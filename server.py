from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, HttpUrl

from init_db import DB_PATH, init_db
from scanner import SCAN_LOCK, run_full_scan
from resume_engine import CONTACT, analyze_job, build_docx, build_pdf, safe_filename, template_style
from resume_render import cover_letter_text, letter_problems
from resume_factory import (
    DEFAULT_TEMPLATE,
    TEMPLATE_KEYS,
    FactoryError,
    brief_analysis,
    build_bundle,
    build_job_files,
    describe_result,
    job_jd_text,
    knockout_check,
    knockout_summary,
)
from resume_design import LAYOUTS, choose_layout, build_design_payload
import resume_stack as stack_store
import resume_insights as insights
import outreach as outreach_engine
import outreach_automation as outreach_auto
import interviews as interview_engine
import recruiter_leads as leads_engine
import mailbox as mailbox_engine
import assistant as assistant_engine

BASE_DIR = Path(__file__).resolve().parent
BUILD_ID = "2026.12.21-resume-factory.1"
APP_ACCESS_KEY = os.getenv("APP_ACCESS_KEY", "").strip()
VALID_STATUSES = ["Interested", "Applied", "Assessment", "Interview", "HR Round", "Selected"]
LOCATION_GROUPS = {"preferred", "kolkata", "bengaluru", "hyderabad", "remote", "other-india"}
LOCATION_SQL = """CASE
    WHEN lower(COALESCE(location,'')) LIKE '%kolkata%' OR lower(COALESCE(location,'')) LIKE '%calcutta%' THEN 'Kolkata'
    WHEN lower(COALESCE(location,'')) LIKE '%bengaluru%' OR lower(COALESCE(location,'')) LIKE '%bangalore%' THEN 'Bengaluru'
    WHEN lower(COALESCE(location,'')) LIKE '%hyderabad%' THEN 'Hyderabad'
    WHEN lower(COALESCE(location,'')) LIKE '%remote%' OR lower(COALESCE(location,'')) LIKE '%worldwide%'
         OR lower(COALESCE(location,'')) LIKE '%anywhere%' THEN 'Remote'
    ELSE 'Other India' END"""
TRANSITION_ROLE_SQL = """(
    lower(title) LIKE '%data analyst%' OR lower(title) LIKE '%business analyst%'
    OR lower(title) LIKE '%business intelligence%' OR lower(title) LIKE '%bi analyst%'
    OR lower(title) LIKE '%power bi%' OR lower(title) LIKE '%reporting analyst%'
    OR lower(title) LIKE '%mis analyst%' OR lower(title) LIKE '%mis executive%'
    OR lower(title) LIKE '%operations analyst%' OR lower(title) LIKE '%data operations%'
    OR lower(title) LIKE '%workforce analyst%' OR lower(title) LIKE '%workforce analytics%'
    OR lower(title) LIKE '%customer insights%' OR lower(title) LIKE '%revenue analyst%'
    OR lower(title) LIKE '%process excellence%' OR lower(title) LIKE '%supply chain%analyst%'
)"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con


def rows(query: str, params=()) -> list[dict]:
    con = connect(); result = [dict(r) for r in con.execute(query, params).fetchall()]; con.close(); return result


def one(query: str, params=()) -> dict | None:
    con = connect(); r = con.execute(query, params).fetchone(); con.close(); return dict(r) if r else None


def add_location_group(where: list[str], params: list, location_group: str) -> None:
    """Add a normalized location filter shared by the radar, shortlist and Jarvis."""
    group = (location_group or "preferred").strip().lower()
    if group not in LOCATION_GROUPS:
        raise HTTPException(422, "Unknown location group")
    if group != "preferred":
        labels = {"kolkata": "Kolkata", "bengaluru": "Bengaluru", "hyderabad": "Hyderabad",
                  "remote": "Remote", "other-india": "Other India"}
        where.append(f"({LOCATION_SQL})=?")
        params.append(labels[group])


def transition_reason(job: dict) -> str:
    hay = f"{job.get('title','')} {job.get('description','')}".lower()
    matches = []
    for label, terms in [
        ("SQL", ("sql",)), ("Power BI", ("power bi", "dax")),
        ("Excel/reporting", ("excel", "reporting", "mis")),
        ("operations analytics", ("operations", "process excellence", "root cause")),
        ("WFM analytics", ("workforce", "forecast", "capacity planning")),
        ("Python", ("python", "pandas")),
    ]:
        if any(term in hay for term in terms):
            matches.append(label)
    evidence = ", ".join(matches[:3]) or "transferable analytics and operations experience"
    return f"Domain-switch fit: {evidence}. Verify the JD and experience requirement before applying."


def recommendation_rows(location_group: str = "preferred", role: str = "", limit: int = 20) -> list[dict]:
    """Return current, preferred transition roles; dated and realistic records rank first."""
    base_where = ["is_active=1", "excluded_reason IS NULL", TRANSITION_ROLE_SQL,
                  "(freshness_verified=1 OR source='Google Sheet Tracker')"]
    base_params: list = []
    add_location_group(base_where, base_params, location_group)
    if role:
        base_where.append("(title LIKE ? OR role_query LIKE ? OR description LIKE ?)")
        base_params += [f"%{role}%", f"%{role}%", f"%{role}%"]
    seniority = ["lower(title) NOT LIKE '%senior%'", "lower(title) NOT LIKE 'sr %'",
                 "lower(title) NOT LIKE '%director%'", "lower(title) NOT LIKE '%vice president%'",
                 "lower(title) NOT LIKE '% avp%'", "lower(title) NOT LIKE '% vp%'",
                 "lower(title) NOT LIKE '%principal%'", "lower(title) NOT LIKE '%manager%'",
                 "lower(title) NOT LIKE '%head of%'", "lower(title) NOT LIKE '%lead %'"]
    order = """freshness_verified DESC,
        CASE WHEN datetime(posted_at)>=datetime('now','-24 hours') THEN 0 ELSE 1 END,
        match_score DESC,COALESCE(posted_at,source_observed_at,last_seen_at) DESC"""
    strict_where = [*base_where, *seniority]
    data = rows(f"""SELECT *,({LOCATION_SQL}) AS location_group
        FROM live_scraped_jobs WHERE {' AND '.join(strict_where)} ORDER BY {order} LIMIT ?""",
                (*base_params, limit))
    # Sparse locations can legitimately have fewer junior/mid-level results. Fill only the
    # remaining slots with broader transition roles, while preserving truthful ranking.
    if len(data) < limit:
        seen_ids = {item['id'] for item in data}
        broader = rows(f"""SELECT *,({LOCATION_SQL}) AS location_group
            FROM live_scraped_jobs WHERE {' AND '.join(base_where)} ORDER BY {order} LIMIT ?""",
                       (*base_params, limit * 2))
        data.extend(item for item in broader if item['id'] not in seen_ids)
        data = data[:limit]
    for item in data:
        item["transition_reason"] = transition_reason(item)
    return data


def search_url(template: str, role: str, location: str) -> str:
    role_slug = re.sub(r"[^a-z0-9]+", "-", role.lower()).strip("-")
    location_slug = re.sub(r"[^a-z0-9]+", "-", location.lower()).strip("-")
    return template.format(role=quote(role), location=quote(location), role_slug=role_slug, location_slug=location_slug)


async def scheduler():
    """Check every five minutes and refresh public feeds hourly."""
    while True:
        await asyncio.sleep(300)
        last = one("SELECT value FROM settings WHERE key='last_scan_at'")
        interval = one("SELECT value FROM settings WHERE key='scan_interval_hours'")
        interval_seconds = float(interval["value"] if interval else 1) * 3600
        due = True
        if last and last["value"]:
            try:
                age = datetime.now(timezone.utc) - datetime.fromisoformat(last["value"])
                due = age.total_seconds() >= interval_seconds
            except ValueError:
                pass
        if due and not SCAN_LOCK.locked():
            await run_full_scan()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    task = asyncio.create_task(scheduler())
    count = one("SELECT COUNT(*) AS n FROM live_scraped_jobs")
    last = one("SELECT value FROM settings WHERE key='last_scan_at'")
    due = not count or count["n"] == 0 or not last or not last["value"]
    if not due:
        try:
            due = (datetime.now(timezone.utc) - datetime.fromisoformat(last["value"])).total_seconds() >= 3600
        except ValueError:
            due = True
    if due:
        asyncio.create_task(run_full_scan())
    if os.getenv("OUTREACH_SCHEDULER", "1") == "1":
        try:
            outreach_auto.start_scheduler(connect)
        except Exception:
            pass
    yield
    task.cancel()


app = FastAPI(title="Sam Career Studio", version="3.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")


@app.middleware("http")
async def optional_app_key(request: Request, call_next):
    """Protect personal APIs on a public host when APP_ACCESS_KEY is configured."""
    if APP_ACCESS_KEY and request.url.path.startswith("/api/") and request.url.path != "/api/health":
        if request.headers.get("x-app-key", "") != APP_ACCESS_KEY:
            return JSONResponse({"detail": "App access key required"}, status_code=401)
    return await call_next(request)


class JobCreate(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    company: str = Field(min_length=1, max_length=160)
    location: str = Field(default="", max_length=120)
    portal: str = Field(default="Direct", max_length=80)
    url: HttpUrl
    status: str = "Interested"
    notes: str = Field(default="", max_length=2000)
    live_job_id: int | None = None


class JobPatch(BaseModel):
    status: str | None = None
    notes: str | None = Field(default=None, max_length=2000)


class SkillPatch(BaseModel):
    mastery: int = Field(ge=0, le=100)


class ATSRequest(BaseModel):
    job_description: str = Field(min_length=30, max_length=30000)
    job_title: str = Field(default="Target role", max_length=200)
    company: str = Field(default="", max_length=200)
    source_url: str = Field(default="", max_length=2000)


class ResumeDownloadRequest(ATSRequest):
    file_format: str = Field(default="docx", pattern="^(docx|pdf)$")


TEMPLATE_PATTERN = "^(" + "|".join(TEMPLATE_KEYS) + ")$"


class FactoryDownloadRequest(BaseModel):
    job_id: int = Field(ge=1)
    file_format: str = Field(default="pdf", pattern="^(docx|pdf)$")
    template: str = Field(default=DEFAULT_TEMPLATE, pattern=TEMPLATE_PATTERN)
    document: str = Field(default="resume", pattern="^(resume|cover_letter)$")


class FactoryBundleRequest(BaseModel):
    job_ids: list[int] = Field(default_factory=list, max_length=40)
    location_group: str = Field(default="preferred")
    role: str = Field(default="", max_length=120)
    limit: int = Field(default=12, ge=1, le=40)
    file_format: str = Field(default="both", pattern="^(docx|pdf|both)$")
    template: str = Field(default=DEFAULT_TEMPLATE, pattern=TEMPLATE_PATTERN)
    cover_letters: bool = True
    record_artifacts: bool = True


class JarvisRequest(BaseModel):
    query: str = Field(min_length=2, max_length=15000)
    context_job_ids: list[int] = Field(default_factory=list, max_length=20)


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")


@app.get("/manifest.webmanifest", include_in_schema=False)
def web_manifest():
    return FileResponse(BASE_DIR / "static" / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    return FileResponse(
        BASE_DIR / "static" / "sw.js",
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )


@app.head("/")
def head_root():
    """Render's port check probes HEAD /; answer it instead of logging a 405."""
    return Response(status_code=200)


@app.get("/api/health")
def health():
    """Public, secret-free liveness plus enough scan state to diagnose an empty radar."""
    active = one("SELECT COUNT(*) AS n FROM live_scraped_jobs WHERE is_active=1 AND excluded_reason IS NULL")
    run = one("""SELECT id,completed_at,status,sources_attempted,sources_succeeded,jobs_seen,jobs_new,error_log
                 FROM scanner_runs ORDER BY id DESC LIMIT 1""")
    last_scan = None
    if run:
        error_lines = [line for line in str(run.pop("error_log") or "").splitlines() if line.strip()]
        last_scan = {**run, "error_count": len(error_lines),
                     "failure": error_lines[0][:240] if run.get("status") == "failed" and error_lines else None}
    return {"status": "ok", "build": BUILD_ID, "database": DB_PATH.exists(),
            "scanner_running": SCAN_LOCK.locked(), "active_jobs": int((active or {}).get("n") or 0),
            "last_scan": last_scan, "access_key_required": bool(APP_ACCESS_KEY), "utc": now()}


@app.get("/api/auth/verify")
def verify_access_key():
    """Lightweight protected endpoint used by the one-time device access dialog."""
    return {"ok": True, "build": BUILD_ID}


@app.get("/api/profile")
def profile():
    record = one("SELECT data_json,updated_at FROM profile WHERE id=1")
    return {**json.loads(record["data_json"]), "updated_at": record["updated_at"]}


@app.get("/api/metrics")
def metrics():
    live = one("""SELECT COUNT(*) total,
        SUM(CASE WHEN is_active=1 AND freshness_verified=1 AND excluded_reason IS NULL
                 AND datetime(posted_at) >= datetime('now','-24 hours') THEN 1 ELSE 0 END) active,
        SUM(CASE WHEN is_active=1 AND freshness_verified=1 AND excluded_reason IS NULL THEN 1 ELSE 0 END) active_72h,
        SUM(CASE WHEN is_active=1 AND freshness_verified=0 AND excluded_reason IS NULL THEN 1 ELSE 0 END) age_unknown,
        SUM(CASE WHEN is_active=1 AND source='Google Sheet Tracker' AND excluded_reason IS NULL THEN 1 ELSE 0 END) sheet_tracked,
        SUM(CASE WHEN excluded_reason IS NOT NULL THEN 1 ELSE 0 END) excluded,
        MAX(scraped_at) last_refresh,
        ROUND(AVG(CASE WHEN is_active=1 AND freshness_verified=1 AND excluded_reason IS NULL
                       AND datetime(posted_at) >= datetime('now','-24 hours') THEN match_score END)) avg_match
        FROM live_scraped_jobs""")
    pipeline = rows("SELECT status,COUNT(*) count FROM jobs GROUP BY status")
    projects = one("SELECT COUNT(*) total,SUM(CASE WHEN source_status='reachable' THEN 1 ELSE 0 END) reachable FROM projects")
    skills = one("SELECT ROUND(AVG(mastery)) avg_mastery FROM skills")
    run = one("SELECT * FROM scanner_runs ORDER BY id DESC LIMIT 1")
    return {"live_jobs": live or {"total":0,"active":0,"last_refresh":None,"avg_match":None},
            "pipeline": {r["status"]: r["count"] for r in pipeline}, "projects": projects,
            "skill_average": skills["avg_mastery"], "last_run": run, "scanner_running": SCAN_LOCK.locked()}


# Portal rows whose pages are read for their schema.org JobPosting data by the scanner.
STRUCTURED_FEED_PORTALS = {"iimjobs", "Hirist", "Weekday"}


@app.get("/api/portals")
def portals(role: str = "Data Analyst", location: str = "Bangalore"):
    result = rows("SELECT * FROM portals WHERE enabled=1 ORDER BY id")
    for item in result:
        item["search_url"] = search_url(item["url_template"], role, location)
        if item["name"] == "Instahyre":
            item["coverage_label"] = "Live feed · age unavailable"
            item["coverage_note"] = "Public API is current but does not expose posting dates; hidden from the strict 72-hour view."
        elif item["name"] in STRUCTURED_FEED_PORTALS:
            item["coverage_label"] = "Live feed · schema.org"
            item["coverage_note"] = "Public search page read for its schema.org JobPosting data; dated only when the publisher supplies a posting date."
        elif item["adapter"] == "hub":
            item["coverage_label"] = "Guided hub"
            item["coverage_note"] = "Opens the in-page hub of verified staffing firms and employer career portals."
        elif item["live_ingestion"]:
            item["coverage_label"] = "Live dated feed"
            item["coverage_note"] = "Public results are ingested with source-provided age/date."
        else:
            item["coverage_label"] = "Search launcher"
            item["coverage_note"] = "Portal blocks or does not offer an unauthenticated public listing API."
    return result


@app.get("/api/roles")
def roles():
    return rows("SELECT * FROM target_roles WHERE active=1 ORDER BY id")


@app.get("/api/jobs")
def get_jobs():
    return rows("SELECT * FROM jobs ORDER BY CASE status " + " ".join(f"WHEN '{s}' THEN {i}" for i,s in enumerate(VALID_STATUSES)) + " END, updated_at DESC")


@app.post("/api/jobs", status_code=201)
def create_job(payload: JobCreate):
    if payload.status not in VALID_STATUSES:
        raise HTTPException(422, "Invalid pipeline status")
    existing = one("SELECT * FROM jobs WHERE url=?", (str(payload.url),))
    if existing:
        return existing
    listing_type, verified, posted, salary = "manual", 0, None, None
    if payload.live_job_id:
        live = one("SELECT * FROM live_scraped_jobs WHERE id=?", (payload.live_job_id,))
        if not live:
            raise HTTPException(404, "Live job not found")
        listing_type, verified, posted, salary = "live_import", 1, live["posted_at"], live["salary_text"]
    ts = now(); con = connect()
    cur = con.execute("""INSERT INTO jobs(title,company,location,portal,url,status,notes,listing_type,verified,
                    source_job_id,posted_at,salary_text,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (payload.title,payload.company,payload.location,payload.portal,str(payload.url),payload.status,
                     payload.notes,listing_type,verified,payload.live_job_id,posted,salary,ts,ts))
    jid = cur.lastrowid; con.commit(); con.close()
    return one("SELECT * FROM jobs WHERE id=?", (jid,))


@app.patch("/api/jobs/{job_id}")
def patch_job(job_id: int, payload: JobPatch):
    job = one("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not job: raise HTTPException(404, "Pipeline job not found")
    status = payload.status if payload.status is not None else job["status"]
    notes = payload.notes if payload.notes is not None else job["notes"]
    if status not in VALID_STATUSES: raise HTTPException(422, "Invalid pipeline status")
    con = connect(); con.execute("UPDATE jobs SET status=?,notes=?,updated_at=? WHERE id=?", (status,notes,now(),job_id)); con.commit(); con.close()
    return one("SELECT * FROM jobs WHERE id=?", (job_id,))


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: int):
    con = connect(); cur = con.execute("DELETE FROM jobs WHERE id=?", (job_id,)); con.commit(); con.close()
    if not cur.rowcount: raise HTTPException(404, "Pipeline job not found")
    return {"deleted": True}


@app.get("/api/scraper/live")
def live_jobs(role: str = "", source: str = "", location: str = "", location_group: str = "preferred",
              min_score: int = 0, freshness: str = Query("today", pattern="^(today|verified|all_current)$"),
              sort: str = Query("fresh", pattern="^(fresh|match)$"), limit: int = Query(100, ge=1, le=500)):
    base_where = ["is_active=1", "excluded_reason IS NULL"]; base_params: list = []
    if freshness in {"today", "verified"}:
        base_where.append("freshness_verified=1")
    if freshness == "today":
        base_where.append("datetime(posted_at) >= datetime('now','-24 hours')")
    if role:
        base_where.append("(role_query LIKE ? OR title LIKE ? OR description LIKE ?)")
        base_params += [f"%{role}%", f"%{role}%", f"%{role}%"]
    if source:
        base_where.append("source=?"); base_params.append(source)
    if location:
        base_where.append("location LIKE ?"); base_params.append(f"%{location}%")
    base_where.append("match_score>=?"); base_params.append(min_score)

    # Counts deliberately ignore the selected location segment so every location chip
    # remains useful and shows how many records are available under the other filters.
    location_counts = rows(f"""SELECT ({LOCATION_SQL}) location_group,COUNT(*) count
        FROM live_scraped_jobs WHERE {' AND '.join(base_where)}
        GROUP BY ({LOCATION_SQL}) ORDER BY count DESC""", tuple(base_params))

    where = list(base_where); params = list(base_params)
    add_location_group(where, params, location_group)
    order = ("match_score DESC,COALESCE(posted_at,source_observed_at,first_seen_at) DESC" if sort == "match"
             else "freshness_verified DESC,COALESCE(posted_at,source_observed_at,first_seen_at) DESC,match_score DESC")
    total = one(f"SELECT COUNT(*) count FROM live_scraped_jobs WHERE {' AND '.join(where)}", tuple(params))["count"]
    data = rows(f"""SELECT *,({LOCATION_SQL}) AS location_group FROM live_scraped_jobs
        WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ?""", (*params, limit))

    fallback = False
    fallback_reason = None
    # Never show a misleading empty screen when the scanner is temporarily empty but the supplied
    # tracker sheet has current records. These are visibly labeled as tracker events, not fresh posts.
    if not data and freshness in {"today", "verified"} and source in {"", "Google Sheet Tracker"}:
        fallback_where = ["is_active=1", "excluded_reason IS NULL", "source='Google Sheet Tracker'", "match_score>=?"]
        fallback_params: list = [min_score]
        if role:
            fallback_where.append("(role_query LIKE ? OR title LIKE ? OR description LIKE ?)")
            fallback_params += [f"%{role}%", f"%{role}%", f"%{role}%"]
        if location:
            fallback_where.append("location LIKE ?"); fallback_params.append(f"%{location}%")
        add_location_group(fallback_where, fallback_params, location_group)
        total = one(f"SELECT COUNT(*) count FROM live_scraped_jobs WHERE {' AND '.join(fallback_where)}",
                    tuple(fallback_params))["count"]
        data = rows(f"""SELECT *,({LOCATION_SQL}) AS location_group FROM live_scraped_jobs
            WHERE {' AND '.join(fallback_where)}
            ORDER BY datetime(source_observed_at) DESC,match_score DESC LIMIT ?""", (*fallback_params, limit))
        fallback = bool(data)
        if fallback:
            fallback_reason = ("No source-dated vacancies matched these filters. Showing deduplicated Google Sheet "
                               "tracker records instead; their timestamps are application/tracker events, not posting dates.")
            location_counts = rows(f"""SELECT ({LOCATION_SQL}) location_group,COUNT(*) count
                FROM live_scraped_jobs WHERE is_active=1 AND excluded_reason IS NULL
                AND source='Google Sheet Tracker' AND match_score>=?
                GROUP BY ({LOCATION_SQL}) ORDER BY count DESC""", (min_score,))

    if fallback:
        source_counts = [{"source": "Google Sheet Tracker", "count": len(data)}]
        freshness_label = "Tracker fallback · posting age unavailable"
    else:
        source_counts = rows(f"""SELECT source,COUNT(*) count FROM live_scraped_jobs
            WHERE {' AND '.join(where)} GROUP BY source ORDER BY count DESC""", tuple(params))
        freshness_label = {"today": "Posted in the past 24 hours", "verified": "Source-dated within 72 hours",
                           "all_current": "Current source results; undated listings explicitly labeled"}[freshness]
    return {"items": data, "count": total, "returned": len(data), "source_counts": source_counts,
            "location_counts": location_counts, "selected_location": location_group,
            "freshness": freshness_label, "fallback": fallback, "fallback_reason": fallback_reason,
            "integrity_note": "Call-centre/BPO-process roles are excluded. Default results were posted in the past 24 hours; the 72-hour view is optional. Always verify availability on the original page.",
            "score_note": "Profile match is a transparent capability relevance heuristic. Salary is not used as a filter or score."}


@app.get("/api/recommendations")
def recommendations(location_group: str = "preferred", role: str = "", limit: int = Query(20, ge=20, le=60)):
    items = recommendation_rows(location_group=location_group, role=role, limit=limit)
    counts = rows(f"""SELECT ({LOCATION_SQL}) location_group,COUNT(*) count
        FROM live_scraped_jobs WHERE is_active=1 AND excluded_reason IS NULL
        AND {TRANSITION_ROLE_SQL} AND (freshness_verified=1 OR source='Google Sheet Tracker')
        GROUP BY ({LOCATION_SQL}) ORDER BY count DESC""")
    dated = sum(1 for item in items if item.get("freshness_verified"))
    return {"items": items, "count": len(items), "location_counts": counts,
            "selected_location": location_group, "dated_count": dated,
            "note": "A live domain-transition shortlist derived from current source records. Tracker-only rows are visibly labeled and never presented as freshly posted."}


JARVIS_SKILLS = [
    ("SQL", ("sql", "cte", "window function"), True),
    ("Power BI / DAX", ("power bi", "powerbi", "dax"), True),
    ("Power Query", ("power query", "m language"), True),
    ("Advanced Excel", ("advanced excel", "pivot", "xlookup", "vba", "macro"), True),
    ("Python / Pandas", ("python", "pandas"), True),
    ("ETL", ("etl", "data pipeline", "data transformation"), True),
    ("Data modeling", ("data model", "star schema", "dimensional model"), True),
    ("Statistics", ("statistics", "hypothesis", "a/b test", "regression"), True),
    ("Tableau", ("tableau",), False),
    ("Looker", ("looker", "lookml"), False),
    ("Cloud", ("aws", "azure", "gcp", "cloud platform"), False),
    ("Snowflake", ("snowflake",), False),
    ("Databricks / Spark", ("databricks", "pyspark", "apache spark"), False),
    ("dbt", (" dbt ", "data build tool"), False),
    ("Airflow", ("airflow", "orchestration"), False),
    ("Git", ("github", "version control", " git "), False),
]


def jarvis_location_and_role(query: str) -> tuple[str, str]:
    location_group = "preferred"
    for tokens, group in [
        (("kolkata", "calcutta"), "kolkata"), (("bangalore", "bengaluru"), "bengaluru"),
        (("hyderabad",), "hyderabad"), (("remote", "work from home", "wfh"), "remote"),
        (("other india", "india wide", "anywhere in india"), "other-india"),
    ]:
        if any(token in query for token in tokens):
            location_group = group
            break
    role = ""
    for terms, value in [
        (("power bi", "dax"), "Power BI"), (("business intelligence", "bi analyst"), "Business Intelligence"),
        (("business analyst",), "Business Analyst"), (("mis", "reporting"), "Reporting Analyst"),
        (("operations analyst",), "Operations Analyst"), (("workforce", "wfm"), "Workforce Analytics"),
        (("customer insight",), "Customer Insights"), (("revenue",), "Revenue Analyst"),
        (("data operations",), "Data Operations"), (("supply chain",), "Supply Chain"),
        (("data analyst", "analytics job"), "Data Analyst"),
    ]:
        if any(term in query for term in terms):
            role = value
            break
    return location_group, role


def jarvis_requested_count(query: str, default: int = 5) -> int:
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
    for word, value in words.items():
        if re.search(rf"\b{word}\b", query):
            return value
    match = re.search(r"\b([1-5])\b", query)
    return int(match.group(1)) if match else default


def jarvis_context_jobs(job_ids: list[int]) -> list[dict]:
    clean_ids = list(dict.fromkeys(int(job_id) for job_id in job_ids if int(job_id) > 0))[:20]
    if not clean_ids:
        return []
    marks = ",".join("?" for _ in clean_ids)
    found = rows(f"SELECT *,({LOCATION_SQL}) AS location_group FROM live_scraped_jobs WHERE id IN ({marks})", clean_ids)
    by_id = {item["id"]: item for item in found}
    result = [by_id[job_id] for job_id in clean_ids if job_id in by_id]
    for item in result:
        item["transition_reason"] = transition_reason(item)
    return result


def jarvis_skill_summary(text: str) -> tuple[list[str], list[str]]:
    hay = f" {text.lower()} "
    present, gaps = [], []
    for label, terms, candidate_has_evidence in JARVIS_SKILLS:
        if any(term in hay for term in terms):
            present.append(label)
            if not candidate_has_evidence:
                gaps.append(label)
    return present, gaps


@app.post("/api/jarvis")
async def jarvis(payload: JarvisRequest):
    """Grounded, no-cost career task agent with explicit, user-confirmed write actions."""
    raw_query = payload.query.strip()
    query = re.sub(r"\s+", " ", raw_query.lower())
    location_group, role = jarvis_location_and_role(query)
    context_items = jarvis_context_jobs(payload.context_job_ids)
    empty = {"jobs": [], "location_group": location_group, "role": role}

    if any(term in query for term in ("what can you do", "help me", "jarvis help", "your capabilities")):
        return {**empty, "action": "none", "message":
                "I can find and compare current jobs, explain profile fit, create a seven-day interview plan, identify skill gaps from pasted JDs, open the ATS matcher, track jobs after confirmation, open your roadmap or pipeline, and refresh sources. I never apply or send messages without you."}

    if any(term in query for term in ("refresh", "sync", "update jobs", "scan now")):
        if not SCAN_LOCK.locked():
            asyncio.create_task(run_full_scan())
            message = "I started a live source refresh. The radar and shortlist will update when it completes."
        else:
            message = "A live source refresh is already running. I will use its results when it completes."
        return {**empty, "message": message, "action": "refresh_jobs"}

    if any(term in query for term in ("apply for", "apply to", "submit application")):
        return {**empty, "action": "none", "message":
                "I will not submit an application or contact an employer automatically. I can compare the roles, open the official application link, or place selected jobs in Interested after you confirm."}

    if any(term in query for term in ("track", "save", "add")) and any(term in query for term in ("job", "role", "first", "top", "these", "them", "interested")):
        count = jarvis_requested_count(query, 2)
        items = (context_items or recommendation_rows(location_group=location_group, role=role, limit=20))[:count]
        return {**empty, "message":
                f"I prepared {len(items)} job{'s' if len(items) != 1 else ''} for your Interested stage. Review the cards and use the confirmation button; I will not apply to them.",
                "action": "confirm_track_jobs", "jobs": items, "result_count": len(items)}

    if any(term in query for term in ("seven day", "7 day", "one week", "interview plan", "prepare for interview", "interview preparation")):
        target = role or "Data Analyst"
        message = (f"Seven-day {target} interview plan:\n"
                   "Day 1 — map the JD, required skills and honest evidence from your profile.\n"
                   "Day 2 — practise SQL joins, CTEs, windows and data-quality checks.\n"
                   "Day 3 — revise Excel, Power Query, KPI definitions and reconciliation.\n"
                   "Day 4 — practise Power BI modeling, DAX and dashboard decisions.\n"
                   "Day 5 — complete one timed analytics case and explain assumptions.\n"
                   "Day 6 — rehearse six STAR stories using only verified experience.\n"
                   "Day 7 — run a mock interview, review gaps and prepare questions for the employer.")
        return {**empty, "message": message, "action": "interview_plan"}

    if any(term in query for term in ("missing skills", "skill gaps", "skills missing", "compare job descriptions", "compare jds")):
        chunks = [chunk.strip() for chunk in re.split(r"(?:\n\s*---+\s*\n|\n\s*jd\s*\d+\s*:?\s*)", raw_query, flags=re.I) if len(chunk.strip()) >= 80]
        if len(chunks) < 2:
            return {**empty, "action": "show_ats", "message":
                    "Paste two or three complete job descriptions into Jarvis and separate them with a line containing ---. I will report common requirements and profile gaps without inventing skills. The ATS matcher is also open for one-JD analysis."}
        frequency: dict[str, int] = {}
        gaps: dict[str, int] = {}
        for chunk in chunks[:3]:
            detected, missing = jarvis_skill_summary(chunk)
            for skill in detected:
                frequency[skill] = frequency.get(skill, 0) + 1
            for skill in missing:
                gaps[skill] = gaps.get(skill, 0) + 1
        common = sorted(frequency, key=lambda skill: (-frequency[skill], skill))[:8]
        missing = sorted(gaps, key=lambda skill: (-gaps[skill], skill))[:6]
        common_text = ", ".join(f"{skill} ({frequency[skill]}/{len(chunks[:3])})" for skill in common) or "No supported skill terms detected"
        gap_text = ", ".join(f"{skill} ({gaps[skill]}/{len(chunks[:3])})" for skill in missing) or "No clear unsupported-tool gaps detected"
        return {**empty, "action": "skill_gap_summary", "message":
                f"Compared {len(chunks[:3])} job descriptions. Common requirements: {common_text}. Profile gaps or unverified tools: {gap_text}. Verify the original JDs; absence from this list does not prove mastery."}

    if any(term in query for term in ("ats variation", "tailor my resume", "tailored resume", "resume for this", "match my resume")):
        return {**empty, "action": "show_ats", "message":
                "Opening the ATS matcher. Paste the complete real JD. It will produce a JD-specific comparison and truth-safe bullet starters; it will not invent experience, employers, metrics or tools."}

    if any(term in query for term in ("compare", "best", "top", "recommend")) and any(term in query for term in ("job", "role", "vacanc", "opportun")):
        count = jarvis_requested_count(query, 5)
        items = (context_items or recommendation_rows(location_group=location_group, role=role, limit=20))[:count]
        label = {"preferred": "your preferred locations", "kolkata": "Kolkata", "bengaluru": "Bengaluru",
                 "hyderabad": "Hyderabad", "remote": "remote", "other-india": "other Indian locations"}[location_group]
        return {**empty, "message":
                f"Here are the {len(items)} strongest current matches for {label}. Each card shows a grounded fit reason. Ranking favors junior/mid-level, source-dated transition roles; verify every JD and experience requirement before applying.",
                "action": "compare_jobs", "jobs": items, "result_count": len(items)}

    if any(term in query for term in ("why suitable", "why is", "explain the", "explain why", "profile fit", "fit for me")):
        items = context_items or recommendation_rows(location_group=location_group, role=role, limit=20)
        index = 0
        for token, value in (("second", 1), ("third", 2), ("fourth", 3), ("fifth", 4)):
            if token in query:
                index = value
                break
        if not items or index >= len(items):
            return {**empty, "action": "none", "message": "I do not have that job in the current conversation. Ask me to compare jobs first."}
        job = items[index]
        reason = transition_reason(job)
        return {**empty, "action": "explain_job", "jobs": [job], "result_count": 1,
                "message": f"{job['title']} at {job['company']}: {reason} Your operations background is supporting context, not proof of every technical requirement. Check the official JD for required years, tools and domain knowledge."}

    if "roadmap" in query or "learn" in query or "study plan" in query:
        return {**empty, "message": "Opening your Data Analyst roadmap. Completed items are saved on this device.",
                "action": "show_roadmap"}
    if "pipeline" in query or "application" in query or "crm" in query:
        return {**empty, "message": "Opening the application pipeline and live 20-job transition shortlist.",
                "action": "show_pipeline"}
    if "ats" in query or "resume match" in query:
        return {**empty, "message": "Opening the ATS matcher. Paste the real job description for an evidence-based comparison.",
                "action": "show_ats"}

    items = recommendation_rows(location_group=location_group, role=role, limit=20)
    label = {"preferred": "your preferred locations", "kolkata": "Kolkata", "bengaluru": "Bengaluru",
             "hyderabad": "Hyderabad", "remote": "remote", "other-india": "other Indian locations"}[location_group]
    role_text = f" {role}" if role else " domain-transition"
    message = (f"I found {len(items)} current{role_text} jobs for {label}. "
               "I ranked source-dated roles first and excluded call-centre, voice, chat-support and BPO-process work. You can ask me to compare the top five or explain the first result.")
    return {**empty, "message": message, "action": "filter_jobs", "jobs": items,
            "result_count": len(items)}


@app.post("/api/scraper/scan", status_code=202)
async def trigger_scan():
    if SCAN_LOCK.locked():
        return {"status": "already_running"}
    asyncio.create_task(run_full_scan())
    return {"status": "started", "message": "Public-source refresh started in the background."}


@app.get("/api/scraper/status")
def scanner_status():
    return {"running": SCAN_LOCK.locked(), "last_run": one("SELECT * FROM scanner_runs ORDER BY id DESC LIMIT 1"),
            "schedule": "Hourly; scheduler checks every 5 minutes", "freshness_window": "72 hours",
            "filters": {"call_center_and_bpo_process": "excluded", "salary_cap": "none", "alert_mode": "dashboard only"},
            "coverage": {
                "target_portals": 15,
                "live_target_portals": ["LinkedIn public results", "Naukri public results", "Indeed India public results", "Glassdoor India public results", "Shine public results", "Instahyre public API (age not supplied)", "iimjobs schema.org JobPosting data", "Hirist schema.org JobPosting data", "Weekday schema.org JobPosting data"],
                "supplemental_public_feeds": ["Public Google Job Application Tracker (posting age unavailable)", "Direct employer Lever/Greenhouse boards", "Remotive", "Jobicy", "Arbeitnow", "RemoteOK", "Himalayas"],
                "search_only_portals": ["Foundit", "Cutshort", "Wellfound", "SimplyHired India", "National Career Service"],
                "guided_hub": ["Randstad India", "TeamLease", "Artech", "Amazon Jobs", "Walmart Careers", "Wells Fargo Jobs", "HSBC Careers", "Standard Chartered Careers", "IBM Careers"],
                "why_search_only": "These sites currently block unattended access or provide no unauthenticated public dated-listings API. No login/CAPTCHA bypass is attempted."
            }}


@app.get("/api/projects")
def projects(category: str = ""):
    if category:
        return rows("SELECT * FROM projects WHERE category=? ORDER BY id", (category,))
    return rows("SELECT * FROM projects ORDER BY id")


@app.get("/api/project-trends")
def project_trends():
    return {"items": rows("SELECT * FROM project_trends ORDER BY datetime(updated_at) DESC LIMIT 12"),
            "note": "Recently updated public GitHub repositories are inspiration signals, not evidence that a project is asked in interviews."}


@app.get("/api/skills")
def skills(): return rows("SELECT * FROM skills ORDER BY category,name")


@app.patch("/api/skills/{skill_id}")
def update_skill(skill_id: int, payload: SkillPatch):
    con=connect(); cur=con.execute("UPDATE skills SET mastery=?,updated_at=? WHERE id=?", (payload.mastery,now(),skill_id)); con.commit(); con.close()
    if not cur.rowcount: raise HTTPException(404, "Skill not found")
    return one("SELECT * FROM skills WHERE id=?", (skill_id,))


@app.get("/api/interview")
def interview(category: str = "", difficulty: str = ""):
    where=[]; params=[]
    if category: where.append("category=?"); params.append(category)
    if difficulty: where.append("difficulty=?"); params.append(difficulty)
    clause = " WHERE " + " AND ".join(where) if where else ""
    return rows("SELECT * FROM interview_qna" + clause + " ORDER BY RANDOM()", params)


@app.post("/api/ats_match")
def ats_match(payload: ATSRequest):
    """Backward-compatible, truth-preserving JD analysis used by the older ATS panel."""
    try:
        return analyze_job(payload.job_title, payload.company, payload.job_description)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@app.post("/api/resume/analyze")
def resume_analyze(payload: ATSRequest):
    """Analyze a JD against the supplied resume without inventing missing evidence."""
    try:
        result = analyze_job(payload.job_title, payload.company, payload.job_description)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    result["source_url"] = payload.source_url
    result["downloads"] = {"docx": "/api/resume/download", "pdf": "/api/resume/download"}
    return result


@app.post("/api/resume/download")
def resume_download(payload: ResumeDownloadRequest):
    """Build an ATS-safe single-column resume as DOCX or PDF from verified resume evidence."""
    try:
        if payload.file_format == "pdf":
            content, _ = build_pdf(payload.job_title, payload.company, payload.job_description)
            media_type = "application/pdf"
        else:
            content, _ = build_docx(payload.job_title, payload.company, payload.job_description)
            media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    filename = safe_filename(payload.job_title, payload.company, payload.file_format)
    return StreamingResponse(
        io.BytesIO(content), media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"',
                 "Cache-Control": "no-store"},
    )


# ---------------------------------------------------------------------------
# Resume Factory: one ATS-safe resume per live radar job
# ---------------------------------------------------------------------------
FACTORY_WHERE = ["is_active=1", "excluded_reason IS NULL", TRANSITION_ROLE_SQL,
                 "(freshness_verified=1 OR source='Google Sheet Tracker')"]


def factory_jobs(location_group: str = "preferred", role: str = "", limit: int = 12) -> list[dict]:
    """Live records eligible for a factory resume, ranked exactly like the radar shortlist."""
    if (location_group or "preferred").strip().lower() not in LOCATION_GROUPS:
        raise HTTPException(422, "Unknown location group")
    where = list(FACTORY_WHERE); params: list = []
    add_location_group(where, params, location_group)
    if role:
        where.append("(title LIKE ? OR role_query LIKE ? OR description LIKE ?)")
        params += [f"%{role}%", f"%{role}%", f"%{role}%"]
    order = """freshness_verified DESC,
        CASE WHEN datetime(posted_at)>=datetime('now','-24 hours') THEN 0 ELSE 1 END,
        match_score DESC,COALESCE(posted_at,source_observed_at,last_seen_at) DESC"""
    return rows(f"SELECT * FROM live_scraped_jobs WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ?",
                (*params, limit))


def factory_job(job_id: int) -> dict:
    job = one(f"SELECT * FROM live_scraped_jobs WHERE id=? AND is_active=1 AND excluded_reason IS NULL", (job_id,))
    if not job:
        raise HTTPException(404, "That live job is no longer active. Refresh the radar and pick a current listing.")
    return job


@app.get("/api/resume/factory/jobs")
def resume_factory_jobs(location_group: str = "preferred", role: str = "", limit: int = Query(12, ge=1, le=40)):
    """Every current radar job with its tailored-resume readiness and honest gap list."""
    jobs = factory_jobs(location_group=location_group, role=role, limit=limit)
    items = []
    for job in jobs:
        try:
            analysis = brief_analysis(job)
        except ValueError as error:  # A record too thin to analyse is reported, never faked.
            items.append({"id": job["id"], "title": job.get("title"), "company": job.get("company"),
                          "location": job.get("location"), "source": job.get("source"), "url": job.get("url"),
                          "posted_at": job.get("posted_at"), "match_score": job.get("match_score"),
                          "tailorable": False, "reason": str(error)})
            continue
        jd_text, _thin = job_jd_text(job)
        gates = knockout_check(job, analyze_job(job.get("title") or "Data Analyst", job.get("company") or "", jd_text))
        auto_layout = choose_layout(job.get("title") or "Data Analyst", jd_text, "auto")
        items.append({
            "id": job["id"], "title": job.get("title"), "company": job.get("company"),
            "location": job.get("location"), "source": job.get("source"), "url": job.get("url"),
            "posted_at": job.get("posted_at"), "match_score": job.get("match_score"),
            "tailorable": True, **analysis,
            "knockout": gates, "knockout_summary": knockout_summary(gates),
            "auto_layout": auto_layout,
        })
    return {
        "items": items,
        "count": len(items),
        "templates": [{"key": "auto", "label": "Auto - match each job"}] + [
            {"key": key, "label": template_style(key)["label"] if key in ("classic", "professional")
             else LAYOUTS[key]["label"]} for key in TEMPLATE_KEYS if key != "auto"],
        "profile_note": ("Every resume uses the verified profile only: supplied PDF resumes plus the public portfolio "
                         "case studies. Missing skills are reported, never written into a file."),
        "disclaimer": "Readiness percentages are deterministic profile-vs-JD diagnostics, not employer ATS scores.",
        "selected_location": location_group,
    }


@app.get("/api/resume/factory/job/{job_id}")
def resume_factory_preview(job_id: int, template: str = Query(DEFAULT_TEMPLATE, pattern=TEMPLATE_PATTERN)):
    """Full analysis + ATS audit for one live job, without downloading anything."""
    job = factory_job(job_id)
    try:
        result = build_job_files(job, formats=("pdf",), template=template)
    except FactoryError as error:
        raise HTTPException(422, str(error)) from error
    return describe_result(result)


@app.post("/api/resume/factory/download")
def resume_factory_download(payload: FactoryDownloadRequest):
    """One-click ATS resume or cover letter for a single live radar job."""
    job = factory_job(payload.job_id)
    wants_cover_letter = payload.document == "cover_letter"
    try:
        result = build_job_files(job, formats=("pdf",) if wants_cover_letter else (payload.file_format,),
                                 template=payload.template, cover_letter=wants_cover_letter)
    except FactoryError as error:
        raise HTTPException(422, str(error)) from error

    if wants_cover_letter:
        available = result.get("cover_letter") or {}
        meta = (available.get(payload.file_format) or available.get("pdf") or available.get("txt"))
        if not meta:
            raise HTTPException(422, "No cover letter was generated for this record.")
        con = connect()
        try:
            stack_store.ensure_schema(con)
            stack_store.record(con, result, "pdf" if "pdf" in available else "txt", kind="cover_letter")
        finally:
            con.close()
        media = {"pdf": "application/pdf",
                 "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                 "txt": "text/plain; charset=utf-8"}.get(payload.file_format, "application/octet-stream")
        return StreamingResponse(
            io.BytesIO(meta["content"]), media_type=media,
            headers={"Content-Disposition": f'attachment; filename="{meta["filename"]}"',
                     "Cache-Control": "no-store"},
        )

    meta = result["files"][payload.file_format]
    failed = [check["check"] for check in meta["ats_checks"] if not check["passed"]]
    media_type = ("application/pdf" if payload.file_format == "pdf"
                  else "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    con = connect()
    try:
        stack_store.ensure_schema(con)
        stack_store.record(con, result, payload.file_format, kind="resume")
    finally:
        con.close()
    return StreamingResponse(
        io.BytesIO(meta["content"]), media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{meta["filename"]}"',
            "Cache-Control": "no-store",
            "X-ATS-Checks-Failed": str(len(failed)),
            "X-Readiness-Score": str(result["analysis"]["score"]),
            "X-ATS-Layout": str(result["template"]),
            "X-Knockout-Status": str((result.get("knockout_summary") or {}).get("status", "")),
        },
    )


@app.post("/api/resume/factory/bundle")
def resume_factory_bundle(payload: FactoryBundleRequest):
    """ZIP of tailored resumes for many live jobs, with JDs, per-file ATS audits and an index."""
    if payload.job_ids:
        wanted = payload.job_ids[:payload.limit or len(payload.job_ids)]
        placeholders = ",".join("?" for _ in wanted)
        jobs = rows(f"""SELECT * FROM live_scraped_jobs WHERE id IN ({placeholders})
                        AND is_active=1 AND excluded_reason IS NULL
                        ORDER BY COALESCE(posted_at,source_observed_at,last_seen_at) DESC""", tuple(wanted))
    else:
        jobs = factory_jobs(location_group=payload.location_group, role=payload.role, limit=payload.limit)
    if not jobs:
        raise HTTPException(404, "No live jobs matched that selection. Refresh the radar and try again.")
    formats = ("pdf", "docx") if payload.file_format == "both" else (payload.file_format,)
    try:
        content, filename, _records = build_bundle(jobs, formats=formats, template=payload.template,
                                                   with_cover_letters=payload.cover_letters)
    except FactoryError as error:
        raise HTTPException(422, str(error)) from error
    return StreamingResponse(
        io.BytesIO(content), media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
    )


# ---------------------------------------------------------------------------
# Resume Stack, follow-ups and follow-through intelligence
# ---------------------------------------------------------------------------
def _stack_connection() -> sqlite3.Connection:
    con = connect()
    stack_store.ensure_schema(con)
    return con


@app.get("/api/resume/stack")
def resume_stack(limit: int = Query(60, ge=1, le=300)):
    """Every generated resume and cover letter, with the job and layout it was built for."""
    con = _stack_connection()
    try:
        items = stack_store.listing(con, limit=limit)
    finally:
        con.close()
    return {
        "items": items,
        "count": len(items),
        "note": ("Each file is fingerprinted (SHA-256) so you can prove what you sent, and attached to a "
                 "pipeline card so you never apply twice with different resumes by accident."),
    }


class StackAttachRequest(BaseModel):
    artifact_id: int = Field(ge=1)
    pipeline_job_id: int = Field(ge=1)


@app.post("/api/resume/stack/attach")
def resume_stack_attach(payload: StackAttachRequest):
    con = _stack_connection()
    try:
        row = stack_store.attach(con, payload.artifact_id, payload.pipeline_job_id)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error
    finally:
        con.close()
    return {"attached": row}


FOLLOW_UP_STATUSES = ("Applied", "Assessment", "Interview", "HR Round")


def _business_days_later(start: datetime, days: int = 7) -> datetime:
    cursor = start
    added = 0
    while added < days:
        cursor += timedelta(days=1)
        if cursor.weekday() < 5:
            added += 1
    return cursor


@app.get("/api/follow-ups")
def follow_ups():
    """Which applications deserve a nudge now, and which have gone quiet."""
    con = connect()
    try:
        con.row_factory = sqlite3.Row
        tracked = {row["job_id"]: dict(row) for row in con.execute("SELECT * FROM follow_ups").fetchall()}
        jobs_rows = [dict(row) for row in con.execute(
            "SELECT * FROM jobs ORDER BY updated_at DESC").fetchall()]
    finally:
        con.close()

    now = datetime.now(timezone.utc)
    items = []
    for job in jobs_rows:
        status = job.get("status") or "Interested"
        if status not in FOLLOW_UP_STATUSES:
            continue
        stored = tracked.get(job["id"], {})
        base = job.get("updated_at") or job.get("created_at")
        try:
            base_dt = datetime.fromisoformat(str(base).replace("Z", "+00:00"))
        except ValueError:
            base_dt = now
        due_text = stored.get("follow_up_on") or _business_days_later(base_dt).date().isoformat()
        try:
            due = datetime.fromisoformat(due_text)
        except ValueError:
            due = now
        days = (due.date() - now.date()).days
        state = "overdue" if days < 0 else "due" if days == 0 else "soon" if days <= 2 else "later"
        items.append({
            "job_id": job["id"], "title": job.get("title"), "company": job.get("company"),
            "status": status, "portal": job.get("portal"), "url": job.get("url"),
            "applied_on": base, "follow_up_on": due_text, "days_until": days, "state": state,
            "note": stored.get("note") or "",
            "advice": ("Send one short, specific note to a named person, then log it."
                       if state in {"overdue", "due"} else "No action yet."),
        })
    order = {"overdue": 0, "due": 1, "soon": 2, "later": 3}
    items.sort(key=lambda item: (order[item["state"]], item["follow_up_on"]))
    return {
        "items": items,
        "overdue": len([item for item in items if item["state"] == "overdue"]),
        "due_today": len([item for item in items if item["state"] == "due"]),
        "rule": "One follow-up at 7-10 business days; after two unanswered nudges, close the card.",
    }


class FollowUpRequest(BaseModel):
    days: int = Field(default=7, ge=1, le=60)
    follow_up_on: str | None = Field(default=None, max_length=20)
    note: str = Field(default="", max_length=600)


@app.post("/api/jobs/{job_id}/follow-up")
def set_follow_up(job_id: int, payload: FollowUpRequest):
    if not one("SELECT id FROM jobs WHERE id=?", (job_id,)):
        raise HTTPException(404, "Pipeline job not found")
    target = payload.follow_up_on or _business_days_later(datetime.now(timezone.utc), payload.days).date().isoformat()
    con = connect()
    try:
        con.execute("""INSERT INTO follow_ups(job_id,follow_up_on,note,updated_at) VALUES(?,?,?,?)
                       ON CONFLICT(job_id) DO UPDATE SET follow_up_on=excluded.follow_up_on,
                       note=excluded.note, updated_at=excluded.updated_at""",
                    (job_id, target, payload.note, now()))
        con.commit()
    finally:
        con.close()
    return {"job_id": job_id, "follow_up_on": target, "note": payload.note}



# ---------------------------------------------------------------------------
# Recruiter outreach: email drafts, delivery and the send log
# ---------------------------------------------------------------------------
def _outreach_connection() -> sqlite3.Connection:
    con = connect()
    outreach_engine.ensure_schema(con)
    return con


def _job_design_payload(job: dict) -> dict:
    jd_text, _thin = job_jd_text(job)
    payload = build_design_payload(job.get("title") or "Data Analyst", job.get("company") or "", jd_text)
    payload["knockout"] = knockout_summary(knockout_check(job, payload["analysis"]))
    return payload


@app.get("/api/outreach/settings")
def outreach_settings():
    """Whether this deployment can send mail itself, and how to enable it."""
    config = outreach_engine.settings()
    config["kinds"] = [{"key": key, **value} for key, value in outreach_engine.KINDS.items()]
    config["sender"] = {"name": outreach_engine.SENDER_NAME, "email": outreach_engine.SENDER_EMAIL,
                        "phone": CONTACT["phone"], "location": CONTACT["location"]}
    config["setup"] = [
        "Create a Gmail App Password (Google Account → Security → 2-Step Verification → App passwords).",
        "Set SMTP_USER=soumyadipsarkar2106@gmail.com and SMTP_PASSWORD=<the 16-character app password>.",
        "Optional: SMTP_HOST (default smtp.gmail.com), SMTP_PORT (default 587), OUTREACH_REPLY_TO.",
        "Restart the app. The Outreach section switches from Gmail links to direct sending automatically.",
    ]
    return config


@app.get("/api/outreach/draft")
def outreach_draft(job_id: int = Query(..., ge=1), kind: str = "application",
                   recruiter_name: str = "", recruiter_email: str = "",
                   attach_resume: bool = True, attach_cover: bool = True):
    """A ready-to-read email for one live posting, grounded in the same evidence as the resume."""
    job = factory_job(job_id)
    payload = _job_design_payload(job)
    contact = {"name": recruiter_name, "email": recruiter_email}
    draft = outreach_engine.compose(job, payload, kind, contact, attach_resume, attach_cover)
    draft["links"] = outreach_engine.compose_links(draft)
    draft["readiness"] = payload["analysis"].get("score")
    draft["knockout"] = payload.get("knockout")
    draft["layout"] = {"key": payload["layout_key"], "label": payload["template_label"],
                       "family": payload["family"], "family_label": payload["family_label"]}
    draft["attachments_available"] = {
        "resume": f"{outreach_engine.SENDER_NAME.replace(' ', '_')}_"
                  f"{(job.get('company') or '').replace(' ', '_')}_"
                  f"{(job.get('title') or '').replace(' ', '_')}_ATS.pdf",
        "cover_letter": f"{outreach_engine.SENDER_NAME.replace(' ', '_')}_"
                        f"{(job.get('company') or '').replace(' ', '_')}_"
                        f"{(job.get('title') or '').replace(' ', '_')}_Cover_Letter.pdf",
    }
    return draft


class OutreachSendRequest(BaseModel):
    job_id: int = Field(ge=1)
    kind: str = Field(default="application", max_length=30)
    to: str = Field(default="", max_length=200)
    cc: str = Field(default="", max_length=400)
    subject: str = Field(default="", max_length=200)
    body: str = Field(default="", max_length=12000)
    recruiter_name: str = Field(default="", max_length=120)
    recruiter_role: str = Field(default="", max_length=120)
    attach_resume: bool = True
    attach_cover: bool = True
    mark_applied: bool = True
    save_only: bool = False
    follow_up_days: int = Field(default=7, ge=1, le=60)


@app.post("/api/outreach/send")
def outreach_send(payload: OutreachSendRequest):
    """Send the email from the user's own mailbox, or hand back a prefilled Gmail draft."""
    job = factory_job(payload.job_id)
    design = _job_design_payload(job)
    contact = {"name": payload.recruiter_name, "email": payload.to, "role": payload.recruiter_role}
    draft = outreach_engine.compose(job, design, payload.kind, contact,
                                    payload.attach_resume, payload.attach_cover)
    if payload.subject.strip():
        draft["subject"] = payload.subject.strip()
    if payload.body.strip():
        draft["body"] = payload.body.strip()
        draft["body_html"] = outreach_engine.to_html(draft["body"])
        draft["word_count"] = len(draft["body"].split())
    links = outreach_engine.compose_links(draft)
    config = outreach_engine.settings()

    con = _outreach_connection()
    try:
        if payload.save_only:
            entry = outreach_engine.log_email(con, job["id"], draft, "draft", "manual")
            return {"sent": False, "provider": "draft", "log_id": entry["id"], "draft": draft,
                    "message": "Draft saved. Nothing was sent.",
                    "gmail_url": links["gmail"], "mailto": links["mailto"], "settings": config}
        if payload.recruiter_name or payload.to:
            outreach_engine.save_contact(con, job["id"], payload.recruiter_name, payload.to,
                                         payload.recruiter_role)
        if not draft["to"]:
            entry = outreach_engine.log_email(con, job["id"], draft, "draft", "gmail_link",
                                              error="No recipient yet")
            return {"sent": False, "provider": "gmail_link", "message": "Add the recruiter's email first, "
                    "or open the prefilled Gmail draft and choose the recipient there.",
                    "gmail_url": links["gmail"], "mailto": links["mailto"], "log_id": entry["id"],
                    "draft": draft, "settings": config}
        if not config["configured"]:
            entry = outreach_engine.log_email(con, job["id"], draft, "draft", "gmail_link",
                                              error="SMTP not configured")
            return {"sent": False, "provider": "gmail_link",
                    "message": ("Saved as a draft and opened in Gmail: this deployment has no SMTP "
                                "credentials, so you press Send yourself. Add SMTP_USER and "
                                "SMTP_PASSWORD to send directly from the app."),
                    "gmail_url": links["gmail"], "mailto": links["mailto"], "log_id": entry["id"],
                    "draft": draft, "settings": config}

        attachments: list[tuple[str, bytes, str]] = []
        files = build_job_files(job, formats=("pdf",), template="auto", cover_letter=True)
        if payload.attach_resume:
            meta = files["files"]["pdf"]
            attachments.append((meta["filename"], meta["content"], "application/pdf"))
        if payload.attach_cover and files.get("cover_letter", {}).get("pdf"):
            meta = files["cover_letter"]["pdf"]
            attachments.append((meta["filename"], meta["content"], "application/pdf"))
        try:
            receipt = outreach_engine.send_smtp(draft, attachments, config)
        except Exception as error:  # noqa: BLE001 - the reason is surfaced to the user verbatim
            entry = outreach_engine.log_email(con, job["id"], draft, "failed", "smtp",
                                              error=str(error)[:400])
            raise HTTPException(502, f"Gmail rejected the message: {error}") from error

        entry = outreach_engine.log_email(con, job["id"], draft, "sent", "smtp",
                                          message_id=receipt["message_id"],
                                          attachments=[name for name, _c, _m in attachments])
        stack_store.ensure_schema(con)
        for name, content, _mime in attachments:
            stack_store.record(con, {"job": job, "template": files["template"],
                                     "family": files["family"],
                                     "analysis": files["analysis"],
                                     "files": {"pdf": {"content": content, "filename": name}}},
                               "pdf", kind="email_attachment")
        pipeline_id, follow_up_on = None, None
        if payload.mark_applied:
            pipeline_id, follow_up_on = _mark_applied(con, job, payload.follow_up_days)
    finally:
        con.close()

    return {"sent": True, "provider": "smtp", "message_id": receipt["message_id"],
            "to": draft["to"], "subject": draft["subject"], "log_id": entry["id"],
            "pipeline_job_id": pipeline_id, "follow_up_on": follow_up_on,
            "attachments": [name for name, _c, _m in attachments],
            "message": f"Sent to {draft['to']} from {receipt['from']}."}


def _mark_applied(con: sqlite3.Connection, job: dict, follow_up_days: int) -> tuple[int | None, str | None]:
    """Put the emailed posting on the pipeline as Applied and schedule one follow-up."""
    stamp = now()
    existing = con.execute("SELECT id,status FROM jobs WHERE url=? OR source_job_id=? LIMIT 1",
                           (job.get("url"), job.get("id"))).fetchone()
    if existing:
        job_id = existing["id"]
        con.execute("UPDATE jobs SET status='Applied', updated_at=? WHERE id=?", (stamp, job_id))
    else:
        cursor = con.execute("""INSERT INTO jobs(title,company,location,portal,url,status,notes,
                                 listing_type,verified,source_job_id,posted_at,salary_text,created_at,updated_at)
                                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                             (job.get("title"), job.get("company"), job.get("location"), job.get("source"),
                              job.get("url"), "Applied", "Emailed the recruiter from the Outreach section.",
                              "live_import", 1, job.get("id"), job.get("posted_at"), job.get("salary_text"),
                              stamp, stamp))
        job_id = cursor.lastrowid
    due = _business_days_later(datetime.now(timezone.utc), follow_up_days).date().isoformat()
    con.execute("""INSERT INTO follow_ups(job_id,follow_up_on,note,updated_at) VALUES(?,?,?,?)
                   ON CONFLICT(job_id) DO UPDATE SET follow_up_on=excluded.follow_up_on,
                   updated_at=excluded.updated_at""",
                (job_id, due, "Application emailed — check for a reply, then nudge once.", stamp))
    con.commit()
    return int(job_id), due


class RecruiterContactRequest(BaseModel):
    name: str = Field(default="", max_length=120)
    email: str = Field(default="", max_length=200)
    role: str = Field(default="", max_length=120)
    notes: str = Field(default="", max_length=600)


@app.post("/api/jobs/{job_id}/recruiter")
def save_recruiter(job_id: int, payload: RecruiterContactRequest):
    """Remember who to write to for this posting."""
    if not one("SELECT id FROM live_scraped_jobs WHERE id=?", (job_id,)) and \
            not one("SELECT id FROM jobs WHERE id=?", (job_id,)):
        raise HTTPException(404, "Job not found")
    con = _outreach_connection()
    try:
        saved = outreach_engine.save_contact(con, job_id, payload.name, payload.email,
                                             payload.role, payload.notes)
    finally:
        con.close()
    return {"saved": saved}


@app.get("/api/outreach/log")
def outreach_log(limit: int = Query(50, ge=1, le=300)):
    con = _outreach_connection()
    try:
        items = outreach_engine.log(con, limit=limit)
        counts = outreach_engine.summary(con)
        contacts = [dict(row) for row in con.execute(
            "SELECT * FROM recruiter_contacts ORDER BY updated_at DESC LIMIT 100").fetchall()]
    finally:
        con.close()
    return {
        "items": items,
        "counts": counts,
        "contacts": contacts,
        "settings": outreach_engine.settings(),
        "note": ("Sending is always a deliberate act: the app never emails anyone in the background. Every "
                 "message is logged with its recipient so a follow-up never goes to the wrong person."),
    }



# ---------------------------------------------------------------------------
# Daily outreach automation: capped queue, dry runs, run reports
# ---------------------------------------------------------------------------
def _auto_connection() -> sqlite3.Connection:
    con = connect()
    outreach_auto.ensure_schema(con)
    return con


@app.get("/api/outreach/automation")
def outreach_automation_status():
    """What the next automatic batch would do, and why."""
    con = _auto_connection()
    try:
        payload = outreach_auto.status(con)
        payload["runs"] = outreach_auto.report(con, limit=10)
    finally:
        con.close()
    return payload


class AutomationSettingsRequest(BaseModel):
    auto_enabled: bool | None = None
    daily_cap: int | None = Field(default=None, ge=1, le=40)
    window_start: str | None = Field(default=None, max_length=5)
    window_end: str | None = Field(default=None, max_length=5)
    gap_seconds: int | None = Field(default=None, ge=0, le=900)
    min_score: int | None = Field(default=None, ge=0, le=100)
    skip_blocked: bool | None = None
    skip_thin: bool | None = None


@app.post("/api/outreach/automation")
def outreach_automation_save(payload: AutomationSettingsRequest):
    con = _auto_connection()
    try:
        saved = outreach_auto.save_settings(con, **payload.model_dump(exclude_none=True))
        status = outreach_auto.status(con)
    finally:
        con.close()
    return {"saved": saved, "status": status}


class AutomationRunRequest(BaseModel):
    dry_run: bool = True
    limit: int | None = Field(default=None, ge=1, le=40)


@app.post("/api/outreach/run-daily")
def outreach_run_daily(payload: AutomationRunRequest):
    """Run today's batch now. Dry run by default so a click never sends by accident."""
    con = _auto_connection()
    try:
        if payload.dry_run:
            result = outreach_auto.run(con, reason="manual-dry", dry_run=True, limit=payload.limit,
                                       settings_override={"auto_enabled": True})
        else:
            result = outreach_auto.run(con, reason="manual", dry_run=False, limit=payload.limit,
                                       settings_override={"auto_enabled": True, "gap_seconds": 0})
        result["status"] = outreach_auto.status(con)
    finally:
        con.close()
    return result


@app.get("/api/outreach/report")
def outreach_report(limit: int = Query(14, ge=1, le=60)):
    con = _auto_connection()
    try:
        return {"runs": outreach_auto.report(con, limit=limit), "status": outreach_auto.status(con)}
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Cover letters: one per live posting, previewable and downloadable
# ---------------------------------------------------------------------------
def _cover_letter_for(job: dict) -> dict:
    design = _job_design_payload(job)
    text = cover_letter_text(design)
    stem = "_".join(part for part in (
        "Soumyadip_Sarkar",
        re.sub(r"[^A-Za-z0-9]+", "_", job.get("company") or "").strip("_"),
        re.sub(r"[^A-Za-z0-9]+", "_", job.get("title") or "").strip("_"),
    ) if part)
    return {
        "job_id": job["id"], "title": job.get("title"), "company": job.get("company"),
        "location": job.get("location"), "url": job.get("url"), "source": job.get("source"),
        "layout": design["layout_key"], "layout_label": design["template_label"],
        "family": design["family"], "family_label": design["family_label"],
        "text": text, "words": len(text.split()),
        "filename": f"{stem}_Cover_Letter",
        "knockout": design.get("knockout"),
        "readiness": design["analysis"].get("score"),
        "review": letter_problems(text),
        "requirements": [row["label"] for row in design["analysis"].get("requirements", [])
                         if row.get("status") == "matched"][:4],
    }


@app.get("/api/cover-letters")
def cover_letters(limit: int = Query(12, ge=1, le=30), location_group: str = "preferred"):
    """Every live posting's cover letter, ready to read before you download it."""
    jobs = factory_jobs(location_group=location_group, limit=limit)
    items = []
    for job in jobs:
        try:
            items.append(_cover_letter_for(job))
        except Exception as error:  # a thin record is reported, never faked
            items.append({"job_id": job["id"], "title": job.get("title"), "company": job.get("company"),
                          "error": str(error)[:160]})
    return {
        "items": items,
        "count": len(items),
        "note": ("Each letter is written from the same evidence as the resume and the posting's own "
                 "requirements. Nothing is copied between jobs: the family paragraph, the proof points and "
                 "the gap line all change with the posting."),
    }


@app.get("/api/cover-letters/{job_id}/text")
def cover_letter_text_file(job_id: int):
    """The plain-text version of one cover letter, for pasting into a portal field."""
    job = factory_job(job_id)
    design = _job_design_payload(job)
    text = cover_letter_text(design)
    stem = "_".join(part for part in (
        "Soumyadip_Sarkar",
        re.sub(r"[^A-Za-z0-9]+", "_", job.get("company") or "").strip("_"),
        re.sub(r"[^A-Za-z0-9]+", "_", job.get("title") or "").strip("_"),
    ) if part)
    return Response(
        content=text, media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{stem}_Cover_Letter.txt"',
                 "Cache-Control": "no-store"},
    )


@app.post("/api/cover-letters/bundle")
def cover_letter_bundle(payload: FactoryBundleRequest):
    """ZIP of cover letters (PDF + DOCX + TXT) for the selected or current live jobs."""
    if payload.job_ids:
        wanted = payload.job_ids[:payload.limit or len(payload.job_ids)]
        placeholders = ",".join("?" for _ in wanted)
        jobs = rows(f"""SELECT * FROM live_scraped_jobs WHERE id IN ({placeholders})
                        AND is_active=1 AND excluded_reason IS NULL""", tuple(wanted))
    else:
        jobs = factory_jobs(location_group=payload.location_group, role=payload.role, limit=payload.limit)
    if not jobs:
        raise HTTPException(404, "No live jobs matched that selection. Refresh the radar and try again.")
    buffer = io.BytesIO()
    index = ["job,company,layout,family,words,filename"]
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for job in jobs:
            try:
                result = build_job_files(job, formats=("pdf",), template="auto", cover_letter=True)
            except FactoryError as error:
                index.append(f'"{job.get("title","")}","{job.get("company","")}","","","","skipped: {error}"')
                continue
            for fmt, meta in (result.get("cover_letter") or {}).items():
                archive.writestr(meta["filename"], meta["content"])
            index.append(f'"{job.get("title","")}","{job.get("company","")}","{result["template"]}",'
                         f'"{result["family"]}","{len(result["cover_letter"]["txt"]["content"].decode().split())}",'
                         f'"{result["cover_letter"]["txt"]["filename"]}"')
        archive.writestr("cover-letters.csv", "\n".join(index))
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return StreamingResponse(
        io.BytesIO(buffer.getvalue()), media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="SAM_Cover_Letters_{stamp}_{len(jobs)}jobs.zip"',
                 "Cache-Control": "no-store"},
    )


# ---------------------------------------------------------------------------
# Interview arranging
# ---------------------------------------------------------------------------
def _interview_connection() -> sqlite3.Connection:
    con = connect()
    interview_engine.ensure_schema(con)
    return con


def _interview_job_context(job_id: int) -> tuple[dict, dict, dict]:
    job = factory_job(job_id)
    design = _job_design_payload(job)
    contact = {}
    con = connect()
    try:
        contact = outreach_engine.contact_for(con, job_id) or {}
    finally:
        con.close()
    return job, design, contact


@app.get("/api/interviews")
def interviews_list(limit: int = Query(60, ge=1, le=200)):
    con = _interview_connection()
    try:
        data = interview_engine.listing(con, limit=limit)
    finally:
        con.close()
    return data


@app.get("/api/interviews/slots")
def interviews_slots(count: int = Query(3, ge=1, le=9)):
    return {"slots": interview_engine.slots(count=count),
            "timezone": "Asia/Kolkata",
            "note": "Business-day slots at 10:30, 14:30 and 16:30 IST. Move them before you send."}


class InterviewCreateRequest(BaseModel):
    job_id: int | None = Field(default=None, ge=1)
    title: str = Field(default="", max_length=160)
    company: str = Field(default="", max_length=160)
    scheduled_for: str = Field(max_length=40)
    mode: str = Field(default="Video call", max_length=40)
    meeting_link: str = Field(default="", max_length=400)
    interviewer: str = Field(default="", max_length=160)
    recruiter_name: str = Field(default="", max_length=120)
    recruiter_email: str = Field(default="", max_length=200)
    status: str = Field(default="Proposed", max_length=20)
    notes: str = Field(default="", max_length=600)


@app.post("/api/interviews", status_code=201)
def interviews_create(payload: InterviewCreateRequest):
    data = payload.model_dump()
    if data.get("job_id"):
        job = one("SELECT * FROM live_scraped_jobs WHERE id=?", (data["job_id"],))
        if job:
            data["title"] = data["title"] or (job.get("title") or "")
            data["company"] = data["company"] or (job.get("company") or "")
    if not data.get("title"):
        raise HTTPException(422, "Give the interview a role title so it is recognisable later.")
    con = _interview_connection()
    try:
        record = interview_engine.create(con, **data)
        if data.get("job_id"):
            try:
                _mark_applied(con, one("SELECT * FROM live_scraped_jobs WHERE id=?", (data["job_id"],)) or {},
                              7)
            except Exception:
                pass
    finally:
        con.close()
    return record


class InterviewUpdateRequest(BaseModel):
    scheduled_for: str | None = Field(default=None, max_length=40)
    mode: str | None = Field(default=None, max_length=40)
    meeting_link: str | None = Field(default=None, max_length=400)
    interviewer: str | None = Field(default=None, max_length=160)
    status: str | None = Field(default=None, max_length=20)
    notes: str | None = Field(default=None, max_length=600)
    title: str | None = Field(default=None, max_length=160)
    company: str | None = Field(default=None, max_length=160)


@app.patch("/api/interviews/{interview_id}")
def interviews_update(interview_id: int, payload: InterviewUpdateRequest):
    con = _interview_connection()
    try:
        try:
            record = interview_engine.update(con, interview_id, **payload.model_dump(exclude_none=True))
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
    finally:
        con.close()
    if not record:
        raise HTTPException(404, "Interview not found")
    return record


@app.delete("/api/interviews/{interview_id}")
def interviews_delete(interview_id: int):
    con = _interview_connection()
    try:
        removed = interview_engine.delete(con, interview_id)
    finally:
        con.close()
    if not removed:
        raise HTTPException(404, "Interview not found")
    return {"deleted": True}


@app.get("/api/interviews/{interview_id}/ics")
def interviews_ics(interview_id: int):
    con = _interview_connection()
    try:
        record = interview_engine.get(con, interview_id)
    finally:
        con.close()
    if not record:
        raise HTTPException(404, "Interview not found")
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{record.get('company') or 'Interview'}_{record.get('title') or 'Round'}").strip("_.")
    return Response(
        content=interview_engine.ics(record), media_type="text/calendar",
        headers={"Content-Disposition": f'attachment; filename="{stem}.ics"', "Cache-Control": "no-store"},
    )


class ReplyParseRequest(BaseModel):
    text: str = Field(default="", max_length=8000)


@app.post("/api/interviews/parse-reply")
def interviews_parse_reply(payload: ReplyParseRequest):
    """Turn a pasted recruiter reply into concrete slots."""
    return interview_engine.parse_reply(payload.text)


class InterviewInviteRequest(BaseModel):
    interview_id: int | None = Field(default=None, ge=1)
    proposed: int = Field(default=3, ge=1, le=5)
    mode: str = Field(default="Video call", max_length=40)


@app.post("/api/jobs/{job_id}/interview-invite")
def interviews_invite(job_id: int, payload: InterviewInviteRequest):
    """Draft the confirmation/availability email for one posting."""
    job, design, contact = _interview_job_context(job_id)
    interview = None
    if payload.interview_id:
        con = _interview_connection()
        try:
            interview = interview_engine.get(con, payload.interview_id)
        finally:
            con.close()
    options = interview_engine.slots(count=payload.proposed)
    draft = interview_engine.reply_draft(job, design, contact, interview, options, payload.mode)
    draft["links"] = outreach_engine.compose_links(draft)
    draft["job"] = {"id": job["id"], "title": job.get("title"), "company": job.get("company")}
    draft["recruiter"] = contact
    draft["slots"] = options
    return draft



# ---------------------------------------------------------------------------
# AI desk: recruiter lead discovery, reply sync and the grounded assistant
# ---------------------------------------------------------------------------
def _desk_connection() -> sqlite3.Connection:
    con = connect()
    leads_engine.ensure_schema(con)
    mailbox_engine.ensure_schema(con)
    return con


@app.get("/api/leads")
def leads_list(status: str = "", limit: int = Query(60, ge=1, le=300)):
    con = _desk_connection()
    try:
        items = leads_engine.listing(con, status=status, limit=limit)
        counts = leads_engine.summary(con)
    finally:
        con.close()
    return {
        "items": items,
        "count": len(items),
        "counts": counts,
        "policy": ("Only addresses a posting or an employer page publishes are stored. Every lead keeps the "
                   "sentence and URL it came from, and one address is emailed once, ever."),
    }


class LeadDiscoverRequest(BaseModel):
    limit_jobs: int = Field(default=25, ge=1, le=80)
    fetch_pages: bool = True
    auto_approve: bool = True
    min_score: int = Field(default=60, ge=0, le=100)


@app.post("/api/leads/discover")
def leads_discover(payload: LeadDiscoverRequest):
    con = _desk_connection()
    try:
        result = leads_engine.run(con, limit_jobs=payload.limit_jobs, fetch_pages=payload.fetch_pages,
                                  auto_approve=payload.auto_approve, min_score=payload.min_score)
        result["counts"] = leads_engine.summary(con)
    finally:
        con.close()
    return result


class LeadDecisionRequest(BaseModel):
    approved: bool = True
    reason: str = Field(default="", max_length=300)


@app.post("/api/leads/{lead_id}")
def leads_decide(lead_id: int, payload: LeadDecisionRequest):
    con = _desk_connection()
    try:
        try:
            record = leads_engine.approve(con, lead_id, payload.approved, payload.reason)
        except ValueError as error:
            raise HTTPException(404, str(error)) from error
        counts = leads_engine.summary(con)
    finally:
        con.close()
    return {"lead": record, "counts": counts}


@app.get("/api/replies")
def replies_list(limit: int = Query(40, ge=1, le=200), category: str = "", needs_reply: bool = False):
    con = _desk_connection()
    try:
        items = mailbox_engine.listing(con, limit=limit, category=category, needs_reply=needs_reply)
        counts = mailbox_engine.summary(con)
        settings = mailbox_engine.settings()
    finally:
        con.close()
    return {
        "items": items,
        "count": len(items),
        "counts": counts,
        "settings": settings,
        "categories": mailbox_engine.CATEGORIES,
        "note": ("Mailbox sync is read-only: IMAP with BODY.PEEK, nothing is marked read, moved or deleted. "
                 "A reply pauses the follow-up for that posting."),
    }


class MailboxSyncRequest(BaseModel):
    days: int = Field(default=21, ge=1, le=60)


@app.post("/api/mailbox/sync")
def mailbox_sync(payload: MailboxSyncRequest):
    con = _desk_connection()
    try:
        result = mailbox_engine.sync(con, days=payload.days)
    finally:
        con.close()
    return result


@app.post("/api/replies/{reply_id}/handled")
def replies_handled(reply_id: int, handled: bool = True):
    con = _desk_connection()
    try:
        try:
            record = mailbox_engine.mark_handled(con, reply_id, handled)
        except ValueError as error:
            raise HTTPException(404, str(error)) from error
        counts = mailbox_engine.summary(con)
    finally:
        con.close()
    return {"reply": record, "counts": counts}


@app.post("/api/replies/{reply_id}/draft")
def replies_draft(reply_id: int):
    con = _desk_connection()
    try:
        row = con.execute("SELECT * FROM email_replies WHERE id=?", (reply_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Reply not found")
        job = one("SELECT * FROM live_scraped_jobs WHERE id=?", (row["job_id"],)) if row["job_id"] else None
        try:
            draft = mailbox_engine.reply_draft(con, reply_id, job=job)
        except ValueError as error:
            raise HTTPException(404, str(error)) from error
    finally:
        con.close()
    draft["job"] = {"id": (job or {}).get("id"), "title": (job or {}).get("title"),
                    "company": (job or {}).get("company")}
    return draft


class AssistantTurn(BaseModel):
    role: str = Field(default="user", max_length=20)
    text: str = Field(default="", max_length=4000)


class AssistantRequest(BaseModel):
    question: str = Field(default="", max_length=2000)
    use_llm: bool = True
    history: list[AssistantTurn] = Field(default_factory=list)


@app.post("/api/assistant")
def assistant_ask(payload: AssistantRequest):
    """Answer a question from your own records — never from thin air."""
    con = _desk_connection()
    try:
        result = assistant_engine.answer(con, payload.question, use_llm=payload.use_llm,
                                         history=[turn.model_dump() for turn in payload.history])
    finally:
        con.close()
    return result


@app.get("/api/assistant")
def assistant_status():
    con = _desk_connection()
    try:
        return assistant_engine.status(con)
    finally:
        con.close()


@app.post("/api/assistant/check")
def assistant_check(force: bool = True):
    """Live key check for the “Test key” button: one tiny call to the provider."""
    return assistant_engine.check_key(force=force)


@app.get("/api/desk")
def desk_summary():
    """One call for the AI desk tab: leads, replies, assistant state."""
    con = _desk_connection()
    try:
        return {
            "leads": {"counts": leads_engine.summary(con)},
            "replies": {"counts": mailbox_engine.summary(con), "settings": mailbox_engine.settings()},
            "assistant": assistant_engine.status(con),
        }
    finally:
        con.close()



# ---------------------------------------------------------------------------
# The daily loop over HTTP: external cron, manual "send now", diagnostics
# ---------------------------------------------------------------------------
class CronTickRequest(BaseModel):
    per_run: int = Field(default=4, ge=1, le=20)
    discover: bool = True
    mailbox: bool = True
    send: bool = True
    dry_run: bool = False
    force_window: bool = False


@app.post("/api/cron/tick")
def cron_tick(payload: CronTickRequest = CronTickRequest()):
    """One idempotent pass: discover published addresses, read replies, send a slice.

    Point a scheduler at this (GitHub Actions / Render cron / cron-job.org) with the
    X-App-Key header. Every pass is capped, so running it often is safe.
    """
    con = connect()
    try:
        leads_engine.ensure_schema(con)
        mailbox_engine.ensure_schema(con)
        outreach_auto.ensure_schema(con)
        result = outreach_auto.daily_tick(con, per_run=payload.per_run, discover=payload.discover,
                                          mailbox=payload.mailbox, send=payload.send,
                                          dry_run=payload.dry_run, force_window=payload.force_window,
                                          source="cron")
    finally:
        con.close()
    return result


@app.get("/api/outreach/diagnostics")
def outreach_diagnostics():
    """Why nothing was sent, what is queued, and the exact fix for each blocker."""
    con = connect()
    try:
        outreach_auto.ensure_schema(con)
        return outreach_auto.diagnostics(con)
    finally:
        con.close()


@app.post("/api/outreach/send-now")
def outreach_send_now(per_run: int = 4, dry_run: bool = False):
    """Send right now, ignoring the window but never the daily cap."""
    con = connect()
    try:
        outreach_auto.ensure_schema(con)
        return outreach_auto.daily_tick(con, per_run=per_run, send=True, dry_run=dry_run, force_window=True,
                                        discover=False, mailbox=True, source="manual")
    finally:
        con.close()


LEDGER_TABLES = ["outreach_emails", "recruiter_leads", "email_replies", "recruiter_contacts"]


@app.get("/api/state/export")
def state_export(tables: str = ""):
    """A JSON snapshot of the records worth keeping if the host has no persistent disk.

    ``?tables=outreach_emails,recruiter_leads`` exports just the send ledger, which is what
    stops the app emailing the same recruiter twice after a host restarts with a fresh disk.
    """
    con = connect()
    con.row_factory = sqlite3.Row
    try:
        leads_engine.ensure_schema(con)
        mailbox_engine.ensure_schema(con)
        outreach_auto.ensure_schema(con)
        requested = [name.strip() for name in (tables or "").split(",") if name.strip()]
        payload_tables = requested or ["live_scraped_jobs", "recruiter_contacts", "outreach_emails",
                                       "recruiter_leads", "email_replies", "interviews", "jobs",
                                       "follow_ups", "resume_artifacts"]
        payload = {"exported_at": datetime.now(timezone.utc).isoformat(),
                   "tables": {}}
        for table in payload_tables:
            try:
                payload["tables"][table] = [dict(row) for row in con.execute(f"SELECT * FROM {table}")]
            except sqlite3.Error:
                payload["tables"][table] = []
    finally:
        con.close()
    return payload


class StateImportRequest(BaseModel):
    tables: dict[str, list[dict]] = Field(default_factory=dict)
    replace: bool = False


@app.post("/api/state/import")
def state_import(payload: StateImportRequest):
    """Restore rows produced by /api/state/export (used after a host wipes the disk)."""
    allowed = {"live_scraped_jobs", "recruiter_contacts", "outreach_emails", "recruiter_leads",
               "email_replies", "interviews", "jobs", "follow_ups", "resume_artifacts"}
    con = connect()
    con.row_factory = sqlite3.Row
    restored: dict[str, int] = {}
    try:
        leads_engine.ensure_schema(con)
        mailbox_engine.ensure_schema(con)
        outreach_auto.ensure_schema(con)
        for table, rows in (payload.tables or {}).items():
            if table not in allowed or not rows:
                continue
            columns = [info["name"] for info in con.execute(f"PRAGMA table_info({table})")]
            written = 0
            for row in rows:
                keys = [key for key in row if key in columns]
                if not payload.replace:
                    # let the target database assign its own ids; a restored row must not
                    # overwrite a different posting that happens to reuse the id
                    keys = [key for key in keys if key != "id"]
                if "job_id" in keys and row.get("job_id") is not None:
                    exists = con.execute("SELECT 1 FROM live_scraped_jobs WHERE id=?", (row["job_id"],)).fetchone()
                    if not exists:
                        keys = [key for key in keys if key != "job_id"]
                if not keys:
                    continue
                verb = "INSERT OR REPLACE" if payload.replace else "INSERT OR IGNORE"
                try:
                    cursor = con.execute(f"{verb} INTO {table}({','.join(keys)}) VALUES({','.join('?' * len(keys))})",
                                         tuple(row[key] for key in keys))
                    written += max(0, cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0)
                except sqlite3.Error:
                    continue
            restored[table] = written
        con.commit()
    finally:
        con.close()
    return {"restored": restored, "message": "State restored; the send log now blocks duplicate addresses."}


@app.get("/api/self-check")
def self_check():
    """Run every panel's data path against this deployment and report pass / warn / fail."""
    import selfcheck

    con = connect()
    try:
        return selfcheck.run(con)
    finally:
        con.close()


@app.get("/api/insights/funnel")
def insight_funnel():
    con = connect()
    try:
        return insights.funnel(con)
    finally:
        con.close()


@app.get("/api/insights/gaps")
def insight_gaps(days: int = Query(14, ge=1, le=90), minimum: int = Query(2, ge=1, le=10)):
    con = connect()
    try:
        return insights.gap_aggregate(con, days=days, minimum=minimum)[0]
    finally:
        con.close()


@app.get("/api/insights/reposts")
def insight_reposts(days: int = Query(30, ge=1, le=120)):
    con = connect()
    try:
        items = insights.repost_scan(con, days=days)
    finally:
        con.close()
    return {"items": items, "count": len(items)}


@app.get("/api/resume/factory/job/{job_id}/interview-prep")
def factory_interview_prep(job_id: int):
    job = factory_job(job_id)
    jd_text, _thin = job_jd_text(job)
    analysis = analyze_job(job.get("title") or "Data Analyst", job.get("company") or "", jd_text)
    return insights.interview_prep(job, analysis)


@app.get("/api/resume/factory/job/{job_id}/referral-note")
def factory_referral_note(job_id: int):
    job = factory_job(job_id)
    jd_text, _thin = job_jd_text(job)
    analysis = analyze_job(job.get("title") or "Data Analyst", job.get("company") or "", jd_text)
    return insights.referral_note(job, analysis)


@app.get("/api/export/jobs.csv")
def export_jobs():
    data = rows("SELECT title,company,location,portal,status,url,listing_type,verified,posted_at,updated_at,notes FROM jobs ORDER BY updated_at DESC")
    output=io.StringIO(); writer=csv.DictWriter(output, fieldnames=list(data[0].keys()) if data else ["title"]); writer.writeheader(); writer.writerows(data)
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv", headers={"Content-Disposition":"attachment; filename=sam-career-pipeline.csv"})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host="0.0.0.0", port=8000, reload=False)
