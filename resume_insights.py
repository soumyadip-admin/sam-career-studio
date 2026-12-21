"""Follow-through intelligence: funnel analytics, gap-to-roadmap, repost detection,
per-job interview prep and referral notes.

All of it is computed from records the app already holds (pipeline rows, live jobs,
resume artifacts, interview bank). Nothing here invents evidence or predicts outcomes.
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone

from resume_engine import EXPERIENCE, PROJECT

STAGES = ["Interested", "Applied", "Assessment", "Interview", "HR Round", "Selected"]
FUNNEL_WEIGHTS = {"Interested": 0, "Applied": 1, "Assessment": 2, "Interview": 3, "HR Round": 4, "Selected": 5}


def funnel(con: sqlite3.Connection) -> dict:
    con.row_factory = sqlite3.Row
    rows = [dict(row) for row in con.execute("SELECT * FROM jobs").fetchall()]
    by_status = Counter(row.get("status") or "Interested" for row in rows)
    by_source = Counter((row.get("portal") or "Unknown") for row in rows)
    applied = sum(count for status, count in by_status.items() if FUNNEL_WEIGHTS.get(status, 0) >= 1)
    interviewed = sum(count for status, count in by_status.items() if FUNNEL_WEIGHTS.get(status, 0) >= 3)
    selected = by_status.get("Selected", 0)

    try:
        artifacts = [dict(row) for row in con.execute(
            "SELECT template, readiness, kind FROM resume_artifacts").fetchall()]
    except sqlite3.OperationalError:
        artifacts = []
    by_template = Counter(row["template"] or "unknown" for row in artifacts if row.get("kind") == "resume")
    readiness = [row["readiness"] for row in artifacts if row.get("readiness") is not None]

    return {
        "pipeline_total": len(rows),
        "by_status": {stage: by_status.get(stage, 0) for stage in STAGES},
        "by_source": dict(by_source.most_common(8)),
        "applied": applied,
        "interviewed": interviewed,
        "selected": selected,
        "interview_rate": round(100 * interviewed / applied) if applied else None,
        "selection_rate": round(100 * selected / applied) if applied else None,
        "resume_versions": dict(by_template),
        "average_readiness": round(sum(readiness) / len(readiness)) if readiness else None,
        "note": ("Rates appear only after you have applied and moved cards. They describe your own pipeline, "
                 "not employer behaviour, and small samples are noisy."),
    }


def gap_aggregate(con: sqlite3.Connection, days: int = 14, minimum: int = 2) -> list[dict]:
    """Which gaps keep appearing in the postings you are actually collecting?"""
    from resume_factory import job_jd_text, job_title, job_company
    from resume_engine import analyze_job

    con.row_factory = sqlite3.Row
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rows = [dict(row) for row in con.execute(
        """SELECT * FROM live_scraped_jobs WHERE is_active=1 AND excluded_reason IS NULL
           AND COALESCE(posted_at,source_observed_at,last_seen_at) >= ?
           ORDER BY match_score DESC LIMIT 60""", (cutoff,)).fetchall()]
    counter: Counter = Counter()
    examples: dict[str, str] = {}
    scanned = 0
    for row in rows:
        try:
            analysis = analyze_job(job_title(row), job_company(row), job_jd_text(row)[0])
        except ValueError:
            continue
        scanned += 1
        for label in analysis["missing"]:
            counter[label] += 1
            examples.setdefault(label, f'{job_title(row)} at {job_company(row) or "an employer"}')
    total = max(scanned, 1)
    ranked = [
        {"gap": label, "jobs": count, "share": round(100 * count / total),
         "example": examples.get(label), "suggestion": _roadmap_suggestion(label)}
        for label, count in counter.most_common(12)
        if count >= minimum
    ]
    return [{"scanned_jobs": scanned, "days": days, "gaps": ranked}]


_ROADMAP = {
    "Python": ("Add a Python for Data Analysis block to the roadmap",
               "Start with pandas Series/DataFrame operations on a dataset you already cleaned in SQL, "
               "then rebuild one Excel automation as a Python script."),
    "Cloud": ("Add one cloud fundamentals exercise",
              "Pick the free tier of one provider, load a small dataset and query it - enough to speak "
              "credibly about storage, compute and cost."),
    "Machine learning": ("Add a supervised-learning baseline",
                         "Fit and evaluate one simple model with a train/test split so you can explain "
                         "variance, leakage and baseline comparison."),
    "Looker": ("Add a Looker/LookML fundamentals task",
               "Read the LookML model docs and rebuild one existing Power BI measure as a LookML view."),
    "Snowflake": ("Add a warehouse trial",
                  "Create a free trial, load one dataset and rewrite a window-function query against it."),
    "Databricks / Spark": ("Add a Spark basics exercise",
                           "Load a CSV into a notebook, run a group-by and a join, and note where Spark "
                           "differs from SQL you already write."),
}


def _roadmap_suggestion(label: str) -> dict:
    title, detail = _ROADMAP.get(label, (f"Strengthen {label}",
                                         f"Find one small, real exercise in {label} and document the output "
                                         "so it can be shown in an interview."))
    return {"task": title, "detail": detail}


def repost_scan(con: sqlite3.Connection, days: int = 30) -> list[dict]:
    """Same role + company appearing repeatedly is usually a recycled or evergreen listing."""
    con.row_factory = sqlite3.Row
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rows = [dict(row) for row in con.execute(
        """SELECT id,title,company,url,source,posted_at,first_seen_at,match_score
           FROM live_scraped_jobs WHERE is_active=1 AND excluded_reason IS NULL
           AND COALESCE(posted_at,source_observed_at,last_seen_at) >= ?""", (cutoff,)).fetchall()]
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        key = (re.sub(r"[^a-z0-9]+", " ", (row["title"] or "").lower()).strip(),
               re.sub(r"[^a-z0-9]+", " ", (row["company"] or "").lower()).strip())
        groups.setdefault(key, []).append(row)
    results = []
    for (title, company), items in groups.items():
        if len(items) < 2 or not company:
            continue
        sources = sorted({item["source"] for item in items})
        results.append({
            "title": items[0]["title"], "company": items[0]["company"], "count": len(items),
            "sources": sources, "urls": [item["url"] for item in items][:4],
            "advice": ("Same role listed repeatedly - verify it is a live vacancy and not an evergreen "
                       "posting before spending effort."),
        })
    return sorted(results, key=lambda item: item["count"], reverse=True)[:8]


def interview_prep(job: dict, analysis: dict) -> dict:
    """Questions the posting itself invites, each paired with a truthful evidence anchor."""
    matched = [row for row in analysis.get("requirements", []) if row["status"] in {"matched", "partial"}]
    gaps = [row["label"] for row in analysis.get("requirements", []) if row["status"] == "gap"]
    bullets = [bullet for role in EXPERIENCE for bullet in role["bullets"]] + list(PROJECT["bullets"])
    questions = []
    for row in matched[:5]:
        anchor = next((bullet for bullet in bullets if row["label"].split()[0].lower() in bullet.lower()), bullets[0])
        questions.append({
            "question": f'This role leans on {row["label"]}. Walk me through a time you used it.',
            "evidence": anchor,
            "kind": "matched",
        })
    for label in gaps[:2]:
        questions.append({
            "question": f"You do not list {label}. How would you get productive with it in the first month?",
            "evidence": ("Be direct: name the closest skill you have, describe the learning plan, and offer "
                         "the first concrete step you would take."),
            "kind": "gap",
        })
    questions.append({
        "question": "Tell me about a report or dashboard you built that someone else relied on.",
        "evidence": PROJECT["bullets"][0],
        "kind": "project",
    })
    questions.append({
        "question": "Describe a data quality problem you found and fixed.",
        "evidence": next((bullet for bullet in bullets if "discrepanc" in bullet.lower()), bullets[0]),
        "kind": "quality",
    })
    return {
        "job": {"id": job.get("id"), "title": job.get("title"), "company": job.get("company")},
        "questions": questions,
        "note": "Answers must come from your own record - the evidence line is a pointer, not a script.",
    }


def referral_note(job: dict, analysis: dict) -> dict:
    title = job.get("title") or "Data Analyst"
    company = job.get("company") or "your team"
    skills = analysis.get("matched") or ["SQL", "Excel", "Power BI"]
    top = ", ".join(skills[:3])
    note = (
        f"Hi, I saw the {title} opening at {company}. I am a data analyst working in {top} - "
        f"700,000+ records analysed across finance, telecom and retail datasets, with reporting automation "
        f"that cut manual effort by 30%. Would you be open to a quick conversation, or pointing me to the "
        f"right person on the team? Happy to send a one-page resume tailored to the role."
    )
    return {"note": note, "word_count": len(note.split()),
            "advice": "Send it once, personalise the first line, and never claim a referral you do not have."}
