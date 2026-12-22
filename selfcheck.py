"""Background check: run every panel's data path against the live database and report.

The UI shows "Loading…" while a panel waits. When a panel never fills, the useful question is
*which* path broke, not that something broke. This module answers it in one request: each check
calls the same function the endpoint calls, times it, and reports PASS / WARN / FAIL with the
real error text.

Rules kept here:
* every check is read-only (nothing is sent, written or deleted),
* a missing optional thing (no Gemini key, no SMTP password) is a WARN with the fix, never a FAIL,
* failures carry the exception message so the fix starts from evidence.
"""
from __future__ import annotations

import sqlite3
import time
import traceback

REQUIRED_TABLES = (
    "jobs", "live_scraped_jobs", "recruiter_contacts", "recruiter_leads",
    "outreach_emails", "email_replies", "resume_artifacts", "settings",
)


def _timed(name: str, group: str, work, *, optional: bool = False, fix: str = "") -> dict:
    started = time.perf_counter()
    try:
        detail = work()
        elapsed = round((time.perf_counter() - started) * 1000)
        status = "PASS"
        if isinstance(detail, tuple):  # (status, text)
            status, detail = detail
        return {"name": name, "group": group, "status": status, "detail": str(detail)[:300],
                "ms": elapsed, "fix": "" if status == "PASS" else fix}
    except Exception as error:  # a check never takes the report down with it
        elapsed = round((time.perf_counter() - started) * 1000)
        return {"name": name, "group": group, "status": "WARN" if optional else "FAIL",
                "detail": f"{type(error).__name__}: {error}"[:300], "ms": elapsed, "fix": fix,
                "trace": traceback.format_exc(limit=3)[-600:]}


def run(con: sqlite3.Connection) -> dict:
    """Every check, in the order a panel loads. Fast enough to call on demand."""
    from assistant import llm_available, model_for
    from outreach_automation import diagnostics as outreach_diagnostics
    from resume_insights import funnel, gap_aggregate, repost_scan
    from resume_render import cover_letter_body, letter_problems

    import server  # imported lazily: server imports this module

    def live_jobs(limit: int = 2) -> list[dict]:
        return server.factory_jobs(location_group="preferred", limit=limit)

    checks: list[dict] = []

    # ---- storage -----------------------------------------------------------
    def database():
        row = con.execute("SELECT 1 AS ok").fetchone()
        size = con.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0]
        assert row and row[0] == 1
        return f"SQLite answered; {size} objects in the schema"

    def tables():
        present = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = [name for name in REQUIRED_TABLES if name not in present]
        if missing:
            raise RuntimeError(f"missing tables: {', '.join(missing)}")
        return f"all {len(REQUIRED_TABLES)} required tables present"

    def jobs_present():
        live = con.execute("SELECT COUNT(*) FROM live_scraped_jobs").fetchone()[0]
        active = con.execute(
            "SELECT COUNT(*) FROM live_scraped_jobs WHERE is_active=1 AND excluded_reason IS NULL"
        ).fetchone()[0]
        if not live:
            return ("WARN", "no postings collected yet — refresh the radar")
        return f"{live} postings stored, {active} active"

    checks.append(_timed("database answers", "storage", database,
                         fix="The database file is unreadable. Re-deploy; the app rebuilds it on boot."))
    checks.append(_timed("schema has every table the panels use", "storage", tables,
                         fix="Run `python init_db.py` against this deployment's DATABASE_PATH."))
    checks.append(_timed("postings collected", "storage", jobs_present,
                         fix="Press Refresh radar on the dashboard."))

    # ---- discovery state ---------------------------------------------------
    def discovery():
        def setting(key, default="0"):
            row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return row[0] if row else default
        scanned, found = setting("leads_last_scanned"), setting("leads_last_found")
        at = setting("leads_last_run", "never")
        if at == "never":
            return ("WARN", "discovery has not run on this deployment yet")
        if int(found) == 0:
            return ("WARN", f"last discovery read {scanned} posting(s), 0 published an address — that is why the queue is empty")
        return f"last discovery read {scanned} posting(s) and found {found} published address(es)"

    checks.append(_timed("address discovery", "outreach", discovery,
                         fix="Run 'Find addresses' on the desk, or wait for the hourly pass."))

    # ---- the four insight panels ------------------------------------------
    def funnel_check():
        data = funnel(con)
        return f"{data['pipeline_total']} pipeline row(s), {data['applied']} applied, interview rate {data['interview_rate']}"

    def gaps_check():
        data = gap_aggregate(con, days=14, minimum=2)[0]
        return f"{data['scanned_jobs']} posting(s) analysed, {len(data['gaps'])} repeated gap(s)"

    def reposts_check():
        items = repost_scan(con, days=30)
        return f"{len(items)} duplicate title+company group(s)"

    def stack_check():
        stack_connection = server._stack_connection()
        try:
            items = server.stack_store.listing(stack_connection, limit=5)
        finally:
            stack_connection.close()
        return f"{len(items)} stored resume artifact(s)"

    checks.append(_timed("panel: application funnel", "insights", funnel_check,
                         fix="This is the /api/insights/funnel path; the trace names the failing field."))
    checks.append(_timed("panel: gaps across live JDs", "insights", gaps_check,
                         fix="A single malformed posting used to break this panel; the trace names it."))
    checks.append(_timed("panel: repost / ghost check", "insights", reposts_check,
                         fix="Check the live_scraped_jobs rows for a null title or company."))
    checks.append(_timed("panel: resume stack", "insights", stack_check,
                         fix="Check that resume_artifacts exists and is readable."))

    # ---- cover letters -----------------------------------------------------
    def letters():
        jobs = live_jobs(2)
        if not jobs:
            return ("WARN", "no live posting to write a letter for")

        problems: list[str] = []
        sample = ""
        for job in jobs:
            payload = server._job_design_payload(job)
            body = cover_letter_body(payload)
            text = " ".join(body)
            sample = sample or (job.get("company") or "employer")
            problems += [f"{sample}: {problem}" for problem in letter_problems(text)]
        if problems:
            return ("WARN", "; ".join(problems[:3]))
        return f"{len(jobs)} letter(s) written from the posting's own requirements, no clichés, each under 300 words"

    def letters_differ():
        """Two *different* postings must not produce the same letter."""
        import difflib

        from resume_factory import job_jd_text

        jobs = live_jobs(12)
        if len(jobs) < 2:
            return ("WARN", "need two live postings to compare letters")
        # Compare the most dissimilar pair the radar holds, so near-duplicate postings
        # cannot make the check pass or fail by accident.
        best_pair, best_distance = None, 0.0
        for first in range(len(jobs)):
            for second in range(first + 1, len(jobs)):
                left = (job_jd_text(jobs[first])[0] + str(jobs[first].get("title")))[:1200]
                right = (job_jd_text(jobs[second])[0] + str(jobs[second].get("title")))[:1200]
                distance = 1 - difflib.SequenceMatcher(None, left.lower(), right.lower()).ratio()
                if distance > best_distance:
                    best_pair, best_distance = (first, second), distance
        if not best_pair:
            return ("WARN", "every live posting reads the same, so there is nothing to compare")
        first, second = best_pair
        left_letter = " ".join(cover_letter_body(server._job_design_payload(jobs[first])))
        right_letter = " ".join(cover_letter_body(server._job_design_payload(jobs[second])))
        similarity = difflib.SequenceMatcher(None, left_letter.lower(), right_letter.lower()).ratio()
        share = round(100 * similarity)
        pair = f"{jobs[first].get('title')} vs {jobs[second].get('title')}"
        if best_distance < 0.15:
            return ("WARN", f"the live postings are near-duplicates ({pair}), so similar letters are expected")
        if share > 85:
            return ("FAIL", f"{pair}: the two letters are {share}% identical despite different postings")
        return f"{pair}: letters only {share}% alike — each one follows its own posting"

    checks.append(_timed("panel: cover letters", "letters", letters,
                         fix="The first failing posting is named in the detail above."))
    checks.append(_timed("letters are specific, not copies", "letters", letters_differ,
                         fix="Rebuild the letter from the posting's requirements (resume_render.cover_letter_body)."))

    # ---- outreach / sending ------------------------------------------------
    def outreach():
        data = outreach_diagnostics(con)
        state = "ready to send" if data.get("ready") else "not able to send yet"
        blockers = ", ".join(item["code"] for item in data.get("blockers", [])) or "none"
        return ("PASS" if data.get("ready") else "WARN",
                f"{state}; sent {data.get('sent_today')}/{data.get('cap')} today; "
                f"last pass {data.get('last_tick_source') or 'never'}; blockers: {blockers}")

    def automation():
        row = con.execute("SELECT value FROM settings WHERE key='auto_enabled'").fetchone()
        enabled = bool(row and row[0] not in {"0", "", "false", "False"})
        queue = con.execute("SELECT COUNT(*) FROM recruiter_contacts").fetchone()[0]
        leads = con.execute(
            "SELECT COUNT(*) FROM recruiter_leads WHERE status IN ('new', 'approved')"
        ).fetchone()[0]
        return (f"automation {'on' if enabled else 'off'}, {queue} contact(s) on file, "
                f"{leads} discovered address(es) waiting")

    checks.append(_timed("sending pipeline", "outreach", outreach,
                         fix="Set SMTP_USER and SMTP_PASSWORD in Render → Environment, then redeploy."))
    checks.append(_timed("automation switch and queue", "outreach", automation,
                         fix="Turn automation on in the DAILY SENDING panel."))

    # ---- assistant ---------------------------------------------------------
    def assistant_check():
        provider, key = llm_available()
        if not key:
            return ("WARN", "no Gemini/OpenAI key on this deployment — the built-in desk answers instead")
        return f"{provider} key present, model {model_for(provider)}"

    checks.append(_timed("AI desk configuration", "assistant", assistant_check,
                         fix="Paste GEMINI_API_KEY in Render → Environment and redeploy."))

    # ---- summary -----------------------------------------------------------
    failed = [check for check in checks if check["status"] == "FAIL"]
    warned = [check for check in checks if check["status"] == "WARN"]
    return {
        "run_at": _now_iso(),
        "checks": checks,
        "passed": sum(1 for check in checks if check["status"] == "PASS"),
        "warned": len(warned),
        "failed": len(failed),
        "total": len(checks),
        "verdict": ("healthy" if not failed and not warned else
                    f"{len(failed)} failure(s), {len(warned)} warning(s)" if failed else
                    f"working, with {len(warned)} warning(s)"),
        "note": ("Read-only: no email is sent and no row is changed by this check. "
                 "A warning is something that needs your action, not a crash."),
    }


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()
