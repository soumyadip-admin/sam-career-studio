import os
import sqlite3
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

import outreach
import server
from init_db import DB_PATH, init_db
from resume_design import build_design_payload
from resume_factory import knockout_check, knockout_summary

ROOT = Path(__file__).resolve().parents[1]

MIS_JD = ("MIS Executive. Advanced Excel, pivot tables, VLOOKUP, macros, Power Query. Prepare daily MIS "
          "reports and dashboards in Power BI. Any graduate, 1-3 years.")
TECH_JD = ("Analytics Engineer. Python, dbt, airflow, snowflake, ETL pipelines, data modelling, warehouse, "
           "aws, sql. 3+ years experience.")

MIS_JOB = {"id": 501, "title": "MIS Executive", "company": "HDFC Bank", "location": "Kolkata, India",
           "source": "Naukri", "url": "https://example.com/mis", "description": MIS_JD}
TECH_JOB = {"id": 502, "title": "Analytics Engineer", "company": "DataForge", "location": "Remote",
            "source": "Shine", "url": "https://example.com/tech", "description": TECH_JD}


def payload_for(job, knockout="CLEAR"):
    payload = build_design_payload(job["title"], job["company"], job["description"])
    payload["knockout"] = {"status": knockout}
    return payload


class ComposeTests(unittest.TestCase):
    def test_application_email_is_specific_and_grounded(self):
        job = dict(MIS_JOB)
        draft = outreach.compose(job, payload_for(job), "application",
                                 {"name": "Priya Nair", "email": "priya@example.com"})
        body = draft["body"]
        self.assertIn("MIS Executive", draft["subject"])
        self.assertIn("HDFC Bank", body)
        self.assertIn("Dear Priya Nair,", body)
        self.assertIn("Naukri", body)
        self.assertIn(outreach.SENDER_EMAIL, body)
        self.assertIn("linkedin.com/in/", body.lower())
        self.assertIn("data-analyst-portfolio", body)
        self.assertTrue(draft["evidence_used"])
        self.assertTrue(any(character.isdigit() for character in draft["evidence_used"][0]))
        self.assertGreaterEqual(draft["word_count"], 110)
        self.assertLessEqual(draft["word_count"], 260)

    def test_email_never_claims_an_unsupported_tool(self):
        job = dict(TECH_JOB)
        draft = outreach.compose(job, payload_for(job), "application")
        lowered = draft["body"].lower()
        for unsupported in ("dbt", "airflow", "snowflake"):
            self.assertNotIn(f" {unsupported} ", lowered,
                             f"{unsupported} appears as a claim in: {draft['body'][:400]}")
        self.assertIn("have not used", lowered, "the gap should be admitted, not hidden")

    def test_kinds_differ_and_stay_short(self):
        job = dict(MIS_JOB)
        payload = payload_for(job)
        bodies = {}
        for kind in ("application", "referral", "follow_up", "recruiter_intro"):
            draft = outreach.compose(job, payload, kind)
            bodies[kind] = draft["body"]
            self.assertLessEqual(draft["word_count"], 260, kind)
            self.assertIn("Best regards,", draft["body"])
        self.assertEqual(len(set(bodies.values())), 4)
        self.assertLess(len(bodies["follow_up"].split()), len(bodies["application"].split()))

    def test_greeting_falls_back_to_hiring_team(self):
        draft = outreach.compose(dict(MIS_JOB), payload_for(dict(MIS_JOB)), "application")
        self.assertTrue(draft["body"].startswith("Hello hiring team,"))
        single = outreach.compose(dict(MIS_JOB), payload_for(dict(MIS_JOB)), "recruiter_intro", {"name": "Priya"})
        self.assertTrue(single["body"].startswith("Hi Priya,"))

    def test_warnings_flag_a_blocked_gate_and_missing_recipient(self):
        job = dict(TECH_JOB)
        draft = outreach.compose(job, payload_for(job, "BLOCKED"))
        joined = " ".join(draft["warnings"]).lower()
        self.assertIn("blocked", joined)
        self.assertIn("recruiter email", joined)
        self.assertEqual(draft["to"], "")

    def test_gmail_link_is_prefilled(self):
        draft = outreach.compose(dict(MIS_JOB), payload_for(dict(MIS_JOB)), "application",
                                 {"name": "Priya Nair", "email": "priya@example.com"})
        links = outreach.compose_links(draft)
        self.assertIn("mail.google.com", links["gmail"])
        self.assertIn("to=priya@example.com", links["gmail"])
        self.assertIn("su=Application", links["gmail"])
        self.assertTrue(links["mailto"].startswith("mailto:priya@example.com"))

    def test_html_body_is_safe_and_styled(self):
        draft = outreach.compose(dict(MIS_JOB), payload_for(dict(MIS_JOB)), "application")
        soup = BeautifulSoup(draft["body_html"], "html.parser")
        self.assertTrue(soup.find("p"))
        self.assertNotIn("<script", draft["body_html"].lower())
        self.assertIn("Soumyadip Sarkar", soup.get_text())


class SettingsAndTransportTests(unittest.TestCase):
    def test_settings_report_link_mode_without_credentials(self):
        with patch.dict(os.environ, {"SMTP_USER": "", "SMTP_PASSWORD": ""}, clear=False):
            config = outreach.settings()
        self.assertFalse(config["configured"])
        self.assertEqual(config["delivery"], "gmail_link")
        self.assertIn("Gmail", config["hint"])

    def test_settings_report_smtp_mode_with_credentials(self):
        with patch.dict(os.environ, {"SMTP_USER": "me@gmail.com", "SMTP_PASSWORD": "abcd efgh"}, clear=False):
            config = outreach.settings()
        self.assertTrue(config["configured"])
        self.assertEqual(config["delivery"], "smtp")

    def test_send_smtp_builds_a_real_message_with_attachments(self):
        sent = {}

        class FakeSMTP:
            def __init__(self, host, port, timeout=30, context=None):
                sent["host"] = host; sent["port"] = port

            def ehlo(self):
                return None

            def starttls(self, context=None):
                sent["tls"] = True

            def login(self, user, password):
                sent["login"] = (user, password)

            def send_message(self, message):
                sent["message"] = message

            def quit(self):
                sent["quit"] = True

        draft = outreach.compose(dict(MIS_JOB), payload_for(dict(MIS_JOB)), "application",
                                 {"name": "Priya Nair", "email": "priya@example.com"})
        with patch.dict(os.environ, {"SMTP_USER": "me@gmail.com", "SMTP_PASSWORD": "abcd efgh"}, clear=False), \
                patch.object(outreach.smtplib, "SMTP", FakeSMTP):
            receipt = outreach.send_smtp(draft, [("resume.pdf", b"%PDF-1.4 test", "application/pdf")])
        message = sent["message"]
        self.assertEqual(message["To"], "priya@example.com")
        self.assertEqual(message["Subject"], draft["subject"])
        self.assertIn("me@gmail.com", message["From"])
        attachments = list(message.iter_attachments())
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0].get_filename(), "resume.pdf")
        self.assertTrue(sent.get("tls"))
        self.assertEqual(receipt["message_id"], message["Message-ID"])

    def test_send_without_credentials_explains_itself(self):
        draft = outreach.compose(dict(MIS_JOB), payload_for(dict(MIS_JOB)), "application",
                                 {"email": "priya@example.com"})
        with patch.dict(os.environ, {"SMTP_USER": "", "SMTP_PASSWORD": ""}, clear=False):
            with self.assertRaises(RuntimeError) as caught:
                outreach.send_smtp(draft)
        self.assertIn("SMTP", str(caught.exception))


class OutreachApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(server.app)
        cls.job_ids = []
        con = sqlite3.connect(DB_PATH)
        stamp = datetime.now(timezone.utc).isoformat()
        for index, job in enumerate((MIS_JOB, TECH_JOB), start=1):
            cursor = con.execute(
                """INSERT INTO live_scraped_jobs(source,external_id,title,company,location,role_query,description,
                     url,posted_at,source_observed_at,first_seen_at,last_seen_at,scraped_at,match_score,is_active,
                     provenance,freshness_verified,fit_tier,excluded_reason)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (job["source"], f"test-outreach-{index}", job["title"], job["company"], job["location"], "",
                 job["description"], job["url"], stamp, stamp, stamp, stamp, stamp, 88, 1, job["source"], 1,
                 "Strong", None))
            cls.job_ids.append(cursor.lastrowid)
        cls.con = con
        con.commit()

    @classmethod
    def tearDownClass(cls):
        con = cls.con
        placeholders = ",".join("?" for _ in cls.job_ids)
        pipeline = [row[0] for row in con.execute(
            f"SELECT id FROM jobs WHERE source_job_id IN ({placeholders})", cls.job_ids).fetchall()]
        con.execute(f"DELETE FROM live_scraped_jobs WHERE id IN ({placeholders})", cls.job_ids)
        con.execute(f"DELETE FROM outreach_emails WHERE job_id IN ({placeholders})", cls.job_ids)
        con.execute(f"DELETE FROM recruiter_contacts WHERE job_id IN ({placeholders})", cls.job_ids)
        con.execute(f"DELETE FROM resume_artifacts WHERE job_id IN ({placeholders})", cls.job_ids)
        if pipeline:
            in_clause = ",".join("?" for _ in pipeline)
            con.execute(f"DELETE FROM follow_ups WHERE job_id IN ({in_clause})", pipeline)
            con.execute(f"DELETE FROM jobs WHERE id IN ({in_clause})", pipeline)
        con.commit()
        con.close()

    def test_draft_endpoint_returns_a_sendable_email(self):
        response = self.client.get("/api/outreach/draft", params={
            "job_id": self.job_ids[0], "kind": "application", "recruiter_name": "Priya Nair",
            "recruiter_email": "priya@example.com"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("MIS Executive", data["subject"])
        self.assertEqual(data["to"], "priya@example.com")
        self.assertIn("gmail", data["links"])
        self.assertTrue(data["layout"]["key"])
        self.assertIn("resume", data["attachments_available"])

    def test_send_without_credentials_saves_a_draft_and_offers_gmail(self):
        with patch.dict(os.environ, {"SMTP_USER": "", "SMTP_PASSWORD": ""}, clear=False):
            response = self.client.post("/api/outreach/send", json={
                "job_id": self.job_ids[0], "kind": "application", "to": "priya@example.com"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertFalse(data["sent"])
        self.assertEqual(data["provider"], "gmail_link")
        self.assertIn("mail.google.com", data["gmail_url"])
        log = self.client.get("/api/outreach/log").json()
        self.assertGreaterEqual(log["counts"]["drafts"], 1)

    def test_send_via_smtp_marks_applied_and_schedules_follow_up(self):
        receipt = {"message_id": "<test@sam-career-studio>", "to": "recruiter@company.com",
                   "from": "soumyadipsarkar2106@gmail.com"}
        with patch.dict(os.environ, {"SMTP_USER": "soumyadipsarkar2106@gmail.com",
                                     "SMTP_PASSWORD": "abcd efgh ijkl mnop"}, clear=False), \
                patch.object(outreach, "send_smtp", return_value=receipt) as sender:
            response = self.client.post("/api/outreach/send", json={
                "job_id": self.job_ids[0], "kind": "application", "to": "recruiter@company.com",
                "recruiter_name": "Amit Sen", "mark_applied": True})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["sent"])
        self.assertEqual(data["provider"], "smtp")
        self.assertEqual(len(data["attachments"]), 2)
        self.assertTrue(data["pipeline_job_id"])
        self.assertTrue(data["follow_up_on"])
        attachments = sender.call_args[0][1]
        self.assertTrue(any(name.endswith("_ATS.pdf") for name, _b, _m in attachments))
        self.assertTrue(any("Cover_Letter" in name for name, _b, _m in attachments))
        follow_ups = self.client.get("/api/follow-ups").json()
        self.assertTrue(any(item["job_id"] == data["pipeline_job_id"] for item in follow_ups["items"]))
        log = self.client.get("/api/outreach/log").json()
        self.assertGreaterEqual(log["counts"]["sent"], 1)
        self.assertTrue(any(row["status"] == "sent" and row["to_email"] == "recruiter@company.com"
                            for row in log["items"]))

    def test_failed_send_is_reported_and_logged(self):
        with patch.dict(os.environ, {"SMTP_USER": "me@gmail.com", "SMTP_PASSWORD": "bad"}, clear=False), \
                patch.object(outreach, "send_smtp", side_effect=RuntimeError("535 authentication failed")):
            response = self.client.post("/api/outreach/send", json={
                "job_id": self.job_ids[1], "kind": "recruiter_intro", "to": "someone@company.com"})
        self.assertEqual(response.status_code, 502)
        self.assertIn("authentication failed", response.json()["detail"])
        log = self.client.get("/api/outreach/log").json()
        self.assertGreaterEqual(log["counts"]["failed"], 1)

    def test_settings_endpoint_documents_setup(self):
        data = self.client.get("/api/outreach/settings").json()
        self.assertEqual(data["sender"]["email"], "soumyadipsarkar2106@gmail.com")
        self.assertTrue(any("App Password" in step for step in data["setup"]))
        self.assertEqual({kind["key"] for kind in data["kinds"]},
                         {"application", "referral", "recruiter_intro", "follow_up"})

    def test_recruiter_contact_is_saved_per_job(self):
        response = self.client.post(f"/api/jobs/{self.job_ids[0]}/recruiter", json={
            "name": "Priya Nair", "email": "priya@example.com", "role": "Talent Acquisition"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["saved"]["email"], "priya@example.com")
        contacts = self.client.get("/api/outreach/log").json()["contacts"]
        self.assertTrue(any(contact["job_id"] == self.job_ids[0] for contact in contacts))


class OutreachUiContractTests(unittest.TestCase):
    def test_nav_and_section_exist(self):
        soup = BeautifulSoup((ROOT / "templates/index.html").read_text(), "html.parser")
        self.assertIn("#outreach", [link.get("href") for link in soup.select("#nav a")])
        for element_id in ("outreach", "outreachJob", "outreachKinds", "outreachName", "outreachTo",
                           "emailSubject", "emailBody", "sendEmail", "openGmail", "outreachLog",
                           "smtpSetup", "deliveryState"):
            self.assertIsNotNone(soup.select_one(f"#{element_id}"), element_id)

    def test_front_end_binds_the_outreach_endpoints(self):
        script = (ROOT / "static/app.js").read_text()
        for token in ("/api/outreach/settings", "/api/outreach/draft", "/api/outreach/send",
                      "/api/outreach/log", "jumpToOutreach", "job-email", "mail.google.com"):
            self.assertIn(token, script)
        self.assertIn("outreachJobOptions", script)

    def test_radar_cards_carry_layout_and_gate_badges(self):
        script = (ROOT / "static/app.js").read_text()
        self.assertIn("radar-badges", script)
        self.assertIn("paintRadarBadges", script)
        self.assertIn("job-email", script)


if __name__ == "__main__":
    unittest.main()
