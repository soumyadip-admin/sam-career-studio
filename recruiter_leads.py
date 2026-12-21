"""Recruiter lead discovery — published addresses only.

Policy, chosen deliberately:

* An address is stored **only** if a page publishes it: the job description
  itself ("send your CV to careers@…") or the employer's own career/contact page
  linked from that description.
* Every lead keeps the URL and the sentence it came from, so any send can be
  defended later.
* No pattern guessing (`careers@guessed-domain.com`) — bounced guesses damage the
  sending domain and are not worth the volume.
* One address is emailed once, ever, no matter how many postings mention it.

`run()` is the daily discovery pass; the API and the scheduler both call it.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import httpx

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
NOISE_DOMAINS = (
    "example.com", "example.org", "sentry.io", "wixpress.com", "googlemail.com",
    "noreply", "no-reply", "donotreply", "notifications", "support@", "privacy@",
)
NON_HIRING_LOCAL = {
    "support", "noreply", "no-reply", "donotreply", "privacy", "legal", "abuse", "postmaster",
    "webmaster", "billing", "sales", "info",
}
HIRING_HINTS = ("career", "careers", "job", "jobs", "hr", "hiring", "talent", "recruit", "people",
                "resume", "cv", "apply")
CAREER_LINK_RE = re.compile(r"(careers?|jobs?|hiring|contact|work-with-us|apply)", re.IGNORECASE)
SEND_CUE_RE = re.compile(
    r"(send|email|mail|share|forward|drop|reach)\s+(?:your\s+)?(?:cv|resume|profile|details|application)"
    r"|(?:cv|resume|profile)\s+(?:to|at)\s", re.IGNORECASE)

SCHEMA = """
CREATE TABLE IF NOT EXISTS recruiter_leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    domain TEXT,
    company TEXT,
    job_id INTEGER,
    source_kind TEXT,
    source_url TEXT,
    evidence TEXT,
    kind TEXT,
    score INTEGER DEFAULT 0,
    status TEXT DEFAULT 'new',
    reason TEXT,
    discovered_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_leads_status ON recruiter_leads(status);
CREATE INDEX IF NOT EXISTS idx_leads_job ON recruiter_leads(job_id);
CREATE TABLE IF NOT EXISTS lead_jobs (
    lead_id INTEGER,
    job_id INTEGER,
    source_url TEXT,
    evidence TEXT,
    discovered_at TEXT,
    PRIMARY KEY (lead_id, job_id)
);
CREATE TABLE IF NOT EXISTS lead_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_on TEXT,
    started_at TEXT,
    finished_at TEXT,
    jobs_scanned INTEGER DEFAULT 0,
    pages_fetched INTEGER DEFAULT 0,
    leads_new INTEGER DEFAULT 0,
    skipped INTEGER DEFAULT 0,
    report TEXT
);
"""


def ensure_schema(con: sqlite3.Connection) -> None:
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    con.commit()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _local_part(address: str) -> str:
    return address.split("@", 1)[0].lower()


def classify(address: str) -> tuple[str, int]:
    """Return (kind, score 0-100). Score is a review aid, not a promise."""
    local = _local_part(address)
    domain = address.split("@", 1)[-1].lower()
    score = 40
    if any(local.startswith(hint) or hint in local for hint in HIRING_HINTS):
        score += 35
    if local in {"careers", "hr", "jobs", "talent", "recruitment", "hiring", "apply"}:
        score += 15
    if any(part in domain for part in ("naukri", "linkedin", "indeed", "shine", "instahyre")):
        score -= 10
    if any(token in domain for token in (".edu", ".gov", ".ac.")):
        score += 5
    local_only = local.replace(".", "").replace("_", "").replace("-", "")
    kind = "hiring mailbox" if local_only in {
        "careers", "career", "hr", "jobs", "job", "talent", "recruitment", "hiring", "apply",
        "resume", "cv", "people", "recruiting"} else "named contact"
    return kind, max(0, min(100, score))


def is_noise(address: str) -> bool:
    lowered = address.lower()
    if any(noise in lowered for noise in NOISE_DOMAINS):
        return True
    local = _local_part(lowered)
    if not local or "@" not in lowered:
        return True
    if local in NON_HIRING_LOCAL:
        return True
    if lowered.endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")):
        return True
    domain = lowered.split("@", 1)[-1]
    return "." not in domain or len(domain.split(".")[-1]) < 2


def evidence_sentence(text: str, address: str, window: int = 180) -> str:
    index = text.lower().find(address.lower())
    if index < 0:
        return ""
    start = max(0, index - window)
    end = min(len(text), index + len(address) + window)
    chunk = re.sub(r"\s+", " ", text[start:end]).strip()
    sentences = re.split(r"(?<=[.!?])\s+", chunk)
    best = next((sentence for sentence in sentences if address.lower() in sentence.lower()), chunk)
    return best.strip()[:300]


def extract_from_text(text: str, *, company: str = "", source_url: str = "",
                      source_kind: str = "job_description") -> list[dict]:
    """Every publishable address in a block of text, with its evidence."""
    if not text:
        return []
    leads: dict[str, dict] = {}
    for match in EMAIL_RE.finditer(text):
        address = match.group(0).strip(".,;:()<>[]").lower()
        if is_noise(address) or address in leads:
            continue
        evidence = evidence_sentence(text, address)
        kind, score = classify(address)
        # A "send your CV to …" sentence is the strongest possible evidence.
        if SEND_CUE_RE.search(evidence):
            score = min(100, score + 15)
        # An address in a bullet list with no hiring context is still a lead, just a weaker one.
        if kind == "named contact" and not any(hint in evidence.lower() for hint in HIRING_HINTS):
            score = max(0, score - 15)
        leads[address] = {
            "email": address,
            "domain": address.split("@", 1)[-1],
            "company": company,
            "kind": kind,
            "score": score,
            "evidence": evidence,
            "source_url": source_url,
            "source_kind": source_kind,
        }
    return sorted(leads.values(), key=lambda lead: -lead["score"])


AGGREGATOR_DOMAINS = ("linkedin.com", "naukri.com", "indeed.", "glassdoor.", "monster.com", "timesjobs.",
                      "foundit.in", "shine.com", "wellfound.com", "instahyre.com", "cutshort.io", "hirist.")


def career_pages(text: str, base_url: str) -> list[str]:
    """Career/contact links referenced by the job description."""
    if not text or not base_url:
        return []
    candidates: list[str] = []
    for match in re.finditer(r"""https?://[^\s"'<>)]+""", text):
        url = match.group(0).rstrip(".,);")
        if CAREER_LINK_RE.search(url):
            candidates.append(url)
    if not candidates:
        for match in re.finditer(r"""(?:href=["'])([^"']+)["']""", text):
            href = match.group(1)
            if CAREER_LINK_RE.search(href):
                candidates.append(urljoin(base_url, href))
    output = []
    seen = set()
    for url in candidates:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or parsed.netloc in seen:
            continue
        if any(aggregator in parsed.netloc.lower() for aggregator in AGGREGATOR_DOMAINS):
            continue
        seen.add(parsed.netloc)
        output.append(url)
    return output[:2]


def fetch_page(url: str, timeout: float = 8.0) -> str:
    """Best-effort page fetch. A blocked or slow page is a skip, never an error."""
    try:
        response = httpx.get(url, timeout=timeout, follow_redirects=True,
                             headers={"User-Agent": "Mozilla/5.0 (compatible; SamCareerStudio/1.0)"})
        if response.status_code >= 400:
            return ""
        return response.text[:400_000]
    except Exception:
        return ""


def store(con: sqlite3.Connection, lead: dict, job_id: int | None) -> tuple[bool, str]:
    """Upsert one lead. Returns (is_new, status)."""
    ensure_schema(con)
    stamp = _now()
    existing = con.execute("SELECT id,status FROM recruiter_leads WHERE email=?", (lead["email"],)).fetchone()
    if existing:
        lead_id = int(existing["id"])
        con.execute("""UPDATE recruiter_leads SET company=COALESCE(NULLIF(company,''),?), score=MAX(score,?),
                       updated_at=? WHERE id=?""",
                    (lead.get("company") or "", lead["score"], stamp, lead_id))
        new = False
        status = existing["status"]
    else:
        cursor = con.execute("""INSERT INTO recruiter_leads(email,domain,company,job_id,source_kind,source_url,
                                 evidence,kind,score,status,reason,discovered_at,updated_at)
                                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                             (lead["email"], lead["domain"], lead.get("company") or "", job_id,
                              lead.get("source_kind") or "job_description", lead.get("source_url") or "",
                              lead.get("evidence") or "", lead.get("kind") or "", lead["score"],
                              "new", "", stamp, stamp))
        lead_id = int(cursor.lastrowid)
        new = True
        status = "new"
    if job_id:
        con.execute("""INSERT INTO lead_jobs(lead_id,job_id,source_url,evidence,discovered_at)
                       VALUES(?,?,?,?,?) ON CONFLICT(lead_id,job_id) DO UPDATE SET
                       evidence=COALESCE(NULLIF(excluded.evidence,''),lead_jobs.evidence)""",
                    (lead_id, job_id, lead.get("source_url") or "", lead.get("evidence") or "", stamp))
    con.commit()
    return new, status


def approve(con: sqlite3.Connection, lead_id: int, approve_flag: bool = True, reason: str = "") -> dict:
    ensure_schema(con)
    status = "approved" if approve_flag else "rejected"
    con.execute("UPDATE recruiter_leads SET status=?, reason=?, updated_at=? WHERE id=?",
                (status, reason, _now(), lead_id))
    con.commit()
    row = con.execute("SELECT * FROM recruiter_leads WHERE id=?", (lead_id,)).fetchone()
    if not row:
        raise ValueError("Lead not found")
    if approve_flag:
        attach_to_job(con, dict(row))
    return dict(row)


def attach_to_job(con: sqlite3.Connection, lead: dict) -> None:
    """Approved lead becomes the posting's recruiter contact, so the batch picks it up."""
    import outreach as outreach_engine

    job_id = lead.get("job_id")
    if not job_id:
        return
    existing = outreach_engine.contact_for(con, job_id) or {}
    if existing.get("email"):
        return  # a human-saved address always wins
    outreach_engine.save_contact(con, job_id, name=lead.get("company") or "Hiring team",
                                 email=lead["email"], role=lead.get("kind") or "Recruiter",
                                 notes=f"Discovered from {lead.get('source_kind')} — {lead.get('source_url')}")


def listing(con: sqlite3.Connection, status: str = "", limit: int = 60) -> list[dict]:
    ensure_schema(con)
    where, params = "", []
    if status:
        where = "WHERE status=?"
        params.append(status)
    rows = con.execute(f"""SELECT l.*, j.title AS job_title, j.company AS job_company, j.url AS job_url,
                                  j.match_score AS job_score
                           FROM recruiter_leads l LEFT JOIN live_scraped_jobs j ON j.id = l.job_id
                           {where} ORDER BY l.score DESC, l.discovered_at DESC LIMIT ?""",
                       (*params, limit)).fetchall()
    output = []
    for row in rows:
        item = dict(row)
        item["attached"] = bool(item.get("job_id"))
        output.append(item)
    return output


def summary(con: sqlite3.Connection) -> dict:
    ensure_schema(con)
    row = con.execute("""SELECT COUNT(*) AS total,
                                SUM(CASE WHEN status='approved' THEN 1 ELSE 0 END) AS approved,
                                SUM(CASE WHEN status='new' THEN 1 ELSE 0 END) AS pending,
                                SUM(CASE WHEN status='rejected' THEN 1 ELSE 0 END) AS rejected
                         FROM recruiter_leads""").fetchone()
    counts = {key: int(value or 0) for key, value in dict(row).items()}
    counts["emailed"] = int(con.execute(
        """SELECT COUNT(DISTINCT to_email) FROM outreach_emails WHERE status='sent'""").fetchone()[0] or 0)
    counts["last_run"] = None
    run = con.execute("SELECT * FROM lead_runs ORDER BY id DESC LIMIT 1").fetchone()
    if run:
        counts["last_run"] = dict(run)
    return counts


def run(con: sqlite3.Connection, limit_jobs: int = 40, fetch_pages: bool = True,
        auto_approve: bool = True, min_score: int = 60) -> dict:
    """Scan current postings for published addresses, store and (optionally) approve them."""
    ensure_schema(con)
    started = _now()
    jobs = [dict(row) for row in con.execute(
        """SELECT * FROM live_scraped_jobs WHERE is_active=1 AND excluded_reason IS NULL
           ORDER BY COALESCE(match_score,0) DESC LIMIT ?""", (limit_jobs,)).fetchall()]
    entries: list[dict] = []
    new_count = fetched = skipped = 0
    for job in jobs:
        description = job.get("description") or ""
        found = extract_from_text(description, company=job.get("company") or "",
                                  source_url=job.get("url") or "", source_kind="job_description")
        if fetch_pages:
            for page in career_pages(description, job.get("url") or ""):
                html = fetch_page(page)
                if not html:
                    skipped += 1
                    continue
                fetched += 1
                found += extract_from_text(html, company=job.get("company") or "",
                                           source_url=page, source_kind="career_page")
        merged: dict[str, dict] = {}
        for lead in found:
            merged.setdefault(lead["email"], lead)
        if not merged:
            skipped += 1
            entries.append({"job_id": job["id"], "title": job.get("title"), "status": "no_address_found"})
            continue
        for lead in merged.values():
            is_new, status = store(con, lead, job["id"])
            if is_new:
                new_count += 1
            approve_now = auto_approve and lead["score"] >= min_score and status == "new"
            if approve_now:
                row = con.execute("SELECT * FROM recruiter_leads WHERE email=?", (lead["email"],)).fetchone()
                approve(con, int(row["id"]), True, "auto-approved: published hiring address")
                status = "approved"
            entries.append({"job_id": job["id"], "title": job.get("title"), "email": lead["email"],
                            "score": lead["score"], "kind": lead["kind"], "status": status,
                            "source": lead.get("source_kind")})
    finished = _now()
    result = {
        "ran": True,
        "started_at": started,
        "finished_at": finished,
        "jobs_scanned": len(jobs),
        "pages_fetched": fetched,
        "leads_new": new_count,
        "skipped": skipped,
        "entries": entries,
        "message": (f"Scanned {len(jobs)} postings · {new_count} new lead(s) · "
                    f"{fetched} career page(s) fetched · {skipped} posting(s) had no published address."),
    }
    con.execute("""INSERT INTO lead_runs(run_on,started_at,finished_at,jobs_scanned,pages_fetched,
                   leads_new,skipped,report) VALUES(?,?,?,?,?,?,?,?)""",
                (_now()[:10], started, finished, len(jobs), fetched, new_count, skipped,
                 __import__("json").dumps(entries[:80])))
    con.commit()
    return result
