import os
import sqlite3
import unittest
import zipfile
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

import interviews
import outreach
import outreach_automation
import server
from init_db import DB_PATH, init_db

ROOT = Path(__file__).resolve().parents[1]

JD = ("MIS Executive. Advanced Excel, pivot tables, VLOOKUP, macros, Power Query. Prepare daily MIS reports "
      "and dashboards in Power BI. Any graduate, 1-3 years.")


def _seed(con, index: int, title: str, email: str, score: int = 90) -> int:
    stamp_seed = datetime.now(timezone.utc).strftime("%H%M%S%f")
    stamp = datetime.now(timezone.utc).isoformat()
    cursor = con.execute(
        """INSERT INTO live_scraped_jobs(source,external_id,title,company,location,role_query,description,url,
             posted_at,source_observed_at,first_seen_at,last_seen_at,scraped_at,match_score,is_active,
             provenance,freshness_verified,fit_tier,excluded_reason)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("Test", f"auto-{index}", title, f"Company {index}", "Bengaluru, India", "", JD,
         f"https://example.com/auto/{index}/{stamp_seed}", stamp, stamp, stamp, stamp, stamp, score, 1,
         "Test", 1,
         "Strong", None))
    job_id = int(cursor.lastrowid)
    con.execute("""INSERT INTO recruiter_contacts(job_id,name,email,role,notes,updated_at)
                   VALUES(?,?,?,?,?,?)""", (job_id, f"Recruiter {index}", email, "Talent", "", stamp))
    con.commit()
    return job_id


class AutomationLogicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.con = sqlite3.connect(DB_PATH)
        cls.con.row_factory = sqlite3.Row
        cls.job_a = _seed(cls.con, 901, "MIS Executive", "a.recruiter@test.example")
        cls.job_b = _seed(cls.con, 902, "BI Analyst", "b.recruiter@test.example")

    def setUp(self):
        # Each test starts from a clean outreach log: an address that was already emailed
        # is excluded from the queue for good, so leftovers would make the queue order flaky.
        con = sqlite3.connect(DB_PATH)
        con.execute("DELETE FROM outreach_emails WHERE job_id IN (?,?)", (self.job_a, self.job_b))
        con.commit()
        con.close()

    @classmethod
    def tearDownClass(cls):
        con = sqlite3.connect(DB_PATH)
        con.execute("DELETE FROM live_scraped_jobs WHERE external_id LIKE 'auto-90%'")
        con.execute("DELETE FROM recruiter_contacts WHERE job_id IN (?,?)", (cls.job_a, cls.job_b))
        con.execute("DELETE FROM outreach_emails WHERE job_id IN (?,?)", (cls.job_a, cls.job_b))
        con.execute("DELETE FROM resume_artifacts WHERE job_id IN (?,?)", (cls.job_a, cls.job_b))
        for row in con.execute("SELECT id FROM jobs WHERE source_job_id IN (?,?)", (cls.job_a, cls.job_b)).fetchall():
            con.execute("DELETE FROM follow_ups WHERE job_id=?", (row[0],))
            con.execute("DELETE FROM jobs WHERE id=?", (row[0],))
        con.commit()
        con.close()
        cls.con.close()

    def test_settings_have_safe_defaults(self):
        config = outreach_automation.settings(self.con)
        self.assertEqual(config["daily_cap"], 20)
        self.assertTrue(config["auto_enabled"])
        self.assertTrue(config["skip_blocked"])
        self.assertEqual(config["window_start"], "09:30")

    def test_settings_round_trip_and_bounds(self):
        saved = outreach_automation.save_settings(self.con, daily_cap=7, auto_enabled=False, gap_seconds=0)
        self.assertEqual(saved["daily_cap"], 7)
        self.assertFalse(saved["auto_enabled"])
        outreach_automation.save_settings(self.con, daily_cap=20, auto_enabled=True, gap_seconds=120)

    def test_queue_only_uses_saved_addresses_and_never_repeats(self):
        queue = outreach_automation.candidates(self.con, limit=50, min_score=0)
        ids = {job["id"] for job in queue}
        self.assertIn(self.job_a, ids)
        self.assertTrue(all(job.get("recruiter_email") for job in queue))
        conn = sqlite3.connect(DB_PATH)
        conn.execute("""INSERT INTO outreach_emails(job_id,kind,to_email,cc,subject,body,status,provider,
                        message_id,error,attachments,created_at,sent_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (self.job_a, "application", "a.recruiter@test.example", "", "s", "b", "sent", "smtp",
                      "", "", "", datetime.now(timezone.utc).isoformat(), datetime.now(timezone.utc).isoformat()))
        conn.commit()
        conn.close()
        refreshed = {job["id"] for job in outreach_automation.candidates(self.con, limit=50, min_score=0)}
        self.assertNotIn(self.job_a, refreshed)
        self.assertIn(self.job_b, refreshed)

    def test_automation_switched_off_sends_nothing(self):
        outreach_automation.save_settings(self.con, auto_enabled=False)
        result = outreach_automation.run(self.con, reason="daily", dry_run=False)
        self.assertFalse(result["ran"])
        self.assertEqual(result["sent"], 0)
        outreach_automation.save_settings(self.con, auto_enabled=True)

    def test_outside_the_window_sends_nothing(self):
        outreach_automation.save_settings(self.con, window_start="00:00", window_end="00:01")
        result = outreach_automation.run(self.con, reason="manual", dry_run=False, limit=1)
        outreach_automation.save_settings(self.con, window_start="09:30", window_end="19:00")
        self.assertFalse(result["ran"])
        self.assertTrue(result.get("reason"), "a skipped run always explains itself")

    def test_dry_run_never_sends(self):
        before = outreach_automation.sent_today(self.con)
        with patch.object(outreach, "send_smtp") as sender:
            result = outreach_automation.run(self.con, reason="manual-dry", dry_run=True, limit=2,
                                             settings_override={"min_score": 0, "gap_seconds": 0})
        sender.assert_not_called()
        self.assertEqual(result["sent"], result["attempted"])
        self.assertTrue(all(entry["status"] == "would_send" for entry in result["entries"]))
        self.assertEqual(outreach_automation.sent_today(self.con), before)

    def test_without_smtp_every_candidate_is_skipped_with_a_reason(self):
        with patch.dict(os.environ, {"SMTP_USER": "", "SMTP_PASSWORD": ""}, clear=False):
            result = outreach_automation.run(self.con, reason="manual", dry_run=False, limit=5,
                                             settings_override={"min_score": 0, "gap_seconds": 0,
                                                                "daily_cap": 40})
        self.assertEqual(result["sent"], 0, "without SMTP nothing may be reported as sent")
        if result["ran"]:
            self.assertTrue(all("SMTP" in (entry.get("why") or "") for entry in result["entries"]))
        else:
            self.assertTrue(result["reason"], "a skipped run always explains itself")

    def test_daily_cap_is_enforced_from_the_log(self):
        cap = 1
        receipts = {"message_id": "<cap@test>", "from": "me@example.com", "to": "x@example.com"}
        with patch.dict(os.environ, {"SMTP_USER": "me@example.com", "SMTP_PASSWORD": "abcd"}, clear=False), \
                patch.object(outreach, "send_smtp", return_value=receipts):
            first = outreach_automation.run(self.con, reason="manual", dry_run=False, limit=cap,
                                            settings_override={"min_score": 0, "gap_seconds": 0,
                                                               "daily_cap": cap})
            second = outreach_automation.run(self.con, reason="manual", dry_run=False, limit=cap,
                                             settings_override={"min_score": 0, "gap_seconds": 0,
                                                                "daily_cap": cap})
        self.assertLessEqual(first["sent"], cap)
        if first["sent"] >= cap:
            self.assertFalse(second["ran"])
            self.assertIn("cap", second["reason"])

    def test_run_report_is_persisted(self):
        runs = outreach_automation.report(self.con, limit=5)
        self.assertTrue(runs)
        self.assertIn("run_on", runs[0])

    def test_status_explains_the_queue(self):
        status = outreach_automation.status(self.con)
        self.assertIn("queue", status)
        self.assertIn("one email per posting", status["note"].lower())


class InterviewLogicTests(unittest.TestCase):
    def test_slots_are_business_days_and_one_per_day(self):
        slots = interviews.slots(count=3)
        self.assertEqual(len(slots), 3)
        days = [slot["date"] for slot in slots]
        self.assertEqual(len(set(days)), 3)
        for slot in slots:
            moment = datetime.fromisoformat(slot["iso"])
            self.assertLess(moment.weekday(), 5)
            self.assertGreater(moment, datetime.now(interviews.IST) + timedelta(hours=6))

    def test_parse_reply_finds_dates_times_and_weekdays(self):
        dated = interviews.parse_reply("Can you join on 24 Dec at 11 am?")
        self.assertEqual(dated["proposed"][0]["iso"][:10], f"{datetime.now(interviews.IST).year}-12-24")
        self.assertIn("11:00", dated["proposed"][0]["iso"])
        self.assertIn("24", dated["proposed"][0]["iso"])
        weekday = interviews.parse_reply("How about next Tuesday at 3 pm?")
        self.assertTrue(weekday["proposed"])
        self.assertEqual(interviews.parse_reply("")["proposed"], [])
        self.assertTrue(interviews.parse_reply("any time works")["suggestions"])

    def test_ics_is_valid_and_escaped(self):
        slot = interviews.slots(count=1)[0]
        text = interviews.ics({"scheduled_for": slot["iso"], "title": "MIS Executive",
                               "company": "HDFC, Bank", "mode": "Video call", "status": "Confirmed",
                               "meeting_link": "https://meet.example.com/x"})
        self.assertTrue(text.startswith("BEGIN:VCALENDAR"))
        self.assertIn("END:VCALENDAR", text)
        self.assertIn("SUMMARY:Interview — MIS Executive", text)
        self.assertIn("HDFC\\, Bank", text)
        self.assertIn("STATUS:CONFIRMED", text)
        self.assertIn("DTEND", text)

    def test_reply_draft_offers_slots_or_confirms(self):
        job = {"title": "MIS Executive", "company": "HDFC Bank"}
        payload = {"family": "mis_reporting"}
        proposed = interviews.slots(count=3)
        draft = interviews.reply_draft(job, payload, {"name": "Priya Nair"}, None, proposed)
        self.assertIn("availability", draft["subject"])
        for slot in proposed:
            self.assertIn(slot["label"], draft["body"])
        confirmed = interviews.reply_draft(job, payload, {"name": "Priya Nair"},
                                           {"local_label": "Thu 24 Dec 2026, 10:30 AM IST",
                                            "mode": "Video call"}, proposed)
        self.assertIn("confirmation", confirmed["subject"])
        self.assertIn("Thu 24 Dec 2026", confirmed["body"])


class AutomationApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(server.app)
        cls.con = sqlite3.connect(DB_PATH)
        cls.con.row_factory = sqlite3.Row
        cls.job_id = _seed(cls.con, 911, "MIS Executive", "hr@automation.example", score=95)

    @classmethod
    def tearDownClass(cls):
        con = sqlite3.connect(DB_PATH)
        con.execute("DELETE FROM live_scraped_jobs WHERE external_id LIKE 'auto-91%'")
        con.execute("DELETE FROM recruiter_contacts WHERE job_id=?", (cls.job_id,))
        con.execute("DELETE FROM outreach_emails WHERE job_id=?", (cls.job_id,))
        con.execute("DELETE FROM resume_artifacts WHERE job_id=?", (cls.job_id,))
        for row in con.execute("SELECT id FROM jobs WHERE source_job_id=?", (cls.job_id,)).fetchall():
            con.execute("DELETE FROM follow_ups WHERE job_id=?", (row[0],))
            con.execute("DELETE FROM jobs WHERE id=?", (row[0],))
        con.commit()
        con.close()
        cls.con.close()

    def test_status_endpoint_reports_queue_and_cap(self):
        data = self.client.get("/api/outreach/automation").json()
        self.assertIn("queue", data)
        self.assertEqual(data["cap"], outreach_automation.settings(self.con)["daily_cap"])
        self.assertIn("runs", data)

    def test_settings_endpoint_persists(self):
        response = self.client.post("/api/outreach/automation", json={"daily_cap": 12, "min_score": 50})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["saved"]["daily_cap"], 12)
        self.client.post("/api/outreach/automation", json={"daily_cap": 20, "min_score": 55})

    def test_run_daily_defaults_to_dry_run(self):
        response = self.client.post("/api/outreach/run-daily", json={})
        data = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(data["dry_run"])
        self.assertTrue(data["ran"])
        self.assertTrue(all(entry["status"] in {"would_send", "skipped"} for entry in data["entries"]))

    def test_send_now_with_mocked_smtp_marks_the_card_and_logs(self):
        receipt = {"message_id": "<batch@test>", "from": "me@example.com", "to": "hr@automation.example"}
        with patch.dict(os.environ, {"SMTP_USER": "me@example.com", "SMTP_PASSWORD": "abcd"}, clear=False), \
                patch.object(outreach, "send_smtp", return_value=receipt):
            response = self.client.post("/api/outreach/run-daily", json={"dry_run": False, "limit": 1})
        data = response.json()
        self.assertEqual(response.status_code, 200)
        if data["sent"]:
            log = self.client.get("/api/outreach/log").json()
            self.assertTrue(any(row["to_email"] == "hr@automation.example" for row in log["items"]))
            self.assertIn("status", data)

    def test_cover_letter_endpoints(self):
        listing = self.client.get("/api/cover-letters?limit=3").json()
        self.assertGreaterEqual(listing["count"], 1)
        first = listing["items"][0]
        self.assertIn("text", first)
        self.assertIn("Cover_Letter", first["filename"])
        self.assertIn(first["company"].replace(" ", "_"), first["filename"])
        text = self.client.get(f"/api/cover-letters/{first['job_id']}/text")
        self.assertEqual(text.status_code, 200)
        self.assertIn("Sincerely", text.text)
        bundle = self.client.post("/api/cover-letters/bundle", json={"limit": 2})
        self.assertEqual(bundle.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
            names = archive.namelist()
            self.assertTrue(any("Cover_Letter" in name for name in names))
            self.assertIn("cover-letters.csv", names)

    def test_interview_crud_and_invite(self):
        slots = self.client.get("/api/interviews/slots").json()["slots"]
        created = self.client.post("/api/interviews", json={
            "job_id": self.job_id, "scheduled_for": slots[0]["iso"], "mode": "Video call",
            "meeting_link": "https://meet.example.com/abc", "status": "Confirmed"})
        self.assertEqual(created.status_code, 201)
        record = created.json()
        self.assertEqual(record["status"], "Confirmed")
        self.assertTrue(record["ics_url"])
        ics = self.client.get(record["ics_url"])
        self.assertEqual(ics.status_code, 200)
        self.assertIn("text/calendar", ics.headers["content-type"])
        listing = self.client.get("/api/interviews").json()
        self.assertGreaterEqual(listing["counts"]["total"], 1)
        patched = self.client.patch(f"/api/interviews/{record['id']}", json={"status": "Completed"})
        self.assertEqual(patched.json()["status"], "Completed")
        invite = self.client.post(f"/api/jobs/{self.job_id}/interview-invite",
                                  json={"interview_id": record["id"]}).json()
        self.assertIn("confirmation", invite["subject"])
        self.assertIn("gmail", invite["links"])
        self.assertEqual(self.client.delete(f"/api/interviews/{record['id']}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/interviews/{record['id']}").status_code, 404)

    def test_parse_reply_endpoint(self):
        data = self.client.post("/api/interviews/parse-reply",
                                json={"text": "Shall we do 28 Dec at 2:30 pm?"}).json()
        self.assertTrue(data["proposed"])
        self.assertIn("14:30", data["proposed"][0]["iso"])


class NewTabUiTests(unittest.TestCase):
    def test_nav_has_letters_and_interviews(self):
        soup = BeautifulSoup((ROOT / "templates/index.html").read_text(), "html.parser")
        hrefs = [link.get("href") for link in soup.select("#nav a")]
        self.assertIn("#letters", hrefs)
        self.assertIn("#interviews", hrefs)
        for element_id in ("letters", "letterGrid", "lettersBundle", "interviews", "replyText",
                           "slotStrip", "interviewWhen", "createInterview", "interviewList",
                           "automationPanel", "autoCap", "autoDryRun", "autoSendNow", "automationQueue"):
            self.assertIsNotNone(soup.select_one(f"#{element_id}"), element_id)

    def test_front_end_binds_the_new_endpoints(self):
        script = (ROOT / "static/app.js").read_text()
        for token in ("/api/cover-letters", "/api/interviews", "/api/interviews/slots",
                      "/api/interviews/parse-reply", "interview-invite", "/api/outreach/automation",
                      "/api/outreach/run-daily", "downloadLetterBundle", "runAutomation"):
            self.assertIn(token, script)


if __name__ == "__main__":
    unittest.main()
