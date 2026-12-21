"""Read-only mailbox sync: what did the recruiter actually say?

Uses the same Gmail App Password the sender uses, over IMAP with the mailbox
opened **read-only** (`readonly=True`) and message bodies fetched with
`BODY.PEEK` — so nothing is marked read, moved or deleted, ever.

Each message is classified (interview request / rejection / acknowledgement /
question), matched to a posting where possible, and stored once per Message-ID.
Follow-ups stop for a posting the moment a real reply lands.
"""

from __future__ import annotations

import email
import imaplib
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS email_replies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT UNIQUE,
    thread_id TEXT,
    job_id INTEGER,
    lead_id INTEGER,
    from_email TEXT,
    from_name TEXT,
    subject TEXT,
    received_at TEXT,
    snippet TEXT,
    body TEXT,
    category TEXT,
    needs_reply INTEGER DEFAULT 0,
    handled INTEGER DEFAULT 0,
    matched_by TEXT,
    fetched_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_replies_job ON email_replies(job_id);
CREATE INDEX IF NOT EXISTS idx_replies_category ON email_replies(category);
CREATE TABLE IF NOT EXISTS mailbox_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT,
    finished_at TEXT,
    fetched INTEGER DEFAULT 0,
    stored INTEGER DEFAULT 0,
    error TEXT
);
"""

CATEGORIES = {
    "interview": "Interview request",
    "rejection": "Not moving forward",
    "ack": "Application acknowledged",
    "question": "Question for you",
    "other": "Other",
}

_INTERVIEW = re.compile(
    r"(schedule|scheduling|invite you|invitation|interview|availability|available for a (call|chat)|"
    r"set up a (call|time)|book a (slot|time)|next round|shortlist(ed)?|hiring manager)", re.IGNORECASE)
_REJECTION = re.compile(
    r"(unfortunately|not (moving|progressing)|regret to inform|not shortlisted|not selected|"
    r"unable to (offer|proceed)|position has been filled|role has been filled|other candidates|"
    r"decided to (move|proceed) with)", re.IGNORECASE)
_ACK = re.compile(
    r"(thank you for (applying|your application)|we('| ha)ve received your application|"
    r"application (has been )?received|received your (cv|resume)|automated (response|reply)|"
    r"do not reply|no-?reply)", re.IGNORECASE)
_QUESTION = re.compile(
    r"(\?|please (share|confirm|send|provide)|let (us|me) know|can you|could you|are you (available|interested)|"
    r"what is your|when can you|notice period|expected ctc|current ctc|salary expectation)", re.IGNORECASE)
_AUTOMATED_SENDERS = ("no-reply", "noreply", "donotreply", "notifications", "mailer-daemon", "postmaster")


def ensure_schema(con: sqlite3.Connection) -> None:
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    con.commit()


def classify(subject: str, body: str) -> tuple[str, bool]:
    text = f"{subject}\n{body}"
    lowered = text.lower()
    if _REJECTION.search(text):
        category = "rejection"
    elif _INTERVIEW.search(text):
        category = "interview"
    elif _ACK.search(text):
        category = "ack"
    elif _QUESTION.search(body or "") and not any(token in lowered[:200] for token in
                                                 ("unsubscribe", "newsletter", "webinar")):
        category = "question"
    else:
        category = "other"
    needs_reply = category in {"interview", "question"}
    if any(token in lowered[:200] for token in ("unsubscribe", "newsletter", "webinar", "promotion")):
        if category in {"ack", "other"}:
            category = "other"
            needs_reply = False
    return category, needs_reply


def _header(message, name: str) -> str:
    raw = message.get(name, "") or ""
    try:
        return str(make_header(decode_header(raw))).strip()
    except Exception:
        return raw.strip()


def _plain_body(message, limit: int = 6000) -> str:
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_type() == "text/plain" and "attachment" not in str(
                    part.get("Content-Disposition") or ""):
                try:
                    return part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8",
                                                                errors="replace")[:limit]
                except Exception:
                    continue
        for part in message.walk():
            if part.get_content_type() == "text/html":
                try:
                    raw = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8",
                                                               errors="replace")
                    return re.sub(r"<[^>]+>", " ", raw)[:limit]
                except Exception:
                    continue
        return ""
    try:
        return message.get_payload(decode=True).decode(message.get_content_charset() or "utf-8",
                                                       errors="replace")[:limit]
    except Exception:
        return str(message.get_payload())[:limit]


def strip_quoted(body: str) -> str:
    """Drop the quoted history so classification sees only the new message."""
    lines = []
    for line in (body or "").splitlines():
        if line.strip().startswith(">"):
            continue
        if re.match(r"^On .{5,80} wrote:$", line.strip()):
            break
        if re.match(r"^-{2,}\s*Original Message\s*-{2,}$", line.strip(), re.IGNORECASE):
            break
        lines.append(line)
    return "\n".join(lines).strip()[:4000]


def settings() -> dict:
    import os
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "").strip()
    return {
        "configured": bool(user and password),
        "host": os.getenv("IMAP_HOST", "imap.gmail.com").strip(),
        "port": int(os.getenv("IMAP_PORT", "993") or 993),
        "user": user,
        "folder": os.getenv("IMAP_FOLDER", "INBOX").strip(),
        "lookback_days": int(os.getenv("IMAP_LOOKBACK_DAYS", "21") or 21),
        "mode": "read-only",
        "hint": ("Mailbox sync uses the same App Password as sending, over IMAP, and never marks "
                 "anything read or deletes anything."),
    }


def fetch(days: int = 21, limit: int = 120) -> dict:
    """Return recent messages. Raises RuntimeError with a readable reason on failure."""
    config = settings()
    if not config["configured"]:
        raise RuntimeError("IMAP needs SMTP_USER and SMTP_PASSWORD (a Gmail App Password).")
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%d-%b-%Y")
    client = imaplib.IMAP4_SSL(config["host"], config["port"])
    messages: list[dict] = []
    try:
        client.login(config["user"], __import__("os").getenv("SMTP_PASSWORD", ""))
        status, _ = client.select(config["folder"], readonly=True)
        if status != "OK":
            raise RuntimeError(f"Could not open {config['folder']} read-only.")
        status, data = client.search(None, "SINCE", since)
        if status != "OK":
            raise RuntimeError("IMAP search failed.")
        ids = data[0].split()[-limit:]
        for message_id in reversed(ids):
            status, payload = client.fetch(message_id, "(BODY.PEEK[])")
            if status != "OK" or not payload or not isinstance(payload[0], tuple):
                continue
            parsed = email.message_from_bytes(payload[0][1])
            body = strip_quoted(_plain_body(parsed))
            subject = _header(parsed, "Subject")
            sender_name, sender_email = parseaddr(_header(parsed, "From"))
            try:
                received = parsedate_to_datetime(_header(parsed, "Date"))
                if received.tzinfo is None:
                    received = received.replace(tzinfo=timezone.utc)
            except Exception:
                received = datetime.now(timezone.utc)
            messages.append({
                "message_id": (parsed.get("Message-ID") or "").strip() or f"imap-{message_id.decode()}",
                "thread_id": (parsed.get("References") or "").split()[0] if parsed.get("References") else "",
                "from_email": sender_email.strip().lower(),
                "from_name": (sender_name or "").strip(),
                "subject": subject,
                "received_at": received.isoformat(),
                "body": body,
            })
    finally:
        try:
            client.logout()
        except Exception:
            pass
    return {"messages": messages, "since": since, "config": config}


def match_job(con: sqlite3.Connection, message: dict) -> tuple[int | None, int | None, str]:
    """Find the posting this message belongs to."""
    sender = (message.get("from_email") or "").lower()
    if sender:
        row = con.execute("SELECT job_id FROM recruiter_contacts WHERE lower(email)=? LIMIT 1",
                          (sender,)).fetchone()
        if row:
            return int(row["job_id"]), None, "recruiter_contact"
        row = con.execute("SELECT id, job_id FROM recruiter_leads WHERE lower(email)=? LIMIT 1",
                          (sender,)).fetchone()
        if row and row["job_id"]:
            return int(row["job_id"]), int(row["id"]), "lead"
    subject = (message.get("subject") or "").lower()
    for job in con.execute("""SELECT id, title, company FROM live_scraped_jobs
                              WHERE is_active=1 AND COALESCE(company,'') <> ''""").fetchall():
        company = (job["company"] or "").strip().lower()
        title = (job["title"] or "").strip().lower()
        if company and company in subject:
            return int(job["id"]), None, "company_in_subject"
        if title and title in subject:
            return int(job["id"]), None, "title_in_subject"
    return None, None, "unmatched"


def sync(con: sqlite3.Connection, days: int | None = None, messages: list[dict] | None = None) -> dict:
    """Fetch and store new replies. `messages` lets tests skip the network entirely."""
    ensure_schema(con)
    config = settings()
    started = datetime.now(timezone.utc).isoformat()
    error = ""
    fetched = 0
    stored = 0
    if messages is None:
        try:
            result = fetch(days or config["lookback_days"])
            messages = result["messages"]
        except Exception as exc:  # noqa: BLE001 - reported to the UI verbatim
            messages = []
            error = str(exc)[:300]
    fetched = len(messages or [])
    for message in messages or []:
        category, needs_reply = classify(message.get("subject", ""), message.get("body", ""))
        job_id, lead_id, matched_by = match_job(con, message)
        cleaned = strip_quoted(message.get("body", "") or "")
        snippet = re.sub(r"\s+", " ", cleaned).strip()[:280]
        try:
            con.execute("""INSERT INTO email_replies(message_id,thread_id,job_id,lead_id,from_email,from_name,
                     subject,received_at,snippet,body,category,needs_reply,handled,matched_by,fetched_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,?,?)""",
                        (message.get("message_id"), message.get("thread_id") or "", job_id, lead_id,
                         message.get("from_email") or "", message.get("from_name") or "",
                         message.get("subject") or "", message.get("received_at") or "",
                         snippet, cleaned or (message.get("body") or ""), category, 1 if needs_reply else 0,
                         matched_by, datetime.now(timezone.utc).isoformat()))
            stored += 1
        except sqlite3.IntegrityError:
            continue
    if stored:
        con.execute("""UPDATE follow_ups SET note = COALESCE(NULLIF(note,''),'') || ' · reply received'
                       WHERE job_id IN (SELECT DISTINCT job_id FROM email_replies
                                        WHERE job_id IS NOT NULL AND received_at >= ?)""",
                    ((datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),))
    con.execute("""INSERT INTO mailbox_runs(started_at,finished_at,fetched,stored,error)
                   VALUES(?,?,?,?,?)""",
                (started, datetime.now(timezone.utc).isoformat(), fetched, stored, error))
    con.commit()
    counts = summary(con)
    return {"fetched": fetched, "stored": stored, "error": error, **counts,
            "message": ("Mailbox sync is read-only: nothing was marked read, moved or deleted."
                        if not error else f"Mailbox sync failed: {error}")}


def summary(con: sqlite3.Connection) -> dict:
    ensure_schema(con)
    by_category = {row["category"]: row["n"] for row in con.execute(
        "SELECT category, COUNT(*) n FROM email_replies GROUP BY category")}
    needs = con.execute("SELECT COUNT(*) FROM email_replies WHERE needs_reply=1 AND handled=0").fetchone()[0]
    return {
        "by_category": by_category,
        "needs_reply": int(needs or 0),
        "total": int(con.execute("SELECT COUNT(*) FROM email_replies").fetchone()[0] or 0),
        "last_run": dict(con.execute("SELECT * FROM mailbox_runs ORDER BY id DESC LIMIT 1").fetchone() or {}),
    }


def listing(con: sqlite3.Connection, limit: int = 40, category: str = "", needs_reply: bool | None = None) -> list[dict]:
    ensure_schema(con)
    clauses, params = [], []
    if category:
        clauses.append("r.category=?")
        params.append(category)
    if needs_reply:
        clauses.append("r.needs_reply=1 AND r.handled=0")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = con.execute(f"""SELECT r.*, j.title AS job_title, j.company AS job_company
                           FROM email_replies r LEFT JOIN live_scraped_jobs j ON j.id = r.job_id
                           {where} ORDER BY r.received_at DESC LIMIT ?""",
                       (*params, limit)).fetchall()
    output = []
    for row in rows:
        item = dict(row)
        item["category_label"] = CATEGORIES.get(item["category"], item["category"])
        output.append(item)
    return output


def mark_handled(con: sqlite3.Connection, reply_id: int, handled: bool = True) -> dict:
    ensure_schema(con)
    con.execute("UPDATE email_replies SET handled=? WHERE id=?", (1 if handled else 0, reply_id))
    con.commit()
    row = con.execute("SELECT * FROM email_replies WHERE id=?", (reply_id,)).fetchone()
    if not row:
        raise ValueError("Reply not found")
    return dict(row)


def reply_draft(con: sqlite3.Connection, reply_id: int, job: dict | None = None,
                payload: dict | None = None) -> dict:
    """Turn a classified reply into the email you actually want to send back."""
    import interviews as interview_engine
    import outreach as outreach_engine

    row = con.execute("SELECT * FROM email_replies WHERE id=?", (reply_id,)).fetchone()
    if not row:
        raise ValueError("Reply not found")
    reply = dict(row)
    recruiter = {"name": reply.get("from_name") or "", "email": reply.get("from_email") or ""}
    title = (job or {}).get("title") or "the role"
    company = (job or {}).get("company") or ""
    greeting = outreach_engine.greeting_for(recruiter)
    # If the recruiter proposed a time, confirm that first and keep two alternatives behind it.
    detected = interview_engine.parse_reply(reply.get("body") or "", start=None)
    proposed = detected.get("proposed") or []
    alternatives = [slot for slot in interview_engine.slots(count=3)
                    if not proposed or slot["iso"][:10] != proposed[0]["iso"][:10]]
    options = (proposed[:1] + alternatives[:2]) if proposed else interview_engine.slots(count=3)
    original_subject = reply.get("subject") or title
    subject_text = original_subject if original_subject.lower().startswith("re:") else f"Re: {original_subject}"

    if reply["category"] == "interview":
        lines = [greeting, "",
                 f"Thank you for the invitation to interview for {title}{f' at {company}' if company else ''}. "
                 f"I am available at any of these times:"]
        lines += [f"- {option['label']}" for option in options]
        lines += ["", "If none of those work, send a slot that does and I will fit around it. "
                      "I can do a video call, a phone call or an in-person round at your office.",
                  "", "Best regards,", outreach_engine.signature_block()]
        subject = subject_text
    elif reply["category"] == "question":
        lines = [greeting, "",
                 f"Thank you for coming back to me about {title}{f' at {company}' if company else ''} — "
                 f"answers below, in order:"]
        lines += ["", "[1] Answer the question here. Keep it to one or two sentences and a number if you have one.",
                  "", "[2] Add any document they asked for as an attachment.",
                  "", "Happy to help with anything else you need before the next step."]
        lines += ["", "Best regards,", outreach_engine.signature_block()]
        subject = subject_text
    elif reply["category"] == "rejection":
        lines = [greeting, "",
                 f"Thank you for letting me know about {title}, and for taking the time to review my "
                 f"application.", "",
                 "If a similar role opens on your team, I would be glad to be considered — my portfolio "
                 "is at the link below and it stays current.", "",
                 "Best regards,", outreach_engine.signature_block()]
        subject = subject_text
    else:
        lines = [greeting, "",
                 "Thank you for getting back to me. Noted, and I will follow your process from here.", "",
                 "Best regards,", outreach_engine.signature_block()]
        subject = subject_text

    body = "\n".join(lines)
    draft = {
        "to": reply.get("from_email") or "",
        "cc": "",
        "subject": subject[:200],
        "body": body,
        "body_html": outreach_engine.to_html(body),
        "kind": "follow_up",
        "attachments": [],
        "warnings": [],
        "word_count": len(body.split()),
        "reply_id": reply_id,
        "category": reply["category"],
        "category_label": CATEGORIES.get(reply["category"], reply["category"]),
        "slots": options if reply["category"] == "interview" else [],
    }
    draft["links"] = outreach_engine.compose_links(draft)
    return draft
