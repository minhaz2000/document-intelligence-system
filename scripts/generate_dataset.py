"""Generate a synthetic invoice dataset with known ground truth.

    python scripts/generate_dataset.py --n 60 --seed 42

Writes ``data/files/*`` and ``data/ground_truth.json``. Every invoice is first built as data (the
ground truth), then printed into one "carrier": a digital PDF, a scanned PDF / JPG / PNG / TIFF at a
noise level (rotation, blur, noise, low contrast), a multi-invoice PDF, an XLSX workbook (two sheets,
both layouts), an XLS or a CSV. Errors are planted on purpose (wrong totals, line and subtotal
mismatches, missing required fields, a future date, duplicate invoices, an exact duplicate file) and
the validation issues each invoice should trigger are written next to its values. Corrupted, encrypted,
empty and mislabelled files are added to test failure handling.

Every page model is printed exactly once per output: a line item appears once in the text layer or
image (the digital PDF draws grid lines around the item rows; it does not add a second table).
Ground truth is what the document *says*: a value that is not printed is ``null``.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
import shutil
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import numpy as np
import openpyxl
import xlwt
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

REPO_ROOT = Path(__file__).resolve().parents[1]
CENT = Decimal("0.01")
PAGE_W, PAGE_H = A4  # points
SCAN_DPI = 200
FUTURE_DATE = date(2027, 6, 18)  # after any evaluation run of this assessment -> INVALID_DATE
ITEMS_PER_PAGE = 22

SUPPLIERS = [
    "Meghna Office Supplies Ltd", "Rivergate Industrial Supply", "Bluepeak Software LLC", "Karnaphuli Packaging Ltd",
    "Sundarban Fresh Foods Ltd", "Alpenhof Maschinenbau GmbH", "Lumen Print Studio", "Orbitron Electronics Inc",
    "Greenleaf Logistics", "Jamuna Paper House", "Atlas Medical Supplies", "Copperfield Hardware Co",
]
CUSTOMERS = [
    "Harbor Health Clinic", "Crescent General Hospital", "Nimbus Retail Ltd", "Silverline Pharmacy",
    "Riverside Care Home", "Summit Diagnostics", "Kingfisher Hotels Ltd", "Brightpath School",
]
ITEMS = [
    "Printer paper A4 ream", "Ballpoint pens box", "Nitrile gloves box", "Surgical masks pack", "USB keyboard",
    "Wireless mouse", "Toner cartridge black", "Hand sanitizer 500ml", "Cardboard boxes large", "Packing tape roll",
    "Cleaning service hours", "Software licence annual", "Network cable 5m", "Office chair", "Steel shelving unit",
    "Thermometer digital", "Bandage roll", "Delivery charge", "Consulting hours", "Laptop stand",
    "Label printer rolls", "Water dispenser rental", "Rice 25kg bag", "Cooking oil 5L",
]
CURRENCIES = {
    "BDT": {"price": (80, 9000), "tax": [Decimal("0.15"), Decimal("0.075")]},
    "USD": {"price": (2, 450), "tax": [Decimal("0"), Decimal("0.05"), Decimal("0.08")]},
    "EUR": {"price": (2, 400), "tax": [Decimal("0.19"), Decimal("0.20")]},
}
NOISE_LEVELS = {  # rotation degrees, gaussian noise sigma, contrast factor, blur radius, jpeg quality
    "clean": (0.0, 0.0, 1.0, 0.0, 92),
    "low": (0.6, 8.0, 0.85, 0.4, 85),
    "medium": (1.5, 18.0, 0.65, 0.8, 70),
    "high": (2.8, 30.0, 0.45, 1.2, 55),
}
# Carrier -> share of the n invoices (the rest goes to digital_pdf).
CARRIER_SHARES = {
    "multi_pdf": 0.10, "scanned_pdf": 0.134, "jpg": 0.10, "png": 0.10, "tiff": 0.10,
    "xlsx": 0.134, "csv": 0.067, "xls": 0.034,
}
IMAGE_CARRIERS = ("scanned_pdf", "jpg", "png", "tiff")
SHEET_CARRIERS = ("xlsx", "csv", "xls")


# --- invoice data ---------------------------------------------------------------------------------


@dataclass
class Item:
    """One printed line item."""

    description: str
    quantity: Decimal
    unit_price: Decimal
    amount: Decimal


@dataclass
class Invoice:
    """Ground truth for one invoice: exactly what the document prints (None = not printed)."""

    gid: str
    invoice_number: str | None
    invoice_date: date | None
    supplier_name: str | None
    customer_name: str | None
    currency: str
    tax_rate: Decimal
    items: list[Item]
    subtotal: Decimal | None
    tax: Decimal | None
    total: Decimal | None
    template: str
    planted: list[str] = field(default_factory=list)
    duplicate_of: str | None = None
    print_line_items: bool = True  # False for one-row-per-invoice spreadsheets

    def to_json(self) -> dict[str, Any]:
        """Ground-truth record (amounts as strings, dates ISO)."""
        def money(value: Decimal | None) -> str | None:
            return None if value is None else format(value, "f")

        return {
            "id": self.gid,
            "invoice_number": self.invoice_number,
            "invoice_date": self.invoice_date.isoformat() if self.invoice_date else None,
            "supplier_name": self.supplier_name,
            "customer_name": self.customer_name,
            "subtotal": money(self.subtotal),
            "tax": money(self.tax),
            "total": money(self.total),
            "currency": self.currency,
            "line_items": [
                {"description": i.description, "quantity": money(i.quantity), "unit_price": money(i.unit_price), "amount": money(i.amount)}
                for i in (self.items if self.print_line_items else [])
            ],
            "template": self.template,
            "planted": self.planted,
            "duplicate_of": self.duplicate_of,
            "expected_issues": expected_issues(self),
        }


def expected_issues(inv: Invoice) -> list[dict[str, str | None]]:
    """Validation issues the printed values must trigger (only rule-derivable, deterministic codes)."""
    issues: list[dict[str, str | None]] = []
    for name in ("invoice_number", "invoice_date", "supplier_name", "total"):
        if getattr(inv, name) is None:
            issues.append({"code": "MISSING_FIELD", "field": name})
    if inv.invoice_date is not None and inv.invoice_date >= FUTURE_DATE:
        issues.append({"code": "INVALID_DATE", "field": "invoice_date"})
    items = inv.items if inv.print_line_items else []
    for pos, item in enumerate(items):
        if (item.quantity * item.unit_price).quantize(CENT, ROUND_HALF_UP) != item.amount:
            issues.append({"code": "LINE_ITEM_MISMATCH", "field": f"line_items[{pos}].amount"})
    if items and inv.subtotal is not None and sum((i.amount for i in items), Decimal(0)) != inv.subtotal:
        issues.append({"code": "SUBTOTAL_MISMATCH", "field": "subtotal"})
    if None not in (inv.subtotal, inv.tax, inv.total) and inv.subtotal + inv.tax != inv.total:  # type: ignore[operator]
        issues.append({"code": "TOTAL_MISMATCH", "field": "total"})
    if inv.duplicate_of:
        issues.append({"code": "DUPLICATE_INVOICE", "field": "invoice_number"})
    return issues


def _money(rng: random.Random, low: int, high: int) -> Decimal:
    return (Decimal(rng.randint(low * 100, high * 100)) / 100).quantize(CENT)


def make_invoice(rng: random.Random, index: int, template: str, number_style: int, max_items: int = 6) -> Invoice:
    """A consistent invoice (planted errors are applied afterwards)."""
    currency = rng.choice(list(CURRENCIES))
    spec = CURRENCIES[currency]
    items = []
    for description in rng.sample(ITEMS, rng.randint(1, max_items)):
        quantity = Decimal(rng.randint(1, 40))
        unit_price = _money(rng, *spec["price"])
        items.append(Item(description, quantity, unit_price, (quantity * unit_price).quantize(CENT)))
    subtotal = sum((i.amount for i in items), Decimal(0))
    rate = rng.choice(spec["tax"])
    tax = (subtotal * rate).quantize(CENT, ROUND_HALF_UP)
    year = rng.choice([2025, 2026])
    day = date(year, 1, 1) + timedelta(days=rng.randint(0, 333 if year == 2026 else 364))
    number = [f"INV-{year}-{1000 + index:04d}", f"TI{year % 100}{5000 + index * 7}", f"BL/{year % 100}/{300 + index}"][number_style % 3]
    return Invoice(
        gid=f"G{index:03d}", invoice_number=number, invoice_date=day, supplier_name=rng.choice(SUPPLIERS),
        customer_name=rng.choice(CUSTOMERS), currency=currency, tax_rate=rate, items=items,
        subtotal=subtotal, tax=tax, total=subtotal + tax, template=template,
    )


def plant(inv: Invoice, error: str, rng: random.Random) -> None:
    """Apply one deliberate error to the printed values."""
    inv.planted.append(error)
    if error == "total_mismatch":
        inv.total = inv.total + Decimal(rng.choice([10, 25, 100, -5])) + Decimal("0.50")  # type: ignore[operator]
    elif error == "subtotal_mismatch":
        inv.subtotal = inv.subtotal + Decimal(rng.choice([20, 50, 120]))  # type: ignore[operator]
        inv.tax = (inv.subtotal * inv.tax_rate).quantize(CENT, ROUND_HALF_UP)
        inv.total = inv.subtotal + inv.tax
    elif error == "line_item_mismatch":
        item = inv.items[0]
        item.amount = item.amount + Decimal(rng.choice([10, 15, 40]))
        inv.subtotal = sum((i.amount for i in inv.items), Decimal(0))
        inv.tax = (inv.subtotal * inv.tax_rate).quantize(CENT, ROUND_HALF_UP)
        inv.total = inv.subtotal + inv.tax
    elif error.startswith("missing_"):
        setattr(inv, error.removeprefix("missing_"), None)
    elif error == "future_date":
        inv.invoice_date = FUTURE_DATE
    else:
        raise ValueError(error)


# --- page model: one layout, printed by both the PDF and the image renderer --------------------------


@dataclass
class Text:
    """A string at (x, y) in points from the top-left; ``align`` is left or right (x is the right edge)."""

    x: float
    y: float
    text: str
    size: float = 10
    bold: bool = False
    align: str = "left"


@dataclass
class Page:
    """Strings plus horizontal/vertical rules (x0, y0, x1, y1)."""

    texts: list[Text] = field(default_factory=list)
    rules: list[tuple[float, float, float, float]] = field(default_factory=list)


def fmt_amount(value: Decimal, style: str) -> str:
    """1,234.50 (en) or 1.234,50 (eu)."""
    text = f"{value:,.2f}"
    return text.replace(",", "_").replace(".", ",").replace("_", ".") if style == "eu" else text


def fmt_date(value: date, template: str) -> str:
    return {"A": value.isoformat(), "B": value.strftime("%d %b %Y"), "C": value.strftime("%d/%m/%Y")}[template]


def fmt_qty(value: Decimal) -> str:
    return str(int(value)) if value == value.to_integral_value() else format(value, "f")


SYMBOL = {"USD": "$", "EUR": "€", "BDT": "Tk "}
LABELS = {  # template -> labels
    "A": {"title": "INVOICE", "number": "Invoice No:", "date": "Date:", "customer": "Bill To:", "head": ("Description", "Qty", "Unit Price", "Amount"),
          "subtotal": "Subtotal", "tax": "VAT ({rate}%)", "total": "Total"},
    "B": {"title": "TAX INVOICE", "number": "Invoice #:", "date": "Invoice Date:", "customer": "Customer:", "head": ("Item", "Quantity", "Rate", "Line Total"),
          "subtotal": "Sub Total", "tax": "Tax {rate}%", "total": "Grand Total"},
    "C": {"title": "INVOICE", "number": "Bill No.", "date": "Dated:", "customer": "Sold To:", "head": ("Particulars", "Qty", "Price", "Amount"),
          "subtotal": "Net Amount", "tax": "VAT {rate}%", "total": "Amount Due"},
}
COLS = (50, 380, 470, 545)  # description left edge; qty / unit price / amount right edges


def layout_invoice(inv: Invoice) -> list[Page]:
    """Lay out an invoice on one or more A4 pages (later pages repeat the title and number)."""
    lab = LABELS[inv.template]
    cur = inv.currency

    def amount(value: Decimal) -> str:
        if inv.template == "C":
            return SYMBOL[cur] + fmt_amount(value, "en")
        return fmt_amount(value, "eu" if (inv.template == "B" and cur == "EUR") else "en")

    chunks = [inv.items[i : i + ITEMS_PER_PAGE] for i in range(0, len(inv.items), ITEMS_PER_PAGE)] or [[]]
    pages = []
    for page_no, chunk in enumerate(chunks):
        page = Page()
        t = page.texts
        y = 60.0
        if inv.template in ("A", "C") and inv.supplier_name:
            t.append(Text(50, y, inv.supplier_name, 15, bold=True))
            t.append(Text(50, y + 17, "42 Station Road, Dhaka 1207" if cur == "BDT" else "18 Harbour Street, Suite 4"))
            y += 50
        t.append(Text(50, y, lab["title"] + (" (continued)" if page_no else ""), 18, bold=True))
        y += 34
        number = f"{lab['number']} {inv.invoice_number}" if inv.invoice_number else None
        when = f"{lab['date']} {fmt_date(inv.invoice_date, inv.template)}" if inv.invoice_date else None
        if inv.template == "A":
            for line in (number, when, f"{lab['customer']} {inv.customer_name}" if page_no == 0 else None, f"Currency: {cur}" if page_no == 0 else None):
                if line:
                    t.append(Text(50, y, line))
                    y += 16
        elif inv.template == "B":
            left = [f"Supplier: {inv.supplier_name}" if inv.supplier_name else None, f"{lab['customer']} {inv.customer_name}" if page_no == 0 else None]
            for l_text, r_text in zip(left, (number, when)):
                if l_text:
                    t.append(Text(50, y, l_text))
                if r_text:
                    t.append(Text(340, y, r_text))
                y += 16
        else:
            if number:
                t.append(Text(50, y, number))
            if when:
                t.append(Text(340, y, when))
            y += 16
            if page_no == 0:
                t.append(Text(50, y, f"{lab['customer']} {inv.customer_name}"))
            y += 16
        y += 18
        head_y = y
        t.append(Text(COLS[0], y, lab["head"][0], bold=True))
        for col, name in zip(COLS[1:], lab["head"][1:]):
            t.append(Text(col, y, name, bold=True, align="right"))
        y += 18
        for item in chunk:
            t.append(Text(COLS[0], y, item.description))
            t.append(Text(COLS[1], y, fmt_qty(item.quantity), align="right"))
            t.append(Text(COLS[2], y, amount(item.unit_price), align="right"))
            t.append(Text(COLS[3], y, amount(item.amount), align="right"))
            y += 18
        if inv.template == "A":  # ruled table: one row per line, columns between the four fields
            top, bottom = head_y - 12, y - 12
            for row in range(len(chunk) + 2):
                page.rules.append((45, top + row * 18, 550, top + row * 18))
            for x in (45, 300, 390, 480, 550):
                page.rules.append((x, top, x, bottom))
        else:
            page.rules.append((45, head_y + 5, 550, head_y + 5))
        if page_no == len(chunks) - 1:
            y += 14
            rate = fmt_qty((inv.tax_rate * 100).normalize())
            summary = [(lab["subtotal"], inv.subtotal), (lab["tax"].format(rate=rate), inv.tax), (lab["total"], inv.total)]
            for label, value in summary:
                if value is None:
                    continue
                if inv.template == "B":
                    t.append(Text(330, y, label, bold=label == lab["total"]))
                    t.append(Text(COLS[3], y, f"{cur} {amount(value)}", bold=label == lab["total"], align="right"))
                else:
                    t.append(Text(330, y, f"{label}:", bold=label == lab["total"]))
                    t.append(Text(COLS[3], y, amount(value), bold=label == lab["total"], align="right"))
                y += 17
            t.append(Text(50, y + 30, "Thank you for your business. Payment within 30 days.", 9))
        pages.append(page)
    return pages


# --- renderers ------------------------------------------------------------------------------------


def draw_pdf_page(c: canvas.Canvas, page: Page) -> None:
    """Print a page model on a reportlab canvas (text layer + rules)."""
    c.setLineWidth(0.6)
    for x0, y0, x1, y1 in page.rules:
        c.line(x0, PAGE_H - y0, x1, PAGE_H - y1)
    for t in page.texts:
        c.setFont("Helvetica-Bold" if t.bold else "Helvetica", t.size)
        (c.drawRightString if t.align == "right" else c.drawString)(t.x, PAGE_H - t.y, t.text)
    c.showPage()


def write_pdf(path: Path, pages: list[Page]) -> None:
    """Digital PDF with a text layer."""
    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    for page in pages:
        draw_pdf_page(c, page)
    c.save()


_FONTS: dict[tuple[int, bool], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}


def _font(size: int, bold: bool) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    key = (size, bold)
    if key not in _FONTS:
        names = ("arialbd.ttf", "DejaVuSans-Bold.ttf") if bold else ("arial.ttf", "DejaVuSans.ttf")
        for name in names:
            try:
                _FONTS[key] = ImageFont.truetype(name, size)
                break
            except OSError:
                continue
        else:
            _FONTS[key] = ImageFont.load_default(size=size)
    return _FONTS[key]


def render_image(page: Page, dpi: int = SCAN_DPI) -> Image.Image:
    """Rasterise a page model (a clean "scan")."""
    scale = dpi / 72
    image = Image.new("L", (round(PAGE_W * scale), round(PAGE_H * scale)), 255)
    draw = ImageDraw.Draw(image)
    for x0, y0, x1, y1 in page.rules:
        draw.line([(x0 * scale, y0 * scale), (x1 * scale, y1 * scale)], fill=0, width=max(1, round(0.6 * scale)))
    for t in page.texts:
        font = _font(round(t.size * scale), t.bold)
        x, y = t.x * scale, t.y * scale
        if t.align == "right":
            x -= draw.textlength(t.text, font=font)
        draw.text((x, y), t.text, fill=0, font=font, anchor="ls")
    return image


def degrade(image: Image.Image, level: str, rng: np.random.Generator) -> Image.Image:
    """Rotation, blur, low contrast and noise for the given level."""
    angle, noise, contrast, blur, _ = NOISE_LEVELS[level]
    if angle:
        image = image.rotate(angle * rng.choice([-1, 1]), resample=Image.BICUBIC, expand=False, fillcolor=255)
    if blur:
        image = image.filter(ImageFilter.GaussianBlur(blur))
    array = np.asarray(image, dtype=np.float64)
    array = 128 + (array - 128) * contrast
    if noise:
        array = array + rng.normal(0, noise, array.shape)
    return Image.fromarray(np.clip(array, 0, 255).astype(np.uint8), "L")


def write_scanned_pdf(path: Path, images: list[Image.Image]) -> None:
    """PDF whose pages are images only (no text layer), like a scanner produces."""
    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    for image in images:
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=80)
        buffer.seek(0)
        c.drawImage(ImageReader(buffer), 0, 0, width=PAGE_W, height=PAGE_H)
        c.showPage()
    c.save()


def write_images(path: Path, carrier: str, images: list[Image.Image], level: str) -> None:
    """JPG / PNG (first page only: those carriers hold one-page invoices) or multi-frame TIFF."""
    if carrier == "jpg":
        images[0].save(path, format="JPEG", quality=NOISE_LEVELS[level][4], dpi=(SCAN_DPI, SCAN_DPI))
    elif carrier == "png":
        images[0].save(path, format="PNG", optimize=True, dpi=(SCAN_DPI, SCAN_DPI))
    else:
        images[0].save(path, format="TIFF", save_all=True, append_images=images[1:], compression="tiff_lzw", dpi=(SCAN_DPI, SCAN_DPI))


# --- spreadsheets ---------------------------------------------------------------------------------


INVOICE_ROW_HEADERS = ("Inv No", "Bill Date", "Vendor", "Client", "Net Amount", "VAT", "Grand Total", "Currency")
LINE_ROW_HEADERS = ("Invoice #", "Date", "Supplier", "Customer", "Item", "Qty", "Rate", "Line Total", "Subtotal", "Tax", "Total", "Currency")


def _cell(value: Any) -> Any:
    return float(value) if isinstance(value, Decimal) else value


def invoice_row(inv: Invoice) -> list[Any]:
    return [inv.invoice_number, inv.invoice_date, inv.supplier_name, inv.customer_name, inv.subtotal, inv.tax, inv.total, inv.currency]


def line_rows(inv: Invoice) -> list[list[Any]]:
    """One row per line item; invoice-level values on the first row only, number on every row."""
    rows = []
    for pos, item in enumerate(inv.items):
        head = [inv.invoice_date, inv.supplier_name, inv.customer_name] if pos == 0 else [None, None, None]
        tail = [inv.subtotal, inv.tax, inv.total, inv.currency] if pos == 0 else [None, None, None, None]
        rows.append([inv.invoice_number, *head, item.description, item.quantity, item.unit_price, item.amount, *tail])
    return rows


def write_xlsx(path: Path, by_rows: list[Invoice], by_lines: list[Invoice]) -> None:
    """Workbook: a title row above the header, one-row-per-invoice sheet, line-item sheet, notes sheet."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Invoices"
    ws.append(["Supplier invoices register"])
    ws.append(list(INVOICE_ROW_HEADERS))
    for inv in by_rows:
        ws.append([_cell(v) for v in invoice_row(inv)])
    for row in ws.iter_rows(min_row=3, min_col=2, max_col=2):
        row[0].number_format = "dd/mm/yyyy"
    ws2 = wb.create_sheet("Line Items")
    ws2.append(list(LINE_ROW_HEADERS))
    for inv in by_lines:
        for row in line_rows(inv):
            ws2.append([_cell(v) for v in row])
    notes = wb.create_sheet("Notes")
    notes.append(["Exported from the purchasing system. Amounts in invoice currency."])
    wb.save(path)


def write_xls(path: Path, invoices: list[Invoice]) -> None:
    """Legacy .xls, one row per invoice."""
    book = xlwt.Workbook()
    sheet = book.add_sheet("Sheet1")
    date_style = xlwt.easyxf(num_format_str="YYYY-MM-DD")
    for col, name in enumerate(INVOICE_ROW_HEADERS):
        sheet.write(0, col, name)
    for r, inv in enumerate(invoices, start=1):
        for col, value in enumerate(invoice_row(inv)):
            if isinstance(value, date):
                sheet.write(r, col, value, date_style)
            elif value is not None:
                sheet.write(r, col, _cell(value))
    book.save(str(path))


def write_csv(path: Path, invoices: list[Invoice]) -> None:
    """European CSV: semicolon delimiter, cp1252, 1.234,50 amounts, dd.mm.yyyy dates."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(INVOICE_ROW_HEADERS)
    for inv in invoices:
        row = invoice_row(inv)
        writer.writerow([
            "" if v is None else v.strftime("%d.%m.%Y") if isinstance(v, date) else fmt_amount(v, "eu") if isinstance(v, Decimal) else v
            for v in row
        ])
    path.write_bytes(buffer.getvalue().encode("cp1252"))


# --- corrupted files ------------------------------------------------------------------------------


def write_corrupted(files_dir: Path, sample_pdf: Path, sample_xlsx: Path) -> list[dict[str, Any]]:
    """Files that must end FAILED (or be rejected at upload) with a readable error."""
    out = []

    def add(name: str, data: bytes, status: str, reason: str) -> None:
        (files_dir / name).write_bytes(data)
        out.append({"file": f"files/{name}", "carrier": "corrupted", "file_type": name.rsplit(".", 1)[1], "noise": None,
                    "expect_status": status, "expected_error": reason, "expected_document_issues": [], "invoices": []})

    pdf = sample_pdf.read_bytes()
    add("bad_truncated.pdf", pdf[: len(pdf) // 3], "FAILED", "truncated PDF")
    add("bad_random_bytes.pdf", bytes(random.Random(7).randrange(256) for _ in range(4096)), "FAILED", "not a PDF despite the extension")
    add("bad_text_as.jpg", b"This is a plain text note, not an image.\n" * 20, "FAILED", "extension says JPG, content is text")
    add("bad_empty.csv", b"", "REJECTED", "empty file")
    xlsx = sample_xlsx.read_bytes()
    add("bad_truncated.xlsx", xlsx[: len(xlsx) // 2], "FAILED", "truncated XLSX (broken zip)")
    encrypted = io.BytesIO()
    c = canvas.Canvas(encrypted, pagesize=A4, encrypt="secret-password", invariant=1)
    c.drawString(50, 780, "INVOICE  Invoice No: ENC-1  Total: 100.00")
    c.showPage()
    c.save()
    add("bad_encrypted.pdf", encrypted.getvalue(), "FAILED", "password-protected PDF")
    return out


# --- assembly -------------------------------------------------------------------------------------


def carrier_counts(n: int) -> dict[str, int]:
    """How many of the n invoices go to each carrier (digital_pdf takes the remainder)."""
    counts = {name: max(1, round(n * share)) for name, share in CARRIER_SHARES.items()}
    counts["multi_pdf"] = max(2, counts["multi_pdf"])
    counts["xlsx"] = max(2, counts["xlsx"])
    counts["digital_pdf"] = n - sum(counts.values())
    if counts["digital_pdf"] < 1:
        raise SystemExit(f"--n {n} is too small for every carrier; use at least 20")
    return counts


def file_entry(name: str, carrier: str, file_type: str, invoices: list[Invoice], noise: str | None = None, doc_issues: list[str] | None = None) -> dict[str, Any]:
    return {"file": f"files/{name}", "carrier": carrier, "file_type": file_type, "noise": noise, "expect_status": "COMPLETED",
            "expected_error": None, "expected_document_issues": doc_issues or [], "invoices": [inv.to_json() for inv in invoices]}


def generate(n: int, seed: int, out_dir: Path) -> dict[str, Any]:
    """Build the whole dataset under ``out_dir`` and return the ground-truth document."""
    rng = random.Random(seed)
    nrng = np.random.default_rng(seed)
    files_dir = out_dir / "files"
    if files_dir.exists():
        shutil.rmtree(files_dir)
    files_dir.mkdir(parents=True)

    counts = carrier_counts(n)
    carriers = [c for c, k in counts.items() for _ in range(k)]
    invoices = []
    for index, carrier in enumerate(carriers, start=1):
        template = "ABC"[index % 3]
        max_items = 6
        inv = make_invoice(rng, index, template, rng.randrange(3), max_items)
        inv.print_line_items = not (carrier in ("csv", "xls") or (carrier == "xlsx" and index % 2 == 0))
        invoices.append((carrier, inv))
    # A long, two-page invoice inside the multi-invoice PDF.
    multi = [inv for c, inv in invoices if c == "multi_pdf"]
    long_inv = multi[min(1, len(multi) - 1)]
    extra = [Item(f"Spare part kit type {k}", Decimal(rng.randint(1, 9)), _money(rng, 5, 90), Decimal(0)) for k in range(1, 22)]
    for item in extra:
        item.amount = (item.quantity * item.unit_price).quantize(CENT)
    long_inv.items += extra
    long_inv.subtotal = sum((i.amount for i in long_inv.items), Decimal(0))
    long_inv.tax = (long_inv.subtotal * long_inv.tax_rate).quantize(CENT, ROUND_HALF_UP)
    long_inv.total = long_inv.subtotal + long_inv.tax

    # Planted errors. Line/subtotal errors need printed line items; missing fields and wrong totals
    # go to single-invoice files only (in a multi-invoice file the number separates the invoices).
    with_items = [inv for c, inv in invoices if inv.print_line_items and c != "multi_pdf"]
    tiff_pair = {inv.gid for c, inv in invoices if c == "tiff"}
    tiff_pair = set(sorted(tiff_pair)[:2]) if len(tiff_pair) >= 2 else set()  # the two-invoice TIFF below
    single = [inv for c, inv in invoices if c not in ("multi_pdf",) + SHEET_CARRIERS and inv.gid not in tiff_pair]
    sheet_rows = [inv for c, inv in invoices if c in ("csv", "xls")]
    plan = [("total_mismatch", single, 4), ("total_mismatch", sheet_rows, 1), ("subtotal_mismatch", with_items, 3),
            ("line_item_mismatch", with_items, 3), ("missing_supplier_name", single, 2), ("missing_invoice_date", single, 2),
            ("missing_invoice_number", single, 1), ("missing_total", single, 1), ("future_date", single, 1)]
    used: set[str] = set()
    for error, pool, k in plan:
        candidates = [inv for inv in pool if inv.gid not in used]
        for inv in rng.sample(candidates, min(k, len(candidates))):
            plant(inv, error, rng)
            used.add(inv.gid)

    entries: list[dict[str, Any]] = []
    levels = list(NOISE_LEVELS)
    by_carrier: dict[str, list[Invoice]] = {}
    for carrier, inv in invoices:
        by_carrier.setdefault(carrier, []).append(inv)

    for inv in by_carrier.get("digital_pdf", []):
        name = f"{inv.gid.lower()}_digital.pdf"
        write_pdf(files_dir / name, layout_invoice(inv))
        entries.append(file_entry(name, "digital_pdf", "pdf", [inv]))

    pages = [page for inv in by_carrier["multi_pdf"] for page in layout_invoice(inv)]
    write_pdf(files_dir / "multi_invoice.pdf", pages)
    entries.append(file_entry("multi_invoice.pdf", "multi_pdf", "pdf", by_carrier["multi_pdf"]))

    level_index = 0
    for carrier in ("scanned_pdf", "jpg", "png"):
        for inv in by_carrier.get(carrier, []):
            level = levels[level_index % len(levels)]
            level_index += 1
            images = [degrade(render_image(p), level, nrng) for p in layout_invoice(inv)]
            ext = {"scanned_pdf": "pdf", "jpg": "jpg", "png": "png"}[carrier]
            name = f"{inv.gid.lower()}_{carrier}_{level}.{ext}"
            if carrier == "scanned_pdf":
                write_scanned_pdf(files_dir / name, images)
            else:
                write_images(files_dir / name, carrier, images, level)
            entries.append(file_entry(name, carrier, {"jpg": "jpeg"}.get(ext, ext), [inv], level))

    tiffs = by_carrier.get("tiff", [])
    groups = [tiffs[:2]] + [[inv] for inv in tiffs[2:]] if len(tiffs) >= 2 else [[inv] for inv in tiffs]
    for group in groups:  # the first TIFF holds two invoices, one per frame
        level = levels[level_index % len(levels)]
        level_index += 1
        images = [degrade(render_image(p), level, nrng) for inv in group for p in layout_invoice(inv)]
        name = f"{'_'.join(inv.gid.lower() for inv in group)}_tiff_{level}.tiff"
        write_images(files_dir / name, "tiff", images, level)
        entries.append(file_entry(name, "tiff", "tiff", group, level))

    xlsx_inv = by_carrier["xlsx"]
    by_rows = [inv for inv in xlsx_inv if not inv.print_line_items]
    by_lines = [inv for inv in xlsx_inv if inv.print_line_items]
    write_xlsx(files_dir / "invoices_register.xlsx", by_rows, by_lines)
    entries.append(file_entry("invoices_register.xlsx", "xlsx", "xlsx", by_rows + by_lines))
    if by_carrier.get("csv"):
        write_csv(files_dir / "invoices_eu.csv", by_carrier["csv"])
        entries.append(file_entry("invoices_eu.csv", "csv", "csv", by_carrier["csv"]))
    if by_carrier.get("xls"):
        write_xls(files_dir / "invoices_legacy.xls", by_carrier["xls"])
        entries.append(file_entry("invoices_legacy.xls", "xls", "xls", by_carrier["xls"]))

    # Duplicates (uploaded after their originals): an exact copy of a file, and two invoices
    # re-sent in another format (same supplier + number, new file).
    clean_digital = [e for e in entries if e["carrier"] == "digital_pdf" and not e["invoices"][0]["planted"]]
    original = rng.choice(clean_digital)
    copy_name = original["file"].split("/")[1].replace(".pdf", "_copy.pdf")
    shutil.copyfile(out_dir / original["file"], files_dir / copy_name)
    copied = json.loads(json.dumps(original["invoices"]))
    for record in copied:
        record["id"] += "-copy"
        record["duplicate_of"] = original["invoices"][0]["id"]
        record["planted"] = ["duplicate_file"]
        record["expected_issues"].append({"code": "DUPLICATE_INVOICE", "field": "invoice_number"})
    entries.append({**original, "file": f"files/{copy_name}", "expected_document_issues": ["DUPLICATE_FILE"], "invoices": copied})

    sources = [inv for c, inv in invoices if c == "digital_pdf" and not inv.planted and inv.gid != original["invoices"][0]["id"]]
    for k, src in enumerate(rng.sample(sources, 2)):
        dup = Invoice(**{**src.__dict__, "gid": f"{src.gid}-dup", "planted": ["duplicate_invoice"], "duplicate_of": src.gid, "items": list(src.items)})
        level = "clean" if k == 0 else "low"
        image = degrade(render_image(layout_invoice(dup)[0]), level, nrng)
        name = f"{dup.gid.lower()}_resent_{level}.png"
        write_images(files_dir / name, "png", [image], level)
        entries.append(file_entry(name, "png", "png", [dup], level))

    entries += write_corrupted(files_dir, files_dir / original["file"].split("/")[1], files_dir / "invoices_register.xlsx")
    for order, entry in enumerate(entries):
        entry["upload_order"] = order
    return {
        "generator": {"script": "scripts/generate_dataset.py", "n": n, "seed": seed, "scan_dpi": SCAN_DPI, "noise_levels": {k: list(v) for k, v in NOISE_LEVELS.items()}},
        "issue_codes_scored": ["MISSING_FIELD", "INVALID_DATE", "LINE_ITEM_MISMATCH", "SUBTOTAL_MISMATCH", "TOTAL_MISMATCH", "DUPLICATE_INVOICE", "DUPLICATE_FILE"],
        "files": entries,
    }


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--n", type=int, default=60, help="number of distinct invoices (default 60)")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "data")
    args = parser.parse_args()
    truth = generate(args.n, args.seed, args.out)
    (args.out / "ground_truth.json").write_text(json.dumps(truth, indent=2, ensure_ascii=False), encoding="utf-8")
    files = truth["files"]
    invoices = sum(len(f["invoices"]) for f in files)
    print(f"Wrote {len(files)} files with {invoices} ground-truth invoices to {args.out}")


if __name__ == "__main__":
    main()
