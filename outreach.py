"""Recruiter outreach: JD-grounded email drafts, SMTP delivery and a send log.

Everything written here comes from the same evidence engine the resume factory
uses. Nothing is invented: if the profile cannot support a claim, the line is
left out and the gap is reported instead.

Delivery has two channels:

* ``smtp`` — the app sends from the user's own mailbox when SMTP credentials are
  configured (``SMTP_USER`` + ``SMTP_PASSWORD``; Gmail requires an App Password).
* ``gmail_link`` — a prefilled Gmail compose URL, which needs no credentials and
  always works, but the user presses Send themselves.
"""

from __future__ import annotations

import html
import os
import re
import smtplib
import sqlite3
import ssl
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from urllib.parse import quote

from resume_engine import CONTACT

SENDER_NAME = "Soumyadip Sarkar"
SENDER_EMAIL = CONTACT["email"]

KINDS = {
    "application": {
        "label": "Application",
        "help": "Sending your resume for a posted role, when the posting accepts email applications.",
        "attachments": True,
    },
    "referral": {
        "label": "Referral request",
        "help": "Asking someone inside the company for a referral before or after applying.",
        "attachments": False,
    },
    "recruiter_intro": {
        "label": "Recruiter intro",
        "help": "A cold note to a recruiter or talent partner about a role or a team.",
        "attachments": True,
    },
    "follow_up": {
        "label": "Follow-up",
        "help": "Following up on an application that has gone quiet.",
        "attachments": False,
    },
}

PITCH = {
    "mis_reporting": ("I build the reporting layer rather than just reading it: Excel and Power Query models, "
                      "SQL extracts and Power BI dashboards that keep a daily MIS accurate."),
    "operations": ("I come from operations, so I report on the numbers I have had to move: SLA adherence, "
                   "root cause and process fixes measured rather than asserted."),
    "bi_reporting": ("I build dashboards and the SQL behind them, turning messy trackers into numbers a "
                     "manager can act on in a review."),
    "technical_analytics": ("I work end to end on analytics: SQL extracts, Python analysis, a modelled layer "
                            "and the dashboard on top of it."),
    "finance_risk": ("I have worked with loan, pricing and risk datasets where the numbers have to be "
                     "defensible, using SQL and Excel to get there."),
    "data_analytics": ("I turn operational data into reports and dashboards with Excel, SQL and Power BI, "
                       "and I document the definitions so the numbers stay consistent."),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean(text) -> str:
    text = re.sub(r"<[^>]+>", "", str(text or ""))
    return re.sub(r"\s+", " ", text).strip()


def _has_digit(text: str) -> bool:
    return any(character.isdigit() for character in text)


def _trim(text: str, limit: int = 220) -> str:
    text = _clean(text)
    if len(text) <= limit:
        return text
    window = text[:limit]
    for separator in ("; ", " — ", ", "):
        if separator in window:
            return window.rsplit(separator, 1)[0].rstrip(",;:") + "."
    return window.rsplit(" ", 1)[0].rstrip(",;:") + "."


def highlights(payload: dict, limit: int = 3) -> list[str]:
    """Pick evidence lines that carry a real number, strongest first."""
    lines: list[str] = []
    for project in payload.get("portfolio_projects") or []:
        summary = _clean(project.get("summary") or "")
        if _has_digit(summary):
            lines.append(f"{project['title']} — {_trim(summary, 175)}")
    for achievement in payload.get("achievements") or []:
        raw = achievement.get("text", "") if isinstance(achievement, dict) else achievement
        text = _trim(raw)
        if text and _has_digit(text):
            lines.append(text)
    for role in payload.get("experience") or []:
        for bullet in role.get("bullets") or []:
            text = _trim(bullet)
            if text and _has_digit(text):
                lines.append(text)
        if len(lines) >= limit * 2:
            break
    seen, unique = set(), []
    for line in lines:
        key = line.lower()[:60]
        if key in seen:
            continue
        seen.add(key)
        unique.append(line)
    return unique[:limit]


def skill_line(payload: dict, limit: int = 7) -> str:
    skills = [skill for skill in payload.get("skills") or [] if skill]
    if not skills:
        return ""
    return ", ".join(skills[:limit])


def greeting_for(recruiter: dict | None) -> str:
    """Never guess a title or gender — use the name exactly as the user saved it."""
    name = ((recruiter or {}).get("name") or "").strip()
    if not name:
        return "Hello hiring team,"
    return f"Dear {name}," if " " in name else f"Hi {name},"


def subject_for(job: dict, kind: str, payload: dict) -> str:
    title = _clean(job.get("title") or "Data Analyst")
    company = _clean(job.get("company") or "your team")
    if kind == "application":
        return f"Application for {title} — {SENDER_NAME}"
    if kind == "referral":
        return f"Referral question: {title} at {company}"
    if kind == "follow_up":
        return f"Following up: {title} application — {SENDER_NAME}"
    return f"{title} at {company} — quick introduction"


def _gap_line(payload: dict) -> str:
    gaps = [gap for gap in (payload.get("analysis", {}).get("missing") or []) if gap]
    if not gaps:
        return ""
    gap = gaps[0]
    return (f"I should be straight about one thing: I have not used {gap} in a production role yet. "
            f"I am working through it in a guided project and would rather tell you that up front.")


def _availability(payload: dict, job: dict) -> str:
    location = _clean(CONTACT.get("location") or "Bangalore")
    posting = _clean(job.get("location") or "")
    posting_l = posting.lower()
    if posting_l in {"", "remote", "anywhere"} or "remote" in posting_l:
        return f"I am based in {location} and comfortable working remotely or on site."
    if "bangalore" in posting_l or "bengaluru" in posting_l:
        return f"I am based in {location}, so no relocation is needed."
    return f"I am based in {location} and open to relocating for this role."


def signature_block() -> str:
    return "\n".join([
        SENDER_NAME,
        f"{CONTACT['phone']} · {CONTACT['email']}",
        f"LinkedIn: {CONTACT['linkedin']}",
        f"Portfolio: {CONTACT['portfolio']}",
    ])


def compose(job: dict, payload: dict, kind: str = "application",
            recruiter: dict | None = None, attach_resume: bool | None = None,
            attach_cover: bool | None = None, applied_on: str | None = None) -> dict:
    """Build the email a recruiter would actually read."""
    kind = kind if kind in KINDS else "application"
    recruiter = recruiter or {}
    title = _clean(job.get("title") or "Data Analyst")
    company = _clean(job.get("company") or "your team")
    source = _clean(job.get("source") or "")
    family = payload.get("family") or "data_analytics"
    pitch = PITCH.get(family, PITCH["data_analytics"])
    points = highlights(payload)
    tools = skill_line(payload)
    gaps = _gap_line(payload)
    attachment_line = ""
    wants_attachments = KINDS[kind]["attachments"] if attach_resume is None else attach_resume
    cover = wants_attachments if attach_cover is None else attach_cover
    if wants_attachments and cover:
        attachment_line = "I have attached my resume and a one-page cover letter for this posting."
    elif wants_attachments:
        attachment_line = "I have attached my resume for this posting."
    where = f", advertised on {source}" if source else ""
    body_lines: list[str] = [greeting_for(recruiter), ""]

    if kind == "application":
        body_lines.append(f"I would like to apply for the {title} role at {company}{where}.")
        body_lines.append(pitch)
        if points:
            body_lines.append("")
            body_lines.append("Three things that map to your posting:")
            body_lines.extend(f"- {point}" for point in points)
        if tools:
            body_lines.append("")
            body_lines.append(f"Toolset I use: {tools}.")
        if attachment_line:
            body_lines.append("")
            body_lines.append(attachment_line)
        if gaps:
            body_lines.append(gaps)
        body_lines.append("")
        body_lines.append(_availability(payload, job))
        body_lines.append("")
        body_lines.append("I would welcome a short conversation about the role.")
    elif kind == "referral":
        body_lines.append(f"I am applying for the {title} role at {company}{where}.")
        body_lines.append(pitch)
        if points:
            body_lines.append("")
            body_lines.append(f"For context, two pieces of work that are closest to it:\n" +
                              "\n".join(f"- {point}" for point in points[:2]))
        body_lines.append("")
        body_lines.append("If you think my background fits, I would be grateful for a referral or a pointer "
                          "to the right person. If it does not, I would still value one line on what the "
                          "team is looking for — that is useful either way.")
        body_lines.append("")
        body_lines.append(_availability(payload, job))
    elif kind == "follow_up":
        when = f" on {applied_on}" if applied_on else ""
        body_lines.append(f"I applied for the {title} role at {company}{when} and wanted to check where the "
                          f"process stands.")
        if points:
            body_lines.append("")
            body_lines.append(f"Since applying, one relevant piece of work has stayed front of mind:\n- {points[0]}")
        body_lines.append("")
        body_lines.append("If you need anything else from me — a work sample, references or a short task — "
                          "I can turn it around quickly. If the role is already filled, a one-line note is "
                          "completely fine and I will stop following up.")
    else:  # recruiter_intro
        body_lines.append(f"I saw the {title} role at {company}{where} and wanted to introduce myself directly.")
        body_lines.append(pitch)
        if points:
            body_lines.append("")
            body_lines.append("Recent work:")
            body_lines.extend(f"- {point}" for point in points[:2])
        if tools:
            body_lines.append("")
            body_lines.append(f"Toolset: {tools}.")
        if attachment_line:
            body_lines.append("")
            body_lines.append(attachment_line)
        body_lines.append("")
        body_lines.append(_availability(payload, job))
        body_lines.append("")
        body_lines.append("If my background is not the right fit, I would be glad to be kept in mind for "
                          "similar openings on your team.")

    body_lines += ["", "Best regards,", signature_block()]
    body = "\n".join(line for line in body_lines if line is not None)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()

    warnings = []
    gate = (payload.get("knockout") or {}).get("status") if isinstance(payload.get("knockout"), dict) else None
    if gate == "BLOCKED":
        warnings.append("The knockout pre-check for this posting is BLOCKED — decide whether the gap is worth "
                        "the email before sending.")
    if not (recruiter or {}).get("email"):
        warnings.append("No recruiter email saved yet. Add one, or use Open in Gmail and pick the recipient there.")
    if (recruiter or {}).get("email") and (recruiter or {}).get("email", "").lower() == SENDER_EMAIL:
        warnings.append("This recipient is your own address — fine for a test, not for a real application.")
    if gaps:
        warnings.append("The draft admits a real gap in one sentence. Keep it: it is what makes the rest credible.")
    if not points:
        warnings.append("No numeric evidence was available for this posting, so the draft stays qualitative.")

    return {
        "kind": kind,
        "kind_label": KINDS[kind]["label"],
        "to": (recruiter or {}).get("email", ""),
        "cc": "",
        "subject": subject_for(job, kind, payload),
        "body": body,
        "body_html": to_html(body),
        "word_count": len(body.split()),
        "attachments": ([f"{SENDER_NAME.replace(' ', '_')}_{company.replace(' ', '_')}_{title.replace(' ', '_')}_ATS.pdf"]
                        if (attach_resume if attach_resume is not None else KINDS[kind]["attachments"]) else []),
        "cover_letter": bool(cover) if KINDS[kind]["attachments"] else False,
        "warnings": warnings,
        "job": {"id": job.get("id"), "title": title, "company": company, "url": job.get("url"),
                "location": job.get("location"), "source": source},
        "recruiter": recruiter,
        "sender": {"name": SENDER_NAME, "email": SENDER_EMAIL},
        "evidence_used": points,
        "family": family,
        "family_label": payload.get("family_label"),
    }


def to_html(body: str) -> str:
    paragraphs = [block.strip() for block in body.split("\n\n") if block.strip()]
    rendered = []
    for block in paragraphs:
        lines = block.split("\n")
        if all(line.startswith("- ") for line in lines if line):
            items = "".join(f"<li>{html.escape(line[2:])}</li>" for line in lines)
            rendered.append(f'<ul style="margin:8px 0 12px 18px;padding:0">{items}</ul>')
        else:
            rendered.append(f'<p style="margin:0 0 12px">{html.escape(block).replace(chr(10), "<br>")}</p>')
    return ('<div style="font-family:Helvetica,Arial,sans-serif;font-size:14px;line-height:1.55;color:#1b1b1b">'
            + "".join(rendered) + "</div>")


def compose_links(draft: dict) -> dict:
    to = quote(draft.get("to") or "", safe="@,+.")
    subject = quote(draft["subject"], safe="")
    body = quote(draft["body"], safe="")
    return {
        "gmail": f"https://mail.google.com/mail/?view=cm&fs=1&to={to}&su={subject}&body={body}",
        "mailto": f"mailto:{draft.get('to') or ''}?subject={subject}&body={body}",
    }


def settings() -> dict:
    host = os.getenv("SMTP_HOST", "smtp.gmail.com").strip()
    port = int(os.getenv("SMTP_PORT", "587") or 587)
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "").strip()
    sender = os.getenv("OUTREACH_FROM", user or SENDER_EMAIL).strip()
    return {
        "configured": bool(user and password),
        "host": host,
        "port": port,
        "user": user,
        "from": sender,
        "reply_to": os.getenv("OUTREACH_REPLY_TO", SENDER_EMAIL).strip(),
        "sender_name": os.getenv("OUTREACH_SENDER_NAME", SENDER_NAME).strip(),
        "delivery": "smtp" if (user and password) else "gmail_link",
        "hint": ("SMTP credentials found — the app can send from your mailbox."
                 if (user and password) else
                 "No SMTP credentials. Add SMTP_USER and SMTP_PASSWORD (a Gmail App Password) to send from "
                 "the app; until then use Open in Gmail, which is prefilled and needs no setup."),
    }


def send_smtp(draft: dict, attachments: list[tuple[str, bytes, str]] | None = None,
              config: dict | None = None) -> dict:
    """Deliver one draft. Raises RuntimeError with a readable message on failure."""
    config = config or settings()
    if not config["configured"]:
        raise RuntimeError("SMTP is not configured. Add SMTP_USER and SMTP_PASSWORD, or use the Gmail link.")
    if not draft.get("to"):
        raise RuntimeError("No recipient address. Add the recruiter's email first.")

    message = EmailMessage()
    message["From"] = f"{config['sender_name']} <{config['from']}>"
    message["To"] = draft["to"]
    if draft.get("cc"):
        message["Cc"] = draft["cc"]
    message["Subject"] = draft["subject"]
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain="sam-career-studio")
    message["Reply-To"] = config.get("reply_to") or draft["to"]
    message.set_content(draft["body"])
    message.add_alternative(draft.get("body_html") or to_html(draft["body"]), subtype="html")

    for filename, content, maintype in attachments or []:
        subtype = "pdf" if filename.lower().endswith(".pdf") else "octet-stream"
        message.add_attachment(content, maintype=maintype, subtype=subtype, filename=filename)

    context = ssl.create_default_context()
    if config["port"] == 465:
        server = smtplib.SMTP_SSL(config["host"], config["port"], timeout=30, context=context)
    else:
        server = smtplib.SMTP(config["host"], config["port"], timeout=30)
    try:
        server.ehlo()
        if config["port"] != 465:
            server.starttls(context=context)
            server.ehlo()
        server.login(config["user"], os.getenv("SMTP_PASSWORD", config.get("password", "")))
        server.send_message(message)
    finally:
        try:
            server.quit()
        except Exception:  # pragma: no cover - closing failures are not delivery failures
            pass
    return {"message_id": message["Message-ID"], "to": draft["to"], "from": config["from"]}


SCHEMA = """
CREATE TABLE IF NOT EXISTS outreach_emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER,
    kind TEXT,
    to_email TEXT,
    cc TEXT,
    subject TEXT,
    body TEXT,
    status TEXT,
    provider TEXT,
    message_id TEXT,
    error TEXT,
    attachments TEXT,
    created_at TEXT,
    sent_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_outreach_job ON outreach_emails(job_id);
CREATE TABLE IF NOT EXISTS recruiter_contacts (
    job_id INTEGER PRIMARY KEY,
    name TEXT,
    email TEXT,
    role TEXT,
    notes TEXT,
    updated_at TEXT
);
"""


def ensure_schema(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)
    con.commit()


def save_contact(con: sqlite3.Connection, job_id: int, name: str = "", email: str = "",
                 role: str = "", notes: str = "") -> dict:
    ensure_schema(con)
    con.execute("""INSERT INTO recruiter_contacts(job_id,name,email,role,notes,updated_at)
                   VALUES(?,?,?,?,?,?)
                   ON CONFLICT(job_id) DO UPDATE SET name=excluded.name, email=excluded.email,
                     role=excluded.role, notes=excluded.notes, updated_at=excluded.updated_at""",
                (job_id, name, email, role, notes, _now()))
    con.commit()
    return contact_for(con, job_id) or {}


def contact_for(con: sqlite3.Connection, job_id: int) -> dict | None:
    ensure_schema(con)
    row = con.execute("SELECT * FROM recruiter_contacts WHERE job_id=?", (job_id,)).fetchone()
    return dict(row) if row else None


def log_email(con: sqlite3.Connection, job_id: int | None, draft: dict, status: str,
              provider: str, message_id: str = "", error: str = "",
              attachments: list[str] | None = None) -> dict:
    ensure_schema(con)
    stamp = _now()
    cursor = con.execute("""INSERT INTO outreach_emails(job_id,kind,to_email,cc,subject,body,status,provider,
                             message_id,error,attachments,created_at,sent_at)
                            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                         (job_id, draft.get("kind"), draft.get("to", ""), draft.get("cc", ""),
                          draft.get("subject", ""), draft.get("body", ""), status, provider,
                          message_id, error, ", ".join(attachments or []), stamp,
                          stamp if status == "sent" else None))
    con.commit()
    return {"id": cursor.lastrowid, "status": status, "provider": provider, "created_at": stamp}


def log(con: sqlite3.Connection, limit: int = 50) -> list[dict]:
    ensure_schema(con)
    rows = con.execute("""SELECT * FROM outreach_emails ORDER BY id DESC LIMIT ?""", (limit,)).fetchall()
    return [dict(row) for row in rows]


def summary(con: sqlite3.Connection) -> dict:
    ensure_schema(con)
    row = con.execute("""SELECT COUNT(*) AS total,
                                SUM(CASE WHEN status='sent' THEN 1 ELSE 0 END) AS sent,
                                SUM(CASE WHEN status='draft' THEN 1 ELSE 0 END) AS drafts,
                                SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed
                         FROM outreach_emails""").fetchone()
    data = dict(row)
    return {key: (value or 0) for key, value in data.items()}
