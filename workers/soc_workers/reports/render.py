"""Report files: CSV, Excel and PDF from one ReportDoc. Cell text that a spreadsheet would run as a
formula is neutralised (log content and incident titles are attacker-influenced)."""

from __future__ import annotations

import csv
import io
from xml.sax.saxutils import escape

from .build import ReportDoc

PDF_MAX_ROWS = 300
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(v):
    """Numbers stay numbers. Text that begins like a formula gets a leading apostrophe."""
    if v is None:
        return ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    s = str(v)
    return "'" + s if s.startswith(_FORMULA_START) else s


def _header(doc: ReportDoc) -> list[tuple[str, str]]:
    head = [("Report", doc.title), ("Period", f"{doc.period} ({doc.timezone})"),
            ("Generated", doc.generated_at.strftime("%Y-%m-%d %H:%M UTC"))]
    if doc.demo_data:
        head.insert(0, ("NOTICE", "DEMO DATA - synthetic records, not production data"))
    return head


def to_csv(doc: ReportDoc) -> bytes:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    for k, v in _header(doc):
        w.writerow([k, safe_cell(v)])
    w.writerow([])
    w.writerow(["Summary"])
    for k, v in doc.summary:
        w.writerow([k, safe_cell(v)])
    for s in doc.sections:
        w.writerow([])
        w.writerow([safe_cell(s.title)])
        if s.note:
            w.writerow(["Note", safe_cell(s.note)])
        if s.rows:
            w.writerow(s.columns)
            w.writerows([[safe_cell(c) for c in r] for r in s.rows])
        elif not s.note:
            w.writerow(["No records in this period"])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")       # BOM: Excel then reads UTF-8 correctly


def to_xlsx(doc: ReportDoc) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    bold, head_fill = Font(bold=True), PatternFill("solid", fgColor="DDE6F3")

    def put(ws, row: int, col: int, v, **style):
        c = ws.cell(row=row, column=col)
        v = safe_cell(v)
        c.value = v
        if isinstance(v, str):
            c.data_type = "s"                               # never let the workbook treat text as a formula
        for k, val in style.items():
            setattr(c, k, val)
        return c

    ws = wb.active
    ws.title = "Summary"
    r = 1
    for k, v in _header(doc):
        put(ws, r, 1, k, font=bold); put(ws, r, 2, v); r += 1
    r += 1
    for k, v in doc.summary:
        put(ws, r, 1, k, font=bold); put(ws, r, 2, v); r += 1
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 34, 70

    used = {"Summary"}
    for s in doc.sections:
        name = "".join(ch for ch in s.title if ch not in '[]:*?/\\')[:31] or "Section"
        base, n = name, 2
        while name in used:
            name = f"{base[:28]} {n}"; n += 1
        used.add(name)
        ws = wb.create_sheet(name)
        r = 1
        put(ws, r, 1, s.title, font=Font(bold=True, size=12)); r += 1
        if s.note:
            put(ws, r, 1, s.note, alignment=Alignment(wrap_text=True)); r += 1
        r += 1
        if not s.rows:
            if not s.note:
                put(ws, r, 1, "No records in this period")
            continue
        for i, col in enumerate(s.columns, 1):
            put(ws, r, i, col, font=bold, fill=head_fill)
        ws.freeze_panes = ws.cell(row=r + 1, column=1)
        for row in s.rows:
            r += 1
            for i, v in enumerate(row, 1):
                put(ws, r, i, v)
        for i, col in enumerate(s.columns, 1):
            longest = max([len(str(col))] + [len(str(row[i - 1])) for row in s.rows[:200] if i <= len(row)])
            ws.column_dimensions[get_column_letter(i)].width = min(60, max(10, longest + 2))
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def to_pdf(doc: ReportDoc) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

    styles = getSampleStyleSheet()
    cell = ParagraphStyle("cell", parent=styles["BodyText"], fontSize=7.5, leading=9.5)
    head = ParagraphStyle("head", parent=cell, fontName="Helvetica-Bold")
    note = ParagraphStyle("note", parent=styles["BodyText"], fontSize=8.5, leading=11, textColor=colors.HexColor("#444444"))
    h2 = ParagraphStyle("h2", parent=styles["Heading2"], fontSize=12, spaceBefore=10, spaceAfter=4)
    page = landscape(A4)
    width = page[0] - 30 * mm

    def para(v, style=cell):
        return Paragraph(escape("" if v is None else str(v)), style)       # text only: no markup from data

    def table(columns, rows, widths=None):
        data = [[para(c, head) for c in columns]] + [[para(c) for c in r] for r in rows]
        t = LongTable(data, repeatRows=1, colWidths=widths or [width / len(columns)] * len(columns))
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#DDE6F3")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#C8CED8")),
            ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        return t

    def decorate(canvas, d):
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor("#555555"))
        canvas.drawString(15 * mm, 8 * mm, f"{doc.title} | {doc.period} | generated {doc.generated_at:%Y-%m-%d %H:%M} UTC")
        canvas.drawRightString(page[0] - 15 * mm, 8 * mm, f"Page {d.page}")
        if doc.demo_data:
            canvas.setFont("Helvetica-Bold", 9)
            canvas.setFillColor(colors.HexColor("#B45309"))
            canvas.drawRightString(page[0] - 15 * mm, page[1] - 9 * mm, "DEMO DATA - synthetic records, not production data")
        canvas.restoreState()

    story = [Paragraph(escape(doc.title), styles["Title"]),
             table(["Item", "Value"], [["Generated", f"{doc.generated_at:%Y-%m-%d %H:%M} UTC"]] + [[k, v] for k, v in doc.summary],
                   [width * 0.3, width * 0.7])]
    for s in doc.sections:
        story.append(Paragraph(escape(s.title), h2))
        if s.note:
            story += [para(s.note, note), Spacer(1, 3)]
        if s.rows:
            story.append(table(s.columns, s.rows[:PDF_MAX_ROWS]))
            if len(s.rows) > PDF_MAX_ROWS:
                story.append(para(f"Showing the first {PDF_MAX_ROWS} of {len(s.rows)} rows. "
                                  "The CSV and Excel versions of this report contain all rows.", note))
        elif not s.note:
            story.append(para("No records in this period.", note))
    out = io.BytesIO()
    SimpleDocTemplate(out, pagesize=page, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm, bottomMargin=14 * mm,
                      title=doc.title, author="FAZ-SOC").build(story, onFirstPage=decorate, onLaterPages=decorate)
    return out.getvalue()


RENDERERS = {"csv": to_csv, "xlsx": to_xlsx, "pdf": to_pdf}
