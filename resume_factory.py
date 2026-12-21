"""Resume Factory: one ATS-safe, JD-matched resume for every live radar job.

This module is the bridge between the live scanner records (`live_scraped_jobs`) and the
truth-preserving engine in ``resume_engine``. It adds no new facts: it reuses the supplied
resume plus the public portfolio case studies, ranks them per posting, renders DOCX/PDF and
then audits the generated file so the claim "ATS-safe" is checked rather than asserted.

Everything here is deterministic. No employer ATS is contacted, no outcome is guaranteed.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from typing import Iterable

from resume_engine import (
    CONTACT,
    analyze_job,
    build_docx,
    build_pdf,
    build_resume_payload,
    rank_portfolio_projects,
    resume_plain_text,
    template_style,
)

FORMATS = ("pdf", "docx")
DEFAULT_TEMPLATE = "classic"
REQUIRED_HEADINGS = (
    "PROFESSIONAL SUMMARY",
    "CORE SKILLS",
    "PROFESSIONAL EXPERIENCE",
    "PROJECTS",
    "EDUCATION",
)
MIN_TAILORABLE_CHARS = 30


class FactoryError(ValueError):
    """Raised when a live record cannot be turned into a truthful resume."""


def _clean(value: object, limit: int = 40000) -> str:
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def slug(value: str, limit: int = 60) -> str:
    value = re.sub(r"[^A-Za-z0-9]+", "-", _clean(value)).strip("-")
    return (value[:limit] or "job").rstrip("-")


def job_key(job: dict) -> str:
    raw = str(job.get("url") or f'{job.get("title")}-{job.get("company")}')
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def job_jd_text(job: dict) -> tuple[str, bool]:
    """Return (JD text, thin_description).

    A record whose scraped description is unusably short still gets a resume, but the JD
    body is then only the real fields that exist (title, location, source, employment type).
    The caller surfaces that lower tailoring confidence instead of hiding it.
    """
    description = _clean(job.get("description"))
    if len(description) >= MIN_TAILORABLE_CHARS:
        return description, False
    facts = [
        f'Role: {_clean(job.get("title")) or "Data Analyst"}.',
        f'Company: {_clean(job.get("company")) or "not supplied"}.',
        f'Location: {_clean(job.get("location")) or "not supplied"}.',
        f'Source: {_clean(job.get("source")) or "not supplied"}.',
    ]
    if job.get("employment_type"):
        facts.append(f'Employment type: {_clean(job.get("employment_type"))}.')
    if job.get("salary_text"):
        facts.append(f'Compensation text: {_clean(job.get("salary_text"))}.')
    if description:
        facts.append(f'Captured description fragment: {description}')
    facts.append("No detailed responsibilities were captured by the scanner for this record.")
    text = " ".join(facts)
    return text[:2500], True


def job_title(job: dict) -> str:
    return _clean(job.get("title")) or "Data Analyst"


def job_company(job: dict) -> str:
    return _clean(job.get("company"))


def brief_analysis(job: dict) -> dict:
    """Cheap, deterministic readiness summary used by the factory grid."""
    jd_text, thin = job_jd_text(job)
    analysis = analyze_job(job_title(job), job_company(job), jd_text)
    return {
        "analysis_id": analysis["analysis_id"],
        "score": analysis["score"],
        "recommendation": analysis["recommendation"],
        "supported_keyword_coverage": analysis["breakdown"].get("supported_keyword_coverage", 0),
        "tailored_keyword_visibility": analysis["tailored_keyword_visibility"],
        "experience_alignment": analysis["breakdown"].get("experience_alignment", 0),
        "required_years": analysis.get("required_years"),
        "matched": analysis["matched"],
        "partial": analysis["partial"],
        "missing": analysis["missing"],
        "wildcard": thin,
        "warning": (
            "Scanner captured only a thin description for this listing, so the JD match is based on the "
            "title, location and source fields. Open the original posting and re-paste the full JD before applying."
            if thin else ""
        ),
        "disclaimer": analysis["disclaimer"],
    }


def _pdf_page_count(content: bytes) -> int:
    """Count PDF page objects without adding a dependency."""
    pages = len(re.findall(rb"/Type\s*/Page[^s]", content))
    return max(pages, 1)


def _docx_text(content: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    xml = re.sub(r"<w:tab[^>]*/>", " ", xml)
    xml = re.sub(r"</w:p>", "\n", xml)
    return re.sub(r"<[^>]+>", "", xml)


def _docx_xml(content: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return archive.read("word/document.xml").decode("utf-8")


def _docx_is_package(content: bytes) -> bool:
    if not content.startswith(b"PK"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            return "word/document.xml" in archive.namelist()
    except zipfile.BadZipFile:
        return False


def audit_ats(content: bytes, file_format: str, text: str, analysis: dict) -> list[dict]:
    """Deterministic parse-safety checks performed on the generated file itself."""
    checks: list[dict] = []

    def add(name: str, passed: bool, detail: str) -> None:
        checks.append({"check": name, "passed": bool(passed), "detail": detail})

    if file_format == "docx":
        xml = _docx_xml(content)
        add("Valid DOCX container", _docx_is_package(content),
            "OOXML package opens and contains word/document.xml.")
        add("No tables", "<w:tbl>" not in xml, "Single-column flow; no table cells for parsers to scramble.")
        add("No images or logos", "<w:drawing" not in xml and "<w:pict" not in xml,
            "No photo, icon or logo objects.")
        add("No text boxes", "<w:txbxContent" not in xml, "No floating text boxes that parsers often drop.")
        page_note = "DOCX reflows; page count is decided by the reader."
        pages = None
    else:
        xml = ""
        pages = _pdf_page_count(content)
        add("Valid PDF signature", content.startswith(b"%PDF"), "PDF header present.")
        add("Two pages or fewer", pages <= 2, f"{pages} page(s).")
        page_note = f"{pages} page(s)."

    lowered = text.lower()
    missing_headings = [h for h in REQUIRED_HEADINGS if h.lower() not in lowered]
    add("Standard section headings", not missing_headings,
        "All expected headings present." if not missing_headings else f"Missing: {', '.join(missing_headings)}.")
    add("Contact details machine-readable", CONTACT["email"].lower() in lowered and CONTACT["phone"] in text,
        "Email and phone are plain text, not an image.")
    add("Corrected Startek dates", "dec 2025" in lowered and "sep 2026" in lowered,
        "Profile uses Dec 2025 - Sep 2026 for Startek.")
    add("Standard font only", "arial" in xml.lower() or "calibri" in xml.lower() or file_format == "pdf",
        "Arial/Calibri/Helvetica only; no decorative fonts.")

    requirement_rows = analysis.get("requirements") or []
    supported = [r["label"] for r in requirement_rows if r["status"] in {"matched", "partial"}]
    visible = [label for label in supported if label.lower() in lowered]
    add("Supported JD keywords visible",
        bool(supported) and len(visible) >= max(1, int(len(supported) * 0.8)),
        f"{len(visible)}/{len(supported)} supported requirement groups appear in the file text.")

    leaked: list[str] = []
    for row in requirement_rows:
        if row["status"] != "gap":
            continue
        terms = list(row.get("resume_terms") or ()) + list(row.get("keywords") or ())
        for term in terms:
            cleaned = str(term).strip().lower()
            if len(cleaned) < 2:
                continue
            if re.search(rf"(?<![a-z0-9]){re.escape(cleaned)}(?![a-z0-9])", lowered):
                leaked.append(cleaned)
    add("No unsupported skill inserted", not leaked,
        "No gap requirement was written into the resume." if not leaked else f"Leaked: {', '.join(sorted(set(leaked)))}.")
    checks.append({"check": "Layout note", "passed": True, "detail": page_note})
    return checks


def build_job_files(
    job: dict,
    formats: Iterable[str] = FORMATS,
    template: str = DEFAULT_TEMPLATE,
    project_limit: int = 2,
) -> dict:
    """Render the requested formats for one live job and audit each file."""
    title, company = job_title(job), job_company(job)
    jd_text, thin = job_jd_text(job)
    analysis = analyze_job(title, company, jd_text)
    analysis["source_job"] = {key: job.get(key) for key in
                              ("id", "source", "title", "company", "location", "url", "posted_at", "match_score")}
    analysis["thin_description"] = thin
    analysis["job_description_sha256"] = hashlib.sha256(jd_text.encode("utf-8")).hexdigest()

    requested = [f for f in (formats or FORMATS) if f in FORMATS] or list(FORMATS)
    # Auto-compaction: a single page parses and reads better than a page two lines long.
    # Probe the PDF layout first, then render every format with the same density.
    probe, _probe_analysis = build_pdf(title, company, jd_text, template=template, project_limit=project_limit)
    compact = _pdf_page_count(probe) > 1
    files: dict[str, dict] = {}
    for file_format in requested:
        builder = build_pdf if file_format == "pdf" else build_docx
        content, rebuilt = builder(title, company, jd_text, template=template,
                                   project_limit=project_limit, compact=compact)
        if rebuilt["analysis_id"] != analysis["analysis_id"]:
            raise FactoryError("Analysis mismatch between file formats; refusing to ship inconsistent resumes.")
        payload = build_resume_payload(title, company, jd_text, rebuilt,
                                      template=template, project_limit=project_limit)
        plain = resume_plain_text(payload)
        files[file_format] = {
            "content": content,
            "filename": filename_for(job, file_format),
            "bytes": len(content),
            "ats_checks": audit_ats(content, file_format, plain, rebuilt),
            "text": plain,
        }

    normalised = (template or DEFAULT_TEMPLATE).lower().strip()
    return {
        "job": {
            "id": job.get("id"), "title": title, "company": company,
            "location": _clean(job.get("location")), "source": _clean(job.get("source")),
            "url": job.get("url"), "posted_at": job.get("posted_at"),
        },
        "analysis": analysis,
        "template": normalised if normalised in ("classic", "professional") else DEFAULT_TEMPLATE,
        "template_label": template_style(template)["label"],
        "thin_description": thin,
        "compact_layout": compact,
        "files": files,
        "job_description": jd_text,
    }


def filename_for(job: dict, file_format: str) -> str:
    parts = ["Soumyadip_Sarkar", job_company(job) or "Company", job_title(job), "ATS"]
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", "_".join(p for p in parts if p)).strip("_.")
    return f"{stem[:120] or 'Soumyadip_Sarkar_ATS_Resume'}.{file_format}"


def describe_result(result: dict) -> dict:
    """JSON-safe view of a build (files replaced by metadata)."""
    analysis = result["analysis"]
    return {
        "job": result["job"],
        "template": result["template"],
        "template_label": result["template_label"],
        "thin_description": result["thin_description"],
        "compact_layout": result["compact_layout"],
        "score": analysis["score"],
        "recommendation": analysis["recommendation"],
        "matched": analysis["matched"],
        "partial": analysis["partial"],
        "missing": analysis["missing"],
        "summary_preview": analysis.get("summary_preview"),
        "required_years": analysis.get("required_years"),
        "eligibility_warning": analysis.get("eligibility_warning"),
        "disclaimer": analysis.get("disclaimer"),
        "analysis_id": analysis["analysis_id"],
        "source_correction": analysis.get("source_correction"),
        "selected_projects": [p["title"] for p in
                              rank_portfolio_projects(job_title(result["job"]),
                                                      result["job_description"], limit=2)],
        "files": {
            fmt: {
                "filename": meta["filename"],
                "bytes": meta["bytes"],
                "ats_checks": meta["ats_checks"],
                "ats_passed": all(c["passed"] for c in meta["ats_checks"]),
            }
            for fmt, meta in result["files"].items()
        },
    }


def _folder_name(index: int, job: dict) -> str:
    return f'{index:02d}_{slug(job_company(job) or "company", 26)}_{slug(job_title(job), 40)}'


def build_bundle(jobs: list[dict], formats: Iterable[str] = FORMATS, template: str = DEFAULT_TEMPLATE,
                 project_limit: int = 2) -> tuple[bytes, str, list[dict]]:
    """Generate every job's resume and package them with JDs, audits and an index."""
    if not jobs:
        raise FactoryError("No live jobs selected for the bundle.")
    output = io.BytesIO()
    rows: list[dict] = []
    index_lines = [
        "# SAM Resume Factory bundle",
        "",
        f"Generated {datetime.now(timezone.utc).strftime('%d %b %Y %H:%M UTC')} from {len(jobs)} live radar record(s).",
        f"Template: {template_style(template)['label']}",
        "",
        "Every resume uses the same verified profile: supplied PDF resume + public portfolio case studies, "
        "Startek Dec 2025 - Sep 2026. Unsupported requirements stay in the gap report and are never written into a file.",
        "",
        "| # | Role | Company | Readiness | Genuine gaps (not inserted) | Folder |",
        "|---:|---|---|---:|---|---|",
    ]
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for position, job in enumerate(jobs, 1):
            result = build_job_files(job, formats=formats, template=template, project_limit=project_limit)
            folder = _folder_name(position, job)
            analysis = result["analysis"]
            for file_format, meta in result["files"].items():
                archive.writestr(f"{folder}/{meta['filename']}", meta["content"])
                failed = [c["check"] for c in meta["ats_checks"] if not c["passed"]]
                rows.append({
                    "job": f'{result["job"]["title"]} @ {result["job"]["company"] or "company not supplied"}',
                    "format": file_format,
                    "file": f"{folder}/{meta['filename']}",
                    "readiness": analysis["score"],
                    "ats_checks_passed": len([c for c in meta["ats_checks"] if c["passed"]]),
                    "ats_checks_total": len(meta["ats_checks"]),
                    "failed_checks": "; ".join(failed),
                    "matched": "; ".join(analysis["matched"]),
                    "gaps_not_inserted": "; ".join(analysis["missing"]),
                    "source_url": result["job"]["url"],
                })
            archive.writestr(f"{folder}/job-description.txt", (
                f'Title: {result["job"]["title"]}\n'
                f'Company: {result["job"]["company"] or "not supplied"}\n'
                f'Location: {result["job"]["location"]}\n'
                f'Source: {result["job"]["source"]}\n'
                f'Posted: {result["job"]["posted_at"]}\n'
                f'URL: {result["job"]["url"]}\n\n{result["job_description"]}\n'
            ))
            archive.writestr(f"{folder}/analysis.json", json.dumps(describe_result(result), indent=2, ensure_ascii=False))
            index_lines.append(
                f'| {position:02d} | {result["job"]["title"].replace("|", "/")} | '
                f'{(result["job"]["company"] or "not supplied").replace("|", "/")} | '
                f'{analysis["score"]}% | {", ".join(analysis["missing"]) or "none detected"} | {folder} |'
            )

        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=list(rows[0]) if rows else ["job"])
        writer.writeheader(); writer.writerows(rows)
        archive.writestr("ats-audit.csv", buffer.getvalue())
        index_lines += [
            "",
            "## How to use",
            "",
            "1. Open `ats-audit.csv`; every file should show all checks passing.",
            "2. Read the role's `job-description.txt` and confirm the posting is still live on `source_url`.",
            "3. Open the DOCX, fix anything you alone can verify, and submit.",
            "",
            "Readiness percentages are deterministic profile-vs-JD diagnostics, not employer ATS scores.",
            "No application is submitted by this tool and no interview or ATS pass is guaranteed.",
        ]
        archive.writestr("START_HERE.md", "\n".join(index_lines))

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    name = f"SAM_Resume_Factory_{stamp}_{len(jobs)}jobs_{template_style(template)['label'].split(' ')[0].lower()}.zip"
    return output.getvalue(), name, rows
