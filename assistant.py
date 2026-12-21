"""The AI desk: an assistant that answers from your own records.

Two brains, one contract:

* the **built-in** engine answers from the database with deterministic routes —
  it always works, needs no key and never invents a row;
* if ``GEMINI_API_KEY`` (Google AI Studio) or ``OPENAI_API_KEY`` is set, the
  same grounded facts are handed to the model for free-form questions, and the
  answer falls back to the built-in one if the call fails.

Every answer carries the rows it used, so any claim can be checked.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timezone

import mailbox

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

SUGGESTIONS = [
    "What has been sent so far, and to whom?",
    "Did anyone reply? What did they say?",
    "Which recruiter emails were found this week?",
    "Who is next in tomorrow's batch?",
    "What interviews are coming up?",
    "Which skills keep appearing in postings I don't have?",
    "What should I do today?",
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def facts(con: sqlite3.Connection) -> dict:
    """A compact, truthful snapshot of everything the assistant may talk about."""
    con.row_factory = sqlite3.Row
    mailbox.ensure_schema(con)
    import outreach_automation as automation
    import recruiter_leads as leads

    def count(sql: str, params: tuple = ()) -> int:
        return int(con.execute(sql, params).fetchone()[0] or 0)

    live_jobs = [dict(row) for row in con.execute(
        """SELECT id,title,company,location,match_score FROM live_scraped_jobs
           WHERE is_active=1 AND excluded_reason IS NULL
           ORDER BY COALESCE(match_score,0) DESC LIMIT 40""").fetchall()]
    pipeline = {row["status"]: row["n"] for row in con.execute(
        "SELECT status, COUNT(*) n FROM jobs GROUP BY status")}
    sent = [dict(row) for row in con.execute(
        """SELECT id,job_id,to_email,subject,status,kind,created_at,sent_at FROM outreach_emails
           WHERE status='sent' ORDER BY id DESC LIMIT 30""").fetchall()]
    replies = [dict(row) for row in con.execute(
        """SELECT r.id,r.job_id,r.from_email,r.from_name,r.subject,r.received_at,r.snippet,r.category,
                  r.needs_reply,r.handled,j.title,j.company
           FROM email_replies r LEFT JOIN live_scraped_jobs j ON j.id=r.job_id
           ORDER BY r.received_at DESC LIMIT 25""").fetchall()]
    lead_rows = leads.listing(con, limit=25)
    interviews_rows = [dict(row) for row in con.execute(
        "SELECT * FROM interviews ORDER BY scheduled_for ASC LIMIT 15").fetchall()]
    gap_rows = []
    try:
        import resume_insights as insights
        gap_rows = insights.gap_aggregate(con, days=30, minimum=2)[0].get("gaps", [])[:6]
    except Exception:
        gap_rows = []
    follow_rows = [dict(row) for row in con.execute(
        "SELECT job_id,follow_up_on,note FROM follow_ups ORDER BY follow_up_on ASC LIMIT 10").fetchall()]
    try:
        queue = [{"title": row.get("title"), "company": row.get("company"), "to": row.get("recruiter_email")}
                 for row in automation.candidates(con, limit=10, min_score=0)]
        automation_status = automation.status(con)
    except Exception:
        queue, automation_status = [], {}

    return {
        "generated_at": _now(),
        "totals": {
            "live_jobs": count("SELECT COUNT(*) FROM live_scraped_jobs WHERE is_active=1"),
            "pipeline": count("SELECT COUNT(*) FROM jobs"),
            "sent_all_time": count("SELECT COUNT(*) FROM outreach_emails WHERE status='sent'"),
            "sent_today": automation_status.get("sent_today", 0),
            "daily_cap": automation_status.get("cap", 20),
            "replies": count("SELECT COUNT(*) FROM email_replies"),
            "needs_reply": count("SELECT COUNT(*) FROM email_replies WHERE needs_reply=1 AND handled=0"),
            "leads_total": count("SELECT COUNT(*) FROM recruiter_leads"),
            "leads_pending": count("SELECT COUNT(*) FROM recruiter_leads WHERE status='new'"),
            "leads_approved": count("SELECT COUNT(*) FROM recruiter_leads WHERE status='approved'"),
            "interviews_upcoming": count(
                "SELECT COUNT(*) FROM interviews WHERE datetime(scheduled_for) >= datetime('now')"),
        },
        "pipeline_by_status": pipeline,
        "live_jobs": live_jobs,
        "sent": sent,
        "replies": replies,
        "leads": lead_rows,
        "interviews": interviews_rows,
        "queue": queue,
        "gaps": gap_rows,
        "follow_ups": follow_rows,
        "automation": {key: automation_status.get(key) for key in
                       ("cap", "sent_today", "remaining_today", "queue_size", "window", "configured",
                        "delivery", "in_window")},
    }


def _short(text: str, limit: int = 150) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def _date(value: str) -> str:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return moment.astimezone(timezone.utc).strftime("%d %b %Y")
    except Exception:
        return str(value or "")[:10]


def _sent_answer(data: dict) -> dict:
    sent = data["sent"]
    totals = data["totals"]
    if not sent:
        return {"answer": ("Nothing has been sent yet. The Outreach tab writes the email and the "
                           "automation sends it — but only to an address you saved or the leads tab "
                           "approved from a posting."),
                "citations": []}
    lines = [f"{totals['sent_all_time']} email(s) sent in total, {totals['sent_today']} today "
             f"(cap {totals['daily_cap']}/day). Most recent:"]
    citations = []
    for row in sent[:6]:
        lines.append(f"· {_date(row.get('sent_at') or row.get('created_at'))} — {row.get('to_email')} · "
                     f"{_short(row.get('subject'), 70)}")
        citations.append({"type": "email", "id": row["id"], "label": row.get("to_email") or ""})
    return {"answer": "\n".join(lines), "citations": citations}


def _replies_answer(data: dict) -> dict:
    replies = data["replies"]
    if not replies:
        return {"answer": ("No recruiter replies have been detected yet. The mailbox sync is read-only and "
                           "runs over IMAP; if it has not been configured, add SMTP_USER/SMTP_PASSWORD and "
                           "press Sync now in the AI desk tab."),
                "citations": []}
    pending = [row for row in replies if row["needs_reply"] and not row["handled"]]
    lines = [f"{data['totals']['replies']} reply(s) on record; {len(pending)} still need an answer."]
    if pending:
        lines.append("")
        lines.append("Waiting on you:")
        for row in pending[:4]:
            lines.append(f"· {row.get('from_name') or row.get('from_email')} — "
                         f"{mailbox.CATEGORIES.get(row['category'], row['category'])} "
                         f"({_date(row.get('received_at'))}): {_short(row.get('snippet'), 120)}")
    lines.append("")
    lines.append("Most recent, whatever the category:")
    for row in replies[:5]:
        label = mailbox.CATEGORIES.get(row["category"], row["category"])
        lines.append(f"· {label} — {row.get('company') or row.get('from_email')} · "
                     f"{_short(row.get('subject'), 60)} ({_date(row.get('received_at'))})")
    citations = [{"type": "reply", "id": row["id"], "label": row.get("subject") or ""} for row in replies[:6]]
    return {"answer": "\n".join(lines), "citations": citations}


def _leads_answer(data: dict) -> dict:
    leads = data["leads"]
    totals = data["totals"]
    if not leads:
        return {"answer": ("No intake addresses have been discovered yet. Run discovery in the AI desk tab: it "
                           "reads only addresses a posting or an employer page publishes, keeps the sentence "
                           "and URL as evidence, and never guesses a mailbox."),
                "citations": []}
    approved = [lead for lead in leads if lead["status"] == "approved"]
    pending = [lead for lead in leads if lead["status"] == "new"]
    lines = [f"{totals['leads_total']} address(es) discovered · {totals['leads_approved']} approved · "
             f"{totals['leads_pending']} waiting for your call."]
    if pending:
        lines.append("")
        lines.append("Pending approval:")
        for lead in pending[:5]:
            lines.append(f"· {lead['email']} — {lead.get('job_company') or lead.get('company') or ''} "
                         f"(score {lead['score']}) from {lead.get('source_kind')}")
    if approved:
        lines.append("")
        lines.append("Approved and usable in the batch:")
        for lead in approved[:5]:
            lines.append(f"· {lead['email']} — {lead.get('job_company') or lead.get('company') or ''}")
    citations = [{"type": "lead", "id": lead["id"], "label": lead["email"]} for lead in leads[:6]]
    return {"answer": "\n".join(lines), "citations": citations}


def _queue_answer(data: dict) -> dict:
    queue = data["queue"]
    automation = data.get("automation") or {}
    if not queue:
        return {"answer": ("Tomorrow's batch is empty: no live posting has an address yet. Either approve a "
                           "discovered lead, or save a recruiter email on a job card. The batch only sends to "
                           "addresses that exist in your records."),
                "citations": []}
    lines = [f"{len(queue)} posting(s) are queued. Today: {automation.get('sent_today', 0)}/"
             f"{automation.get('cap', 20)} used, window {automation.get('window', '09:30–19:00 IST')}, "
             f"delivery {automation.get('delivery', 'unknown')}."]
    for row in queue[:8]:
        lines.append(f"· {row.get('title')} — {row.get('company')} → {row.get('to')}")
    if not automation.get("configured"):
        lines.append("")
        lines.append("Note: SMTP is not configured on this deployment, so the batch will report every "
                     "candidate as skipped until SMTP_USER and SMTP_PASSWORD are set.")
    return {"answer": "\n".join(lines),
            "citations": [{"type": "queue", "id": index, "label": row.get("title") or ""}
                          for index, row in enumerate(queue[:8])]}


def _interviews_answer(data: dict) -> dict:
    rows = data["interviews"]
    if not rows:
        return {"answer": ("No interviews are on the tracker. When a recruiter proposes a time, paste their reply "
                           "into the Interviews tab — it extracts the slot and drafts the confirmation."),
                "citations": []}
    lines = ["Your interview rounds:"]
    for row in rows[:8]:
        lines.append(f"· {row.get('scheduled_for')} — {row.get('title') or 'Interview'} "
                     f"({row.get('company') or ''}) · {row.get('status')} · {row.get('mode')}")
    return {"answer": "\n".join(lines),
            "citations": [{"type": "interview", "id": row["id"], "label": row.get("title") or ""}
                          for row in rows[:8]]}


def _gaps_answer(data: dict) -> dict:
    gaps = data["gaps"]
    if not gaps:
        return {"answer": "No repeated requirement is missing across the current postings.", "citations": []}
    lines = ["Skills that keep appearing in live postings without evidence on your profile:"]
    for gap in gaps:
        suggestion = gap.get("suggestion") or {}
        lines.append(f"· {gap.get('gap')} — {gap.get('jobs')} posting(s), {gap.get('share')}%"
                     + (f". Next step: {suggestion.get('task')}" if suggestion else ""))
    return {"answer": "\n".join(lines),
            "citations": [{"type": "gap", "id": gap.get("gap"), "label": gap.get("gap")} for gap in gaps]}


def _pipeline_answer(data: dict) -> dict:
    by_status = data["pipeline_by_status"]
    if not by_status:
        return {"answer": "The pipeline is empty. Track a live job to start measuring anything.",
                "citations": []}
    lines = ["Pipeline: " + ", ".join(f"{status} {count}" for status, count in by_status.items())]
    follow = data["follow_ups"]
    if follow:
        lines.append("")
        lines.append("Follow-ups due:")
        for row in follow[:5]:
            lines.append(f"· job {row['job_id']} — {row['follow_up_on']}"
                         + (f" · {_short(row.get('note'), 80)}" if row.get("note") else ""))
    return {"answer": "\n".join(lines), "citations": []}


def _job_specific(con: sqlite3.Connection, data: dict, question: str) -> dict | None:
    lowered = question.lower()
    for job in data["live_jobs"]:
        company = (job.get("company") or "").lower()
        title = (job.get("title") or "").lower()
        if (company and company in lowered) or (title and title in lowered and len(title) > 5):
            sent = [row for row in data["sent"] if row.get("job_id") == job["id"]]
            replies = [row for row in data["replies"] if row.get("job_id") == job["id"]]
            leads = [lead for lead in data["leads"] if lead.get("job_id") == job["id"]]
            interviews = [row for row in data["interviews"] if row.get("job_id") == job["id"]]
            lines = [f"{job['title']} at {job['company']} — match {job.get('match_score') or '—'}%."]
            lines.append(f"Emails sent: {len(sent)}" + (f" (last to {sent[0]['to_email']})" if sent else ""))
            lines.append(f"Replies: {len(replies)}" +
                         (f" — {replies[0]['category']}: {_short(replies[0].get('snippet'), 120)}" if replies else ""))
            if leads:
                lines.append("Discovered addresses: " + ", ".join(f"{lead['email']} ({lead['status']})"
                                                                  for lead in leads[:3]))
            if interviews:
                lines.append("Interview: " + ", ".join(f"{row['scheduled_for']} ({row['status']})"
                                                       for row in interviews[:2]))
            if not sent and not leads:
                lines.append("Nothing has gone out for this posting and no address is on file — add one or "
                             "approve a discovered lead.")
            return {"answer": "\n".join(lines),
                    "citations": [{"type": "job", "id": job["id"], "label": f"{job['title']} · {job['company']}"}]}
    return None


def _next_actions(data: dict) -> dict:
    lines = []
    totals = data["totals"]
    if totals["needs_reply"]:
        lines.append(f"1. Answer {totals['needs_reply']} recruiter repl(y/ies) — they expire quickly.")
    if totals["leads_pending"]:
        lines.append(f"{len(lines) + 1}. Approve or reject {totals['leads_pending']} discovered address(es).")
    if not (data.get("automation") or {}).get("configured"):
        lines.append(f"{len(lines) + 1}. Add SMTP_USER and SMTP_PASSWORD so sending and reply sync switch on.")
    if totals["interviews_upcoming"]:
        lines.append(f"{len(lines) + 1}. Prep for {totals['interviews_upcoming']} upcoming interview(s) — "
                     f"each posting has a prep sheet in the Factory tab.")
    if data["gaps"]:
        lines.append(f"{len(lines) + 1}. Close the top gap: {data['gaps'][0].get('gap')}.")
    if not lines:
        lines.append("Run discovery, approve a couple of addresses, and let tomorrow's batch send. "
                     "Then this list will fill itself.")
    return {"answer": "\n".join(lines), "citations": []}


def builtin(con: sqlite3.Connection, question: str, data: dict | None = None) -> dict:
    data = data or facts(con)
    lowered = (question or "").lower()
    if not lowered.strip():
        return {"answer": "Ask me about your emails, replies, leads, interviews or what to do next.",
                "intent": "help", "citations": []}
    specific = _job_specific(con, data, question)
    routes = [
        ("replies", r"repl(y|ies|ied)|heard back|response|respond|what did (they|he|she|anyone) say|"
                    r"answer from|inbox", _replies_answer),
        ("sent", r"\bsent\b|send|emailed|outreach|what.*(went|go) out|to whom", _sent_answer),
        ("leads", r"lead|discover|recruiter email|address|found|harvest|scrap", _leads_answer),
        ("queue", r"queue|next batch|tomorrow|who.*next|cap|automation|daily", _queue_answer),
        ("interviews", r"interview|schedul|slot|calendar|round", _interviews_answer),
        ("gaps", r"gap|missing|skill|learn|roadmap", _gaps_answer),
        ("pipeline", r"pipeline|status|funnel|applied|progress|follow.?up", _pipeline_answer),
        ("actions", r"what should i do|next step|today|priority|todo", _next_actions),
    ]
    if specific and not re.search(r"lead|interview|queue|sent|reply|gap", lowered):
        return {**specific, "intent": "job"}
    for intent, pattern, handler in routes:
        if re.search(pattern, lowered):
            payload = handler(data) if handler is not _next_actions else _next_actions(data)
            return {**payload, "intent": intent}
    if specific:
        return {**specific, "intent": "job"}
    summary = (f"Right now: {data['totals']['live_jobs']} live postings, "
               f"{data['totals']['sent_all_time']} email(s) sent ({data['totals']['sent_today']} today), "
               f"{data['totals']['replies']} repl(y/ies) ({data['totals']['needs_reply']} awaiting you), "
               f"{data['totals']['leads_pending']} lead(s) pending approval, "
               f"{data['totals']['interviews_upcoming']} interview(s) upcoming.")
    return {"answer": summary + "\n\nTry: " + " · ".join(SUGGESTIONS[:3]), "intent": "overview",
            "citations": []}


def llm_available() -> tuple[str, str]:
    if os.getenv("GEMINI_API_KEY", "").strip():
        return "gemini", os.getenv("GEMINI_API_KEY", "").strip()
    if os.getenv("OPENAI_API_KEY", "").strip():
        return "openai", os.getenv("OPENAI_API_KEY", "").strip()
    return "", ""


def _prompt(question: str, data: dict) -> str:
    compact = {
        "totals": data["totals"],
        "pipeline": data["pipeline_by_status"],
        "recent_sent": data["sent"][:12],
        "replies": data["replies"][:12],
        "leads": data["leads"][:12],
        "interviews": data["interviews"][:8],
        "queue": data["queue"][:8],
        "gaps": data["gaps"],
        "automation": data["automation"],
    }
    return (
        "You are the assistant inside Sam Career Studio, a job-search tool. Answer the user's question "
        "using ONLY the JSON records below. Rules: quote real values; if the data does not contain the "
        "answer, say so plainly instead of guessing; never invent an employer, recruiter, reply, date or "
        "number; keep answers under 160 words; use short lines or bullets; refer to dates as DD Mon YYYY.\n\n"
        f"RECORDS:\n{json.dumps(compact, default=str)[:12000]}\n\nQUESTION: {question}"
    )


def _call_llm(provider: str, key: str, question: str, data: dict) -> str:
    import httpx

    prompt = _prompt(question, data)
    if provider == "gemini":
        response = httpx.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent",
            params={"key": key},
            json={"contents": [{"parts": [{"text": prompt}]}],
                  "generationConfig": {"temperature": 0.2, "maxOutputTokens": 500}},
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
        candidates = payload.get("candidates") or []
        if not candidates:
            raise RuntimeError("no candidates returned")
        return candidates[0]["content"]["parts"][0]["text"].strip()
    response = httpx.post(
        "https://api.openai.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": OPENAI_MODEL, "temperature": 0.2, "max_tokens": 500,
              "messages": [{"role": "user", "content": prompt}]},
        timeout=20,
    )
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"].strip()


def answer(con: sqlite3.Connection, question: str, use_llm: bool = True) -> dict:
    data = facts(con)
    built = builtin(con, question, data)
    provider, key = llm_available()
    needs_more_than_builtin = built["intent"] == "overview" and len(question.split()) > 4
    if use_llm and provider and (needs_more_than_builtin or os.getenv("ASSISTANT_ALWAYS_LLM", "0") == "1"):
        try:
            text = _call_llm(provider, key, question, data)
            if text:
                return {"answer": text, "intent": built["intent"], "citations": built["citations"],
                        "engine": provider, "used_llm": True,
                        "note": "Answered by the model from your own records; check the citation rows."}
        except Exception as error:  # noqa: BLE001 - fall back, never fail the question
            return {**built, "engine": "builtin", "used_llm": False,
                    "note": f"Model call failed ({str(error)[:140]}), so this is the built-in answer."}
    return {**built, "engine": "builtin", "used_llm": False,
            "note": ("" if provider else
                     "Built-in engine. Add GEMINI_API_KEY (Google AI Studio) or OPENAI_API_KEY for "
                     "free-form answers; the records it reads are identical.")}


def status(con: sqlite3.Connection) -> dict:
    provider, _key = llm_available()
    data = facts(con)
    return {
        "engine": provider or "builtin",
        "llm_ready": bool(provider),
        "model": GEMINI_MODEL if provider == "gemini" else OPENAI_MODEL if provider == "openai" else "",
        "suggestions": SUGGESTIONS,
        "totals": data["totals"],
        "mailbox": mailbox.settings(),
        "generated_at": data["generated_at"],
        "note": ("Answers are grounded in your own rows: emails, replies, leads, interviews and the "
                 "pipeline. Nothing is invented; if the data is missing, the answer says so."),
    }
