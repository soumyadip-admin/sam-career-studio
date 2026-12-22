"""The background check and the cover-letter quality gate.

Two promises this file protects:
1. A panel that cannot load says why — the self-check reports FAIL/WARN per path instead of
   freezing the page, and it never raises.
2. A cover letter is written from the posting's own requirements, is short, has no clichés,
   admits gaps instead of claiming them, and two different postings never share a letter.
"""
from __future__ import annotations

import sqlite3
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

import selfcheck
import server
from init_db import DB_PATH, init_db
from resume_design import build_design_payload
from resume_render import LETTER_CLICHES, cover_letter_body, letter_problems

MIS_JD = ("MIS Executive. Advanced Excel (pivot tables, XLOOKUP, macros), Power Query, SQL and Power BI "
          "dashboards. Prepare daily MIS reports for management. 1-3 years.")
ENGINEER_JD = ("Data Engineer. Build ETL pipelines in Python with Airflow and dbt, load into Snowflake, "
               "write advanced SQL, enforce data quality tests. 2-4 years.")


def _payload(title: str, company: str, description: str) -> dict:
    payload = build_design_payload(title, company, description)
    payload["target_company"] = company
    return payload


class CoverLetterQualityTests(unittest.TestCase):
    def test_letter_has_no_cliches_and_stays_short(self):
        for title, company, jd in (("MIS Executive", "Zenith Retail", MIS_JD),
                                   ("Data Engineer", "Lumen Health", ENGINEER_JD)):
            letter = " ".join(cover_letter_body(_payload(title, company, jd)))
            self.assertEqual(letter_problems(letter), [], f"{company}: {letter_problems(letter)}")
            low = letter.lower()
            for phrase in LETTER_CLICHES:
                self.assertNotIn(phrase, low)
            self.assertLess(len(letter.split()), 300)
            self.assertGreater(len(letter.split()), 110)
            self.assertIn(company, letter)
            self.assertIn(title.split()[0], letter)

    def test_letter_answers_the_posting_it_is_written_for(self):
        payload = _payload("MIS Executive", "Zenith Retail", MIS_JD)
        letter = " ".join(cover_letter_body(payload))
        matched = [row["label"] for row in payload["analysis"]["requirements"] if row["status"] == "matched"]
        self.assertTrue(matched)
        self.assertTrue(any(label.lower() in letter.lower() for label in matched),
                        "the letter must name the capability the posting actually asks for")
        self.assertNotIn("Snowflake", letter)

    def test_gap_is_admitted_not_claimed(self):
        payload = _payload("Data Engineer", "Lumen Health", ENGINEER_JD)
        letter = " ".join(cover_letter_body(payload))
        gaps = [row["label"] for row in payload["analysis"]["requirements"] if row["status"] == "gap"]
        if gaps:
            self.assertIn("still building", letter.lower())
            self.assertIn(gaps[0], letter)
            claimed = f"on {gaps[0]}, i"
            self.assertNotIn(claimed.lower(), letter.lower(),
                             "a gap must never be introduced as experience")

    def test_two_different_postings_get_two_different_letters(self):
        import difflib

        first = " ".join(cover_letter_body(_payload("MIS Executive", "Zenith Retail", MIS_JD)))
        second = " ".join(cover_letter_body(_payload("Data Engineer", "Lumen Health", ENGINEER_JD)))
        similarity = difflib.SequenceMatcher(None, first.lower(), second.lower()).ratio()
        self.assertLess(similarity, 0.75, f"letters are {similarity:.0%} identical")

    def test_letter_uses_only_evidence_that_exists(self):
        from resume_engine import BASE_SKILLS

        payload = _payload("MIS Executive", "Zenith Retail", MIS_JD)
        letter = " ".join(cover_letter_body(payload))
        for tool in ("Snowflake", "Airflow", "dbt", "Kubernetes"):
            self.assertNotIn(tool, letter)
        self.assertIn("Power BI", letter + " " + " ".join(BASE_SKILLS))


class SelfCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.con = sqlite3.connect(DB_PATH)
        cls.con.row_factory = sqlite3.Row
        cls.client = TestClient(server.app)

    @classmethod
    def tearDownClass(cls):
        cls.con.close()

    def test_report_has_every_check_with_a_status_and_timing(self):
        report = selfcheck.run(self.con)
        self.assertGreaterEqual(report["total"], 12)
        self.assertEqual(report["passed"] + report["warned"] + report["failed"], report["total"])
        self.assertTrue(report["verdict"])
        groups = set()
        for check in report["checks"]:
            groups.add(check["group"])
            self.assertIn(check["status"], {"PASS", "WARN", "FAIL"})
            self.assertTrue(check["name"])
            self.assertTrue(check["detail"])
            self.assertIsInstance(check["ms"], int)
            if check["status"] != "PASS":
                self.assertTrue(check["fix"], f"{check['name']} needs a fix hint")
        self.assertTrue({"storage", "insights", "letters", "outreach"} <= groups)

    def test_a_broken_dependency_is_reported_not_raised(self):
        with patch.object(server, "factory_jobs", side_effect=RuntimeError("database went away")):
            report = selfcheck.run(self.con)
        letters = [check for check in report["checks"] if check["name"].startswith("panel: cover letters")]
        self.assertTrue(letters)
        self.assertEqual(letters[0]["status"], "FAIL")
        self.assertIn("database went away", letters[0]["detail"])
        self.assertIn("trace", letters[0])

    def test_endpoint_answers_200_and_is_read_only(self):
        before = self.con.execute("SELECT COUNT(*) FROM outreach_emails").fetchone()[0]
        response = self.client.get("/api/self-check")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn("checks", body)
        self.assertIn("verdict", body)
        self.assertIn("read-only", body["note"].lower())
        after = self.con.execute("SELECT COUNT(*) FROM outreach_emails").fetchone()[0]
        self.assertEqual(before, after)

    def test_every_insight_endpoint_the_page_calls_answers(self):
        for path in ("/api/insights/funnel", "/api/insights/gaps", "/api/insights/reposts",
                     "/api/resume/stack", "/api/cover-letters?limit=3"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, f"{path} -> {response.status_code}")


if __name__ == "__main__":
    unittest.main()
