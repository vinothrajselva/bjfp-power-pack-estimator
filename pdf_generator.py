from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Table, TableStyle,
                                Spacer, HRFlowable)
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from io import BytesIO
import os

ORANGE = colors.HexColor("#E07B00")
GREEN = colors.HexColor("#4CAF50")
LIGHT_ORANGE = colors.HexColor("#FFF3E0")
LIGHT_GREEN = colors.HexColor("#E8F5E9")
HEADER_BG = colors.HexColor("#F5F5F5")


def generate_offer_pdf(project, cylinders, power_data, bom_items, cost_data, offer=None):
    from datetime import datetime
    from xml.sax.saxutils import escape
    if offer is None:
        from offer_content import build_offer
        offer = build_offer(None, power_data, bom_items, cost_data)
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=15 * mm,
        leftMargin=15 * mm,
        topMargin=15 * mm,
        bottomMargin=15 * mm,
    )
    styles = getSampleStyleSheet()
    story = []

    # ── Header ──────────────────────────────────────────────────────────────
    title_style = ParagraphStyle("title", parent=styles["Title"],
                                  fontSize=18, textColor=ORANGE, spaceAfter=2)
    sub_style = ParagraphStyle("sub", parent=styles["Normal"],
                                fontSize=11, textColor=GREEN,
                                alignment=TA_CENTER, spaceAfter=8)
    normal = ParagraphStyle("n", parent=styles["Normal"], fontSize=9, spaceAfter=4)
    bold_label = ParagraphStyle("bl", parent=styles["Normal"], fontSize=9,
                                 fontName="Helvetica-Bold")
    small = ParagraphStyle("sm", parent=styles["Normal"], fontSize=8)
    center = ParagraphStyle("c", parent=styles["Normal"], fontSize=9,
                             alignment=TA_CENTER)

    story.append(Paragraph("BJ FLUID POWER", title_style))
    story.append(Paragraph("Tiny Hydraulic Solutions", sub_style))
    story.append(HRFlowable(width="100%", thickness=1, color=ORANGE))
    story.append(Spacer(1, 6))

    # ── Project info table ───────────────────────────────────────────────────
    proj_data = [
        [Paragraph("<b>Project No:</b>", normal), project.get("project_no", ""),
         Paragraph("<b>Customer:</b>", normal), project.get("customer_name", "")],
        [Paragraph("<b>Ref No:</b>", normal), project.get("ref_no", ""),
         Paragraph("<b>Qty:</b>", normal), f'{project.get("qty", 1)} Nos'],
    ]
    if project.get("product_name"):
        proj_data.append([Paragraph("<b>Product:</b>", normal),
                          Paragraph(f"<b>{escape(project['product_name'])}</b>", normal), "", ""])
    proj_table = Table(proj_data, colWidths=[35 * mm, 55 * mm, 30 * mm, 55 * mm])
    proj_table.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.lightgrey),
        ("BACKGROUND", (0, 0), (0, -1), HEADER_BG),
        ("BACKGROUND", (2, 0), (2, -1), HEADER_BG),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ] + ([("SPAN", (1, 2), (3, 2))] if len(proj_data) > 2 else [])))
    story.append(proj_table)
    story.append(Spacer(1, 8))

    story.append(Paragraph("Dear Sir,", normal))
    story.append(Paragraph(
        "Thank you very much for your valuable enquiry. "
        "Please find below our best offer for your reference.", normal))
    story.append(Spacer(1, 6))

    # ── Technical Parameters ─────────────────────────────────────────────────
    story.append(Paragraph("<b>Technical Parameters</b>", bold_label))
    story.append(Spacer(1, 3))
    tech_data = [["Parameter", "Value", "Unit"]] + [list(r) for r in offer["tech"]]
    tech_table = Table(tech_data, colWidths=[80 * mm, 50 * mm, 45 * mm])
    tech_table.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("BACKGROUND", (0, 0), (-1, 0), GREEN),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.lightgrey),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [LIGHT_ORANGE, colors.white]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(tech_table)
    story.append(Spacer(1, 8))

    # ── Construction summary ────────────────────────────────────────────────
    if offer["construction"]:
        story.append(Paragraph("<b>Power Pack Construction</b>", bold_label))
        story.append(Spacer(1, 3))
        story.append(Paragraph(escape(offer["intro"]), normal))
        con_data = [[Paragraph(f"<b>{escape(lbl)}</b>", normal),
                     Paragraph("<br/>".join(escape(d) for d in descs), normal)]
                    for lbl, descs in offer["construction"]]
        con_table = Table(con_data, colWidths=[45 * mm, 130 * mm])
        con_table.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.5, colors.lightgrey),
            ("BACKGROUND", (0, 0), (0, -1), HEADER_BG),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))
        story.append(con_table)
        story.append(Spacer(1, 8))

    # ── Note ─────────────────────────────────────────────────────────────────
    from offer_content import offer_note
    note = escape(offer_note(project.get("offer_notes") if isinstance(project, dict) else getattr(project, "offer_notes", None))).replace("\n", "<br/>")
    story.append(Paragraph(f"<b>Note:</b> {note}", small))
    story.append(Spacer(1, 10))

    # ── Closing ──────────────────────────────────────────────────────────────
    story.append(Paragraph(
        "We believe our offer will be satisfactory to you and we look forward "
        "to receiving your valuable Purchase Order.", small))
    story.append(Spacer(1, 8))
    story.append(Paragraph("Regards,", small))
    story.append(Paragraph("<b>Murali N</b>", small))
    story.append(Paragraph("+91-9019373473", small))
    story.append(Paragraph("Marketing2@bjfluidpower.in", small))

    doc.build(story)
    buffer.seek(0)
    return buffer.read()
