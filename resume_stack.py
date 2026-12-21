"""Resume Stack: every generated file is recorded and linked to its application.

A resume without provenance is a file you cannot trust twice. This module stores one row
per generated document - which job, which layout, which analysis, the file's SHA-256 and
the readiness score - so the pipeline can show exactly what was sent to whom.
"""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS resume_artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER,
    job_url TEXT,
    job_title TEXT,
    company TEXT,
    template TEXT,
    family TEXT,
    readiness INTEGER,
    analysis_id TEXT,
    kind TEXT,
    file_format TEXT,
    filename TEXT,
    sha256 TEXT,
    bytes INTEGER,
    pipeline_job_id INTEGER,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_resume_artifacts_job ON resume_artifacts(job_id);
CREATE INDEX IF NOT EXISTS idx_resume_artifacts_created ON resume_artifacts(created_at);
"""


def ensure_schema(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)
    con.commit()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def record(con: sqlite3.Connection, result: dict, file_format: str, kind: str = "resume") -> dict:
    """Persist one generated document. Returns the stored row."""
    meta = (result.get("files") or {}).get(file_format) or (result.get("cover_letter") or {}).get(file_format)
    if not meta:
        raise ValueError("Nothing to record: unknown file")
    job = result.get("job") or {}
    content = meta.get("content") or b""
    row = {
        "job_id": job.get("id"), "job_url": job.get("url"), "job_title": job.get("title"),
        "company": job.get("company"), "template": result.get("template"),
        "family": result.get("family"), "readiness": (result.get("analysis") or {}).get("score"),
        "analysis_id": (result.get("analysis") or {}).get("analysis_id"),
        "kind": kind, "file_format": file_format, "filename": meta.get("filename"),
        "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content),
        "pipeline_job_id": None, "created_at": _now(),
    }
    con.execute(
        """INSERT INTO resume_artifacts(job_id,job_url,job_title,company,template,family,readiness,
            analysis_id,kind,file_format,filename,sha256,bytes,pipeline_job_id,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (row["job_id"], row["job_url"], row["job_title"], row["company"], row["template"], row["family"],
         row["readiness"], row["analysis_id"], row["kind"], row["file_format"], row["filename"],
         row["sha256"], row["bytes"], row["pipeline_job_id"], row["created_at"]),
    )
    con.commit()
    row["id"] = con.execute("SELECT last_insert_rowid()").fetchone()[0]
    return row


def record_many(con: sqlite3.Connection, result: dict, kinds: dict[str, list[str]]) -> list[dict]:
    stored = []
    for kind, formats in kinds.items():
        for file_format in formats:
            if kind == "resume" and file_format not in (result.get("files") or {}):
                continue
            if kind == "cover_letter" and file_format not in (result.get("cover_letter") or {}):
                continue
            stored.append(record(con, result, file_format, kind=kind))
    return stored


def listing(con: sqlite3.Connection, limit: int = 60) -> list[dict]:
    con.row_factory = sqlite3.Row
    rows = con.execute(
        """SELECT a.*, j.status AS pipeline_status, j.title AS pipeline_title
           FROM resume_artifacts a
           LEFT JOIN jobs j ON j.id = a.pipeline_job_id
           ORDER BY a.created_at DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    return [dict(row) for row in rows]


def attach(con: sqlite3.Connection, artifact_id: int, pipeline_job_id: int) -> dict:
    con.execute("UPDATE resume_artifacts SET pipeline_job_id=? WHERE id=?", (pipeline_job_id, artifact_id))
    con.commit()
    con.row_factory = sqlite3.Row
    row = con.execute("SELECT * FROM resume_artifacts WHERE id=?", (artifact_id,)).fetchone()
    if not row:
        raise ValueError("Artifact not found")
    return dict(row)


def for_job(con: sqlite3.Connection, job_id: int) -> list[dict]:
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT * FROM resume_artifacts WHERE job_id=? OR pipeline_job_id=? ORDER BY created_at DESC",
        (job_id, job_id),
    ).fetchall()
    return [dict(row) for row in rows]
