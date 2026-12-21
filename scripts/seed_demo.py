"""Local demo data only — never run this against a real workspace.

It inserts five fictional postings that publish fictional recruiter addresses, runs
discovery on them, logs two sends and stores three replies, so the AI desk and the
outreach tabs have something to show on a fresh checkout.

    python scripts/seed_demo.py          # insert (idempotent)
    python scripts/seed_demo.py --reset  # also clear the demo rows first
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import sqlite3  # noqa: E402

import mailbox as mailbox_engine  # noqa: E402
import recruiter_leads as leads_engine  # noqa: E402
from init_db import DB_PATH, init_db  # noqa: E402

JOBS = [
    ("LinkedIn", "demo-brightpath", "Data Analyst - MIS", "Brightpath Analytics", "Bengaluru, India", 94,
     "Data Analyst - MIS. Advanced Excel (pivot tables, XLOOKUP), SQL, Power BI dashboards, daily MIS reporting. "
     "1-3 years. Send your updated CV to careers@brightpath-analytics.in with the subject 'Data Analyst - MIS'. "
     "Role queries: rahul.menon@brightpath-analytics.in. https://brightpath-analytics.in/careers/data-analyst"),
    ("Naukri", "demo-zenith", "MIS Executive", "Zenith Retail", "Bengaluru, India", 91,
     "MIS Executive. Advanced Excel (pivot tables, VLOOKUP, Power Query), SQL basics, daily MIS reporting and "
     "dashboards. 1-3 years. Share your updated CV at careers@zenithretail.in with the subject 'MIS Executive'. "
     "Role queries: sneha.k@zenithretail.in. https://zenithretail.in/careers/mis-executive"),
    ("LinkedIn", "demo-northwind", "Business Analyst", "Northwind Logistics", "Hyderabad, India", 88,
     "Business Analyst - operations. SQL, Power BI, requirement gathering, stakeholder reporting. 2-4 years. "
     "Apply with your CV to hiring@northwindlogistics.com. https://northwindlogistics.com/careers"),
    ("Foundit", "demo-lumen", "Data Analyst", "Lumen Health", "Remote, India", 86,
     "Data Analyst for clinical operations. Excel, SQL, Power BI, data cleaning, KPI reporting. 1-3 years. "
     "Email resumes@lumenhealth.in to be considered. https://lumenhealth.in/careers/apply"),
    ("Tesco Careers", "demo-tesco-mis", "MIS & Reporting Analyst", "Tesco", "Bengaluru, India", 84,
     "MIS & Reporting Analyst. Excel, SQL, Power BI dashboarding, weekly business reporting, data quality checks. "
     "2-4 years. Please send your CV to hiring@tesco.example quoting the job reference."),
]

REPLIES = [
    {"message_id": "<demo-r1@desk>", "from_email": "sneha.k@zenithretail.in", "from_name": "Sneha Kulkarni",
     "subject": "Re: MIS Executive - Zenith Retail", "hours": 5,
     "body": "Hi Soumyadip, thanks for sharing your profile. Before we schedule a call, could you please confirm "
             "your notice period and expected CTC? Also let us know if you can work from the Bengaluru office."},
    {"message_id": "<demo-r2@desk>", "from_email": "careers@brightpath-analytics.in", "from_name": "Rahul Menon",
     "subject": "Re: Data Analyst - MIS", "hours": 20,
     "body": "Hi Soumyadip, we liked your profile. Are you available for a video interview on 24 Dec at 11 am? "
             "Please share your availability.\n\nOn Mon, 21 Dec 2026 at 09:30, Soumyadip Sarkar wrote:\n> original"},
    {"message_id": "<demo-r3@desk>", "from_email": "hr@fictional-retail.in", "from_name": "Fictional Retail HR",
     "subject": "Your application for Business Analyst", "hours": 48,
     "body": "Unfortunately we are not moving forward with your application for this role."},
]


def seed(reset: bool = False) -> None:
    init_db()
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    if reset:
        for table in ("outreach_emails", "recruiter_leads", "lead_jobs", "email_replies", "lead_runs"):
            try:
                con.execute(f"DELETE FROM {table}")
            except sqlite3.Error:
                pass
        con.commit()

    for source, external_id, title, company, location, score, jd in JOBS:
        if con.execute("SELECT id FROM live_scraped_jobs WHERE external_id=?", (external_id,)).fetchone():
            continue
        con.execute(
            """INSERT INTO live_scraped_jobs(source,external_id,title,company,location,role_query,description,url,
                 posted_at,source_observed_at,first_seen_at,last_seen_at,scraped_at,match_score,is_active,
                 provenance,freshness_verified,fit_tier,excluded_reason)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (source, external_id, title, company, location, "", jd, f"https://example.com/{external_id}",
             stamp, stamp, stamp, stamp, stamp, score, 1, source, 1, "Strong", None))
    con.commit()

    print(leads_engine.run(con, limit_jobs=40, fetch_pages=False, auto_approve=True)["message"])

    for external_id, days in (("demo-zenith", 3), ("demo-brightpath", 2)):
        job = con.execute("SELECT * FROM live_scraped_jobs WHERE external_id=?", (external_id,)).fetchone()
        if not job:
            continue
        contact = con.execute("SELECT * FROM recruiter_contacts WHERE job_id=?", (job["id"],)).fetchone()
        duplicate = con.execute("SELECT id FROM outreach_emails WHERE job_id=? AND status='sent'",
                                (job["id"],)).fetchone()
        if not contact or duplicate:
            continue
        sent_at = (now - timedelta(days=days)).isoformat()
        con.execute(
            """INSERT INTO outreach_emails(job_id,kind,to_email,cc,subject,body,status,provider,message_id,
                 error,attachments,created_at,sent_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (job["id"], "initial", contact["email"], "",
             f"Application: {job['title']} — Soumyadip Sarkar (Excel · SQL · Power BI)",
             (f"Dear {contact['name'] or 'Hiring Team'},\n\nI am applying for the {job['title']} role at "
              f"{job['company']}. My updated resume and cover letter are attached.\n\nRegards,\nSoumyadip Sarkar"),
             "sent", "gmail_link", f"<demo-{external_id}@local>", "", "2", sent_at, sent_at))
    con.commit()

    mailbox_engine.ensure_schema(con)
    messages = []
    for item in REPLIES:
        messages.append({"message_id": item["message_id"], "from_email": item["from_email"],
                         "from_name": item["from_name"], "subject": item["subject"],
                         "received_at": (now - timedelta(hours=item["hours"])).isoformat(),
                         "body": item["body"]})
    mailbox_engine.sync(con, messages=messages)
    print("replies:", mailbox_engine.summary(con)["total"], "| leads:", leads_engine.summary(con)["total"])
    con.close()


if __name__ == "__main__":
    seed(reset="--reset" in sys.argv)
