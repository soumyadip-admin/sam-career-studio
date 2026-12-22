"""Daily outreach automation: a capped, deduplicated queue of recruiter emails.

The point of this module is to make "send 20 a day" safe to run unattended:

* only postings that have a **recruiter address the user typed** are ever used —
  the app never guesses or harvests an address;
* one email per posting, ever (a resend needs a manual press);
* a hard daily cap (default 20) enforced from the send log, not from memory;
* a sending window (default 09:30–19:00 IST) and a randomised gap between sends;
* BLOCKED knockout gates are skipped with the reason recorded, and thin JDs are
  skipped too — a generic email is worse than no email;
* every run writes a report row, and a run never happens twice in a day.

`run()` is the only place that sends. It is called by the manual button, by the
API, or by the background scheduler in `start_scheduler()`.
"""

from __future__ import annotations

import json
import os
import random
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import outreach as outreach_engine
from resume_factory import FactoryError, build_job_files, job_jd_text, knockout_check, knockout_summary
from resume_engine import analyze_job

DAILY_CAP = 20
WINDOW_START = "09:30"
WINDOW_END = "19:00"
MIN_GAP_SECONDS = 75
MAX_GAP_SECONDS = 240

SCHEMA = """
CREATE TABLE IF NOT EXISTS outreach_automation (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS outreach_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_on TEXT,
    reason TEXT,
    started_at TEXT,
    finished_at TEXT,
    attempted INTEGER DEFAULT 0,
    sent INTEGER DEFAULT 0,
    skipped INTEGER DEFAULT 0,
    failed INTEGER DEFAULT 0,
    report TEXT
);
CREATE INDEX IF NOT EXISTS idx_outreach_runs_day ON outreach_runs(run_on);
"""

DEFAULT_SETTINGS = {
    "auto_enabled": "1",
    "daily_cap": str(DAILY_CAP),
    "window_start": WINDOW_START,
    "window_end": WINDOW_END,
    "gap_seconds": "120",
    "min_score": "55",
    "skip_blocked": "1",
    "skip_thin": "1",
}


def ensure_schema(con: sqlite3.Connection) -> None:
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    con.commit()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ist(moment: datetime | None = None) -> datetime:
    return (moment or _now()).astimezone(timezone(timedelta(hours=5, minutes=30)))


def settings(con: sqlite3.Connection) -> dict:
    ensure_schema(con)
    stored = {row["key"]: row["value"] for row in con.execute("SELECT key,value FROM outreach_automation")}
    merged = {**DEFAULT_SETTINGS, **stored}
    return {
        "auto_enabled": merged["auto_enabled"] == "1",
        "daily_cap": int(merged["daily_cap"] or DAILY_CAP),
        "window_start": merged["window_start"],
        "window_end": merged["window_end"],
        "gap_seconds": int(merged["gap_seconds"] or 0),
        "min_score": int(merged["min_score"] or 0),
        "skip_blocked": merged["skip_blocked"] == "1",
        "skip_thin": merged["skip_thin"] == "1",
    }


def save_settings(con: sqlite3.Connection, **updates) -> dict:
    ensure_schema(con)
    allowed = set(DEFAULT_SETTINGS)
    for key, value in updates.items():
        if key not in allowed or value is None:
            continue
        if isinstance(value, bool):
            value = "1" if value else "0"
        con.execute("""INSERT INTO outreach_automation(key,value) VALUES(?,?)
                       ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                    (key, str(value)))
    con.commit()
    return settings(con)


def sent_today(con: sqlite3.Connection) -> int:
    outreach_engine.ensure_schema(con)
    day = _ist().date().isoformat()
    row = con.execute("""SELECT COUNT(*) FROM outreach_emails
                         WHERE status='sent' AND substr(COALESCE(sent_at, created_at), 1, 10)=?""",
                      (day,)).fetchone()
    return int(row[0] or 0)


def already_emailed(con: sqlite3.Connection) -> set[int]:
    outreach_engine.ensure_schema(con)
    return {int(row[0]) for row in con.execute(
        "SELECT DISTINCT job_id FROM outreach_emails WHERE status='sent' AND job_id IS NOT NULL")}


def emailed_addresses(con: sqlite3.Connection) -> set[str]:
    """One address is contacted once, even if several postings publish it."""
    outreach_engine.ensure_schema(con)
    return {str(row[0]).lower() for row in con.execute(
        "SELECT DISTINCT to_email FROM outreach_emails WHERE status='sent' AND COALESCE(to_email,'') <> ''")}


def candidates(con: sqlite3.Connection, limit: int = 20, min_score: int = 0) -> list[dict]:
    """Live postings with a saved recruiter address, deduplicated and ranked."""
    con.row_factory = sqlite3.Row
    done = already_emailed(con)
    contacted = emailed_addresses(con)
    rows = con.execute("""
        SELECT j.*, c.name AS recruiter_name, c.email AS recruiter_email, c.role AS recruiter_role
        FROM live_scraped_jobs j
        JOIN recruiter_contacts c ON c.job_id = j.id
        WHERE j.is_active=1 AND j.excluded_reason IS NULL
          AND TRIM(COALESCE(c.email,'')) <> ''
        ORDER BY COALESCE(j.match_score,0) DESC,
                 COALESCE(j.posted_at, j.source_observed_at, j.last_seen_at) DESC
        LIMIT ?""", (max(limit * 4, 40),)).fetchall()
    queue = []
    for row in rows:
        job = dict(row)
        if job["id"] in done:
            continue
        if int(job.get("match_score") or 0) < min_score:
            continue
        if (job.get("recruiter_email") or "").lower() in contacted:
            continue
        queue.append(job)
        if len(queue) >= limit:
            break
    return queue


def in_window(config: dict, moment: datetime | None = None) -> bool:
    local = _ist(moment)
    try:
        start = datetime.strptime(config["window_start"], "%H:%M").time()
        end = datetime.strptime(config["window_end"], "%H:%M").time()
    except ValueError:
        return True
    return start <= local.time() <= end


def ran_today(con: sqlite3.Connection, reason: str = "daily") -> bool:
    ensure_schema(con)
    day = _ist().date().isoformat()
    row = con.execute("SELECT COUNT(*) FROM outreach_runs WHERE run_on=? AND reason=?",
                      (day, reason)).fetchone()
    return bool(row[0])


def report(con: sqlite3.Connection, limit: int = 14) -> list[dict]:
    ensure_schema(con)
    rows = con.execute("""SELECT * FROM outreach_runs ORDER BY id DESC LIMIT ?""", (limit,)).fetchall()
    output = []
    for row in rows:
        item = dict(row)
        try:
            item["report"] = json.loads(item.get("report") or "{}")
        except json.JSONDecodeError:
            item["report"] = {}
        output.append(item)
    return output


def run(con: sqlite3.Connection, reason: str = "manual", dry_run: bool = False,
        limit: int | None = None, settings_override: dict | None = None,
        max_sends: int | None = None) -> dict:
    """Send today's batch. Returns a report; never raises for a single bad posting."""
    config = {**settings(con), **(settings_override or {})}
    cap = int(limit or config["daily_cap"])
    already = sent_today(con)
    remaining = max(0, cap - already)
    started = _now().isoformat()
    attempt = skipped = failed = sent = 0
    entries: list[dict] = []
    resume_files: list[tuple[str, bytes, str]] = []

    if not config["auto_enabled"] and reason == "daily":
        return {"ran": False, "reason": "automation is switched off", "sent": 0, "entries": []}
    if remaining <= 0:
        return {"ran": False, "reason": f"daily cap reached ({already}/{cap})", "sent": 0, "entries": []}
    if not dry_run and not in_window(config):
        return {"ran": False, "reason": f"outside the sending window ({config['window_start']}–{config['window_end']})",
                "sent": 0, "entries": []}

    target = outreach_engine.settings()
    queue = candidates(con, limit=remaining, min_score=config["min_score"])
    if max_sends is not None:
        # One cron pass sends a slice; the daily cap still governs the day.
        queue = queue[:max(0, int(max_sends))]
    for index, job in enumerate(queue):
        attempt += 1
        title = job.get("title") or "Data Analyst"
        company = job.get("company") or ""
        entry = {"job_id": job["id"], "title": title, "company": company,
                 "to": job.get("recruiter_email")}
        try:
            jd_text, thin = job_jd_text(job)
            if thin and config["skip_thin"]:
                skipped += 1
                entry["status"] = "skipped"
                entry["why"] = "captured JD is too thin to tailor an email to"
                entries.append(entry)
                continue
            gates = knockout_summary(knockout_check(job, analyze_job(title, company, jd_text)))
            entry["gate"] = gates.get("status")
            if gates.get("status") == "BLOCKED" and config["skip_blocked"]:
                skipped += 1
                entry["status"] = "skipped"
                entry["why"] = gates.get("headline") or "knockout gate is blocked"
                entries.append(entry)
                continue

            files = build_job_files(job, formats=("pdf",), template="auto", cover_letter=True)
            payload = files["analysis"]
            payload["family"] = files.get("family")
            payload["knockout"] = gates
            contact = {"name": job.get("recruiter_name"), "email": job.get("recruiter_email"),
                       "role": job.get("recruiter_role")}
            draft = outreach_engine.compose(job, payload, "application", contact,
                                            attach_resume=True, attach_cover=True)
            attachments = [(files["files"]["pdf"]["filename"], files["files"]["pdf"]["content"],
                            "application/pdf")]
            cover = (files.get("cover_letter") or {}).get("pdf")
            if cover:
                attachments.append((cover["filename"], cover["content"], "application/pdf"))
            entry["subject"] = draft["subject"]
            entry["attachments"] = [name for name, _c, _m in attachments]

            if dry_run:
                sent += 1
                entry["status"] = "would_send"
                entries.append(entry)
                continue
            if not target["configured"]:
                skipped += 1
                entry["status"] = "skipped"
                entry["why"] = "SMTP is not configured on this deployment"
                entries.append(entry)
                continue

            receipt = outreach_engine.send_smtp(draft, attachments, target)
            outreach_engine.log_email(con, job["id"], draft, "sent", "smtp",
                                      message_id=receipt["message_id"],
                                      attachments=entry["attachments"])
            _record_side_effects(con, job, files, attachments)
            sent += 1
            entry["status"] = "sent"
            entry["message_id"] = receipt["message_id"]
            entries.append(entry)
            resume_files.append((attachments[0][0], attachments[0][1], "application/pdf"))

            if index < len(queue) - 1 and config["gap_seconds"] > 0:
                time.sleep(random.randint(int(config["gap_seconds"] * 0.6), int(config["gap_seconds"] * 1.6)))
        except FactoryError as error:
            skipped += 1
            entry["status"] = "skipped"
            entry["why"] = str(error)[:200]
            entries.append(entry)
        except Exception as error:  # noqa: BLE001 - one bad posting must not stop the batch
            failed += 1
            entry["status"] = "failed"
            entry["why"] = str(error)[:200]
            entries.append(entry)
            try:
                outreach_engine.log_email(con, job["id"], {"to": job.get("recruiter_email"),
                                                           "subject": entry.get("subject", ""),
                                                           "body": "", "kind": "application"},
                                          "failed", "smtp", error=str(error)[:300])
            except Exception:
                pass

    finished = _now().isoformat()
    result = {
        "ran": True,
        "reason": reason,
        "dry_run": dry_run,
        "started_at": started,
        "finished_at": finished,
        "cap": cap,
        "already_today": already,
        "attempted": attempt,
        "sent": sent,
        "skipped": skipped,
        "failed": failed,
        "entries": entries,
        "message": _summary_line(dry_run, sent, skipped, failed, attempt, already, cap),
    }
    if not dry_run:
        ensure_schema(con)
        con.execute("""INSERT INTO outreach_runs(run_on,reason,started_at,finished_at,attempted,sent,
                       skipped,failed,report) VALUES(?,?,?,?,?,?,?,?,?)""",
                    (_ist().date().isoformat(), reason, started, finished, attempt, sent, skipped, failed,
                     json.dumps({k: result[k] for k in ("entries", "cap", "already_today")})))
        con.commit()
    return result


def _record_side_effects(con: sqlite3.Connection, job: dict, files: dict,
                         attachments: list[tuple[str, bytes, str]]) -> None:
    """Mark the card Applied, schedule the follow-up, fingerprint the files."""
    import resume_stack as stack_store
    from server import _mark_applied  # local import avoids a circular import at module load

    try:
        stack_store.ensure_schema(con)
        for name, content, _mime in attachments:
            stack_store.record(con, {"job": job, "template": files["template"], "family": files["family"],
                                     "analysis": files["analysis"],
                                     "files": {"pdf": {"content": content, "filename": name}}},
                               "pdf", kind="email_attachment")
    except Exception:
        pass
    try:
        _mark_applied(con, job, 7)
    except Exception:
        pass


def _summary_line(dry_run: bool, sent: int, skipped: int, failed: int, attempted: int,
                  already: int, cap: int) -> str:
    if not attempted:
        return ("Nothing to send: no live posting has a recruiter address saved yet. Add the address on a "
                "job card (✉ Email → save contact) and it joins tomorrow's batch.")
    prefix = "Dry run: " if dry_run else ""
    base = (f"{prefix}{sent} email(s) {'ready' if dry_run else 'sent'}, {skipped} skipped, {failed} failed "
            f"out of {attempted} considered.")
    if already + sent >= cap:
        base += f" Daily cap of {cap} reached."
    return base


def status(con: sqlite3.Connection) -> dict:
    config = settings(con)
    sent = sent_today(con)
    queue = candidates(con, limit=config["daily_cap"], min_score=config["min_score"])
    delivery = outreach_engine.settings()
    return {
        "settings": config,
        "sent_today": sent,
        "remaining_today": max(0, config["daily_cap"] - sent),
        "queue": [{"job_id": job["id"], "title": job.get("title"), "company": job.get("company"),
                   "score": job.get("match_score"), "to": job.get("recruiter_email"),
                   "recruiter": job.get("recruiter_name"), "url": job.get("url")}
                  for job in queue],
        "queue_size": len(queue),
        "delivery": delivery["delivery"],
        "configured": delivery["configured"],
        "ran_today": ran_today(con, "daily"),
        "in_window": in_window(config),
        "window": f"{config['window_start']}–{config['window_end']} IST",
        "cap": config["daily_cap"],
        "note": ("The queue only contains postings where you saved a recruiter address. One email per "
                 "posting ever, capped per day, inside working hours, with a pause switch."),
    }


# ---------------------------------------------------------------------------
# Daily discovery + mailbox sync (best effort, never fatal)
# ---------------------------------------------------------------------------
def _kv(con: sqlite3.Connection, key: str) -> str:
    row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return str(row[0]) if row else ""


def _set_kv(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute("""INSERT INTO settings(key,value,updated_at) VALUES(?,?,?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                (key, value, _now().isoformat()))
    con.commit()


def _discovery_due(con: sqlite3.Connection, local: datetime) -> bool:
    last = _kv(con, "leads_last_run")
    if not last:
        return local.hour >= 8
    return last[:10] != local.date().isoformat() and local.hour >= 8


def _run_discovery(con: sqlite3.Connection) -> dict:
    try:
        import recruiter_leads as leads
        result = leads.run(con)
        _set_kv(con, "leads_last_run", _now().isoformat())
        _set_kv(con, "leads_last_scanned", str(result.get("jobs_scanned") or 0))
        _set_kv(con, "leads_last_found", str(result.get("leads_new") or 0))
        return {"ran": True, "message": result.get("message"), "leads_new": result.get("leads_new"),
                "jobs_scanned": result.get("jobs_scanned")}
    except Exception as error:  # noqa: BLE001 - a failed crawl must not kill the day
        return {"ran": False, "error": str(error)[:200]}


def _mailbox_due(con: sqlite3.Connection, local: datetime) -> bool:
    last = _kv(con, "mailbox_last_sync")
    if not last:
        return True
    try:
        previous = datetime.fromisoformat(last)
    except ValueError:
        return True
    return (_now() - previous).total_seconds() >= 1800


def _sync_mailbox(con: sqlite3.Connection) -> dict:
    try:
        import mailbox as mailbox_engine
        if not mailbox_engine.settings()["configured"]:
            return {"ran": False, "error": "IMAP needs SMTP_USER and SMTP_PASSWORD (a Gmail App Password)."}
        result = mailbox_engine.sync(con)
        _set_kv(con, "mailbox_last_sync", _now().isoformat())
        return {"ran": True, "stored": result.get("stored"), "fetched": result.get("fetched"),
                "needs_reply": result.get("needs_reply"), "error": result.get("error", "")}
    except Exception as error:  # noqa: BLE001
        return {"ran": False, "error": str(error)[:200]}


# ---------------------------------------------------------------------------
# The daily loop: discover addresses, read replies, send the capped batch
# ---------------------------------------------------------------------------
# The cron tick and the in-app scheduler can fire at the same moment. One lock means
# only one pass can be inside the send path, so the two can never add up past the cap.
_TICK_LOCK = threading.Lock()
def diagnostics(con: sqlite3.Connection) -> dict:
    """Plain-language answer to "why has nothing been sent?" with the exact fix."""
    config = settings(con)
    target = outreach_engine.settings()
    sent = sent_today(con)
    queue = candidates(con, limit=config["daily_cap"], min_score=config["min_score"])
    blockers: list[dict] = []
    if not target["configured"]:
        blockers.append({
            "code": "smtp_missing", "blocking": True,
            "message": "No SMTP credentials on this deployment, so nothing can physically be sent.",
            "fix": ("Render → Environment → add SMTP_USER (soumyadipsarkar2106@gmail.com) and SMTP_PASSWORD "
                    "(a 16-character Gmail App Password), then let it redeploy."),
        })
    if not queue:
        scanned = _kv(con, "leads_last_scanned")
        found = _kv(con, "leads_last_found")
        detail = ""
        if scanned:
            detail = (f" Last discovery read {scanned} posting(s) and found {found or '0'} published "
                      "address(es); most job posts never publish one.")
        blockers.append({
            "code": "empty_queue", "blocking": True,
            "message": ("No posting in the queue has a published recruiter address yet." + detail),
            "fix": ("Press “Find addresses” on the AI desk — it keeps only addresses a posting or an employer "
                    "career page actually publishes. Every posting without one is listed as “no address found” "
                    "in its report, so nothing is guessed."),
        })
    if not config["auto_enabled"]:
        blockers.append({"code": "automation_off", "blocking": True,
                         "message": "Automation is switched off in settings.",
                         "fix": "Turn it back on in the Outreach tab."})
    if not in_window(config):
        blockers.append({"code": "outside_window", "blocking": True,
                         "message": f"Outside the sending window ({config['window_start']}–{config['window_end']} IST).",
                         "fix": "The hourly tick sends inside the window; widen it in the Outreach tab if needed."})
    if sent >= config["daily_cap"]:
        blockers.append({"code": "cap_reached", "blocking": True,
                         "message": f"Daily cap reached ({sent}/{config['daily_cap']}).",
                         "fix": "Nothing more is sent today — this is the 20/day safety cap."})
    last_run = (report(con, limit=1) or [None])[0]
    last_tick = _kv(con, "last_tick_at")
    last_tick_source = _kv(con, "last_tick_source")
    leads_last_run = _kv(con, "leads_last_run")
    return {
        "configured": target["configured"],
        "smtp": {"user": target.get("user") or "", "host": target.get("host") or "",
                 "port": target.get("port") or "", "delivery": target["delivery"]},
        "cap": config["daily_cap"],
        "sent_today": sent,
        "remaining_today": max(0, config["daily_cap"] - sent),
        "window": f"{config['window_start']}–{config['window_end']} IST",
        "in_window": in_window(config),
        "queue_size": len(queue),
        "queue": [{"title": job.get("title"), "company": job.get("company"), "to": job.get("recruiter_email")}
                  for job in queue[:8]],
        "auto_enabled": config["auto_enabled"],
        "last_run": last_run,
        "last_tick_at": last_tick,
        "last_tick_source": last_tick_source,
        "last_discovery_at": leads_last_run,
        "last_discovery_scanned": int(_kv(con, "leads_last_scanned") or 0),
        "last_discovery_found": int(_kv(con, "leads_last_found") or 0),
        "scheduler_started": _scheduler_started,
        "blockers": blockers,
        "ready": not any(item["blocking"] for item in blockers),
    }



def daily_tick(con: sqlite3.Connection, per_run: int = 4, discover: bool = True,
               mailbox: bool = True, send: bool = True, dry_run: bool = False,
               force_window: bool = False, gap_seconds: int = 0, source: str = "scheduler") -> dict:
    """One idempotent pass of the whole loop: find addresses, read replies, send a slice.

    Safe to call every 15 minutes from an external cron (the free Render instance
    sleeps, so a background thread alone cannot be trusted). Each pass sends at
    most ``per_run`` emails and the hard daily cap still wins, so a day of hourly
    ticks lands at or below 20 sends with natural spacing in between.
    """
    ensure_schema(con)
    started = _now().isoformat()
    local = _ist()
    if not _TICK_LOCK.acquire(blocking=False):
        return {"ran": False, "started_at": started, "source": source, "busy": True,
                "message": "another pass is already running — nothing sent this time",
                "discovery": None, "mailbox": None, "batch": None,
                "diagnostics": diagnostics(con)}
    try:
        return _daily_tick_locked(con, per_run=per_run, discover=discover, mailbox=mailbox, send=send,
                                  dry_run=dry_run, force_window=force_window, gap_seconds=gap_seconds,
                                  source=source, started=started, local=local)
    finally:
        _TICK_LOCK.release()


def _daily_tick_locked(con: sqlite3.Connection, *, per_run: int, discover: bool, mailbox: bool, send: bool,
                       dry_run: bool, force_window: bool, gap_seconds: int, source: str,
                       started: str, local: datetime) -> dict:
    result: dict = {"ran": True, "started_at": started, "per_run": per_run, "source": source,
                    "discovery": None, "mailbox": None, "batch": None}
    if discover and (force_window or _discovery_due(con, local)):
        result["discovery"] = _run_discovery(con)
    if mailbox and _mailbox_due(con, local):
        result["mailbox"] = _sync_mailbox(con)
    if send:
        config = settings(con)
        remaining = max(0, int(config["daily_cap"]) - sent_today(con))
        # A manual "send now" may run outside the window; the daily cap still applies.
        # Ticks send a small slice back-to-back: the spacing comes from the tick interval,
        # not from a sleep that would hold the HTTP request open for minutes.
        side = {"gap_seconds": str(max(0, gap_seconds))}
        if force_window:
            side.update({"window_start": "00:00", "window_end": "23:59"})
        if remaining == 0:
            result["batch"] = {"ran": False, "reason": f"daily cap reached ({config['daily_cap']}/{config['daily_cap']})",
                               "sent": 0, "entries": []}
        else:
            result["batch"] = run(con, reason="daily", dry_run=dry_run, max_sends=per_run,
                                  settings_override=side)
    result["finished_at"] = _now().isoformat()
    result["diagnostics"] = diagnostics(con)
    _set_kv(con, "last_tick_at", result["finished_at"])
    _set_kv(con, "last_tick_source", source)
    try:
        _set_kv(con, "last_tick_report", json.dumps({
            "at": result["finished_at"],
            "sent": (result.get("batch") or {}).get("sent"),
            "skipped": (result.get("batch") or {}).get("skipped"),
            "reason": (result.get("batch") or {}).get("reason"),
            "message": (result.get("batch") or {}).get("message"),
            "discovery": (result.get("discovery") or {}).get("message"),
            "mailbox": (result.get("mailbox") or {}).get("stored"),
        })[:4000])
    except Exception:
        pass
    batch = result.get("batch") or {}
    if batch.get("sent"):
        result["message"] = f"Sent {batch['sent']} email(s) this pass. " + str(batch.get("message") or "")
    elif batch.get("ran") and batch.get("dry_run"):
        result["message"] = "Dry pass: " + str(batch.get("message") or "")
    else:
        result["message"] = ("Nothing sent this pass: "
                             + str(batch.get("reason") or (batch.get("message") or "no queued posting")))
    return result


# ---------------------------------------------------------------------------
# Background scheduler
# ---------------------------------------------------------------------------
_scheduler_started = False
_scheduler_lock = threading.Lock()


def start_scheduler(get_connection, hour: int = 10, poll_seconds: int = 900) -> bool:
    """Run the daily batch once per day, after `hour` IST, in a daemon thread.

    Safe to call more than once; the second call is a no-op. It is a best-effort
    scheduler for a single-worker deployment (render.yaml runs --workers 1).
    """
    global _scheduler_started
    with _scheduler_lock:
        if _scheduler_started:
            return False
        _scheduler_started = True

    def loop() -> None:
        # A free host wakes on a request; run the first pass almost immediately so a
        # wake actually sends instead of waiting a full poll interval.
        delay = 20
        while True:
            time.sleep(delay)
            delay = poll_seconds
            try:
                con = get_connection()
                try:
                    ensure_schema(con)
                    local = _ist()
                    if local.hour >= hour:
                        daily_tick(con, per_run=4, source="scheduler")
                finally:
                    con.close()
            except Exception:
                pass

    threading.Thread(target=loop, name="outreach-scheduler", daemon=True).start()
    return True
