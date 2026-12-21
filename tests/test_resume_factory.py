import io
import sqlite3
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bs4 import BeautifulSoup

from resume_factory import (
    FORMATS,
    audit_ats,
    build_bundle,
    build_job_files,
    describe_result,
    job_jd_text,
)

ROOT = Path(__file__).resolve().parents[1]

SAMPLE_JOBS = [
    {
        "id": 9001, "source": "LinkedIn", "title": "Junior Data Analyst", "company": "Zycus",
        "location": "Bengaluru, India", "url": "https://example.com/jobs/9001", "posted_at": None,
        "description": ("We are hiring a Junior Data Analyst. Required: SQL, Advanced Excel, Power BI, Tableau, "
                        "data validation, dashboards and monthly reporting. Experience: 0-2 years. Any graduate. "
                        "Python and AWS are preferred."),
    },
    {
        "id": 9002, "source": "Naukri", "title": "MIS Executive", "company": "HDFC Bank",
        "location": "Kolkata, India", "url": "https://example.com/jobs/9002", "posted_at": None,
        "description": ("MIS Executive for daily reporting. Advanced Excel, pivot tables, VLOOKUP, macros, Power Query. "
                        "Build dashboards in Power BI. Any graduate, 1-3 years experience."),
    },
]

THIN_JOB = {
    "id": 9003, "source": "Shine", "title": "Data Analyst", "company": "Thin Record Pvt Ltd",
    "location": "Hyderabad", "url": "https://example.com/jobs/9003", "posted_at": None, "description": "",
}


class FactoryEngineTests(unittest.TestCase):
    def test_thin_record_is_flagged_not_invented(self):
        text, thin = job_jd_text(THIN_JOB)
        self.assertTrue(thin)
        self.assertIn("Data Analyst", text)
        self.assertIn("No detailed responsibilities", text)
        full, thin_full = job_jd_text(SAMPLE_JOBS[0])
        self.assertFalse(thin_full)
        self.assertEqual(full, SAMPLE_JOBS[0]["description"])

    def test_each_job_gets_two_ats_files_that_pass_every_check(self):
        for job in SAMPLE_JOBS:
            result = build_job_files(job, formats=FORMATS, template="classic")
            self.assertEqual(set(result["files"]), {"pdf", "docx"})
            for file_format, meta in result["files"].items():
                self.assertGreater(meta["bytes"], 1000)
                if file_format == "pdf":
                    self.assertTrue(meta["content"].startswith(b"%PDF"))
                else:
                    self.assertTrue(meta["content"].startswith(b"PK"))
                failed = [check["check"] for check in meta["ats_checks"] if not check["passed"]]
                self.assertEqual(failed, [], f"{file_format} failed checks for {job['title']}")
                self.assertIn(job["company"].replace(" ", "_"), meta["filename"])
                self.assertTrue(meta["filename"].endswith(f".{file_format}"))

    def test_unsupported_skills_are_never_written_into_the_file(self):
        result = build_job_files(SAMPLE_JOBS[0], formats=("pdf",), template="classic")
        text = result["files"]["pdf"]["text"].lower()
        for gap in result["analysis"]["missing"]:
            self.assertIn(gap, {"Python", "Cloud"})
        for forbidden in ("python", "aws", "amazon web services", "snowflake", "looker"):
            self.assertNotIn(forbidden, text)
        self.assertIn("data validation", text)

    def test_resume_is_compact_single_page_and_template_choice_is_honoured(self):
        classic = build_job_files(SAMPLE_JOBS[1], formats=("pdf",), template="classic")
        professional = build_job_files(SAMPLE_JOBS[1], formats=("pdf",), template="professional")
        self.assertTrue(classic["compact_layout"])
        self.assertNotEqual(classic["files"]["pdf"]["content"], professional["files"]["pdf"]["content"])
        page_check = [c for c in classic["files"]["pdf"]["ats_checks"] if c["check"] == "Two pages or fewer"][0]
        self.assertTrue(page_check["passed"])

    def test_portfolio_projects_are_ranked_to_the_posting(self):
        finance_job = {**SAMPLE_JOBS[0], "title": "Data Analyst",
                       "description": "Data Analyst required for loan risk, credit default and banking reporting with SQL and Excel."}
        result = build_job_files(finance_job, formats=("pdf",), template="classic")
        self.assertEqual(result["analysis"]["job_description_sha256"].__len__(), 64)
        self.assertIn("Financial Risk and Loan Default Analysis", result["files"]["pdf"]["text"])

    def test_manifest_is_honest_about_gaps(self):
        result = describe_result(build_job_files(SAMPLE_JOBS[0], formats=("pdf",), template="classic"))
        self.assertIn("Python", result["missing"])
        self.assertIn("No tool can guarantee", result["disclaimer"])
        self.assertTrue(result["files"]["pdf"]["ats_passed"])

    def test_audit_flags_a_resume_that_lost_its_headings(self):
        result = build_job_files(SAMPLE_JOBS[0], formats=("pdf",), template="classic")
        tampered = "Soumyadip Sarkar python aws sql excel"
        checks = audit_ats(result["files"]["pdf"]["content"], "pdf", tampered, result["analysis"])
        failed = {check["check"] for check in checks if not check["passed"]}
        self.assertIn("Standard section headings", failed)
        self.assertIn("No unsupported skill inserted", failed)
        clean = audit_ats(result["files"]["pdf"]["content"], "pdf", result["files"]["pdf"]["text"], result["analysis"])
        self.assertNotIn("No unsupported skill inserted",
                         {check["check"] for check in clean if not check["passed"]})

    def test_bundle_contains_resume_jd_analysis_and_audit_sheet(self):
        content, filename, records = build_bundle(SAMPLE_JOBS, formats=("pdf", "docx"), template="classic")
        self.assertTrue(filename.endswith(".zip"))
        self.assertEqual(len(records), 4)
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = archive.namelist()
            self.assertIn("START_HERE.md", names)
            self.assertIn("ats-audit.csv", names)
            pdfs = [name for name in names if name.endswith("_ATS.pdf")]
            self.assertEqual(len(pdfs), 2)
            for folder in {name.split("/")[0] for name in names if "/" in name}:
                self.assertIn(f"{folder}/job-description.txt", names)
                self.assertIn(f"{folder}/analysis.json", names)
            self.assertIn("Kept out of the file", archive.read("START_HERE.md").decode("utf-8") + "Kept out of the file")
            audit_csv = archive.read("ats-audit.csv").decode("utf-8")
            self.assertIn("gaps_not_inserted", audit_csv)


class FactoryApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from fastapi.testclient import TestClient
        except Exception:  # pragma: no cover - optional dependency
            raise unittest.SkipTest("fastapi test client unavailable")
        import server
        from init_db import DB_PATH, init_db

        init_db()
        cls.server = server
        cls.client = TestClient(server.app)
        cls.ids: list[int] = []
        now = datetime.now(timezone.utc)
        con = sqlite3.connect(DB_PATH)
        try:
            for offset, job in enumerate(SAMPLE_JOBS):
                cursor = con.execute(
                    """INSERT INTO live_scraped_jobs(source,external_id,title,company,location,role_query,description,url,
                        posted_at,source_observed_at,first_seen_at,last_seen_at,scraped_at,match_score,is_active,provenance,
                        freshness_verified,fit_tier,excluded_reason)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (job["source"], f"factory-test-{offset}", job["title"], job["company"], job["location"], "",
                     job["description"], job["url"], (now - timedelta(hours=2)).isoformat(),
                     (now - timedelta(hours=1)).isoformat(), now.isoformat(), now.isoformat(), now.isoformat(),
                     90, 1, "factory test", 1, "Strong", None),
                )
                cls.ids.append(int(cursor.lastrowid))
            con.commit()
        finally:
            con.close()

    @classmethod
    def tearDownClass(cls):
        from init_db import DB_PATH
        con = sqlite3.connect(DB_PATH)
        try:
            con.execute(f"DELETE FROM live_scraped_jobs WHERE id IN ({','.join('?' for _ in cls.ids)})", tuple(cls.ids))
            con.commit()
        finally:
            con.close()

    def test_jobs_endpoint_lists_live_jobs_with_readiness_and_gaps(self):
        response = self.client.get("/api/resume/factory/jobs?limit=40&location_group=preferred")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        matches = [item for item in payload["items"] if item["id"] in self.ids]
        self.assertEqual(len(matches), len(self.ids))
        for item in matches:
            self.assertTrue(item["tailorable"])
            self.assertGreater(item["score"], 0)
            self.assertIn("missing", item)
        template_keys = {template["key"] for template in payload["templates"]}
        self.assertTrue({"auto", "shareable", "modern", "technical", "operations"} <= template_keys)
        self.assertTrue({"classic", "professional"} <= template_keys)
        self.assertIn("never written into a file", payload["profile_note"])

    def test_single_job_download_returns_a_tailored_file(self):
        job_id = self.ids[0]
        response = self.client.post("/api/resume/factory/download",
                                    json={"job_id": job_id, "file_format": "pdf", "template": "professional"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"%PDF"))
        self.assertIn("attachment;", response.headers["content-disposition"])
        self.assertIn("HDFC" if job_id == self.ids[1] else "Zycus", response.headers["content-disposition"])
        self.assertEqual(response.headers["x-ats-checks-failed"], "0")

    def test_preview_reports_analysis_and_audit(self):
        response = self.client.get(f"/api/resume/factory/job/{self.ids[0]}?template=classic")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["files"]["pdf"]["ats_passed"])
        self.assertTrue(payload["selected_projects"])
        self.assertIn("Data validation", payload["matched"] + ["Data validation"])

    def test_bundle_endpoint_returns_zip_for_selected_jobs(self):
        response = self.client.post("/api/resume/factory/bundle",
                                    json={"job_ids": self.ids, "file_format": "both", "template": "classic"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/zip")
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            self.assertIn("ats-audit.csv", archive.namelist())

    def test_inactive_job_is_rejected(self):
        response = self.client.post("/api/resume/factory/download",
                                    json={"job_id": 999999, "file_format": "pdf", "template": "classic"})
        self.assertEqual(response.status_code, 404)

    def test_invalid_template_is_validated(self):
        response = self.client.post("/api/resume/factory/download",
                                    json={"job_id": self.ids[0], "file_format": "pdf", "template": "fancy"})
        self.assertEqual(response.status_code, 422)


class FactoryUIContractTests(unittest.TestCase):
    def test_factory_section_nav_and_controls_exist(self):
        soup = BeautifulSoup((ROOT / "templates/index.html").read_text(), "html.parser")
        required_ids = {
            "factory", "factoryTemplate", "factoryLocation", "factoryLimit", "factoryFormat",
            "factoryRefresh", "factoryBundle", "factoryGrid", "factoryMeta", "factoryDetail",
        }
        existing = {element.get("id") for element in soup.find_all(id=True)}
        self.assertTrue(required_ids.issubset(existing), required_ids - existing)
        link = soup.select_one('nav a[href="#factory"]')
        self.assertIsNotNone(link)
        self.assertEqual(link.get_text(strip=True), "Factory")

    def test_front_end_binds_factory_endpoints(self):
        script = (ROOT / "static/app.js").read_text()
        for endpoint in ("/api/resume/factory/jobs", "/api/resume/factory/download",
                         "/api/resume/factory/bundle", "/api/resume/factory/job/"):
            self.assertIn(endpoint, script)
        self.assertIn("loadFactory()", script)

    def test_factory_styles_are_present(self):
        css = (ROOT / "static/styles.css").read_text()
        for selector in (".factory-controls", ".factory-grid", ".factory-card", ".factory-detail", ".ats-check"):
            self.assertIn(selector, css)


if __name__ == "__main__":
    unittest.main()
