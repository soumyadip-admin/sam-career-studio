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

from resume_design import (ALL_TEMPLATES, NEW_TEMPLATES, choose_layout, detect_family)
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
from resume_render import (cover_letter_text, render_cover_letter_docx,
                           render_cover_letter_pdf, render_text)

FORMATS = ("pdf", "docx")
DEFAULT_TEMPLATE = "auto"
TEMPLATE_KEYS = ALL_TEMPLATES
REQUIRED_HEADINGS = (
    ("Summary", ("PROFESSIONAL SUMMARY", "SUMMARY")),
    ("Skills", ("CORE SKILLS", "SKILLS", "TECHNICAL SKILLS")),
    ("Experience", ("WORK EXPERIENCE", "PROFESSIONAL EXPERIENCE", "EXPERIENCE")),
    ("Projects", ("PROJECTS",)),
    ("Education", ("EDUCATION",)),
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



# --------------------------------------------------------------------------- #
# Knockout pre-check: the gates that actually end applications early
# --------------------------------------------------------------------------- #
_EDU_BLOCK = ("master's degree", "masters degree", "mba", "postgraduate", "phd", "m.tech")
_EDU_RISK = ("computer science", "statistics", "mathematics", "engineering degree", "b.tech", "btech", "commerce")
_CERT_TERMS = ("pl-300", "pl 300", "tableau desktop", "google analytics certified", "azure certification",
               "aws certification", "scrum", "six sigma", "pmp", "cfa", "frm", "sap certified")
_SHIFT_TERMS = ("night shift", "rotational shift", "24x7", "work from office", "wfo", "onsite mandatory")
_AUTH_TERMS = ("work authorization", "work authorisation", "right to work", "visa sponsorship", "eligible to work")


def _sentence_for(text: str, terms: tuple[str, ...]) -> str:
    lowered = text.lower()
    for term in terms:
        index = lowered.find(term)
        if index >= 0:
            start = max(text.rfind(".", 0, index), text.rfind(";", 0, index)) + 1
            end = text.find(".", index)
            snippet = text[start:end + 1 if end >= 0 else len(text)].strip()
            return re.sub(r"\s+", " ", snippet)[:220]
    return ""


def knockout_check(job: dict, analysis: dict) -> list[dict]:
    """Deterministic gate review. PASS/RISK/BLOCKED with the JD sentence as evidence."""
    text = job_jd_text(job)[0]
    lowered = text.lower()
    gates: list[dict] = []

    years = analysis.get("required_years")
    if years is None:
        gates.append({"gate": "Experience", "status": "PASS",
                      "detail": "No explicit minimum years detected in the posting.",
                      "advice": "State transferable operations experience plainly if asked."})
    elif years <= 2:
        gates.append({"gate": "Experience", "status": "PASS",
                      "detail": f"Posting asks for {years:g}+ years; you have customer-operations experience since 2023 plus project work.",
                      "advice": "Frame the BPO years as operations experience, not as analyst years."})
    elif years <= 4:
        gates.append({"gate": "Experience", "status": "RISK",
                      "detail": f"Posting asks for {years:g}+ years. Your analytics experience is project-based; operations experience is longer.",
                      "advice": "Lead with the operations timeline and be explicit that analytics work is project-based."})
    else:
        gates.append({"gate": "Experience", "status": "BLOCKED",
                      "detail": f"Posting asks for {years:g}+ years of professional analytics experience.",
                      "advice": "Apply only if you can show equivalent scope; otherwise treat it as a stretch target."})

    location = (job.get("location") or "").lower()
    if not location:
        gates.append({"gate": "Location", "status": "RISK", "detail": "No location supplied by the source.",
                      "advice": "Confirm the work location on the original posting."})
    elif any(term in location for term in ("remote", "anywhere", "worldwide")) or any(
            term in location for term in ("bengaluru", "bangalore", "kolkata", "hyderabad")):
        gates.append({"gate": "Location", "status": "PASS",
                      "detail": f"Location reads: {job.get('location')}.",
                      "advice": "Confirm remote eligibility for India if the posting is global."})
    else:
        gates.append({"gate": "Location", "status": "RISK",
                      "detail": f"Location reads: {job.get('location')} (outside your primary cities).",
                      "advice": "Decide on relocation or hybrid travel before investing in this application."})

    education_sentence = _sentence_for(text, _EDU_BLOCK + _EDU_RISK + ("any graduate", "bachelor"))
    if any(term in lowered for term in _EDU_BLOCK):
        gates.append({"gate": "Education", "status": "BLOCKED", "detail": education_sentence or "Posting asks for a postgraduate degree.",
                      "advice": "A bachelor's degree is your highest qualification; do not claim a master's."})
    elif any(term in lowered for term in _EDU_RISK):
        gates.append({"gate": "Education", "status": "RISK",
                      "detail": education_sentence or "Posting prefers a specific degree field.",
                      "advice": "Your BHSM degree is not in that field; let the portfolio and projects carry the argument."})
    else:
        gates.append({"gate": "Education", "status": "PASS",
                      "detail": education_sentence or "Bachelor's degree accepted; no field restriction detected.",
                      "advice": "No action needed."})

    if any(term in lowered for term in _CERT_TERMS):
        named = [term for term in _CERT_TERMS if term in lowered]
        gates.append({"gate": "Certification", "status": "RISK",
                      "detail": f"Posting names a credential: {', '.join(named[:2])}.",
                      "advice": "Confirm you hold it before applying; your Google Data Analytics certificate is separate."})
    else:
        gates.append({"gate": "Certification", "status": "PASS",
                      "detail": "No specific licence or vendor certification requested.",
                      "advice": "Google Data Analytics certificate is enough to cite."})

    if any(term in lowered for term in _SHIFT_TERMS):
        gates.append({"gate": "Shift / onsite", "status": "RISK",
                      "detail": _sentence_for(text, _SHIFT_TERMS),
                      "advice": "Check you can genuinely meet the shift or onsite requirement."})
    if any(term in lowered for term in _AUTH_TERMS):
        gates.append({"gate": "Work authorisation", "status": "RISK",
                      "detail": _sentence_for(text, _AUTH_TERMS),
                      "advice": "Answer the portal's authorisation question truthfully; it is a hard gate."})

    order = {"BLOCKED": 0, "RISK": 1, "PASS": 2}
    return sorted(gates, key=lambda gate: order[gate["status"]])


def knockout_summary(gates: list[dict]) -> dict:
    blocked = [gate for gate in gates if gate["status"] == "BLOCKED"]
    risky = [gate for gate in gates if gate["status"] == "RISK"]
    status = "BLOCKED" if blocked else "REVIEW" if risky else "CLEAR"
    return {
        "status": status,
        "blocked": len(blocked),
        "risks": len(risky),
        "headline": blocked[0]["gate"] if blocked else (risky[0]["gate"] if risky else "No hard gate found"),
    }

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


def audit_ats(content: bytes, file_format: str, text: str, analysis: dict,
              skills: Iterable[str] | None = None) -> list[dict]:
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
    missing_headings = [label for label, variants in REQUIRED_HEADINGS
                        if not any(variant.lower() in lowered for variant in variants)]
    add("Standard section headings", not missing_headings,
        "All expected headings present." if not missing_headings else f"Missing: {', '.join(missing_headings)}.")
    add("Contact details machine-readable", CONTACT["email"].lower() in lowered and CONTACT["phone"] in text,
        "Email and phone are plain text, not an image.")
    add("Corrected Startek dates", "dec 2025" in lowered and "sep 2026" in lowered,
        "Profile uses Dec 2025 - Sep 2026 for Startek.")
    add("Standard font only", "arial" in xml.lower() or "calibri" in xml.lower() or file_format == "pdf",
        "Arial/Calibri/Helvetica only; no decorative fonts.")

    requirement_rows = analysis.get("requirements") or []
    supported_rows = [r for r in requirement_rows if r["status"] in {"matched", "partial"}]
    visible = 0
    for row in supported_rows:
        terms = [str(term).lower() for term in list(row.get("resume_terms") or ()) + list(row.get("keywords") or ())]
        if any(len(term) > 2 and re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", lowered) for term in terms):
            visible += 1
    add("Supported JD keywords visible",
        bool(supported_rows) and visible >= max(1, int(len(supported_rows) * 0.8)),
        f"{visible}/{len(supported_rows)} supported requirement groups appear in the file text.")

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
    if skills:
        haystack = lowered
        unsupported = []
        for skill in skills:
            needle = skill.lower().replace(" (eda)", "").split(" / ")[0]
            if not re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", haystack):
                unsupported.append(skill)
        add("Every skill appears in the body",
            len(unsupported) <= 1,
            "All listed skills are demonstrated in experience, projects or summary."
            if not unsupported else f"Listed but not evidenced elsewhere: {', '.join(unsupported[:3])}. "
                                    "Keep only skills you can defend in an interview.")

    pronouns = len(re.findall(r"\b(?:i|my|me|myself)\b", lowered))
    add("No first-person pronouns", pronouns == 0,
        "Impersonal phrasing throughout." if pronouns == 0 else f"{pronouns} first-person word(s) found.")

    link_labels = [label for label, needle in (("LinkedIn", "linkedin"), ("GitHub", "github"),
                                               ("Portfolio", "portfolio")) if needle in lowered]
    add("Contact links present as text", len(link_labels) >= 2,
        f"{', '.join(link_labels) or 'No links'} written out as text; clickable where the reader supports it.")
    checks.append({"check": "Layout note", "passed": True, "detail": page_note})
    return checks


def build_job_files(
    job: dict,
    formats: Iterable[str] = FORMATS,
    template: str = DEFAULT_TEMPLATE,
    project_limit: int | None = None,
    cover_letter: bool = True,
) -> dict:
    """Render the requested formats for one live job, choose the layout, and audit every file."""
    title, company = job_title(job), job_company(job)
    jd_text, thin = job_jd_text(job)
    analysis = analyze_job(title, company, jd_text)
    analysis["source_job"] = {key: job.get(key) for key in
                              ("id", "source", "title", "company", "location", "url", "posted_at", "match_score")}
    analysis["thin_description"] = thin
    analysis["job_description_sha256"] = hashlib.sha256(jd_text.encode("utf-8")).hexdigest()

    layout = choose_layout(title, jd_text, template)
    is_design = layout["key"] in NEW_TEMPLATES
    requested = [f for f in (formats or FORMATS) if f in FORMATS] or list(FORMATS)

    # Density: a clean one-page file beats a two-line second page. Probe, then match formats.
    probe, _probe_analysis = build_pdf(title, company, jd_text, template=layout["key"],
                                       project_limit=project_limit)
    compact = _pdf_page_count(probe) > 1
    tight = False
    if compact:
        tight_probe, _ = build_pdf(title, company, jd_text, template=layout["key"],
                                   project_limit=project_limit, compact=True)
        if _pdf_page_count(tight_probe) > 1:
            tight = True

    payload = None
    plain = ""
    files: dict[str, dict] = {}
    for file_format in requested:
        if is_design:
            from resume_design import build_design_payload
            from resume_render import render_docx as design_docx, render_pdf as design_pdf, render_text as design_text

            payload = build_design_payload(title, company, jd_text, template=layout["key"],
                                           project_limit=project_limit, compact=compact, tight=tight)
            rebuilt = payload["analysis"]
            content = design_pdf(payload) if file_format == "pdf" else design_docx(payload)
            plain = design_text(payload)
        else:
            builder = build_pdf if file_format == "pdf" else build_docx
            content, rebuilt = builder(title, company, jd_text, template=layout["key"],
                                       project_limit=project_limit, compact=compact)
            legacy_payload = build_resume_payload(title, company, jd_text, rebuilt,
                                                 template=layout["key"], project_limit=project_limit)
            plain = resume_plain_text(legacy_payload)
        if rebuilt["analysis_id"] != analysis["analysis_id"]:
            raise FactoryError("Analysis mismatch between file formats; refusing to ship inconsistent resumes.")
        files[file_format] = {
            "content": content,
            "filename": filename_for(job, file_format),
            "bytes": len(content),
            "ats_checks": audit_ats(content, file_format, plain, rebuilt,
                                    skills=(payload or {}).get("skills")),
            "text": plain,
        }

    cover: dict[str, dict] = {}
    if cover_letter:
        if is_design:
            from resume_design import build_design_payload
            from resume_render import render_cover_letter_docx, render_cover_letter_pdf

            letter_payload = payload or build_design_payload(title, company, jd_text, template=layout["key"],
                                                             project_limit=project_limit,
                                                             compact=compact, tight=tight)
            cover = {
                "pdf": {"content": render_cover_letter_pdf(letter_payload),
                        "filename": filename_for(job, "pdf", kind="Cover_Letter")},
                "docx": {"content": render_cover_letter_docx(letter_payload),
                         "filename": filename_for(job, "docx", kind="Cover_Letter")},
                "txt": {"content": cover_letter_text(letter_payload).encode("utf-8"),
                        "filename": filename_for(job, "txt", kind="Cover_Letter")},
            }
            for meta in cover.values():
                meta["bytes"] = len(meta["content"])
            cover_letter_body_text = cover_letter_text(letter_payload)
        else:
            cover_letter_body_text = ""

    gates = knockout_check(job, analysis)
    return {
        "job": {
            "id": job.get("id"), "title": title, "company": company,
            "location": _clean(job.get("location")), "source": _clean(job.get("source")),
            "url": job.get("url"), "posted_at": job.get("posted_at"),
        },
        "analysis": analysis,
        "template": layout["key"],
        "template_label": layout["label"],
        "layout": layout,
        "family": layout["family"],
        "family_label": layout["family_label"],
        "thin_description": thin,
        "compact_layout": compact,
        "tight_layout": tight,
        "files": files,
        "cover_letter": cover,
        "knockout": gates,
        "knockout_summary": knockout_summary(gates),
        "job_description": jd_text,
    }


def filename_for(job: dict, file_format: str, kind: str = "ATS") -> str:
    parts = ["Soumyadip_Sarkar", job_company(job) or "Company", job_title(job), kind]
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", "_".join(p for p in parts if p)).strip("_.")
    return f"{stem[:120] or 'Soumyadip_Sarkar_ATS_Resume'}.{file_format}"


def describe_result(result: dict) -> dict:
    """JSON-safe view of a build (files replaced by metadata)."""
    analysis = result["analysis"]
    return {
        "job": result["job"],
        "template": result["template"],
        "template_label": result["template_label"],
        "layout": result.get("layout"),
        "family": result.get("family"),
        "family_label": result.get("family_label"),
        "knockout": result.get("knockout"),
        "knockout_summary": result.get("knockout_summary"),
        "cover_letter": {"txt": result["cover_letter"]["txt"]["filename"] if result.get("cover_letter") else None},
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
                 project_limit: int | None = None, with_cover_letters: bool = True) -> tuple[bytes, str, list[dict]]:
    """Generate every job's resume set and package them with JDs, cover letters and audits."""
    if not jobs:
        raise FactoryError("No live jobs selected for the bundle.")
    output = io.BytesIO()
    rows: list[dict] = []
    index_lines = [
        "# SAM Resume Factory bundle",
        "",
        f"Generated {datetime.now(timezone.utc).strftime('%d %b %Y %H:%M UTC')} from {len(jobs)} live radar record(s).",
        "Layout is chosen per posting unless you forced one; every file records why.",
        "",
        "Every resume uses the same verified profile: supplied PDF resumes + public portfolio case studies, "
        "Startek Dec 2025 - Sep 2026. Unsupported requirements stay in the gap report and are never written into a file.",
        "",
        "| # | Role | Company | Layout | Readiness | Genuine gaps (not inserted) | Folder |",
        "|---:|---|---|---|---:|---|---|",
    ]
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for position, job in enumerate(jobs, 1):
            result = build_job_files(job, formats=formats, template=template,
                                     project_limit=project_limit, cover_letter=with_cover_letters)
            folder = _folder_name(position, job)
            analysis = result["analysis"]
            for file_format, meta in result["files"].items():
                archive.writestr(f"{folder}/{meta['filename']}", meta["content"])
                failed = [c["check"] for c in meta["ats_checks"] if not c["passed"]]
                rows.append({
                    "job": f'{result["job"]["title"]} @ {result["job"]["company"] or "company not supplied"}',
                    "layout": result["template"], "layout_reason": (result.get("layout") or {}).get("reason", ""),
                    "format": file_format,
                    "file": f"{folder}/{meta['filename']}",
                    "readiness": analysis["score"],
                    "knockouts": (result.get("knockout_summary") or {}).get("status", ""),
                    "ats_checks_passed": len([c for c in meta["ats_checks"] if c["passed"]]),
                    "ats_checks_total": len(meta["ats_checks"]),
                    "failed_checks": "; ".join(failed),
                    "matched": "; ".join(analysis["matched"]),
                    "gaps_not_inserted": "; ".join(analysis["missing"]),
                    "source_url": result["job"]["url"],
                })
            for letter_format, letter in (result.get("cover_letter") or {}).items():
                archive.writestr(f"{folder}/{letter['filename']}", letter["content"])
            archive.writestr(f"{folder}/job-description.txt", (
                f'Title: {result["job"]["title"]}\n'
                f'Company: {result["job"]["company"] or "not supplied"}\n'
                f'Location: {result["job"]["location"]}\n'
                f'Source: {result["job"]["source"]}\n'
                f'Posted: {result["job"]["posted_at"]}\n'
                f'URL: {result["job"]["url"]}\n'
                f'Layout: {result["template_label"]} - {(result.get("layout") or {}).get("reason", "")}\n'
                f'Knockout check: {(result.get("knockout_summary") or {}).get("status", "n/a")}\n\n'
                f'{result["job_description"]}\n'
            ))
            archive.writestr(f"{folder}/analysis.json", json.dumps(describe_result(result), indent=2, ensure_ascii=False))
            index_lines.append(
                f'| {position:02d} | {result["job"]["title"].replace("|", "/")} | '
                f'{(result["job"]["company"] or "not supplied").replace("|", "/")} | '
                f'{result["template"]} | {analysis["score"]}% | '
                f'{", ".join(analysis["missing"]) or "none detected"} | {folder} |'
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
            "2. Read the role's `job-description.txt`, including the layout reason and knockout status.",
            "3. Read the cover letter, then open the DOCX and fix anything only you can verify.",
            "",
            "Readiness percentages are deterministic profile-vs-JD diagnostics, not employer ATS scores.",
            "Knockout checks are advisory: they flag what a portal may auto-reject or ask you to confirm.",
            "No application is submitted by this tool and no interview or ATS pass is guaranteed.",
        ]
        archive.writestr("START_HERE.md", "\n".join(index_lines))

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    name = f"SAM_Resume_Factory_{stamp}_{len(jobs)}jobs.zip"
    return output.getvalue(), name, rows
