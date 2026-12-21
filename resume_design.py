"""Design layer for the Resume Factory.

Everything here is presentation and *selection*: which of six layouts a posting
deserves, how its professional summary is composed, how skills are grouped, which
bullets and projects lead, and the order of certifications.

It never introduces a fact. Every sentence is assembled from the same verified
profile (the supplied PDF resumes plus the public portfolio case studies), and the
only thing that changes between two postings is ordering, emphasis and wording of
evidence the candidate already has.
"""
from __future__ import annotations

import io
import re
from datetime import datetime, timezone

from resume_engine import (
    ACHIEVEMENTS,
    BASE_SKILLS,
    CONTACT,
    COURSES,
    EDUCATION,
    EXPERIENCE,
    PROJECT,
    STARTEK_DATE_CORRECTION,
)

# --------------------------------------------------------------------------- #
# Families: which kind of posting is this, and how should it be answered?
# --------------------------------------------------------------------------- #
FAMILIES: dict[str, dict] = {
    "mis_reporting": {
        "label": "MIS / reporting",
        "layout": "shareable",
        "identity": (
            "MIS and reporting-focused analyst",
            "Reporting and MIS analyst",
        ),
        "context": (
            "Builds daily and monthly management reporting from large operational trackers, "
            "keeping definitions, validation rules and refresh routines consistent across teams.",
            "Turns tracker data into repeatable management reports, with validation rules and audit "
            "trails that keep numbers defensible.",
        ),
        "proof": (
            "Documented results include 30% less manual reporting time through Excel macro automation "
            "and 99.5% data accuracy across reporting systems.",
            "Automated a monthly reporting suite and implemented validation rules supporting 99.5% "
            "data accuracy across 700,000+ records.",
        ),
        "skill_groups": (
            ("Spreadsheets & Reporting", ("Advanced Excel", "Pivot Tables", "VLOOKUP", "Excel Macros",
                                          "Excel Automation", "Power Query", "Performance Reporting")),
            ("BI & Dashboards", ("Power BI", "Tableau", "Dashboard Development", "Data Visualization")),
            ("Data & Quality", ("SQL", "Data Validation", "Data Quality", "ETL Processes", "Data Entry",
                                "Database Management")),
            ("Tools", ("CRM", "Microsoft Office", "Technical Documentation")),
        ),
        "bullet_counts": (4, 4, 3, 2),
        "projects": 1,
        "achievements": False,
        "cert_order": ("excel", "google", "accenture", "powerbi"),
    },
    "operations": {
        "label": "Operations / process",
        "layout": "operations",
        "identity": (
            "Operations analyst with customer-operations experience",
            "Operations and performance-reporting analyst",
        ),
        "context": (
            "Has worked frontline service operations at Startek, Alorica and Teleperformance, turning "
            "CRM, billing and service data into performance reporting managers act on.",
            "Combines hands-on service-delivery experience with data quality, root-cause analysis and "
            "management reporting.",
        ),
        "proof": (
            "Investigated and resolved data discrepancies through root-cause analysis, improving data "
            "quality by 15% across 1,000+ customer records.",
            "Improved data quality by 15% at Alorica through root-cause analysis, and automated monthly "
            "reporting to remove 30% of manual effort.",
        ),
        "skill_groups": (
            ("Operations & Reporting", ("Performance Reporting", "CRM", "Data Quality", "Data Validation",
                                        "Technical Documentation")),
            ("Spreadsheets", ("Advanced Excel", "Pivot Tables", "VLOOKUP", "Excel Macros", "Power Query")),
            ("BI & Analysis", ("Power BI", "Tableau", "Dashboard Development", "SQL", "Exploratory Data Analysis (EDA)")),
            ("Statistics", ("Statistical Analysis", "Regression Analysis", "R")),
        ),
        "bullet_counts": (4, 4, 3, 2),
        "projects": 1,
        "achievements": True,
        "cert_order": ("google", "excel", "accenture", "powerbi"),
    },
    "bi_reporting": {
        "label": "BI / dashboarding",
        "layout": "modern",
        "identity": (
            "BI analyst focused on SQL-driven reporting and stakeholder-ready dashboards",
            "Dashboard-focused BI analyst",
        ),
        "context": (
            "Builds executive dashboards in Power BI and Tableau on top of validated SQL extracts, and "
            "documents the query and indexing changes behind faster reports.",
            "Designs KPI dashboards and reporting layers that hold up to stakeholder scrutiny, backed by "
            "documented data validation.",
        ),
        "proof": (
            "Worked across 700,000+ records in five industry datasets, with query and indexing changes "
            "linked to 25% faster report generation.",
            "Built dashboards covering 700,000+ records across automotive, financial, telecom, retail and "
            "aviation data, with 99.5% data accuracy through validation rules.",
        ),
        "skill_groups": (
            ("BI & Visualization", ("Power BI", "Tableau", "Dashboard Development", "Data Visualization")),
            ("SQL & Data", ("SQL", "SQL Joins", "Window Functions", "ETL Processes", "Database Management",
                            "Data Validation", "Data Quality")),
            ("Analysis", ("R", "Regression Analysis", "Statistical Analysis", "Exploratory Data Analysis (EDA)")),
            ("Reporting & Tools", ("Advanced Excel", "Power Query", "Performance Reporting", "CRM")),
        ),
        "bullet_counts": (3, 4, 2, 2),
        "projects": 2,
        "achievements": False,
        "cert_order": ("google", "accenture", "powerbi", "excel"),
    },
    "technical_analytics": {
        "label": "Technical analytics",
        "layout": "technical",
        "identity": (
            "Data analyst with a SQL-first, reproducibility-minded approach",
            "Analytics-focused analyst working close to the warehouse and BI layer",
        ),
        "context": (
            "Works from relational schemas outward: joins, aggregations and window functions to extract "
            "and validate data, then dashboards and documented assumptions on top.",
            "Builds analysis end to end - schema design, SQL extraction, validation and visual delivery - "
            "and documents the query changes that make reports faster.",
        ),
        "proof": (
            "Designed a relational schema and wrote 20+ analytical SQL queries over 80,000+ flight "
            "bookings, and documented indexing changes linked to 25% faster reporting.",
            "Handled 700,000+ records end to end with SQL joins, window functions and validation rules, "
            "supporting 99.5% data accuracy across reporting systems.",
        ),
        "skill_groups": (
            ("Languages & Libraries", ("SQL", "R", "Advanced Excel", "Power Query")),
            ("SQL Techniques", ("SQL Joins", "Window Functions", "Database Management", "ETL Processes")),
            ("BI & Visualization", ("Power BI", "Tableau", "Dashboard Development", "Data Visualization")),
            ("Quality & Analysis", ("Data Validation", "Data Quality", "Exploratory Data Analysis (EDA)",
                                    "Statistical Analysis", "Regression Analysis")),
        ),
        "bullet_counts": (2, 3, 2, 2),
        "projects": 3,
        "achievements": False,
        "cert_order": ("google", "accenture", "excel", "powerbi"),
    },
    "finance_risk": {
        "label": "Finance / risk analytics",
        "layout": "shareable",
        "identity": (
            "Risk and finance-focused data analyst",
            "Analytical analyst with financial-risk project depth",
        ),
        "context": (
            "Analysed 120,000+ loan records to surface pre-default patterns, engineering risk tiers in SQL "
            "and building dashboards that show risk distribution, alongside fraud-adjacent data quality work.",
            "Works on credit and risk questions with SQL, R and dashboarding, with a documented bias toward "
            "validation and auditability.",
        ),
        "proof": (
            "Engineered risk tiers in SQL over 120,000+ loan records and built dashboards visualising risk "
            "distribution, with 99.5% data accuracy supported by validation rules.",
            "Built regression models explaining 72% of price variance and analysed 120,000+ loan records, "
            "maintaining 99.5% data accuracy through validation rules.",
        ),
        "skill_groups": (
            ("Risk & Analysis", ("SQL", "SQL Joins", "Window Functions", "Regression Analysis",
                                 "Statistical Analysis", "Exploratory Data Analysis (EDA)")),
            ("Reporting & BI", ("Power BI", "Tableau", "Dashboard Development", "Performance Reporting")),
            ("Data Quality", ("Data Validation", "Data Quality", "ETL Processes", "Database Management")),
            ("Spreadsheets & Tools", ("Advanced Excel", "Pivot Tables", "Power Query", "R", "CRM")),
        ),
        "bullet_counts": (3, 4, 2, 2),
        "projects": 2,
        "achievements": False,
        "cert_order": ("google", "accenture", "excel", "powerbi"),
    },
    "data_analytics": {
        "label": "Data analytics (general)",
        "layout": "shareable",
        "identity": (
            "Data analyst with operations experience and hands-on reporting projects",
            "Data analyst focused on reporting accuracy and decision-ready dashboards",
        ),
        "context": (
            "Built Power BI and Excel dashboards, used SQL to extract and validate data, and translated "
            "findings into management reporting.",
            "Combines dashboard building with data validation and root-cause analysis, and documents "
            "assumptions so results can be reproduced.",
        ),
        "proof": (
            "Google Data Analytics certified, with documented data quality, root-cause analysis and "
            "technical communication work across 700,000+ records.",
            "Delivered reporting across 700,000+ records with 99.5% data accuracy and 30% less manual "
            "reporting time.",
        ),
        "skill_groups": (
            ("Data & SQL", ("SQL", "SQL Joins", "Window Functions", "Database Management", "ETL Processes")),
            ("BI & Visualization", ("Power BI", "Tableau", "Dashboard Development", "Data Visualization")),
            ("Spreadsheets", ("Advanced Excel", "Pivot Tables", "VLOOKUP", "Excel Macros", "Power Query")),
            ("Statistics & Quality", ("R", "Exploratory Data Analysis (EDA)", "Statistical Analysis",
                                      "Regression Analysis", "Data Validation", "Data Quality")),
        ),
        "bullet_counts": (3, 4, 2, 2),
        "projects": 2,
        "achievements": False,
        "cert_order": ("google", "excel", "accenture", "powerbi"),
    },
}

FAMILY_ORDER = ("technical_analytics", "operations", "finance_risk", "bi_reporting", "mis_reporting", "data_analytics")

# --------------------------------------------------------------------------- #
# Layouts: structural differences only. No colour, no icons, no columns.
# --------------------------------------------------------------------------- #
LAYOUTS: dict[str, dict] = {
    "shareable": {
        "label": "Shareable ATS - Harvard style",
        "header": "center",
        "name_caps": True,
        "headline_style": "accent",
        "skill_style": "grouped",
        "dates": "tab",
        "sections": ("summary", "skills", "experience", "projects", "education", "certifications", "languages"),
        "density": 1.0,
    },
    "modern": {
        "label": "Modern ATS - left aligned",
        "header": "left",
        "name_caps": False,
        "headline_style": "italic",
        "skill_style": "grouped_compact",
        "dates": "tab",
        "sections": ("summary", "skills", "experience", "projects", "education", "certifications", "languages"),
        "density": 1.0,
    },
    "technical": {
        "label": "Technical compact ATS",
        "header": "left",
        "name_caps": False,
        "headline_style": "mono",
        "skill_style": "matrix",
        "dates": "tab",
        "sections": ("skills", "summary", "projects", "experience", "education", "certifications", "languages"),
        "density": 0.95,
    },
    "operations": {
        "label": "Operations / achievements ATS",
        "header": "center",
        "name_caps": True,
        "headline_style": "accent",
        "skill_style": "grouped",
        "dates": "tab",
        "sections": ("summary", "achievements", "experience", "skills", "projects", "education", "certifications"),
        "density": 1.0,
    },
}

MANUAL_TEMPLATES = ("classic", "professional")
NEW_TEMPLATES = tuple(LAYOUTS)
ALL_TEMPLATES = ("auto",) + NEW_TEMPLATES + MANUAL_TEMPLATES
DEFAULT_TEMPLATE = "auto"

# Signals used to route a posting to a family. Deterministic and explainable.
_SIGNALS: dict[str, tuple[tuple[str, ...], float]] = {
    "technical_analytics": ((
        "analytics engineer", "data engineer", "bi developer", "etl", "pipeline", "dbt", "airflow",
        "spark", "databricks", "snowflake", "warehouse", "python", "pandas", "api", "json",
        "aws", "azure", "gcp", "cloud", "data platform", "dimensional", "data model",
    ), 1.0),
    "operations": ((
        "mis executive", "operations analyst", "operation executive", "process excellence",
        "process improvement", "root cause", "sla", "service delivery", "back office", "wfm",
        "workforce", "capacity planning", "customer operations", "business process", "bpo",
        "quality assurance", "reporting analyst", "team lead",
    ), 1.0),
    "finance_risk": ((
        "loan", "credit", "risk", "banking", "bank", "insurance", "fraud", "default", "portfolio",
        "underwriting", "treasury", "nbfc", "financial services", "aml", "kyc",
    ), 1.0),
    "bi_reporting": ((
        "business intelligence", "bi analyst", "dashboard", "tableau", "power bi", "looker",
        "data visualization", "kpi", "stakeholder", "reporting layer", "metrics",
    ), 1.0),
    "mis_reporting": ((
        "mis", "advanced excel", "pivot table", "vlookup", "xlookup", "macro", "power query",
        "management reporting", "daily report", "monthly report", "report generation",
        "spreadsheet", "data entry",
    ), 1.0),
}


def _hits(text: str, terms: tuple[str, ...]) -> list[str]:
    lowered = text.lower()
    return [term for term in terms if re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", lowered)]


def detect_family(title: str, description: str) -> tuple[str, dict]:
    """Route a posting to a role family and explain the decision in plain words."""
    hay = f"{title} {description}"
    title_l = (title or "").lower()
    scores: dict[str, list[str]] = {}
    for family, (terms, weight) in _SIGNALS.items():
        found = _hits(hay, terms)
        # A "Python preferred / AWS is a plus" line should not outvote the core stack.
        strong = []
        for term in found:
            index = hay.lower().find(term)
            window = hay.lower()[max(0, index - 90):index]
            if re.search(r"(preferred|plus|bonus|nice to have|good to have|added advantage)", window):
                continue
            strong.append(term)
        scores[family] = strong if family == "technical_analytics" else found
    # Title evidence outranks description noise, so weight it twice.
    title_scores = {family: _hits(title_l, terms) for family, (terms, _w) in _SIGNALS.items()}

    def total(family: str) -> float:
        return len(scores.get(family, [])) + 2 * len(title_scores.get(family, []))

    ranked = sorted(FAMILY_ORDER, key=lambda family: (total(family), -FAMILY_ORDER.index(family)), reverse=True)
    best = ranked[0]
    if total(best) == 0:
        best = "data_analytics"
    # The technical layout only wins on real tooling depth, not on one "nice to have" line.
    if best == "technical_analytics" and total(best) < 3:
        remaining = [family for family in ranked if family != "technical_analytics"]
        best = next((family for family in remaining if total(family) > 0), "data_analytics")
    evidence = (title_scores.get(best, []) + scores.get(best, []))[:5]
    reason = (
        f"Routed to {FAMILIES[best]['label']} because the posting names "
        + ", ".join(sorted(set(evidence)))
        + "."
        if evidence else
        "General analytics signal only, so the neutral analytics profile is used."
    )
    return best, {
        "family": best,
        "family_label": FAMILIES[best]["label"],
        "reason": reason,
        "signals": sorted(set(evidence)),
        "scores": {family: total(family) for family in FAMILIES},
    }


def choose_layout(title: str, description: str, requested: str = "auto") -> dict:
    """Pick a layout. 'auto' follows the role family; anything else is obeyed as-is."""
    family, meta = detect_family(title, description)
    requested = (requested or "auto").lower().strip()
    if requested in NEW_TEMPLATES:
        return {
            "key": requested, "label": LAYOUTS[requested]["label"], "auto": False,
            "family": family, "family_label": meta["family_label"],
            "reason": f"{LAYOUTS[requested]['label']} chosen manually; posting routed to {meta['family_label']}.",
        }
    if requested in MANUAL_TEMPLATES:
        return {
            "key": requested, "label": {"classic": "Classic ATS", "professional": "Professional ATS"}[requested],
            "auto": False, "family": family, "family_label": meta["family_label"],
            "reason": f"Legacy {requested} template chosen manually for {meta['family_label']}.",
        }
    key = FAMILIES[family]["layout"]
    return {
        "key": key, "label": LAYOUTS[key]["label"], "auto": True,
        "family": family, "family_label": meta["family_label"], "reason": meta["reason"],
    }


# --------------------------------------------------------------------------- #
# Selection helpers
# --------------------------------------------------------------------------- #
def _analysis_hits(analysis: dict | None) -> set[str]:
    if not analysis:
        return set()
    supported = set()
    for row in analysis.get("requirements", []):
        if row.get("status") in {"matched", "partial"}:
            supported.update(row.get("resume_terms") or ())
            supported.add(row.get("label", ""))
    return {item.lower() for item in supported if item}


def group_skills(family: str, analysis: dict | None, limit: int = 7) -> list[tuple[str, list[str]]]:
    """Return grouped skills, JD-matched items first inside each group, capped for scannability."""
    supported = _analysis_hits(analysis)
    base = set(BASE_SKILLS)
    groups: list[tuple[str, list[str]]] = []
    for label, items in FAMILIES[family]["skill_groups"]:
        allowed = [item for item in items if item in base or item.replace(" (EDA)", "") in " ".join(BASE_SKILLS).lower()]
        ranked = sorted(allowed, key=lambda item: (0 if item.lower() in supported else 1, items.index(item)))
        kept = ranked[:limit]
        if kept:
            groups.append((label, kept))
    return groups


def order_courses(family: str, courses: list[str] | None = None) -> list[str]:
    courses = list(courses or COURSES)
    order = FAMILIES[family]["cert_order"]
    keywords = {
        "google": ("google",), "excel": ("microsoft excel", "excel"), "accenture": ("accenture",),
        "powerbi": ("power bi",),
    }

    def rank(course: str) -> tuple[int, int]:
        lowered = course.lower()
        for position, key in enumerate(order):
            if any(term in lowered for term in keywords.get(key, ())):
                return position, 0
        return len(order), 1

    return sorted(courses, key=rank)


def achievements_for(family: str) -> list[dict]:
    if not FAMILIES[family]["achievements"]:
        return []
    return ACHIEVEMENTS[:4]


def compose_summary(family: str, analysis: dict | None, projects: list[dict], variant: int = 0) -> str:
    """Four-slot summary: identity, evidence from this JD, context, proof + certification."""
    data = FAMILIES[family]
    supported = [row for row in (analysis or {}).get("requirements", [])
                 if row.get("status") in {"matched", "partial"}]
    tools: list[str] = []
    for row in supported:
        for term in row.get("resume_terms") or ():
            if term and term not in tools:
                tools.append(term)
    preferred = ["SQL", "Advanced Excel", "Power BI", "Tableau", "Power Query", "Pivot Tables",
                 "Dashboard Development", "Data Validation", "R", "CRM", "ETL Processes", "Data Quality"]
    ordered_tools = [tool for tool in preferred if tool in tools] or tools[:5]
    ordered_tools = ordered_tools[:4]
    if not ordered_tools:
        ordered_tools = ["Advanced Excel", "SQL", "Power BI", "Tableau"]
    display = {
        "Dashboard Development": "dashboards", "Performance Reporting": "performance reporting",
        "Data Quality": "data quality", "Data Validation": "data validation",
        "ETL Processes": "ETL", "Database Management": "database management",
        "Exploratory Data Analysis (EDA)": "EDA", "Regression Analysis": "regression analysis",
        "Statistical Analysis": "statistical analysis", "Microsoft Office": "Microsoft Office",
    }
    ordered_tools = [display.get(tool, tool) for tool in ordered_tools]
    if len(ordered_tools) > 1:
        tool_phrase = ", ".join(ordered_tools[:-1]) + f" and {ordered_tools[-1]}"
    else:
        tool_phrase = ordered_tools[0]

    identity = data["identity"][variant % len(data["identity"])]
    context = data["context"][variant % len(data["context"])]
    proof = data["proof"][variant % len(data["proof"])]
    domain = ""
    if projects:
        first = projects[0]["title"].lower()
        if "loan" in first or "financial" in first:
            domain = " On the financial side, worked 120,000+ loan records to expose pre-default risk patterns."
        elif "churn" in first:
            domain = " Customer-analytics work includes churn segmentation across 7,043 telecom customers."
        elif "retail" in first:
            domain = " Retail analytics work covers 500,000+ transactions and seasonal performance patterns."
        elif "flight" in first:
            domain = " Travel analytics work covers 80,000+ bookings with 20+ analytical SQL queries."

    sentence_one = f"{identity}, working with {tool_phrase}."
    sentence_two = context
    sentence_three = proof
    summary = " ".join([sentence_one, sentence_two + domain, sentence_three,
                        "Google Data Analytics certified."]).strip()
    summary = re.sub(r"\s+", " ", summary)
    if len(summary) > 460:
        summary = summary[: summary.rfind(".", 0, 460) + 1]
    return summary


def bullet_counts(family: str) -> tuple[int, int, int, int]:
    return FAMILIES[family]["bullet_counts"]


def project_limit(family: str) -> int:
    return FAMILIES[family]["projects"]


def headline(job_title: str) -> str:
    """Normalise a scraped title without inflating seniority."""
    value = re.sub(r"<[^>]+>", " ", job_title or "")
    value = re.sub(r"\((?:remote|hybrid|onsite|on-site|contract|full[- ]time|part[- ]time|urgent)\)", " ", value, flags=re.I)
    value = re.sub(r"\b(?:remote|hybrid|onsite|on-site|urgent hiring|immediate joiner|apply now)\b", " ", value, flags=re.I)
    value = re.sub(r"\b(?:fresher|freshers)\b", " ", value, flags=re.I)
    value = re.sub(r"\s*[-|/]\s*(?:contract|full[- ]time|part[- ]time|internship)\b", " ", value, flags=re.I)
    value = re.sub(r"\s+", " ", value).strip(" -|,/:")
    value = re.sub(r"\s{2,}", " ", value)
    return value[:90] or "Data Analyst"


def contact_links() -> list[tuple[str, str]]:
    return [
        ("LinkedIn", CONTACT["linkedin"]),
        ("GitHub", CONTACT["github"]),
        ("Portfolio", CONTACT["portfolio"]),
    ]


# --------------------------------------------------------------------------- #
# Payload: one verified profile, re-arranged for one posting
# --------------------------------------------------------------------------- #
def _keyword_terms(analysis: dict) -> list[str]:
    terms: list[str] = []
    for row in analysis.get("requirements", []):
        if row.get("status") in {"matched", "partial"}:
            terms.extend(row.get("keywords") or ())
    return terms


def _rank(items: list[str], terms: list[str]) -> list[str]:
    lowered = [term.lower() for term in terms if len(term) > 2]

    def score(item: str) -> tuple[int, int]:
        text = item.lower()
        return sum(1 for term in lowered if term in text), len(item)

    return sorted(items, key=score, reverse=True)


def build_design_payload(job_title: str, company: str, description: str, template: str = "auto",
                         project_limit: int | None = None, compact: bool = False,
                         tight: bool = False) -> dict:
    from resume_engine import analyze_job, rank_portfolio_projects

    analysis = analyze_job(job_title, company, description)
    layout = choose_layout(job_title, description, template or "auto")
    family = layout["family"]
    terms = _keyword_terms(analysis)

    clean_headline = headline(job_title)
    limit = project_limit if project_limit is not None else project_limit_for(family)
    if compact:
        limit = min(limit, 2)
    projects = rank_portfolio_projects(clean_headline, description, limit=limit)

    counts = bullet_counts(family)
    if compact:
        counts = tuple(max(2, count - 1) for count in counts)
    experience = []
    for index, role in enumerate(EXPERIENCE):
        ranked = _rank(list(role["bullets"]), terms)
        experience.append({**role, "bullets": ranked[: counts[index]]})
    project_bullet_cap = 3 if family == "operations" else 2
    if compact:
        project_bullet_cap = max(2, project_bullet_cap - 1)
    project_bullets = _rank(list(PROJECT["bullets"]), terms)[:project_bullet_cap]

    groups = group_skills(family, analysis)
    achievements = achievements_for(family)
    if compact:
        achievements = achievements[:3]
    variant = sum(ord(ch) for ch in str(analysis["analysis_id"])) % 2
    summary = compose_summary(family, analysis, projects, variant=variant)

    return {
        "name": CONTACT["name"],
        "headline": clean_headline,
        "contact": CONTACT,
        "links": contact_links(),
        "summary": summary,
        "skills": [skill for _label, items in groups for skill in items],
        "skill_groups": groups,
        "experience": experience,
        "project": {**PROJECT, "bullets": project_bullets},
        "portfolio_projects": projects,
        "achievements": achievements,
        "education": EDUCATION,
        "courses": order_courses(family),
        "languages": "English | Bengali | Hindi",
        "layout": layout,
        "layout_key": layout["key"],
        "layout_config": LAYOUTS[layout["key"]],
        "family": family,
        "family_label": layout["family_label"],
        "template_label": layout["label"],
        "compact": compact,
        "tight": tight,
        "target_company": company,
        "analysis": analysis,
        "profile_version": "verified-profile-2026-12-21",
        "startek_dates": STARTEK_DATE_CORRECTION,
        "generated_at": datetime.now(timezone.utc).strftime("%d %b %Y"),
    }


def project_limit_for(family: str) -> int:
    return FAMILIES[family]["projects"]
