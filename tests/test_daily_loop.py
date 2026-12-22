"""The daily loop: diagnostics, the capped tick, the cron endpoint and state backup."""

import os
import sqlite3
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

import outreach
import outreach_automation as automation
import server
from init_db import DB_PATH, init_db

JD = ("MIS Executive. Advanced Excel (pivot tables, VLOOKUP, Power Query), SQL, Power BI dashboards, daily MIS "
      "reporting. 1-3 years. Send your CV to the address in the posting.")
NOW = datetime.now(timezone.utc).isoformat()
SMTP_ENV = {"SMTP_USER": "soumyadipsarkar2106@gmail.com", "SMTP_PASSWORD": "abcdefghijklmnop"}



def demo_contacts(con):
    """Recruiter rows that belong to the demo dataset, so tests can isolate the queue."""
    return [dict(row) for row in con.execute(
        """SELECT rc.* FROM recruiter_contacts rc JOIN live_scraped_jobs j ON j.id = rc.job_id
           WHERE j.external_id LIKE 'demo-%'""")]


def quarantine(con):
    con.execute("""DELETE FROM recruiter_contacts WHERE job_id IN
                   (SELECT id FROM live_scraped_jobs WHERE external_id LIKE 'demo-%')""")
    con.execute("UPDATE settings SET value='' WHERE key IN ('leads_last_run','mailbox_last_sync')")
    con.commit()


def restore_contacts(con, rows):
    for row in rows:
        keys = [key for key in row if key != "id"]
        con.execute(f"INSERT INTO recruiter_contacts({','.join(keys)}) VALUES({','.join('?' * len(keys))})",
                    tuple(row[key] for key in keys))
    con.commit()


def seed(con, index: int, email: str, score: int = 90) -> int:
    cursor = con.execute(
        """INSERT INTO live_scraped_jobs(source,external_id,title,company,location,role_query,description,url,
             posted_at,source_observed_at,first_seen_at,last_seen_at,scraped_at,match_score,is_active,
             provenance,freshness_verified,fit_tier,excluded_reason)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("Test", f"tick-{index}", f"MIS Executive {index}", f"Tick Co {index}", "Bengaluru, India", "", JD,
         f"https://example.com/tick/{index}", NOW, NOW, NOW, NOW, NOW, score, 1, "Test", 1, "Strong", None))
    job_id = int(cursor.lastrowid)
    con.execute("""INSERT INTO recruiter_contacts(job_id,name,email,role,notes,updated_at)
                   VALUES(?,?,?,?,?,?)""", (job_id, "Talent Team", email, "Talent", "", NOW))
    con.commit()
    return job_id


def fake_smtp(store):
    def _send(draft, attachments, target):
        store.append({"to": draft.get("to"), "subject": draft.get("subject"),
                      "attachments": [name for name, _content, _mime in attachments]})
        return {"message_id": f"<tick-{len(store)}@test>"}
    return _send


class DiagnosticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.con = sqlite3.connect(DB_PATH)
        cls.con.row_factory = sqlite3.Row
        automation.ensure_schema(cls.con)
        cls.job = seed(cls.con, 901, "tick.diag@test.example")

    @classmethod
    def tearDownClass(cls):
        con = sqlite3.connect(DB_PATH)
        con.execute("DELETE FROM live_scraped_jobs WHERE external_id LIKE 'tick-90%'")
        con.execute("DELETE FROM recruiter_contacts WHERE email LIKE '%tick.diag%'")
        con.execute("DELETE FROM outreach_emails WHERE to_email LIKE '%tick.diag%'")
        con.execute("DELETE FROM resume_artifacts WHERE job_id=?", (cls.job,))
        con.execute("DELETE FROM follow_ups WHERE job_id=?", (cls.job,))
        for row in con.execute("SELECT id FROM jobs WHERE source_job_id=?", (cls.job,)).fetchall():
            con.execute("DELETE FROM jobs WHERE id=?", (row[0],))
        con.commit()
        con.close()
        cls.con.close()

    def test_missing_smtp_is_reported_with_the_exact_fix(self):
        with patch.dict(os.environ, {"SMTP_USER": "", "SMTP_PASSWORD": ""}, clear=False):
            diag = automation.diagnostics(self.con)
        codes = [item["code"] for item in diag["blockers"]]
        self.assertIn("smtp_missing", codes)
        blocker = next(item for item in diag["blockers"] if item["code"] == "smtp_missing")
        self.assertIn("SMTP_USER", blocker["fix"])
        self.assertIn("App Password", blocker["fix"])
        self.assertFalse(diag["ready"])

    def test_configured_smtp_with_a_queue_is_ready(self):
        with patch.dict(os.environ, SMTP_ENV, clear=False):
            automation.save_settings(self.con, auto_enabled=True, window_start="00:00", window_end="23:59",
                                     daily_cap=20)
            diag = automation.diagnostics(self.con)
        self.assertTrue(diag["configured"])
        self.assertGreaterEqual(diag["queue_size"], 1)
        self.assertTrue(diag["ready"], [item["message"] for item in diag["blockers"]])
        self.assertEqual(diag["remaining_today"], max(0, diag["cap"] - diag["sent_today"]))

    def test_empty_queue_explains_what_discovery_saw(self):
        con = sqlite3.connect(DB_PATH)
        con.execute("INSERT INTO settings(key,value,updated_at) VALUES('leads_last_scanned','170',?) "
                    "ON CONFLICT(key) DO UPDATE SET value='170'", (NOW,))
        con.execute("INSERT INTO settings(key,value,updated_at) VALUES('leads_last_found','0',?) "
                    "ON CONFLICT(key) DO UPDATE SET value='0'", (NOW,))
        con.commit()
        con.close()
        previous = automation.settings(self.con)
        automation.save_settings(self.con, min_score=1000)  # force an empty queue
        try:
            with patch.dict(os.environ, SMTP_ENV, clear=False):
                diag = automation.diagnostics(self.con)
        finally:
            automation.save_settings(self.con, min_score=previous["min_score"])
        blocker = next(item for item in diag["blockers"] if item["code"] == "empty_queue")
        self.assertIn("170", blocker["message"], "the user must see how many postings were read")
        self.assertIn("publish", blocker["fix"].lower())

    def test_outside_window_is_flagged_but_not_fatal_to_diagnostics(self):
        with patch.dict(os.environ, SMTP_ENV, clear=False):
            automation.save_settings(self.con, window_start="00:00", window_end="00:01")
            diag = automation.diagnostics(self.con)
            automation.save_settings(self.con, window_start="00:00", window_end="23:59")
        self.assertIn("outside_window", [item["code"] for item in diag["blockers"]])
        self.assertFalse(diag["in_window"])


class TickTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.con = sqlite3.connect(DB_PATH)
        cls.con.row_factory = sqlite3.Row
        automation.ensure_schema(cls.con)
        cls.jobs = [seed(cls.con, 910 + index, f"tick.{index}@test.example", score=95 - index)
                    for index in range(6)]
        cls.demo = demo_contacts(cls.con)

    @classmethod
    def tearDownClass(cls):
        con = sqlite3.connect(DB_PATH)
        con.execute("DELETE FROM live_scraped_jobs WHERE external_id LIKE 'tick-91%'")
        con.execute("DELETE FROM recruiter_contacts WHERE email LIKE 'tick.%@test.example'")
        con.execute("DELETE FROM outreach_emails WHERE to_email LIKE 'tick.%@test.example'")
        con.execute("DELETE FROM resume_artifacts WHERE job_id IN (%s)" % ",".join("?" * len(cls.jobs)),
                    tuple(cls.jobs))
        con.execute("DELETE FROM follow_ups WHERE job_id IN (%s)" % ",".join("?" * len(cls.jobs)),
                    tuple(cls.jobs))
        for job in cls.jobs:
            for row in con.execute("SELECT id FROM jobs WHERE source_job_id=?", (job,)).fetchall():
                con.execute("DELETE FROM jobs WHERE id=?", (row[0],))
        con.execute("DELETE FROM settings WHERE key IN ('last_tick_at','last_tick_report')")
        con.commit()
        restore_contacts(con, cls.demo)
        con.close()
        cls.con.close()

    def setUp(self):
        con = sqlite3.connect(DB_PATH)
        con.execute("DELETE FROM outreach_emails WHERE to_email LIKE 'tick.%@test.example'")
        con.execute("DELETE FROM outreach_emails WHERE job_id IN (SELECT id FROM live_scraped_jobs "
                    "WHERE external_id LIKE 'demo-%')")
        quarantine(con)
        con.commit()
        con.close()
        automation.save_settings(self.con, auto_enabled=True, daily_cap=20, gap_seconds=0,
                                 window_start="00:00", window_end="23:59", min_score=0)

    def test_one_pass_sends_only_its_slice(self):
        store = []
        with patch.dict(os.environ, SMTP_ENV, clear=False), \
                patch.object(outreach, "send_smtp", side_effect=fake_smtp(store)):
            result = automation.daily_tick(self.con, per_run=2)
        self.assertTrue(result["batch"]["ran"], result["batch"].get("reason"))
        self.assertEqual(result["batch"]["sent"], 2)
        self.assertEqual(len(store), 2)
        self.assertTrue(all(entry["attachments"] for entry in store), "resume (and cover letter) must be attached")
        self.assertIn("message", result)

    def test_two_passes_keep_going_until_the_daily_cap(self):
        automation.save_settings(self.con, daily_cap=3)
        store = []
        with patch.dict(os.environ, SMTP_ENV, clear=False), \
                patch.object(outreach, "send_smtp", side_effect=fake_smtp(store)):
            first = automation.daily_tick(self.con, per_run=2)
            second = automation.daily_tick(self.con, per_run=2)
        self.assertEqual(first["batch"]["sent"], 2)
        self.assertEqual(second["batch"]["sent"], 1, "the cap, not the per-pass slice, is the ceiling")
        self.assertIn("cap", (second["message"] or "").lower() + (second["batch"].get("reason") or "").lower())
        self.assertEqual(automation.sent_today(self.con), 3)

    def test_discovery_runs_once_a_day(self):
        def crawl(con):
            # mimic the real crawl, which records the day it ran
            automation._set_kv(con, "leads_last_run", automation._now().isoformat())
            return {"ran": True, "message": "scanned"}

        with patch.dict(os.environ, SMTP_ENV, clear=False), \
                patch.object(outreach, "send_smtp", side_effect=fake_smtp([])), \
                patch.object(automation, "_run_discovery", side_effect=crawl) as crawl_mock:
            first = automation.daily_tick(self.con, per_run=1)
            second = automation.daily_tick(self.con, per_run=1)
        self.assertEqual(crawl_mock.call_count, 1, "a second tick on the same day must not crawl again")
        self.assertTrue(first["discovery"]["ran"])
        self.assertIsNone(second["discovery"])

    def test_mailbox_errors_are_reported_not_fatal(self):
        with patch.dict(os.environ, {"SMTP_USER": "", "SMTP_PASSWORD": ""}, clear=False), \
                patch.object(outreach, "send_smtp", side_effect=fake_smtp([])):
            result = automation.daily_tick(self.con, per_run=1, send=False)
        self.assertFalse(result["mailbox"]["ran"])
        self.assertIn("SMTP_USER", result["mailbox"]["error"])

    def test_tick_records_its_timestamp_and_caller_for_the_ui(self):
        with patch.dict(os.environ, SMTP_ENV, clear=False), \
                patch.object(outreach, "send_smtp", side_effect=fake_smtp([])):
            automation.daily_tick(self.con, per_run=1, source="cron")
        diag = automation.diagnostics(self.con)
        self.assertTrue(diag["last_tick_at"])
        self.assertEqual(diag["last_tick_source"], "cron", "the UI must say what triggered the last pass")
        self.assertTrue(diag["last_run"], "the batch report must be queryable")
        for key in ("scheduler_started", "last_discovery_at", "last_discovery_scanned", "last_discovery_found"):
            self.assertIn(key, diag)

    def test_a_second_pass_cannot_run_at_the_same_time(self):
        automation._TICK_LOCK.acquire()
        try:
            result = automation.daily_tick(self.con, per_run=2, dry_run=True)
        finally:
            automation._TICK_LOCK.release()
        self.assertFalse(result.get("ran", True))
        self.assertTrue(result.get("busy"))
        self.assertIn("already running", result["message"])

    def test_dry_pass_sends_nothing_real(self):
        with patch.dict(os.environ, SMTP_ENV, clear=False), \
                patch.object(outreach, "send_smtp", side_effect=fake_smtp([])) as sender:
            result = automation.daily_tick(self.con, per_run=2, dry_run=True)
        sender.assert_not_called()
        self.assertEqual(result["batch"]["sent"], 2)
        self.assertEqual(automation.sent_today(self.con), 0)


class CronApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(server.app)
        cls.con = sqlite3.connect(DB_PATH)
        cls.con.row_factory = sqlite3.Row
        automation.ensure_schema(cls.con)
        automation.save_settings(cls.con, gap_seconds=0, window_start="00:00", window_end="23:59", min_score=0)
        cls.job = seed(cls.con, 930, "tick.api@test.example", score=93)
        cls.demo = demo_contacts(cls.con)
        quarantine(cls.con)

    @classmethod
    def tearDownClass(cls):
        con = sqlite3.connect(DB_PATH)
        con.execute("DELETE FROM outreach_emails WHERE to_email LIKE '%tick.api%'")
        con.execute("DELETE FROM recruiter_contacts WHERE email LIKE '%tick.api%'")
        con.execute("DELETE FROM live_scraped_jobs WHERE external_id LIKE 'tick-93%'")
        con.execute("DELETE FROM resume_artifacts WHERE job_id=?", (cls.job,))
        con.execute("DELETE FROM follow_ups WHERE job_id=?", (cls.job,))
        for row in con.execute("SELECT id FROM jobs WHERE source_job_id=?", (cls.job,)).fetchall():
            con.execute("DELETE FROM jobs WHERE id=?", (row[0],))
        restore_contacts(con, cls.demo)
        con.commit()
        con.close()
        cls.con.close()

    def test_tick_endpoint_requires_the_app_key(self):
        with patch.object(server, "APP_ACCESS_KEY", "secret-key"):
            denied = self.client.post("/api/cron/tick", json={"send": False, "discover": False, "mailbox": False})
            allowed = self.client.post("/api/cron/tick", headers={"x-app-key": "secret-key"},
                                       json={"send": False, "discover": False, "mailbox": False})
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(allowed.status_code, 200)
        self.assertIn("diagnostics", allowed.json())

    def test_tick_endpoint_validates_the_slice_size(self):
        response = self.client.post("/api/cron/tick", json={"per_run": 99})
        self.assertEqual(response.status_code, 422)

    def test_tick_endpoint_dry_run_reports_a_plan(self):
        con = sqlite3.connect(DB_PATH)
        con.execute("DELETE FROM outreach_emails WHERE to_email='tick.api@test.example'")
        con.commit()
        con.close()
        with patch.dict(os.environ, SMTP_ENV, clear=False):
            payload = self.client.post("/api/cron/tick", json={
                "per_run": 2, "dry_run": True, "discover": False, "mailbox": False, "send": True}).json()
        self.assertTrue(payload["batch"]["ran"])
        self.assertGreaterEqual(payload["batch"]["sent"], 1)
        self.assertEqual(automation.sent_today(self.con), 0)

    def test_send_now_endpoint_bypasses_the_window_but_not_the_cap(self):
        automation.save_settings(self.con, window_start="00:00", window_end="00:01", daily_cap=20)
        store = []
        with patch.dict(os.environ, SMTP_ENV, clear=False), \
                patch.object(outreach, "send_smtp", side_effect=fake_smtp(store)):
            payload = self.client.post("/api/outreach/send-now?per_run=1").json()
        self.assertTrue(payload["batch"]["ran"], payload["batch"].get("reason"))
        self.assertEqual(payload["batch"]["sent"], 1)
        automation.save_settings(self.con, window_start="00:00", window_end="23:59")

    def test_diagnostics_endpoint_is_plain_language(self):
        payload = self.client.get("/api/outreach/diagnostics").json()
        for key in ("configured", "cap", "sent_today", "remaining_today", "queue_size", "blockers", "ready", "window"):
            self.assertIn(key, payload)
        for blocker in payload["blockers"]:
            self.assertTrue(blocker["message"])
            self.assertTrue(blocker["fix"])


class StateBackupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(server.app)
        cls.con = sqlite3.connect(DB_PATH)
        cls.con.row_factory = sqlite3.Row
        cls.job = seed(cls.con, 940, "tick.state@test.example", score=90)

    @classmethod
    def tearDownClass(cls):
        con = sqlite3.connect(DB_PATH)
        con.execute("DELETE FROM live_scraped_jobs WHERE external_id LIKE 'tick-94%'")
        con.execute("DELETE FROM recruiter_contacts WHERE email LIKE '%tick.state%'")
        con.execute("DELETE FROM resume_artifacts WHERE job_id=?", (cls.job,))
        con.execute("DELETE FROM follow_ups WHERE job_id=?", (cls.job,))
        for row in con.execute("SELECT id FROM jobs WHERE source_job_id=?", (cls.job,)).fetchall():
            con.execute("DELETE FROM jobs WHERE id=?", (row[0],))
        con.commit()
        con.close()
        cls.con.close()

    def test_export_then_import_restores_the_send_log(self):
        snapshot = self.client.get("/api/state/export").json()
        self.assertIn("tables", snapshot)
        self.assertIn("outreach_emails", snapshot["tables"])
        self.assertTrue(snapshot["tables"]["live_scraped_jobs"])

        con = sqlite3.connect(DB_PATH)
        con.execute("DELETE FROM live_scraped_jobs WHERE external_id='tick-940'")
        con.commit()
        con.close()
        self.assertIsNone(sqlite3.connect(DB_PATH).execute(
            "SELECT id FROM live_scraped_jobs WHERE external_id='tick-940'").fetchone())

        rows = [row for row in snapshot["tables"]["live_scraped_jobs"] if row["external_id"] == "tick-940"]
        response = self.client.post("/api/state/import", json={"tables": {"live_scraped_jobs": rows}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["restored"]["live_scraped_jobs"], 1)
        restored = sqlite3.connect(DB_PATH).execute(
            "SELECT title FROM live_scraped_jobs WHERE external_id='tick-940'").fetchone()
        self.assertIsNotNone(restored)

    def test_export_can_be_limited_to_the_send_ledger(self):
        payload = self.client.get("/api/state/export?tables=outreach_emails,recruiter_leads").json()
        self.assertEqual(set(payload["tables"]), {"outreach_emails", "recruiter_leads"})

    def test_import_lets_the_target_assign_its_own_ids(self):
        con = sqlite3.connect(DB_PATH)
        con.execute("""INSERT INTO outreach_emails(job_id,kind,to_email,cc,subject,body,status,provider,
                         message_id,error,attachments,created_at,sent_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (self.job, "initial", "tick.ledger@test.example", "", "s", "b", "sent", "smtp",
                     "<ledger@test>", "", "", NOW, NOW))
        con.commit()
        ledger = self.client.get("/api/state/export?tables=outreach_emails").json()
        row = next(item for item in ledger["tables"]["outreach_emails"]
                   if item["to_email"] == "tick.ledger@test.example")
        con.execute("DELETE FROM outreach_emails WHERE to_email='tick.ledger@test.example'")
        con.commit()
        con.close()

        row = dict(row, id=999999)  # a stale id must not overwrite an unrelated row
        response = self.client.post("/api/state/import", json={"tables": {"outreach_emails": [row]}}).json()
        self.assertEqual(response["restored"]["outreach_emails"], 1)
        check = sqlite3.connect(DB_PATH)
        restored = check.execute("SELECT id, to_email FROM outreach_emails WHERE to_email=?",
                                 ("tick.ledger@test.example",)).fetchone()
        self.assertIsNotNone(restored, "the ledger row must come back even with a stale id")
        self.assertNotEqual(restored[0], 999999)
        self.assertFalse(check.execute("SELECT 1 FROM outreach_emails WHERE id=999999").fetchone())
        check.execute("DELETE FROM outreach_emails WHERE to_email='tick.ledger@test.example'")
        check.commit()
        check.close()

    def test_import_counts_only_rows_that_were_really_written(self):
        ledger = self.client.get("/api/state/export?tables=recruiter_leads").json()
        rows = ledger["tables"]["recruiter_leads"][:1]
        if not rows:
            self.skipTest("no leads in this database")
        first = self.client.post("/api/state/import", json={"tables": {"recruiter_leads": rows}}).json()
        second = self.client.post("/api/state/import", json={"tables": {"recruiter_leads": rows}}).json()
        self.assertEqual(second["restored"]["recruiter_leads"], 0,
                         "a duplicate email must not be counted as restored")
        self.assertIn(first["restored"]["recruiter_leads"], (0, 1))

    def test_head_probe_does_not_405(self):
        response = self.client.head("/")
        self.assertEqual(response.status_code, 200, "Render's port check probes HEAD /")

    def test_import_ignores_unknown_tables(self):
        response = self.client.post("/api/state/import",
                                    json={"tables": {"sqlite_master": [{"name": "x"}]}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["restored"], {})


if __name__ == "__main__":
    unittest.main()
