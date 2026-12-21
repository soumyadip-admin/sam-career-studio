"""Interview arranging: slot proposals, calendar invites, reply drafts and a tracker.

The app cannot read the user's mailbox from the deployed server (no OAuth there),
so arranging works from what the user pastes or confirms:

1. a recruiter reply is pasted in → the date/time mentions are extracted and
   offered as three concrete slots;
2. a slot is chosen → the interview is stored, an `.ics` invite is generated and
   a confirmation email is drafted, grounded in the posting's own evidence;
3. the tracker shows what is coming up, with a prep link per interview.

Everything stays honest: no slot is described as "confirmed" until the user
confirms it, and the confirmation email never invents a meeting link.
"""

from __future__ import annotations

import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

import outreach as outreach_engine

IST = timezone(timedelta(hours=5, minutes=30))
SLOT_TIMES = ("10:30", "14:30", "16:30")
DURATION_MINUTES = 45

SCHEMA = """
CREATE TABLE IF NOT EXISTS interviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER,
    title TEXT,
    company TEXT,
    recruiter_name TEXT,
    recruiter_email TEXT,
    scheduled_for TEXT,
    mode TEXT,
    meeting_link TEXT,
    interviewer TEXT,
    status TEXT,
    source TEXT,
    notes TEXT,
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_interviews_when ON interviews(scheduled_for);
"""

MODES = ("Video call", "Phone call", "In person", "Assignment round", "HR round")
STATUSES = ("Proposed", "Confirmed", "Completed", "Rescheduled", "Cancelled")

_MONTHS = {name.lower(): index for index, name in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), start=1)}
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def ensure_schema(con: sqlite3.Connection) -> None:
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    con.commit()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _local(moment: datetime) -> datetime:
    return moment.astimezone(IST)


def slots(start: datetime | None = None, days: int = 5, count: int = 3) -> list[dict]:
    """Next `count` business-day slots at fixed mid-morning/afternoon times, IST."""
    cursor = _local(start or datetime.now(timezone.utc))
    output: list[dict] = []
    offset = 0
    while len(output) < count and offset < days * 3:
        day = cursor + timedelta(days=offset)
        offset += 1
        if day.weekday() >= 5:
            continue
        # One slot per business day, rotating mid-morning / afternoon / late afternoon,
        # so three options read as three different days rather than one crowded day.
        clock = SLOT_TIMES[(offset - 1) % len(SLOT_TIMES)]
        hour, minute = (int(part) for part in clock.split(":"))
        moment = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if moment <= cursor + timedelta(hours=12):
            continue
        output.append({
            "iso": moment.isoformat(),
            "label": moment.strftime("%a %d %b, %I:%M %p IST"),
            "date": moment.date().isoformat(),
            "time": clock,
        })
    return output


def parse_reply(text: str, start: datetime | None = None) -> dict:
    """Pull the date/time a recruiter proposed out of pasted reply text."""
    cleaned = (text or "").strip()
    lowered = cleaned.lower()
    found: dict = {"raw": cleaned, "dates": [], "times": [], "weekdays": [], "proposed": [],
                   "suggestions": slots(start, count=3),
                   "advice": "Paste the recruiter's reply to detect the time they proposed."}
    if not cleaned:
        return found

    for match in re.finditer(r"\b(\d{1,2})\s*(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b",
                             lowered):
        found["dates"].append({"day": int(match.group(1)), "month": _MONTHS[match.group(2)]})
    for match in re.finditer(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+(\d{1,2})\b", lowered):
        found["dates"].append({"day": int(match.group(2)), "month": _MONTHS[match.group(1)]})
    for match in re.finditer(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})\b", cleaned):
        day, month, year = (int(part) for part in match.groups())
        if month <= 12 and day <= 31:
            found["dates"].append({"day": day, "month": month, "year": year if year > 99 else 2000 + year})
    for match in re.finditer(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", lowered):
        hour = int(match.group(1)) % 12
        minute = int(match.group(2) or 0)
        if match.group(3) == "pm":
            hour += 12
        found["times"].append({"hour": hour, "minute": minute})
    for index, weekday in enumerate(_WEEKDAYS):
        if weekday in lowered:
            found["weekdays"].append(index)

    interpreted = []
    base = _local(start or datetime.now(timezone.utc))
    for date in found["dates"][:3]:
        year = date.get("year") or base.year
        try:
            day = base.replace(year=year, month=date["month"], day=date["day"])
        except ValueError:
            continue
        time_part = found["times"][0] if found["times"] else {"hour": 10, "minute": 30}
        day = day.replace(hour=time_part["hour"], minute=time_part["minute"], second=0, microsecond=0)
        interpreted.append({"iso": day.isoformat(), "label": day.strftime("%a %d %b, %I:%M %p IST")})
    if not interpreted and found["weekdays"]:
        for weekday in found["weekdays"][:1]:
            delta = (weekday - base.weekday()) % 7 or 7
            time_part = found["times"][0] if found["times"] else {"hour": 10, "minute": 30}
            day = (base + timedelta(days=delta)).replace(hour=time_part["hour"], minute=time_part["minute"],
                                                         second=0, microsecond=0)
            interpreted.append({"iso": day.isoformat(), "label": day.strftime("%a %d %b, %I:%M %p IST")})
    found["proposed"] = interpreted
    found["suggestions"] = slots(start, count=3)
    if interpreted:
        found["advice"] = ("The recruiter proposed a time. Confirm it, or offer two alternatives from the "
                           "suggestions so the thread stays easy to answer.")
    else:
        found["advice"] = ("No time was detected in that text. Offer three concrete slots — a reply with "
                           "specific times gets answered far more often than one that says “any time works”.")
    return found


def create(con: sqlite3.Connection, *, job_id: int | None = None, title: str = "", company: str = "",
           scheduled_for: str, mode: str = "Video call", meeting_link: str = "", interviewer: str = "",
           recruiter_name: str = "", recruiter_email: str = "", status: str = "Proposed",
           source: str = "manual", notes: str = "") -> dict:
    ensure_schema(con)
    if status not in STATUSES:
        status = "Proposed"
    if mode not in MODES:
        mode = "Video call"
    moment = _normalise_when(scheduled_for)
    stamp = _now()
    cursor = con.execute("""INSERT INTO interviews(job_id,title,company,recruiter_name,recruiter_email,
                             scheduled_for,mode,meeting_link,interviewer,status,source,notes,created_at,updated_at)
                            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                         (job_id, title, company, recruiter_name, recruiter_email, moment, mode,
                          meeting_link, interviewer, status, source, notes, stamp, stamp))
    con.commit()
    return get(con, cursor.lastrowid) or {}


def _normalise_when(value: str) -> str:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=IST)
    return moment.isoformat()


def get(con: sqlite3.Connection, interview_id: int) -> dict | None:
    ensure_schema(con)
    con.row_factory = sqlite3.Row
    row = con.execute("SELECT * FROM interviews WHERE id=?", (interview_id,)).fetchone()
    return _decorate(dict(row)) if row else None


def listing(con: sqlite3.Connection, limit: int = 60) -> dict:
    ensure_schema(con)
    con.row_factory = sqlite3.Row
    rows = [dict(row) for row in con.execute(
        "SELECT * FROM interviews ORDER BY scheduled_for ASC LIMIT ?", (limit,)).fetchall()]
    decorated = [_decorate(row) for row in rows]
    upcoming = [item for item in decorated if item["state"] in {"today", "soon", "later"}]
    upcoming.sort(key=lambda item: item["scheduled_for"])
    past = [item for item in decorated if item["state"] == "past"]
    return {
        "items": decorated,
        "upcoming": upcoming,
        "past": past[-10:],
        "counts": {"total": len(decorated), "upcoming": len(upcoming),
                   "confirmed": len([item for item in decorated if item["status"] == "Confirmed"]),
                   "proposed": len([item for item in decorated if item["status"] == "Proposed"])},
        "note": ("A Proposed slot is a suggestion you can still move; Confirmed is what you both agreed. "
                 "Nothing here claims a recruiter confirmed anything you did not confirm yourself."),
    }


def _decorate(row: dict) -> dict:
    moment = None
    try:
        moment = datetime.fromisoformat(str(row.get("scheduled_for")).replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=IST)
    except (ValueError, TypeError):
        pass
    now = datetime.now(timezone.utc)
    if moment:
        local = _local(moment)
        hours = (moment - now).total_seconds() / 3600
        state = "past" if hours < -1 else "today" if local.date() == _local(now).date() else \
                "soon" if hours <= 72 else "later"
        row["local_label"] = local.strftime("%a %d %b %Y, %I:%M %p IST")
        row["hours_until"] = round(hours, 1)
        row["state"] = state
    else:
        row["local_label"] = str(row.get("scheduled_for") or "")
        row["hours_until"] = None
        row["state"] = "unknown"
    row["prep_url"] = f"/api/resume/factory/job/{row['job_id']}/interview-prep" if row.get("job_id") else None
    row["ics_url"] = f"/api/interviews/{row['id']}/ics"
    return row


def ics(interview: dict, duration_minutes: int = DURATION_MINUTES) -> str:
    """A calendar file that works in Gmail, Outlook and Apple Calendar."""
    start = datetime.fromisoformat(str(interview["scheduled_for"]).replace("Z", "+00:00"))
    if start.tzinfo is None:
        start = start.replace(tzinfo=IST)
    end = start + timedelta(minutes=duration_minutes)
    title = interview.get("title") or "Interview"
    company = interview.get("company") or ""
    summary = f"Interview — {title}" + (f" at {company}" if company else "")
    description_bits = [f"Mode: {interview.get('mode') or 'Video call'}"]
    if interview.get("interviewer"):
        description_bits.append(f"Interviewer: {interview['interviewer']}")
    if interview.get("meeting_link"):
        description_bits.append(f"Link: {interview['meeting_link']}")
    if interview.get("notes"):
        description_bits.append(f"Notes: {interview['notes']}")
    description_bits.append("Bring: resume (PDF), portfolio link, two questions for the interviewer.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    uid = f"{uuid.uuid4().hex}@sam-career-studio"

    def esc(text: str) -> str:
        return str(text).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")

    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//SAM Career Studio//Interview//EN",
        "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}",
        f"DTSTART:{start.strftime('%Y%m%dT%H%M%S')}", f"DTEND:{end.strftime('%Y%m%dT%H%M%S')}",
        f"TZID:Asia/Kolkata", f"SUMMARY:{esc(summary)}", f"DESCRIPTION:{esc(chr(10).join(description_bits))}",
        f"LOCATION:{esc(interview.get('meeting_link') or interview.get('mode') or '')}",
        f"STATUS:{'CONFIRMED' if interview.get('status') == 'Confirmed' else 'TENTATIVE'}",
        "BEGIN:VALARM", "TRIGGER:-PT60M", "ACTION:DISPLAY", "DESCRIPTION:Interview in an hour",
        "END:VALARM", "END:VEVENT", "END:VCALENDAR", "",
    ]
    return "\r\n".join(lines)


def reply_draft(job: dict, payload: dict, recruiter: dict | None, interview: dict | None = None,
                proposed: list[dict] | None = None, mode: str = "Video call") -> dict:
    """A short confirmation email that offers concrete times or confirms one."""
    recruiter = recruiter or {}
    title = job.get("title") or "the role"
    company = job.get("company") or "your team"
    greeting = outreach_engine.greeting_for(recruiter)
    options = proposed or slots(count=3)
    lines = [greeting, ""]
    if interview:
        lines.append(f"Thank you for the invitation to interview for the {title} role at {company}. "
                     f"I have put {interview['local_label']} in my calendar for a {mode.lower()}.")
        lines.append("")
        lines.append("I will join on time, and I can share my resume, portfolio and any documents you need "
                     "before then.")
        if interview.get("meeting_link"):
            lines.append("")
            lines.append(f"I will use the link you shared: {interview['meeting_link']}")
    else:
        lines.append(f"Thank you for getting back to me about the {title} role at {company}. "
                     f"I would be glad to talk.")
        lines.append("")
        lines.append("I am available at any of these times:")
        lines.extend(f"- {option['label']}" for option in options[:3])
        lines.append("")
        lines.append("If none of those work, send me a slot that does and I will fit around it. "
                     "I can do a video call, a phone call or an in-person round at your office.")
    lines += ["", "Best regards,", outreach_engine.signature_block()]
    body = "\n".join(lines)
    subject = (f"Re: {title} — interview confirmation" if interview else f"Re: {title} — availability")
    return {"subject": subject, "body": body, "body_html": outreach_engine.to_html(body),
            "word_count": len(body.split()), "to": recruiter.get("email", ""),
            "kind": "follow_up", "attachments": [], "warnings": []}


def update(con: sqlite3.Connection, interview_id: int, **fields) -> dict:
    ensure_schema(con)
    allowed = {"scheduled_for", "mode", "meeting_link", "interviewer", "status", "notes", "title",
               "company", "recruiter_name", "recruiter_email"}
    updates = {key: value for key, value in fields.items() if key in allowed and value is not None}
    if "scheduled_for" in updates:
        updates["scheduled_for"] = _normalise_when(updates["scheduled_for"])
    if "status" in updates and updates["status"] not in STATUSES:
        raise ValueError(f"Unknown interview status: {updates['status']}")
    if not updates:
        return get(con, interview_id) or {}
    assignments = ", ".join(f"{key}=?" for key in updates)
    con.execute(f"UPDATE interviews SET {assignments}, updated_at=? WHERE id=?",
                (*updates.values(), _now(), interview_id))
    con.commit()
    return get(con, interview_id) or {}


def delete(con: sqlite3.Connection, interview_id: int) -> bool:
    ensure_schema(con)
    cursor = con.execute("DELETE FROM interviews WHERE id=?", (interview_id,))
    con.commit()
    return bool(cursor.rowcount)
