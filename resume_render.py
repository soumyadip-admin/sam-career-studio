"""Renderers for the four design layouts (DOCX + PDF) and the cover letter.

Presentation only: no new facts are created here. Layout differences live in
``resume_design.LAYOUTS``; this module turns a design payload into a file.

ATS rules enforced in both formats: one reading column, contact details in the body,
real text (never an image), standard fonts, ruled plain-text headings, dates on the
same line as their role via a right tab stop (DOCX) or a borderless alignment line
(PDF), and no colour except link blue.
"""
from __future__ import annotations

import io
import re

from resume_engine import CONTACT, STARTEK_DATE_CORRECTION

LINK_BLUE = "1155CC"


def _short_summary(text: str, limit: int = 150) -> str:
    """Keep the claim, drop the tail, never reword the evidence."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    boundary = max(cut.rfind(";"), cut.rfind(","))
    return (cut[:boundary] if boundary > 60 else cut).rstrip(" ,;") + "."
TEXT = "111111"
RULE = "111111"


def _mm(value: float):
    from reportlab.lib.units import mm
    return value * mm


# --------------------------------------------------------------------------- #
# DOCX
# --------------------------------------------------------------------------- #
def _docx_hyperlink(paragraph, url: str, text: str, size: float | None = None, bold: bool = False):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.opc.constants import RELATIONSHIP_TYPE as RT

    relationship_id = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), relationship_id)
    run = OxmlElement("w:r")
    properties = OxmlElement("w:rPr")
    color = OxmlElement("w:color"); color.set(qn("w:val"), LINK_BLUE); properties.append(color)
    underline = OxmlElement("w:u"); underline.set(qn("w:val"), "single"); properties.append(underline)
    if bold:
        properties.append(OxmlElement("w:b"))
    if size:
        half_points = OxmlElement("w:sz"); half_points.set(qn("w:val"), str(int(size * 2))); properties.append(half_points)
    run.append(properties)
    text_element = OxmlElement("w:t")
    text_element.text = text
    text_element.set(qn("xml:space"), "preserve")
    run.append(text_element)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)
    return hyperlink


def render_docx(payload: dict) -> bytes:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    config = payload["layout_config"]
    compact = payload.get("compact", False)
    extra = 0.95 if payload.get("tight") else 1.0
    scale = (0.93 if compact else 1.0) * config.get("density", 1.0) * extra
    body_size = 9.6 * scale
    font = "Arial"

    document = Document()
    section = document.sections[0]
    section.page_width = Inches(8.27); section.page_height = Inches(11.69)
    section.top_margin = Inches(0.46 if compact else 0.55)
    section.bottom_margin = Inches(0.46 if compact else 0.55)
    section.left_margin = Inches(0.6); section.right_margin = Inches(0.6)
    usable_width = 8.27 - 1.2

    normal = document.styles["Normal"]
    normal.font.name = font
    normal.font.size = Pt(round(body_size, 1))
    normal.paragraph_format.space_after = Pt(round(2.0 * scale, 1))
    normal.paragraph_format.line_spacing = 1.03
    for style_name in ("Title", "Heading 1", "Heading 2"):
        style = document.styles[style_name]
        style.font.name = font
        style.font.color.rgb = RGBColor(17, 17, 17)

    document.core_properties.title = f'{payload["name"]} - {payload["headline"]}'
    document.core_properties.author = payload["name"]
    document.core_properties.subject = f'ATS resume tailored for {payload.get("target_company") or payload["headline"]}'
    document.core_properties.keywords = ", ".join(payload["skills"])[:255]

    center = config["header"] == "center"
    align = WD_ALIGN_PARAGRAPH.CENTER if center else WD_ALIGN_PARAGRAPH.LEFT

    name_paragraph = document.add_paragraph()
    name_paragraph.alignment = align
    name_paragraph.paragraph_format.space_after = Pt(0)
    name_run = name_paragraph.add_run(payload["name"].upper() if config["name_caps"] else payload["name"])
    name_run.bold = True
    name_run.font.name = font
    name_run.font.size = Pt(round((19.5 if compact else 21) * scale, 1))
    name_run.font.color.rgb = RGBColor(17, 17, 17)
    if config["name_caps"]:
        tracking = OxmlElement("w:spacing"); tracking.set(qn("w:val"), "22")
        name_run._element.get_or_add_rPr().append(tracking)

    headline_paragraph = document.add_paragraph()
    headline_paragraph.alignment = align
    headline_paragraph.paragraph_format.space_after = Pt(1)
    headline_run = headline_paragraph.add_run(payload["headline"])
    headline_run.bold = config["headline_style"] != "italic"
    headline_run.italic = config["headline_style"] == "italic"
    headline_run.font.size = Pt(round(10.6 * scale, 1))
    headline_run.font.color.rgb = RGBColor(17, 17, 17)

    contact_paragraph = document.add_paragraph()
    contact_paragraph.alignment = align
    contact_paragraph.paragraph_format.space_after = Pt(0)
    contact_paragraph.add_run(f'{CONTACT["phone"]} | {CONTACT["email"]} | {CONTACT["location"]}').font.size = Pt(round(9.2 * scale, 1))

    links_paragraph = document.add_paragraph()
    links_paragraph.alignment = align
    links_paragraph.paragraph_format.space_after = Pt(0)
    for index, (label, url) in enumerate(payload["links"]):
        if index:
            links_paragraph.add_run(" | ").font.size = Pt(round(9.2 * scale, 1))
        _docx_hyperlink(links_paragraph, url, label, size=round(9.2 * scale, 1))

    def heading(text: str) -> None:
        paragraph = document.add_paragraph()
        paragraph.paragraph_format.space_before = Pt(round(4.5 * scale, 1))
        paragraph.paragraph_format.space_after = Pt(round(2.2 * scale, 1))
        paragraph.paragraph_format.keep_with_next = True
        run = paragraph.add_run(text.upper())
        run.bold = True
        run.font.name = font
        run.font.size = Pt(round(10.2 * scale, 1))
        run.font.color.rgb = RGBColor(17, 17, 17)
        properties = paragraph._p.get_or_add_pPr()
        border = OxmlElement("w:pBdr"); bottom = OxmlElement("w:bottom")
        bottom.set(qn("w:val"), "single"); bottom.set(qn("w:sz"), "6")
        bottom.set(qn("w:space"), "1"); bottom.set(qn("w:color"), RULE)
        border.append(bottom); properties.append(border)

    def bullet(text: str, bold_prefix: str = "") -> None:
        paragraph = document.add_paragraph(style="List Bullet")
        paragraph.paragraph_format.left_indent = Inches(0.2)
        paragraph.paragraph_format.first_line_indent = Inches(-0.15)
        paragraph.paragraph_format.space_after = Pt(round(1.2 * scale, 1))
        if bold_prefix:
            prefix = paragraph.add_run(f"{bold_prefix} ")
            prefix.bold = True
            prefix.font.size = Pt(round(body_size, 1))
        paragraph.add_run(text).font.size = Pt(round(body_size, 1))

    def tabbed_line(left: str, right: str, left_bold: bool = True, left_italic_suffix: str = "") -> None:
        paragraph = document.add_paragraph()
        paragraph.paragraph_format.tab_stops.add_tab_stop(Inches(usable_width), WD_TAB_ALIGNMENT.RIGHT)
        paragraph.paragraph_format.space_before = Pt(round(1.8 * scale, 1))
        paragraph.paragraph_format.space_after = Pt(0)
        paragraph.paragraph_format.keep_with_next = True
        run = paragraph.add_run(left)
        run.bold = left_bold
        run.font.size = Pt(round(body_size + 0.4, 1))
        if left_italic_suffix:
            suffix = paragraph.add_run(left_italic_suffix)
            suffix.italic = True
            suffix.font.size = Pt(round(body_size, 1))
        tab = paragraph.add_run("\t")
        tab.font.size = Pt(round(body_size, 1))
        date_run = paragraph.add_run(right)
        date_run.italic = True
        date_run.font.size = Pt(round(body_size, 1))

    def paragraph(text: str, size: float | None = None) -> None:
        node = document.add_paragraph()
        node.paragraph_format.space_after = Pt(round(2.0 * scale, 1))
        node.add_run(text).font.size = Pt(round(size or body_size, 1))

    def skills_block() -> None:
        style = config["skill_style"]
        for label, items in payload["skill_groups"]:
            node = document.add_paragraph()
            node.paragraph_format.space_after = Pt(round(1.4 if style == "matrix" else 2.0, 1))
            label_run = node.add_run(f"{label}: ")
            label_run.bold = True
            label_run.font.size = Pt(round(body_size, 1))
            node.add_run(", ".join(items)).font.size = Pt(round(body_size, 1))

    def projects_block() -> None:
        role = payload["project"]
        tabbed_line(role["title"], role["dates"])
        for value in role["bullets"]:
            bullet(value)
        for project in payload["portfolio_projects"]:
            paragraph_ = document.add_paragraph()
            paragraph_.paragraph_format.space_before = Pt(round(1.6 * scale, 1))
            paragraph_.paragraph_format.space_after = Pt(0)
            paragraph_.paragraph_format.keep_with_next = True
            title_run = paragraph_.add_run(project["title"])
            title_run.bold = True
            title_run.font.size = Pt(round(body_size + 0.4, 1))
            stack = paragraph_.add_run(f' ({project["stack"]}) ')
            stack.italic = True
            stack.font.size = Pt(round(body_size - 0.4, 1))
            _docx_hyperlink(paragraph_, project["url"], "GitHub", size=round(body_size - 0.4, 1))
            bullet(_short_summary(project["summary"]))

    renderers = {
        "summary": lambda: paragraph(payload["summary"]),
        "skills": skills_block,
        "achievements": lambda: [bullet(item["text"], item["metric"] + " -") for item in payload["achievements"]],
        "experience": lambda: [
            (tabbed_line(f'{role["title"]} - {role["company"]}', role["dates"]),
             [bullet(value) for value in role["bullets"]])
            for role in payload["experience"]
        ],
        "projects": projects_block,
        "education": lambda: [
            tabbed_line(f'{item["degree"]} - {item["school"]}', item["dates"], left_bold=False)
            for item in payload["education"]
        ],
        "certifications": lambda: [bullet(value) for value in payload["courses"]],
        "languages": lambda: paragraph(payload["languages"]),
    }
    headings = {
        "summary": "Professional Summary",
        "skills": "Technical Skills" if config["skill_style"] == "matrix" else "Skills",
        "achievements": "Selected Achievements",
        "experience": "Work Experience",
        "projects": "Projects",
        "education": "Education",
        "certifications": "Certifications",
        "languages": "Languages",
    }

    for key in config["sections"]:
        renderer = renderers.get(key)
        if not renderer:
            continue
        if key == "achievements" and not payload["achievements"]:
            continue
        if key == "languages" and (not payload.get("languages") or payload.get("compact")):
            continue
        heading(headings[key])
        renderer()

    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


# --------------------------------------------------------------------------- #
# PDF
# --------------------------------------------------------------------------- #
def render_pdf(payload: dict) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (HRFlowable, KeepTogether, ListFlowable, ListItem, Paragraph,
                                    SimpleDocTemplate, Spacer, Table, TableStyle)
    from xml.sax.saxutils import escape

    config = payload["layout_config"]
    compact = payload.get("compact", False)
    extra = 0.95 if payload.get("tight") else 1.0
    scale = (0.93 if compact else 1.0) * config.get("density", 1.0) * extra
    body_size = 9.3 * scale

    output = io.BytesIO()
    document = SimpleDocTemplate(
        output, pagesize=A4,
        leftMargin=(15 if compact else 17) * mm, rightMargin=(15 if compact else 17) * mm,
        topMargin=(11 if compact else 13) * mm, bottomMargin=(11 if compact else 13) * mm,
        title=f'{payload["name"]} - {payload["headline"]}', author=payload["name"],
        subject=f'ATS resume tailored for {payload.get("target_company") or payload["headline"]}',
        keywords=", ".join(payload["skills"])[:255],
    )
    usable = A4[0] - document.leftMargin - document.rightMargin
    styles = getSampleStyleSheet()
    center = config["header"] == "center"
    alignment = TA_CENTER if center else TA_LEFT

    body = ParagraphStyle("Body", parent=styles["BodyText"], fontName="Helvetica",
                          fontSize=round(body_size, 2), leading=round(body_size * (1.18 if compact else 1.25), 2), spaceAfter=round(1.4 * scale, 2))
    small = ParagraphStyle("Small", parent=body, fontSize=round(body_size - 0.8, 2), leading=round(body_size * 1.2, 2))
    name_style = ParagraphStyle("Name", parent=body, fontName="Helvetica-Bold",
                                fontSize=round(19 * scale, 2), leading=round(22 * scale, 2),
                                alignment=alignment, spaceAfter=0.5)
    headline_style = ParagraphStyle("Headline", parent=body, fontName="Helvetica-Oblique" if config["headline_style"] == "italic" else "Helvetica-Bold",
                                    fontSize=round(10.4 * scale, 2), leading=round(12.6 * scale, 2),
                                    alignment=alignment, spaceAfter=1)
    contact_style = ParagraphStyle("Contact", parent=small, alignment=alignment, spaceAfter=0.5)
    heading_style = ParagraphStyle("Heading", parent=body, fontName="Helvetica-Bold",
                                   fontSize=round(10 * scale, 2), leading=round(12 * scale, 2),
                                   spaceBefore=round(4 * scale, 2), spaceAfter=1.5)
    role_style = ParagraphStyle("Role", parent=body, fontName="Helvetica-Bold",
                                fontSize=round(body_size + 0.3, 2), leading=round(body_size * 1.25, 2), spaceAfter=0)
    date_style = ParagraphStyle("Date", parent=small, alignment=2, leading=round(body_size * 1.2, 2), spaceAfter=0)

    def safe(value: str) -> str:
        return escape(str(value)).replace("&amp;", "&amp;")

    def link(label: str, url: str) -> str:
        return f'<link href="{escape(url)}" color="#{LINK_BLUE}"><u>{safe(label)}</u></link>'

    def section_heading(text: str):
        return [Paragraph(safe(text.upper()), heading_style),
                HRFlowable(width="100%", thickness=0.7, color=colors.HexColor("#" + RULE),
                           spaceBefore=0.6, spaceAfter=round(2.4 * scale, 2))]

    def bullets(values, raw: bool = False):
        return ListFlowable(
            [ListItem(Paragraph(value if raw else safe(value), small), leftIndent=9) for value in values],
            bulletType="bullet", start="\u2022", leftIndent=12, bulletFontSize=round(body_size * 0.9, 1),
            bulletColor=colors.HexColor("#333333"), spaceAfter=round(1 * scale, 2))

    def tabbed(left_html: str, right_text: str):
        table = Table([[Paragraph(left_html, role_style), Paragraph(safe(right_text), date_style)]],
                      colWidths=[usable * 0.76, usable * 0.24])
        table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), round(1.4 * scale, 2)), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        return table

    story = [Paragraph(safe(payload["name"].upper() if config["name_caps"] else payload["name"]), name_style),
             Paragraph(safe(payload["headline"]), headline_style),
             Paragraph(safe(f'{CONTACT["phone"]} | {CONTACT["email"]} | {CONTACT["location"]}'), contact_style),
             Paragraph(" | ".join(link(label, url) for label, url in payload["links"]), contact_style),
             Spacer(1, round(2 * scale, 2))]

    def skills_block():
        flow = []
        for label, items in payload["skill_groups"]:
            flow.append(Paragraph(f"<b>{safe(label)}:</b> {safe(', '.join(items))}", small))
        return flow

    def projects_block():
        flow = [tabbed(f'<b>{safe(payload["project"]["title"])}</b>', payload["project"]["dates"]),
                bullets(payload["project"]["bullets"])]
        for project in payload["portfolio_projects"]:
            flow.append(tabbed(
                f'<b>{safe(project["title"])}</b> <i>({safe(project["stack"])})</i> '
                f'{link("GitHub", project["url"])}',
                "",
            ))
            flow.append(Paragraph(safe(_short_summary(project["summary"])), small))
        return flow

    blocks = {
        "summary": lambda: [Paragraph(safe(payload["summary"]), body)],
        "skills": skills_block,
        "achievements": lambda: [bullets([f'<b>{safe(item["metric"])}</b> - {safe(item["text"])}'
                                          for item in payload["achievements"]], raw=True)],
        "experience": lambda: [
            KeepTogether([tabbed(f'<b>{safe(role["title"])} - {safe(role["company"])}</b>', role["dates"]),
                          bullets(role["bullets"])])
            for role in payload["experience"]
        ],
        "projects": projects_block,
        "education": lambda: [tabbed(f'{safe(item["degree"])} - {safe(item["school"])}', item["dates"])
                              for item in payload["education"]],
        "certifications": lambda: [bullets(payload["courses"])],
        "languages": lambda: [Paragraph(safe(payload["languages"]), body)],
    }
    headings = {
        "summary": "Professional Summary",
        "skills": "Technical Skills" if config["skill_style"] == "matrix" else "Skills",
        "achievements": "Selected Achievements",
        "experience": "Work Experience",
        "projects": "Projects",
        "education": "Education",
        "certifications": "Certifications",
        "languages": "Languages",
    }

    for key in config["sections"]:
        block = blocks.get(key)
        if not block:
            continue
        if key == "achievements" and not payload["achievements"]:
            continue
        if key == "languages" and (not payload.get("languages") or payload.get("compact")):
            continue
        story += section_heading(headings[key])
        story += block()

    document.build(story)
    return output.getvalue()


# --------------------------------------------------------------------------- #
# Plain text (audit + copy/paste friendly)
# --------------------------------------------------------------------------- #
def render_text(payload: dict) -> str:
    lines = [payload["name"].upper() if payload["layout_config"]["name_caps"] else payload["name"],
             payload["headline"],
             f'{CONTACT["phone"]} | {CONTACT["email"]} | {CONTACT["location"]}',
             " | ".join(f"{label} ({url})" for label, url in payload["links"]),
             "PROFESSIONAL SUMMARY", payload["summary"]]
    for key in payload["layout_config"]["sections"]:
        if key == "summary":
            continue
        if key == "skills":
            lines.append("SKILLS")
            for label, items in payload["skill_groups"]:
                lines.append(f"{label}: {', '.join(items)}")
        elif key == "achievements":
            if payload["achievements"]:
                lines.append("SELECTED ACHIEVEMENTS")
                lines.extend(f'{item["metric"]} - {item["text"]}' for item in payload["achievements"])
        elif key == "experience":
            lines.append("WORK EXPERIENCE")
            for role in payload["experience"]:
                lines.append(f'{role["title"]} - {role["company"]} | {role["dates"]}')
                lines.extend(role["bullets"])
        elif key == "projects":
            lines.append("PROJECTS")
            lines.append(f'{payload["project"]["title"]} | {payload["project"]["dates"]}')
            lines.extend(payload["project"]["bullets"])
            for project in payload["portfolio_projects"]:
                lines.append(f'{project["title"]} ({project["stack"]}) {project["url"]}')
                lines.append(project["summary"])
        elif key == "education":
            lines.append("EDUCATION")
            lines.extend(f'{item["degree"]} - {item["school"]} | {item["dates"]}' for item in payload["education"])
        elif key == "certifications":
            lines.append("CERTIFICATIONS")
            lines.extend(payload["courses"])
        elif key == "languages":
            lines.append("LANGUAGES")
            lines.append(payload["languages"])
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Cover letter
# --------------------------------------------------------------------------- #
def cover_letter_body(payload: dict) -> list[str]:
    analysis = payload["analysis"]
    supported = [row["label"] for row in analysis.get("requirements", []) if row["status"] == "matched"][:3]
    company = payload.get("target_company") or "your team"
    role = payload["headline"]
    tools = payload["skills"][:4]
    evidence = payload["project"]["bullets"][:2]
    project = payload["portfolio_projects"][0]["title"] if payload["portfolio_projects"] else ""
    gaps = [row["label"] for row in analysis.get("requirements", []) if row["status"] == "gap"][:2]

    opening = (
        f"I am applying for the {role} role at {company}. Your posting asks for "
        f"{', '.join(supported) if supported else 'analytical and reporting capability'}, which matches the work I "
        f"have been doing in {', '.join(tools)}."
    )
    middle_parts = [f"Most recently I {evidence[0][0].lower() + evidence[0][1:]}" if evidence else ""]
    if len(evidence) > 1:
        middle_parts.append(evidence[1][0].lower() + evidence[1][1:])
    if project:
        middle_parts.append(
            f"I also built {project}, which gave me practice taking a dataset from cleaning through validation to a "
            f"dashboard someone else had to trust."
        )
    middle = " ".join(part for part in middle_parts if part)
    closing = (
        "I work deliberately around data quality and reproducible reporting, and I am comfortable documenting "
        "assumptions so numbers survive review. "
        + (f"I am still building depth in {', '.join(gaps)} and would rather be candid about that than overstate it. "
           if gaps else "")
        + f"I would welcome the chance to discuss how I can support {company}."
    )
    return [opening, middle, closing]


def render_cover_letter_docx(payload: dict) -> bytes:
    from docx import Document
    from docx.shared import Inches, Pt, RGBColor

    document = Document()
    section = document.sections[0]
    section.page_width = Inches(8.27); section.page_height = Inches(11.69)
    section.top_margin = Inches(0.8); section.bottom_margin = Inches(0.8)
    section.left_margin = Inches(0.9); section.right_margin = Inches(0.9)
    normal = document.styles["Normal"]
    normal.font.name = "Arial"; normal.font.size = Pt(10.5)
    normal.paragraph_format.space_after = Pt(8)
    normal.paragraph_format.line_spacing = 1.15

    name = document.add_paragraph()
    run = name.add_run(CONTACT["name"]); run.bold = True; run.font.size = Pt(17)
    name.paragraph_format.space_after = Pt(2)
    document.add_paragraph(f'{CONTACT["phone"]} | {CONTACT["email"]} | {CONTACT["location"]}')
    document.add_paragraph(" | ".join(url for _label, url in payload["links"]))
    document.add_paragraph(payload["generated_at"])
    document.add_paragraph(f'Hiring Team\n{payload.get("target_company") or "the organisation"}')
    document.add_paragraph(f'Re: {payload["headline"]}')

    for block in cover_letter_body(payload):
        document.add_paragraph(block)
    document.add_paragraph(f'Sincerely,\n{CONTACT["name"]}')

    output = io.BytesIO(); document.save(output); return output.getvalue()


def render_cover_letter_pdf(payload: dict) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
    from xml.sax.saxutils import escape

    output = io.BytesIO()
    document = SimpleDocTemplate(output, pagesize=A4, leftMargin=22 * mm, rightMargin=22 * mm,
                                 topMargin=20 * mm, bottomMargin=20 * mm,
                                 title=f'Cover letter - {payload["headline"]}', author=CONTACT["name"])
    styles = getSampleStyleSheet()
    body = ParagraphStyle("Body", parent=styles["BodyText"], fontName="Helvetica", fontSize=10.4,
                          leading=14.2, spaceAfter=8)
    small = ParagraphStyle("Small", parent=body, fontSize=9.2, leading=12.4, spaceAfter=3)
    name_style = ParagraphStyle("Name", parent=body, fontName="Helvetica-Bold", fontSize=16, leading=19, spaceAfter=2)

    story = [
        Paragraph(escape(CONTACT["name"]), name_style),
        Paragraph(escape(f'{CONTACT["phone"]} | {CONTACT["email"]} | {CONTACT["location"]}'), small),
        Paragraph(escape(" | ".join(url for _label, url in payload["links"])), small),
        Paragraph(escape(payload["generated_at"]), small),
        Spacer(1, 6),
        Paragraph(escape(f'Hiring Team, {payload.get("target_company") or "the organisation"}'), body),
        Paragraph(escape(f'Re: {payload["headline"]}'), body),
    ]
    for block in cover_letter_body(payload):
        story.append(Paragraph(escape(block), body))
    story.append(Paragraph(escape(f'Sincerely,\n{CONTACT["name"]}'), body))
    document.build(story)
    return output.getvalue()


def cover_letter_text(payload: dict) -> str:
    lines = [CONTACT["name"], f'{CONTACT["phone"]} | {CONTACT["email"]} | {CONTACT["location"]}',
             " | ".join(url for _label, url in payload["links"]), payload["generated_at"],
             f'Hiring Team, {payload.get("target_company") or "the organisation"}',
             f'Re: {payload["headline"]}', ""]
    for block in cover_letter_body(payload):
        lines += [block, ""]
    lines += ["Sincerely,", CONTACT["name"]]
    return "\n".join(lines)
