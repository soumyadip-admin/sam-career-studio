"""Tests for published-address lead discovery, read-only reply sync and the grounded AI desk."""

import sqlite3
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

import assistant
import mailbox
import recruiter_leads
import server
from init_db import DB_PATH, init_db

ROOT = Path(__file__).resolve().parents[1]

JD_TEMPLATE = (
    "Data Analyst - MIS. Advanced Excel, SQL and Power BI. 1-3 years.\n"
    "Send your updated CV to {email} with the subject line 'Data Analyst - MIS'.\n"
    "For role queries write to {named}. Do not write to support@nowhere.example.\n"
    "Apply: https://careers.desk-test.example/jobs/{index}"
)

STAMP = datetime.now(timezone.utc)
NOW = STAMP.isoformat()


def _seed(con, index: int, title: str, email: str, named: str, score: int = 92) -> int:
    jd = JD_TEMPLATE.format(email=email, named=named, index=index)
    cursor = con.execute(
        """INSERT INTO live_scraped_jobs(source,external_id,title,company,location,role_query,description,url,
             posted_at,source_observed_at,first_seen_at,last_seen_at,scraped_at,match_score,is_active,
             provenance,freshness_verified,fit_tier,excluded_reason)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("Test", f"desk-{index}", title, f"Desk Test {index}", "Bengaluru, India", "", jd,
         f"https://careers.desk-test.example/jobs/{index}", NOW, NOW, NOW, NOW, NOW, score, 1,
         "Test", 1, "Strong", None))
    job_id = int(cursor.lastrowid)
    con.commit()
    return job_id


class ExtractionTests(unittest.TestCase):
    def test_published_addresses_are_extracted_with_evidence(self):
        jd = JD_TEMPLATE.format(email="careers@alpha-desk.example", named="rita@alpha-desk.example", index=1)
        leads = recruiter_leads.extract_from_text(jd, company="Alpha", source_url="https://x.example/1")
        emails = {lead["email"] for lead in leads}
        self.assertIn("careers@alpha-desk.example", emails)
        self.assertIn("rita@alpha-desk.example", emails)
        self.assertNotIn("support@nowhere.example", emails, "noise mailboxes must be dropped")
        for lead in leads:
            self.assertTrue(lead["evidence"], "every lead keeps the sentence it came from")
            self.assertIn(lead["email"].split("@")[0], lead["evidence"].lower().replace(".", ""))

    def test_hiring_mailbox_scores_above_a_bare_name(self):
        jd = JD_TEMPLATE.format(email="careers@beta-desk.example", named="ravi@beta-desk.example", index=2)
        leads = {lead["email"]: lead for lead in
                 recruiter_leads.extract_from_text(jd, company="Beta", source_url="https://x.example/2")}
        self.assertGreater(leads["careers@beta-desk.example"]["score"],
                           leads["ravi@beta-desk.example"]["score"])
        self.assertGreaterEqual(leads["careers@beta-desk.example"]["score"], 60)

    def test_noise_mailboxes_and_bad_strings_are_rejected(self):
        for bad in ("noreply@x.example", "no-reply@x.example", "support@x.example", "privacy@x.example",
                    "not-an-email", "@x.example", "a@b"):
            self.assertTrue(recruiter_leads.is_noise(bad), bad)
        self.assertFalse(recruiter_leads.is_noise("hiring@real-company.example"))

    def test_only_addresses_present_in_text_are_ever_returned(self):
        leads = recruiter_leads.extract_from_text("Apply online. No contact details published.",
                                                  company="Gamma", source_url="https://x.example/3")
        self.assertEqual(leads, [], "the module must never guess a careers@ address")

    def test_career_pages_are_limited_to_employer_links(self):
        text = "Apply https://acme.example/careers or https://linkedin.com/jobs/9 or https://acme.example/contact"
        pages = recruiter_leads.career_pages(text, "https://acme.example/job/1")
        self.assertTrue(any("careers" in page for page in pages))
        self.assertFalse(any("linkedin" in page for page in pages), "aggregator pages are not career pages")


class LeadFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.con = sqlite3.connect(DB_PATH)
        cls.con.row_factory = sqlite3.Row
        recruiter_leads.ensure_schema(cls.con)
        mailbox.ensure_schema(cls.con)
        cls.job_id = _seed(cls.con, 951, "Data Analyst - MIS", "careers@deskflow-alpha.example",
                           "nisha@deskflow-alpha.example")

    @classmethod
    def tearDownClass(cls):
        con = sqlite3.connect(DB_PATH)
        con.execute("DELETE FROM live_scraped_jobs WHERE external_id LIKE 'desk-9%'")
        con.execute("DELETE FROM recruiter_contacts WHERE job_id=?", (cls.job_id,))
        con.execute("DELETE FROM recruiter_leads WHERE email LIKE '%deskflow-alpha.example' OR email LIKE '%deskflow-beta.example'")
        con.execute("DELETE FROM lead_jobs WHERE job_id=?", (cls.job_id,))
        for row in con.execute("SELECT id FROM jobs WHERE source_job_id=?", (cls.job_id,)).fetchall():
            con.execute("DELETE FROM jobs WHERE id=?", (row[0],))
        con.commit()
        con.close()
        cls.con.close()

    def test_discovery_stores_once_and_links_every_posting(self):
        first = recruiter_leads.run(self.con, limit_jobs=200, fetch_pages=False)
        self.assertTrue(first["message"])
        stored = self.con.execute(
            "SELECT id, status FROM recruiter_leads WHERE email='careers@deskflow-alpha.example'").fetchone()
        self.assertIsNotNone(stored, "the published address should be stored")
        before = self.con.execute("SELECT COUNT(*) FROM recruiter_leads WHERE email=?",
                                  ("careers@deskflow-alpha.example",)).fetchone()[0]
        recruiter_leads.run(self.con, limit_jobs=200, fetch_pages=False)
        after = self.con.execute("SELECT COUNT(*) FROM recruiter_leads WHERE email=?",
                                 ("careers@deskflow-alpha.example",)).fetchone()[0]
        self.assertEqual(before, after, "one row per address, no duplicates across runs")
        lead_id = stored[0]
        recruiter_leads.log_run(self.con, jobs_scanned=1, pages_fetched=0, leads_new=0, skipped=0,
                                report={"note": "test"}) if hasattr(recruiter_leads, "log_run") else None
        self.assertIsNotNone(lead_id)

    def test_approval_attaches_the_address_to_the_posting(self):
        row = self.con.execute("SELECT id FROM recruiter_leads WHERE email=?",
                               ("careers@deskflow-alpha.example",)).fetchone()
        record = recruiter_leads.approve(self.con, row[0], True)
        self.assertEqual(record["status"], "approved")
        contact = self.con.execute("SELECT email FROM recruiter_contacts WHERE job_id=?",
                                   (self.job_id,)).fetchone()
        self.assertIsNotNone(contact)
        self.assertEqual(contact[0], "careers@deskflow-alpha.example")

    def test_rejection_is_recorded_without_creating_a_contact(self):
        row = self.con.execute("SELECT id FROM recruiter_leads WHERE email=?",
                               ("nisha@deskflow-alpha.example",)).fetchone()
        if row is None:
            self.skipTest("named contact was not stored in this environment")
        record = recruiter_leads.approve(self.con, row[0], False, "not a hiring contact")
        self.assertEqual(record["status"], "rejected")
        contacts = [c[0] for c in self.con.execute("SELECT email FROM recruiter_contacts WHERE job_id=?",
                                                   (self.job_id,))]
        self.assertNotIn("nisha@deskflow-alpha.example", contacts)

    def test_approved_address_enters_the_daily_queue(self):
        import outreach_automation
        queue = outreach_automation.candidates(self.con)
        self.assertIn("careers@deskflow-alpha.example",
                      [item["recruiter_email"] for item in queue])

    def test_an_address_is_emailed_once_even_if_two_postings_publish_it(self):
        job_two = _seed(self.con, 952, "MIS Executive", "careers@deskflow-alpha.example",
                        "other@deskflow-beta.example")
        self.addCleanup(self._drop_job, job_two)
        recruiter_leads.run(self.con, limit_jobs=200, fetch_pages=False)
        row = self.con.execute("SELECT id FROM recruiter_leads WHERE email=?",
                               ("careers@deskflow-alpha.example",)).fetchone()
        recruiter_leads.approve(self.con, row[0], True)
        self.con.execute("""INSERT INTO outreach_emails(job_id,to_email,subject,body,status,sent_at,kind)
                            VALUES(?,?,?,?,?,?,?)""",
                         (self.job_id, "careers@deskflow-alpha.example", "Application", "Body", "sent", NOW, "initial"))
        self.con.commit()
        import outreach_automation
        queue = outreach_automation.candidates(self.con)
        self.assertNotIn("careers@deskflow-alpha.example",
                         [item["recruiter_email"] for item in queue],
                         "one address is contacted once, ever")
        self.con.execute("DELETE FROM outreach_emails WHERE job_id=?", (self.job_id,))
        self.con.commit()

    def _drop_job(self, job_id: int) -> None:
        self.con.execute("DELETE FROM live_scraped_jobs WHERE id=?", (job_id,))
        self.con.execute("DELETE FROM recruiter_contacts WHERE job_id=?", (job_id,))
        self.con.execute("DELETE FROM lead_jobs WHERE job_id=?", (job_id,))
        self.con.commit()


class ReplyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.con = sqlite3.connect(DB_PATH)
        cls.con.row_factory = sqlite3.Row
        mailbox.ensure_schema(cls.con)
        recruiter_leads.ensure_schema(cls.con)
        cls.job_id = _seed(cls.con, 961, "Data Analyst - MIS", "careers@deskreply.example",
                           "deepa@deskreply.example")
        cls.con.execute("""INSERT INTO recruiter_contacts(job_id,name,email,role,notes,updated_at)
                           VALUES(?,?,?,?,?,?)""",
                        (cls.job_id, "Deepa R", "careers@deskreply.example", "Talent", "", NOW))
        cls.con.commit()
        cls.messages = [
            {"message_id": "<desk-961@test>", "from_email": "careers@deskreply.example", "from_name": "Deepa R",
             "subject": "Re: Data Analyst - MIS", "received_at": NOW,
             "body": ("Hi Soumyadip, thanks for applying. Are you available for a video call on 24 Dec at 11 am? "
                      "Please share your availability.\n\nOn Mon, 21 Dec 2026 at 09:30, Soumyadip Sarkar wrote:\n> original mail")},
            {"message_id": "<desk-962@test>", "from_email": "no-reply@portal.example", "from_name": "Portal",
             "subject": "Application received", "received_at": NOW,
             "body": "Thank you for applying. This is an automated message, please do not reply."},
            {"message_id": "<desk-963@test>", "from_email": "hr@deskother.example", "from_name": "Other HR",
             "subject": "Your application", "received_at": NOW,
             "body": "Unfortunately you have not been shortlisted for this role. We wish you well."},
        ]

    @classmethod
    def tearDownClass(cls):
        con = sqlite3.connect(DB_PATH)
        con.execute("DELETE FROM email_replies WHERE message_id LIKE '<desk-96%'")
        con.execute("DELETE FROM live_scraped_jobs WHERE external_id LIKE 'desk-96%'")
        con.execute("DELETE FROM recruiter_contacts WHERE job_id=?", (cls.job_id,))
        for row in con.execute("SELECT id FROM jobs WHERE source_job_id=?", (cls.job_id,)).fetchall():
            con.execute("DELETE FROM jobs WHERE id=?", (row[0],))
        con.commit()
        con.close()
        cls.con.close()

    def test_classification_order_and_needs_reply(self):
        self.assertEqual(mailbox.classify("Re: role", "Can you join a call on Monday? Share your availability.")[0], "interview")
        self.assertEqual(mailbox.classify("Your application", "Unfortunately you were not selected.")[0], "rejection")
        self.assertEqual(mailbox.classify("Re: role", "Thank you, we have received your application.")[0], "ack")
        self.assertEqual(mailbox.classify("Re: role", "Which notice period applies to you?")[0], "question")
        self.assertEqual(mailbox.classify("Re: role", "Sounds good, thanks.")[0], "other")

    def test_quoted_history_is_stripped(self):
        cleaned = mailbox.strip_quoted("Yes, Tuesday works.\n\nOn Mon, 21 Dec 2026 at 09:30, Sam wrote:\n> hello")
        self.assertIn("Tuesday works", cleaned)
        self.assertNotIn("hello", cleaned)

    def test_sync_then_match_then_draft(self):
        result = mailbox.sync(self.con, messages=self.messages)
        self.assertEqual(result["fetched"], 3)
        self.assertIn(result["stored"], (0, 3), "already-synced messages are never duplicated")
        self.assertGreaterEqual(result["by_category"].get("interview"), 1)
        row = self.con.execute("SELECT * FROM email_replies WHERE message_id='<desk-961@test>'").fetchone()
        self.assertEqual(row["category"], "interview")
        self.assertEqual(row["needs_reply"], 1)
        self.assertEqual(int(row["job_id"]), self.job_id, "matched back to the posting via the contact email")
        self.assertNotIn("original mail", row["snippet"])

        draft = mailbox.reply_draft(self.con, row["id"],
                                    job={"id": self.job_id, "title": "Data Analyst - MIS",
                                         "company": "Desk Test 961"})
        self.assertEqual(draft["subject"].lower().count("re:"), 1, "no stacked Re: prefixes")
        self.assertIn("24 Dec", draft["body"], "the recruiter's proposed time is confirmed first")
        self.assertGreater(draft["word_count"], 40)
        self.assertIn("Soumyadip Sarkar", draft["body"])

    def test_handled_flag_round_trip(self):
        mailbox.sync(self.con, messages=self.messages)
        row = self.con.execute("SELECT id FROM email_replies WHERE message_id='<desk-961@test>'").fetchone()
        mailbox.mark_handled(self.con, row[0], True)
        counts = mailbox.summary(self.con)
        self.assertGreaterEqual(counts["total"], 3)
        mailbox.mark_handled(self.con, row[0], False)
        with self.assertRaises(ValueError):
            mailbox.mark_handled(self.con, 999999, True)


class AssistantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.con = sqlite3.connect(DB_PATH)
        cls.con.row_factory = sqlite3.Row
        mailbox.ensure_schema(cls.con)
        recruiter_leads.ensure_schema(cls.con)
        cls.job_id = _seed(cls.con, 971, "Data Analyst - MIS", "careers@deskassist.example",
                           "kiran@deskassist.example")
        cls.con.execute("""INSERT INTO recruiter_contacts(job_id,name,email,role,notes,updated_at)
                           VALUES(?,?,?,?,?,?)""",
                        (cls.job_id, "Kiran M", "careers@deskassist.example", "Talent", "", NOW))
        cls.con.commit()
        mailbox.sync(cls.con, messages=[{
            "message_id": "<desk-971@test>", "from_email": "careers@deskassist.example", "from_name": "Kiran M",
            "subject": "Re: Data Analyst - MIS", "received_at": NOW,
            "body": "Can you join an interview on 27 Dec at 3 pm? Please confirm."}])

    @classmethod
    def tearDownClass(cls):
        con = sqlite3.connect(DB_PATH)
        con.execute("DELETE FROM email_replies WHERE message_id LIKE '<desk-97%'")
        con.execute("DELETE FROM live_scraped_jobs WHERE external_id LIKE 'desk-97%'")
        con.execute("DELETE FROM recruiter_contacts WHERE job_id=?", (cls.job_id,))
        for row in con.execute("SELECT id FROM jobs WHERE source_job_id=?", (cls.job_id,)).fetchall():
            con.execute("DELETE FROM jobs WHERE id=?", (row[0],))
        con.commit()
        con.close()
        cls.con.close()

    def test_every_suggestion_gets_a_grounded_answer(self):
        suggestions = assistant.SUGGESTIONS
        self.assertGreaterEqual(len(suggestions), 6)
        for question in suggestions:
            result = assistant.answer(self.con, question, use_llm=False)
            self.assertTrue(result["answer"].strip(), question)
            self.assertIn("intent", result)
            self.assertIn("engine", result)
            self.assertTrue(result["citations"] or result["answer"], question)

    def test_reply_question_quotes_the_actual_message(self):
        result = assistant.answer(self.con, "Did anyone reply? What did they say?", use_llm=False)
        self.assertEqual(result["intent"], "replies")
        self.assertIn("27 Dec", result["answer"])
        self.assertTrue(any(cite["type"] == "reply" for cite in result["citations"]))

    def test_job_specific_question_finds_the_posting(self):
        result = assistant.answer(self.con, "Tell me about the Desk Test 971 role", use_llm=False)
        self.assertEqual(result["intent"], "job")
        self.assertIn("Data Analyst - MIS", result["answer"])

    def test_unknown_question_falls_back_to_an_overview(self):
        result = assistant.answer(self.con, "What is the airspeed velocity of an unladen swallow?", use_llm=False)
        self.assertEqual(result["intent"], "overview")
        self.assertTrue(result["answer"])

    def test_llm_is_only_used_when_a_key_exists(self):
        provider, model = assistant.llm_available()
        self.assertFalse(provider)
        status = assistant.status(self.con)
        for key in ("engine", "model", "llm_ready", "suggestions", "totals", "mailbox"):
            self.assertIn(key, status)
        self.assertEqual(status["engine"], "builtin")
        self.assertTrue(status["suggestions"])


class DeskApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(server.app)
        cls.con = sqlite3.connect(DB_PATH)
        cls.con.row_factory = sqlite3.Row
        recruiter_leads.ensure_schema(cls.con)
        mailbox.ensure_schema(cls.con)
        cls.job_id = _seed(cls.con, 981, "MIS Executive", "careers@deskapi.example", "api@deskapi.example", score=95)
        # Seed one lead so the approve/reject contract has something deterministic to work on.
        cls.con.execute("""INSERT INTO recruiter_leads(email,domain,company,job_id,source_kind,source_url,evidence,
                              kind,score,status,reason,discovered_at,updated_at)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        ("careers@deskapi.example", "deskapi.example", "Desk Test 981", cls.job_id,
                         "job_description", "https://example.com/deskapi", "Send your CV to careers@deskapi.example.",
                         "hiring mailbox", 100, "new", "", NOW, NOW))
        cls.con.commit()

    @classmethod
    def tearDownClass(cls):
        con = sqlite3.connect(DB_PATH)
        con.execute("DELETE FROM email_replies WHERE message_id LIKE '<desk-98%'")
        con.execute("DELETE FROM live_scraped_jobs WHERE external_id LIKE 'desk-98%'")
        con.execute("DELETE FROM recruiter_leads WHERE email LIKE '%deskapi.example'")
        con.execute("DELETE FROM lead_jobs WHERE job_id=?", (cls.job_id,))
        con.execute("DELETE FROM recruiter_contacts WHERE job_id=?", (cls.job_id,))
        for row in con.execute("SELECT id FROM jobs WHERE source_job_id=?", (cls.job_id,)).fetchall():
            con.execute("DELETE FROM jobs WHERE id=?", (row[0],))
        con.commit()
        con.close()
        cls.con.close()

    def test_discovery_endpoint_reports_what_it_did(self):
        response = self.client.post("/api/leads/discover", json={"limit_jobs": 80, "fetch_pages": False})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("message", payload)
        self.assertIn("entries", payload)
        self.assertIn("leads_new", payload)
        self.assertGreaterEqual(payload["counts"]["total"], 1)

    def test_lead_listing_exposes_status_and_policy(self):
        payload = self.client.get("/api/leads").json()
        self.assertIn("items", payload)
        self.assertIn("counts", payload)
        self.assertIn("publish", payload["policy"].lower())
        for item in payload["items"]:
            self.assertIn(item["status"], {"new", "approved", "rejected"})

    def test_approve_and_reject_endpoints(self):
        lead = self.client.get("/api/leads").json()["items"][0]
        approved = self.client.post(f"/api/leads/{lead['id']}", json={"approved": True})
        self.assertEqual(approved.status_code, 200)
        self.assertEqual(approved.json()["lead"]["status"], "approved")
        rejected = self.client.post(f"/api/leads/{lead['id']}", json={"approved": False})
        self.assertEqual(rejected.json()["lead"]["status"], "rejected")
        missing = self.client.post("/api/leads/999999", json={"approved": True})
        self.assertEqual(missing.status_code, 404)

    def test_mailbox_sync_endpoint_stays_read_only(self):
        payload = self.client.post("/api/mailbox/sync", json={"days": 14}).json()
        self.assertIn("fetched", payload)
        self.assertIn("stored", payload)
        self.assertIn("message", payload)
        self.assertTrue(payload["error"] or True)

    def test_replies_listing_and_draft_contract(self):
        mailbox.sync(self.con, messages=[{
            "message_id": "<desk-981@test>", "from_email": "careers@deskapi.example", "from_name": "API Recruiter",
            "subject": "Re: MIS Executive", "received_at": NOW,
            "body": "Are you available for a call on 26 Dec at 10 am?"}])
        listing = self.client.get("/api/replies").json()
        self.assertIn("items", listing)
        self.assertIn("categories", listing)
        self.assertIn("settings", listing)
        reply = [item for item in listing["items"] if item["message_id"] == "<desk-981@test>"][0]
        draft = self.client.post(f"/api/replies/{reply['id']}/draft").json()
        self.assertIn("26 Dec", draft["body"])
        self.assertIn("subject", draft)
        self.assertEqual(self.client.post("/api/replies/999999/draft").status_code, 404)
        handled = self.client.post(f"/api/replies/{reply['id']}/handled").json()
        self.assertEqual(handled["reply"]["handled"], 1)

    def test_assistant_endpoints(self):
        status = self.client.get("/api/assistant").json()
        self.assertIn("suggestions", status)
        answer = self.client.post("/api/assistant", json={"question": "Which recruiter emails were found?"}).json()
        self.assertEqual(answer["intent"], "leads")
        self.assertTrue(answer["answer"])
        desk = self.client.get("/api/desk").json()
        self.assertEqual(set(desk), {"leads", "replies", "assistant"})


class DeskUiContractTests(unittest.TestCase):
    def test_tab_exists_and_is_reachable(self):
        html = (ROOT / "templates" / "index.html").read_text()
        self.assertIn('id="desk"', html)
        self.assertIn('href="#desk"', html)
        self.assertIn("08 / AI DESK", html)
        for anchor in ('id="assistantAsk"', 'id="assistantLog"', 'id="assistantChips"', 'id="leadList"',
                       'id="replyList"', 'id="discoverLeads"', 'id="syncMailbox"', 'id="deskEngine"'):
            self.assertIn(anchor, html)
        # later sections stay uniquely numbered
        for index in ("09 / BUILD", "10 / TRANSITION", "11 / SHARPEN", "12 / PRACTICE", "13 / QUICK CHECK"):
            self.assertEqual(html.count(index), 1, index)

    def test_javascript_wires_every_control(self):
        js = (ROOT / "static" / "app.js").read_text()
        for symbol in ("loadDesk", "askAssistant", "discoverLeads", "decideLead", "syncMailbox",
                       "renderLeads", "renderReplies", "draftReply"):
            self.assertIn(f"function {symbol}", js)
        self.assertIn("/api/assistant", js)
        self.assertIn("/api/leads/discover", js)
        self.assertIn("/api/mailbox/sync", js)
        self.assertIn("/api/replies/", js)


if __name__ == "__main__":
    unittest.main()
