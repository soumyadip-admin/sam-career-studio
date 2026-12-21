import io
import sqlite3
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pymupdf
from bs4 import BeautifulSoup

from resume_design import (ALL_TEMPLATES, FAMILIES, LAYOUTS, build_design_payload, choose_layout,
                           compose_summary, detect_family, headline)
from resume_factory import audit_ats, build_bundle, build_job_files, knockout_check, knockout_summary
from resume_insights import funnel, gap_aggregate, interview_prep, referral_note, repost_scan
from resume_render import (cover_letter_text, render_cover_letter_pdf, render_docx, render_pdf,
                           render_text)

ROOT = Path(__file__).resolve().parents[1]

MIS_JD = ("MIS Executive. Advanced Excel, pivot tables, VLOOKUP, macros, Power Query. Prepare daily MIS "
          "reports and dashboards in Power BI. Any graduate, 1-3 years.")
OPS_JD = ("Operations Analyst. Process improvement, root cause analysis, SLA adherence, CRM and service "
          "delivery reporting. 2+ years in BPO operations.")
BI_JD = ("BI Analyst. Build dashboards in Tableau and Power BI, advanced SQL with window functions, "
         "stakeholder management. 2+ years.")
TECH_JD = ("Analytics Engineer. Python, dbt, airflow, snowflake, ETL pipelines, data modelling, "
           "warehouse, aws, sql. 3+ years experience.")
FIN_JD = "Credit Risk Analyst. Loan default analysis, banking portfolio, SQL and Excel, risk reporting. 2 years."

JOBS = {
    "mis": ("MIS Executive", MIS_JD),
    "ops": ("Operations Analyst", OPS_JD),
    "bi": ("BI Analyst", BI_JD),
    "tech": ("Analytics Engineer", TECH_JD),
    "finance": ("Credit Risk Analyst", FIN_JD),
}


def _job(title, jd, job_id=1, company="Example Co", location="Bengaluru, India"):
    return {"id": job_id, "source": "LinkedIn", "title": title, "company": company,
            "location": location, "url": f"https://example.com/job/{job_id}", "description": jd}


class LayoutTests(unittest.TestCase):
    def test_six_templates_are_offered(self):
        for key in ("auto", "shareable", "modern", "technical", "operations", "classic", "professional"):
            self.assertIn(key, ALL_TEMPLATES)
        self.assertEqual(len(LAYOUTS), 4)

    def test_every_layout_renders_one_audited_page(self):
        for index, (title, jd) in enumerate(JOBS.values(), start=1):
            for layout in LAYOUTS:
                result = build_job_files(_job(title, jd, job_id=index), formats=("pdf", "docx"), template=layout)
                pdf = result["files"]["pdf"]["content"]
                self.assertTrue(result["files"]["docx"]["content"].startswith(b"PK"))
                self.assertLessEqual(pymupdf.open(stream=pdf, filetype="pdf").page_count, 1,
                                     f"{layout} overflowed for {title}")
                failed = [check["check"] for check in result["files"]["pdf"]["ats_checks"] if not check["passed"]]
                self.assertEqual(failed, [], f"{layout}/{title} failed audit: {failed}")
                self.assertTrue(all(check["passed"] for check in result["files"]["pdf"]["ats_checks"]))

    def test_layout_differs_structurally_not_just_by_colour(self):
        section_orders = {tuple(LAYOUTS[key]["sections"]) for key in LAYOUTS}
        self.assertGreaterEqual(len(section_orders), 3)
        self.assertEqual(LAYOUTS["technical"]["sections"][0], "skills")
        self.assertEqual(LAYOUTS["operations"]["sections"][1], "achievements")
        self.assertEqual(LAYOUTS["shareable"]["header"], "center")
        self.assertEqual(LAYOUTS["modern"]["header"], "left")
        self.assertNotEqual(LAYOUTS["shareable"]["sections"], LAYOUTS["technical"]["sections"])


class FamilyTests(unittest.TestCase):
    def test_postings_route_to_different_families(self):
        expectations = {"mis": "mis_reporting", "ops": "operations", "bi": "bi_reporting",
                        "tech": "technical_analytics", "finance": "finance_risk"}
        for key, family in expectations.items():
            title, jd = JOBS[key]
            detected, meta = detect_family(title, jd)
            self.assertEqual(detected, family, f"{title} routed to {detected}: {meta['reason']}")
            self.assertTrue(meta["reason"])

    def test_nice_to_have_python_does_not_force_the_technical_layout(self):
        jd = ("Junior Data Analyst. Required: SQL, Advanced Excel and Power BI dashboards. "
              "Python and AWS are preferred but not required.")
        layout = choose_layout("Junior Data Analyst", jd, "auto")
        self.assertNotEqual(layout["key"], "technical")
        self.assertTrue(layout["auto"])

    def test_each_family_composes_a_different_summary(self):
        summaries = {}
        for key, (title, jd) in JOBS.items():
            payload = build_design_payload(title, "Example Co", jd)
            summaries[key] = payload["summary"]
            self.assertNotIn(" I ", f" {payload['summary']} ")
            self.assertGreater(len(payload["summary"]), 120)
        self.assertEqual(len(set(summaries.values())), len(summaries), "two families shared a summary")

    def test_summaries_only_use_supported_tools(self):
        payload = build_design_payload(JOBS["tech"][0], "Example Co", JOBS["tech"][1])
        summary = payload["summary"].lower()
        for unsupported in ("snowflake", "databricks", "airflow", "dbt", "aws"):
            self.assertNotIn(unsupported, summary)

    def test_headline_cleaning_keeps_the_role(self):
        self.assertEqual(headline("Data Analyst (Remote) - Contract"), "Data Analyst")
        self.assertEqual(headline("MIS Executive | Urgent Hiring"), "MIS Executive")
        self.assertEqual(headline(""), "Data Analyst")


class KnockoutTests(unittest.TestCase):
    def _gates(self, **overrides):
        job = _job("Data Analyst", MIS_JD, **overrides)
        payload = build_design_payload(job["title"], job["company"], job["description"])
        return knockout_check(job, payload["analysis"])

    def test_junior_role_passes_the_experience_gate(self):
        gates = {gate["gate"]: gate for gate in self._gates()}
        self.assertEqual(gates["Experience"]["status"], "PASS")

    def test_senior_years_block_and_postgraduate_blocks(self):
        jd = "Data Analyst. SQL and Power BI. 6+ years experience required. Master's degree required."
        payload = build_design_payload("Data Analyst", "Example Co", jd)
        gates = {gate["gate"]: gate for gate in knockout_check(_job("Data Analyst", jd), payload["analysis"])}
        self.assertEqual(gates["Experience"]["status"], "BLOCKED")
        self.assertEqual(gates["Education"]["status"], "BLOCKED")
        self.assertEqual(knockout_summary(list(gates.values()))["status"], "BLOCKED")

    def test_location_outside_target_cities_is_a_risk(self):
        gates = {gate["gate"]: gate for gate in self._gates(location="Pune, India")}
        self.assertEqual(gates["Location"]["status"], "RISK")
        gates_remote = {gate["gate"]: gate for gate in self._gates(location="Remote")}
        self.assertEqual(gates_remote["Location"]["status"], "PASS")

    def test_every_gate_carries_evidence_and_advice(self):
        for gate in self._gates():
            self.assertIn(gate["status"], {"PASS", "RISK", "BLOCKED"})
            self.assertTrue(gate["detail"])
            self.assertTrue(gate["advice"])


class CoverLetterTests(unittest.TestCase):
    def test_cover_letter_is_written_from_the_posting_and_evidence(self):
        payload = build_design_payload(JOBS["mis"][0], "HDFC Bank", JOBS["mis"][1])
        payload["target_company"] = "HDFC Bank"
        letter = cover_letter_text(payload)
        self.assertIn("MIS Executive", letter)
        self.assertIn("HDFC Bank", letter)
        self.assertIn("Sincerely", letter)
        self.assertNotIn("Python", letter)
        self.assertLess(len(letter.split()), 420)

    def test_cover_letter_renders_pdf_and_docx(self):
        payload = build_design_payload(JOBS["ops"][0], "Swiggy", JOBS["ops"][1])
        pdf = render_cover_letter_pdf(payload)
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertEqual(pymupdf.open(stream=pdf, filetype="pdf").page_count, 1)

    def test_bundle_includes_cover_letters_and_layout_column(self):
        jobs = [_job(*JOBS["mis"], job_id=1), _job(*JOBS["ops"], job_id=2)]
        content, _name, rows = build_bundle(jobs, formats=("pdf",))
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = archive.namelist()
            self.assertEqual(len([n for n in names if "Cover_Letter" in n]), 6)
            audit = archive.read("ats-audit.csv").decode("utf-8")
            self.assertIn("layout", audit)
            self.assertIn("knockouts", audit)
        self.assertTrue(all(row["layout"] for row in rows))


class FactoryLayoutIntegrationTests(unittest.TestCase):
    def test_same_job_produces_different_files_for_different_layouts(self):
        job = _job(*JOBS["ops"])
        auto = build_job_files(job, formats=("pdf",), template="auto")
        forced = build_job_files(job, formats=("pdf",), template="technical")
        self.assertEqual(auto["layout"]["key"], "operations")
        self.assertEqual(forced["layout"]["key"], "technical")
        self.assertNotEqual(auto["files"]["pdf"]["content"], forced["files"]["pdf"]["content"])
        self.assertFalse(forced["layout"]["auto"])

    def test_auto_layout_records_a_reason(self):
        job = _job(*JOBS["mis"])
        result = build_job_files(job, formats=("pdf",), template="auto")
        self.assertEqual(result["layout"]["key"], "shareable")
        self.assertIn("MIS", result["layout"]["reason"])
        self.assertTrue(result["layout"]["auto"])


class StackAndFollowThroughTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from init_db import DB_PATH, init_db
        import resume_stack

        init_db()
        cls.db_path = DB_PATH
        cls.stack = resume_stack
        now = datetime.now(timezone.utc).isoformat()
        cls.con = sqlite3.connect(DB_PATH)
        cls.con.row_factory = sqlite3.Row
        cls.con.execute("DELETE FROM resume_artifacts WHERE job_id >= 9900")
        cursor = cls.con.execute(
            """INSERT INTO jobs(title,company,location,portal,url,status,created_at,updated_at)
               VALUES('Test Analyst','Stack Co','Bengaluru','Naukri','https://example.com/stack','Applied',?,?)""",
            (now, now))
        cls.pipeline_job_id = int(cursor.lastrowid)
        cls.con.commit()
        cls.stack.ensure_schema(cls.con)
        cls.result = build_job_files(_job(*JOBS["bi"], job_id=9901), formats=("pdf",))

    @classmethod
    def tearDownClass(cls):
        cls.con.execute("DELETE FROM jobs WHERE id=?", (cls.pipeline_job_id,))
        cls.con.execute("DELETE FROM resume_artifacts WHERE job_id>=9900 OR pipeline_job_id=?", (cls.pipeline_job_id,))
        cls.con.commit()
        cls.con.close()

    def test_artifact_is_fingerprinted_and_attachable(self):
        row = self.stack.record(self.con, self.result, "pdf", kind="resume")
        self.assertEqual(len(row["sha256"]), 64)
        self.assertEqual(row["template"], "modern")
        attached = self.stack.attach(self.con, row["id"], self.pipeline_job_id)
        self.assertEqual(attached["pipeline_job_id"], self.pipeline_job_id)
        listed = self.stack.listing(self.con, limit=20)
        self.assertTrue(any(item["id"] == row["id"] for item in listed))

    def test_funnel_reports_own_pipeline_only(self):
        data = funnel(self.con)
        self.assertIn("Applied", data["by_status"])
        self.assertIsNone(data["interview_rate"]) if not data["applied"] else None
        self.assertIn("not employer behaviour", data["note"])

    def test_gap_aggregation_and_repost_scan_run_on_live_shape(self):
        gaps = gap_aggregate(self.con, days=3650, minimum=1)[0]
        self.assertIn("scanned_jobs", gaps)
        self.assertTrue(all("suggestion" in gap for gap in gaps["gaps"]))
        self.assertIsInstance(repost_scan(self.con, days=3650), list)

    def test_interview_prep_and_referral_note_are_grounded(self):
        payload = build_design_payload(JOBS["bi"][0], "Example Co", JOBS["bi"][1])
        prep = interview_prep(_job(*JOBS["bi"]), payload["analysis"])
        self.assertGreaterEqual(len(prep["questions"]), 5)
        self.assertTrue(all(question["evidence"] for question in prep["questions"]))
        note = referral_note(_job(*JOBS["bi"]), payload["analysis"])
        self.assertLess(note["word_count"], 120)
        self.assertIn("BI Analyst", note["note"])


class TemplateUIContractTests(unittest.TestCase):
    def test_template_selector_offers_auto_and_all_layouts(self):
        html = (ROOT / "templates/index.html").read_text()
        soup = BeautifulSoup(html, "html.parser")
        values = {option.get("value") for option in soup.select("#factoryTemplate option")}
        self.assertEqual(values, set(ALL_TEMPLATES))
        self.assertEqual(soup.select_one("#factoryTemplate option[selected]").get("value"), "auto")

    def test_follow_up_and_insight_containers_exist(self):
        soup = BeautifulSoup((ROOT / "templates/index.html").read_text(), "html.parser")
        for element_id in ("followUpQueue", "factoryInsights", "insightFunnel", "insightGaps",
                           "insightReposts", "insightStack"):
            self.assertIsNotNone(soup.select_one(f"#{element_id}"), element_id)

    def test_front_end_binds_new_endpoints(self):
        script = (ROOT / "static/app.js").read_text()
        for endpoint in ("/api/follow-ups", "/api/insights/funnel", "/api/insights/gaps",
                         "/api/insights/reposts", "/api/resume/stack", "/interview-prep",
                         "/referral-note", "cover_letter"):
            self.assertIn(endpoint, script)
        self.assertIn("factory-cover", script)


if __name__ == "__main__":
    unittest.main()
