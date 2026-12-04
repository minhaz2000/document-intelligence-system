"""Builders for test input files (PDFs, images, workbooks, CSVs). Everything is generated, nothing is checked in."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.platypus import Table, TableStyle

INVOICE_LINES = [
    "INVOICE",
    "Invoice No: INV-2024-0042",
    "Invoice Date: 2024-03-15",
    "Supplier: Acme Trading Ltd",
    "Customer: Globex Corporation",
    "Description Qty Unit Price Amount",
    "Steel bolts 10 12.50 125.00",
    "Copper wire 5 20.00 100.00",
    "Subtotal: 225.00",
    "Tax: 22.50",
    "Total: 247.50 USD",
]


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in ("arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def render_text_image(lines: Sequence[str] = INVOICE_LINES, width: int = 1700, font_size: int = 40) -> Image.Image:
    """White page with black text lines (a clean "scan" at roughly 200 DPI)."""
    line_height = int(font_size * 1.8)
    image = Image.new("L", (width, 150 + line_height * len(lines) + 150), 255)
    draw = ImageDraw.Draw(image)
    font = _font(font_size)
    for i, line in enumerate(lines):
        draw.text((120, 150 + i * line_height), line, fill=0, font=font)
    return image


def degrade(image: Image.Image, seed: int = 0, noise: float = 25.0, contrast: float = 0.45, blur: bool = True) -> Image.Image:
    """Low contrast + gaussian noise (+ slight blur): a poor-quality scan."""
    rng = np.random.default_rng(seed)
    array = np.asarray(image.convert("L"), dtype=np.float64)
    array = 128 + (array - 128) * contrast
    array = np.clip(array + rng.normal(0, noise, array.shape), 0, 255).astype(np.uint8)
    result = Image.fromarray(array, "L")
    return result.filter(ImageFilter.GaussianBlur(0.8)) if blur else result


def make_text_pdf(path: Path, pages: Sequence[Sequence[str]] | None = None, with_table: bool = True) -> Path:
    """Digital PDF with a real text layer; the first page also gets a ruled line-item table."""
    pages = pages or [INVOICE_LINES]
    pdf = canvas.Canvas(str(path), pagesize=A4)
    for page_index, lines in enumerate(pages):
        y = 800
        for line in lines:
            pdf.drawString(60, y, line)
            y -= 18
        if with_table and page_index == 0:
            table = Table([["Description", "Qty", "Unit Price", "Amount"], ["Steel bolts", "10", "12.50", "125.00"], ["Copper wire", "5", "20.00", "100.00"]])
            table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
            table.wrapOn(pdf, 400, 200)
            table.drawOn(pdf, 60, y - 80)
        pdf.showPage()
    pdf.save()
    return path


def make_mixed_pdf(path: Path, scanned: Image.Image, text_lines: Sequence[str] = INVOICE_LINES, encrypt: str | None = None) -> Path:
    """Page 1: text layer. Page 2: only an embedded image (a scanned page)."""
    pdf = canvas.Canvas(str(path), pagesize=A4, encrypt=encrypt)
    y = 800
    for line in text_lines:
        pdf.drawString(60, y, line)
        y -= 18
    pdf.showPage()
    width, height = A4
    pdf.drawImage(ImageReader(scanned.convert("RGB")), 0, height - width * scanned.height / scanned.width, width=width, height=width * scanned.height / scanned.width)
    pdf.showPage()
    pdf.save()
    return path


def make_scanned_pdf(path: Path, images: Sequence[Image.Image]) -> Path:
    """Image-only PDF (no text layer), one page per image."""
    first, *rest = [img.convert("RGB") for img in images]
    first.save(path, "PDF", resolution=200, save_all=True, append_images=rest)
    return path


def make_zero_page_pdf(path: Path) -> Path:
    """Syntactically valid PDF whose page tree is empty."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [] /Count 0 >>"]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))
    return path


def make_xls(path: Path, sheets: dict[str, list[list[object]]]) -> Path:
    """Legacy .xls workbook (BIFF8) via xlwt; ``date`` values get a date format."""
    import datetime as dt

    import xlwt

    book = xlwt.Workbook()
    date_style = xlwt.easyxf(num_format_str="YYYY-MM-DD")
    for name, rows in sheets.items():
        sheet = book.add_sheet(name)
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                if isinstance(value, dt.date):
                    sheet.write(r, c, value, date_style)
                elif value is not None:
                    sheet.write(r, c, value)
    book.save(str(path))
    return path


def make_xlsx(path: Path, sheets: dict[str, list[list[object]]]) -> Path:
    """XLSX workbook via openpyxl."""
    from openpyxl import Workbook

    book = Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(list(row))
    book.save(path)
    return path
