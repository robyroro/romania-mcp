"""Local comparison exports. Never accept a file path from a model."""

import io
import os
from pathlib import Path
from uuid import uuid4

from . import market

FIELDS = ("name", "cui", "county", "caen", "revenue", "net_result", "margin", "growth", "employees", "debts", "equity")
LABELS = ("Companie", "CUI", "Județ", "CAEN", "Cifră de afaceri", "Rezultat net", "Marjă %", "Creștere %",
          "Salariați", "Datorii", "Capitaluri")


def workbook(data):
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.chart import BarChart, Reference
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    def append(sheet, values):
        sheet.append([ILLEGAL_CHARACTERS_RE.sub("", v) if isinstance(v, str) else v for v in values])
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"  # including untrusted text that looks like a formula

    book = Workbook()
    sheet = book.active
    sheet.title = f"Companii {data['year']}"
    sheet.freeze_panes = "C2"
    append(sheet, LABELS)
    for i, size in enumerate((44, 16, 20, 10, 23, 21, 14, 14, 13, 22, 22), 1):
        sheet.column_dimensions[get_column_letter(i)].width = size
    for i, item in enumerate(data["companies"], 2):
        append(sheet, [item.get(k) for k in FIELDS])
        for cell in sheet[i]:
            if not i % 2:
                cell.fill = PatternFill("solid", fgColor="EAF5F2")
            if cell.column >= 5:
                cell.number_format = "#,##0.00" if cell.column in (7, 8) else "#,##0"
    sheet.auto_filter.ref = sheet.dimensions
    chart = BarChart()
    chart.type = "bar"
    chart.title = "Cifră de afaceri și rezultat net (RON), primele 10 rânduri"
    last = min(sheet.max_row, 11)
    chart.add_data(Reference(sheet, min_col=5, max_col=6, min_row=1, max_row=last), titles_from_data=True)
    chart.set_categories(Reference(sheet, min_col=2, min_row=2, max_row=last))
    chart.width, chart.height = 27, 12
    chart.series[0].graphicalProperties.solidFill = "057B68"
    chart.series[1].graphicalProperties.solidFill = "183653"
    sheet.add_chart(chart, "A" + str(sheet.max_row + 3))
    sources = book.create_sheet("Surse")
    append(sources, ["Sursă", "Data exportului", "Fișier", "SHA-256"])
    for row in data["filings"] + [data["onrc"]]:
        if row:
            append(sources, ["ONRC" if row["kind"] == "onrc" else "Ministerul Finanțelor",
                             row["published_on"], row["source_url"], row["sha256"]])
    for key, width in zip("ABCD", (32, 24, 126, 72)):
        sources.column_dimensions[key].width = width
    append(sources, ["Metodă", "RON, valori nominale", data["note"]])
    append(sources, ["Fără bilanț în selecție", "", ", ".join(map(str, data["missing"]))])
    for page in book:
        page.row_dimensions[1].height = 24
        page.sheet_view.showGridLines = False
        for cell in page[1]:
            cell.font = Font(name="Calibri", bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="183653")
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def pdf(data):
    from reportlab.lib.colors import HexColor
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen.canvas import Canvas

    font = "MarketSans"
    if font not in pdfmetrics.getRegisteredFontNames():
        candidates = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/arial.ttf",
                      Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                      Path("/System/Library/Fonts/Supplemental/Arial.ttf")]
        path = next((p for p in candidates if p.is_file()), None)
        if path:
            pdfmetrics.registerFont(TTFont(font, str(path)))
        else:
            font = "Helvetica"

    out = io.BytesIO()
    c = Canvas(out, pagesize=(842, 595))
    c.setTitle("romania-mcp | " + str(data["year"]))
    navy, green, muted = "#172F46", "#007862", "#51677B"

    def label(x, y, text, size=10, color=navy, right=False, width=None):
        text = str(text if text is not None else "-").replace("\n", " ")
        if font == "Helvetica":
            import unicodedata
            text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
        if width and c.stringWidth(text, font, size) > width:
            while c.stringWidth(text + "...", font, size) > width:
                text = text[:-1]
            text += "..."
        c.setFont(font, size)
        c.setFillColor(HexColor(color))
        (c.drawRightString if right else c.drawString)(x, y, text)

    def number(x, y, v, percent=False):
        text = "-" if v is None else (f"{v:,.2f}%" if percent else f"{v:,}").replace(",", " ").replace(".", ",")
        label(x, y, text, 9, "#A72F26" if v is not None and v < 0 else navy, True)

    rows = data["companies"]
    maximum = max([1] + [r["revenue"] or 0 for r in rows])
    for i in range(0, len(rows), 9):
        label(34, 557, "ROMANIA MCP     /     ANALIZĂ FINANCIARĂ", 10, green)
        label(808, 557, f"{i//9 + 1} / {(len(rows)+8)//9}", 10, muted, True)
        label(34, 518, f"Rezultate financiare în {data['year']}", 25)
        label(808, 518, "Valori în RON", 11, muted, True)
        for x, name in zip((34, 421, 548, 628, 715, 808), (LABELS[0], LABELS[4], LABELS[5], "Marjă", "Creștere", LABELS[8])):
            label(x, 482, name, 10, green, x != 34)
        for j, r in enumerate(rows[i:i + 9]):
            y = 455 - j * 38
            c.setStrokeColor(HexColor("#D4E1E3"))
            c.line(34, y + 15, 808, y + 15)
            label(34, y, r.get("name") or f"CUI {r['cui']}", 10, width=236)
            label(34, y - 13, f"{r['cui']}    /    {r.get('county') or '-'}    /    CAEN {r.get('caen') or '-'}", 8, muted, width=240)
            for x, key in zip((421, 548, 628, 715, 808), ("revenue", "net_result", "margin", "growth", "employees")):
                number(x, y, r[key], key in ("margin", "growth"))
            if r["revenue"]:
                c.setFillColor(HexColor(green))
                c.rect(421 - 125 * r["revenue"] / maximum, y - 11, 125 * r["revenue"] / maximum, 4, stroke=0, fill=1)
        label(34, 97, "Barele compară cifra de afaceri cu maximul din selecție. Creșterea cere același CAEN și o bază pozitivă în anul anterior.", 9, muted)
        label(34, 81, "Date lipsă marcate cu '-'. CUI fără bilanț în selecție: " + (", ".join(map(str, data["missing"])) or "niciunul"), 9, muted, width=775)
        label(34, 54, "Surse publice   /   data.gov.ro   /   CC BY 4.0", 9, green)
        sources = [r for r in data["filings"] if int(r["period_start"][:4]) in (data["year"], data["year"]-1)]
        for idx, source in enumerate(sources + [data["onrc"]]):
            if source:
                x, y = 34 + (idx % 4) * 195, 38 - (idx // 4) * 14
                title = "ONRC" if source["kind"] == "onrc" else "MF " + source["id"].removeprefix("finance-").upper()
                label(x, y, title + "   /   " + source["published_on"], 8, muted)
                if source["source_url"].startswith("https://"):
                    c.linkURL(source["source_url"], (x, y-3, x + 175, y+10), relative=0)
        c.showPage()
    c.save()
    return out.getvalue()


def render(store, cuis, year, fmt):
    data = market.compare(store, cuis, year)
    if not data["companies"]:
        raise ValueError("No matching local financial filings")
    if fmt not in ("pdf", "xlsx"):
        raise ValueError("Choose pdf or xlsx")
    return (pdf if fmt == "pdf" else workbook)(data), data


def save(store, cuis, year=None, fmt="xlsx"):
    payload, data = render(store, cuis, year, fmt)
    folder = Path(store.path).resolve().parent / "exports"
    folder.mkdir(exist_ok=True)
    path = folder / f"companies-{data['year']}-{uuid4().hex[:12]}.{fmt}"
    with path.open("xb") as file:
        file.write(payload)
    return {"path": str(path), "year": data["year"], "companies": len(data["companies"]), "missing": data["missing"]}
