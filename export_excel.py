# -*- coding: utf-8 -*-
"""تصدير العملاء المحتملين إلى ملف Excel عربي من اليمين إلى اليسار."""
import io
from datetime import datetime, timezone

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

HEADERS = [
    ("#", 6),
    ("المنصة", 22),
    ("نص الطلب", 70),
    ("التصنيف", 18),
    ("نوع الإشارة", 14),
    ("الأولوية", 9),
    ("الكلمة المفتاحية", 18),
    ("الرابط", 46),
    ("وقت الرصد", 20),
    ("حالة المتابعة", 16),
]


def build_workbook(leads):
    wb = Workbook()
    ws = wb.active
    ws.title = "العملاء المحتملون"
    ws.sheet_view.rightToLeft = True

    title_fill = PatternFill("solid", fgColor="0F2B46")
    head_fill = PatternFill("solid", fgColor="1B4F72")
    thin = Side(style="thin", color="D5DBDB")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(HEADERS))
    cell = ws.cell(row=1, column=1, value="Ultimate Pro — تقرير العملاء المحتملين")
    cell.font = Font(name="Arial", size=14, bold=True, color="FFFFFF")
    cell.fill = title_fill
    cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28

    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(HEADERS))
    cell = ws.cell(row=2, column=1,
                   value="تاريخ التصدير: " + datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                   + f"  |  عدد السجلات: {len(leads)}")
    cell.font = Font(name="Arial", size=10, color="1B4F72")
    cell.alignment = Alignment(horizontal="center")

    for i, (head, width) in enumerate(HEADERS, start=1):
        c = ws.cell(row=3, column=i, value=head)
        c.font = Font(name="Arial", size=11, bold=True, color="FFFFFF")
        c.fill = head_fill
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = border
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.row_dimensions[3].height = 24

    for r, lead in enumerate(leads, start=4):
        found = (lead.get("found_at") or "")[:16].replace("T", " ")
        values = [
            r - 3,
            lead.get("platform", ""),
            lead.get("text", ""),
            lead.get("category", ""),
            lead.get("intent", ""),
            lead.get("priority", ""),
            lead.get("keyword", ""),
            lead.get("url", ""),
            found,
            lead.get("status", ""),
        ]
        for i, value in enumerate(values, start=1):
            c = ws.cell(row=r, column=i, value=value)
            c.font = Font(name="Arial", size=10)
            c.alignment = Alignment(horizontal="right", vertical="top", wrap_text=(i == 3))
            c.border = border
        if lead.get("url"):
            c = ws.cell(row=r, column=8)
            c.hyperlink = lead["url"]
            c.font = Font(name="Arial", size=9, color="1F618D", underline="single")

    ws.freeze_panes = "A4"
    ws.auto_filter.ref = f"A3:{get_column_letter(len(HEADERS))}{max(3, len(leads) + 3)}"

    summary = wb.create_sheet("ملخص")
    summary.sheet_view.rightToLeft = True
    summary.column_dimensions["A"].width = 26
    summary.column_dimensions["B"].width = 12
    summary["A1"] = "التصنيف"
    summary["B1"] = "العدد"
    for c in (summary["A1"], summary["B1"]):
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = head_fill
        c.alignment = Alignment(horizontal="center")
    counts = {}
    for lead in leads:
        counts[lead.get("category", "")] = counts.get(lead.get("category", ""), 0) + 1
    for i, (cat, n) in enumerate(sorted(counts.items(), key=lambda x: -x[1]), start=2):
        summary.cell(row=i, column=1, value=cat).alignment = Alignment(horizontal="right")
        summary.cell(row=i, column=2, value=n).alignment = Alignment(horizontal="center")

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
