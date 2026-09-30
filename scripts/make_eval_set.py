"""Builds the evaluation set (Milestone 5): 25 FICTIONAL documents + correct answers.

    python scripts/make_eval_set.py

Writes evals/supplier_invoice/:
  manifest.yaml        the cases in the order they must run, plus "as_of" (fixed "today")
  docs/<case>.pdf|jpg  the documents
  labels/<case>.json   what a careful person would record, and which flags SHOULD fire

Each document and its label are made from the same description below, so the
labels are exact. Then a SELF-CHECK runs the real validation checks (M2) on
every label: the check flags that fire must equal the label's expected flags,
or the script stops. That keeps labels and config honest with each other.

Everything is made up. Never put real client documents in here.
"""

from __future__ import annotations

import json
import math
import sys
from datetime import date, timedelta
from pathlib import Path

import yaml
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "evals" / "supplier_invoice"
AS_OF = date(2026, 9, 30)  # the fixed "today" for date checks, so results don't drift
FONTS = Path("C:/Windows/Fonts")

sys.path.insert(0, str(ROOT / "src"))
from extractor.config import load_document_type  # noqa: E402
from extractor.validation import run_checks  # noqa: E402

DOC_TYPE = load_document_type("supplier_invoice")
CHECK_NAMES = {c.name for c in DOC_TYPE.validation}


# --- Describing a document ----------------------------------------------


def item(desc, qty, unit, *, printed_total=None, discount_pct=None, vatable=True):
    true_total = round(qty * unit * (1 - (discount_pct or 0) / 100), 2)
    return {
        "description": desc, "quantity": qty, "unit_price": unit,
        "line_total": true_total if printed_total is None else printed_total,
        "true_total": true_total, "discount_pct": discount_pct, "vatable": vatable,
    }


def invoice(supplier, vat_no, number, inv_date, due, items, *, title="TAX INVOICE", currency="ZAR",
            money_style="en", layout="A", faded_vat=False, vat_per_line=False, vat_inclusive_lines=False,
            no_vat=False, total_adjust=0.0, date_style="long"):
    """due: a date, or an int = payment terms in days ("30 days")."""
    subtotal = round(sum(i["true_total"] for i in items), 2)
    vatable = [i["true_total"] for i in items if i["vatable"]]
    if no_vat:
        vat = 0.0
    elif vat_per_line:
        vat = round(sum(round(t * 0.15, 2) for t in vatable), 2)
    else:
        vat = round(sum(vatable) * 0.15, 2)
    total = round(subtotal + vat + total_adjust, 2)
    if vat_inclusive_lines:  # lines printed including VAT
        items = [dict(i, unit_price=round(i["unit_price"] * 1.15, 2), line_total=round(i["line_total"] * 1.15, 2))
                 for i in items]
    due_date = inv_date + timedelta(days=due) if isinstance(due, int) else due
    return dict(supplier=supplier, vat_no=vat_no, number=number, inv_date=inv_date, due=due, due_date=due_date,
                items=items, title=title, currency=currency, money_style=money_style, layout=layout,
                faded_vat=faded_vat, subtotal=subtotal, vat=vat, total=total, no_vat=no_vat,
                vat_inclusive_lines=vat_inclusive_lines, date_style=date_style)


def label_for(spec, expected_flags=(), allowed_flags=(), notes=""):
    fields = {
        "supplier_name": spec["supplier"],
        "supplier_vat_number": spec["vat_no"],
        "invoice_number": spec["number"],
        "invoice_date": spec["inv_date"].isoformat(),
        "due_date": spec["due_date"].isoformat() if spec["due_date"] else None,
        "currency": spec["currency"],
        "subtotal_excl_vat": spec["subtotal"],
        # No VAT line printed -> nothing to record ("as printed"); a person decides.
        "vat_amount": None if spec["no_vat"] else spec["vat"],
        "total_amount": spec["total"],
    }
    lines = [{k: i[k] for k in ("description", "quantity", "unit_price", "line_total")} for i in spec["items"]]
    return {"document_matches_type": True, "fields": fields, "line_items": lines,
            "expected_flags": list(expected_flags), "allowed_flags": list(allowed_flags), "notes": notes}


def not_an_invoice_label(notes):
    return {"document_matches_type": False, "fields": {}, "line_items": [],
            "expected_flags": ["document"], "allowed_flags": [], "notes": notes}


# --- Writing numbers and dates the way the document shows them ---------------


def money(x, style):
    sign = "-" if x < 0 else ""
    whole, cents = f"{abs(x):,.2f}".split(".")
    if style == "za":  # "R 1 234,56"
        return f"{sign}R {whole.replace(',', ' ')},{cents}"
    if style == "usd":
        return f"{sign}${whole}.{cents}"
    return f"{sign}R{whole}.{cents}"


def show_date(d, style):
    return {"long": d.strftime("%d %B %Y"), "slash": d.strftime("%d/%m/%Y"), "iso": d.isoformat()}[style]


def text_lines(spec):
    """The document as a simple list of (size, text) lines, for photo renderings."""
    s = spec
    out = [("big", s["supplier"]), ("small", "14 Fictional Street, Stellenbosch, 7600")]
    if s["vat_no"]:
        out.append(("small", f"VAT No: {s['vat_no']}"))
    out += [("big", s["title"]), ("normal", f"Invoice no: {s['number']}"),
            ("normal", f"Date: {show_date(s['inv_date'], s['date_style'])}"),
            ("normal", f"Due: {s['due']} days" if isinstance(s['due'], int) else f"Due: {show_date(s['due'], s['date_style'])}"),
            ("normal", "")]
    out.append(("normal", "Description | Qty | Unit price | Amount"))
    for i in s["items"]:
        out.append(("normal", f"{i['description']} | {i['quantity']} | {money(i['unit_price'], s['money_style'])} | "
                              f"{money(i['line_total'], s['money_style'])}"))
    out += [("normal", ""), ("normal", f"Subtotal (excl. VAT): {money(s['subtotal'], s['money_style'])}")]
    if not s["no_vat"]:
        out.append(("normal", f"VAT @ 15%: {money(s['vat'], s['money_style'])}"))
    out.append(("big", f"TOTAL DUE: {money(s['total'], s['money_style'])}"))
    return out


# --- Rendering PDFs -----------------------------------------------------------


def render_pdf(path: Path, spec: dict) -> None:
    s, ms = spec, spec["money_style"]
    font = "Times-Roman" if s["layout"] == "C" else "Helvetica"
    bold = "Times-Bold" if s["layout"] == "C" else "Helvetica-Bold"
    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)  # invariant: same bytes every time
    w, h = A4
    y = h - 25 * mm

    if s["layout"] == "B":  # title left, supplier right
        c.setFont(bold, 20)
        c.drawString(20 * mm, y, s["title"])
        c.setFont(bold, 12)
        c.drawRightString(w - 20 * mm, y, s["supplier"])
        info_x, align_right = w - 20 * mm, True
    else:  # supplier left, title right (A) or centred header (C)
        c.setFont(bold, 18)
        (c.drawCentredString(w / 2, y, s["supplier"]) if s["layout"] == "C" else c.drawString(20 * mm, y, s["supplier"]))
        c.setFont(bold, 14)
        c.drawRightString(w - 20 * mm, y - (10 * mm if s["layout"] == "C" else 0), s["title"])
        info_x, align_right = 20 * mm, False

    c.setFont(font, 9)
    draw = c.drawRightString if align_right else c.drawString
    draw(info_x, y - 6 * mm, "14 Fictional Street, Stellenbosch, 7600  |  accounts@example.co.za")
    if s["vat_no"]:
        if s["faded_vat"]:
            c.setFillColor(colors.Color(0.8, 0.8, 0.8))
        draw(info_x, y - 11 * mm, f"VAT No: {s['vat_no']}")
        c.setFillColor(colors.black)

    c.setFont(font, 10)
    y -= 22 * mm
    due_text = f"{s['due']} days" if isinstance(s["due"], int) else show_date(s["due"], s["date_style"])
    for text in (f"Invoice no: {s['number']}", f"Date: {show_date(s['inv_date'], s['date_style'])}", f"Due: {due_text}"):
        c.drawRightString(w - 20 * mm, y, text)
        y -= 5 * mm
    c.drawString(20 * mm, y + 10 * mm, "Bill to: Demo Client (Pty) Ltd, 1 Sample Street, Stellenbosch")

    has_discount = any(i["discount_pct"] for i in s["items"])
    cols = [(22, "Description"), (112, "Qty"), (127, "Unit price")] + ([(152, "Disc.")] if has_discount else []) + [(170, "Amount")]

    def header_row(y):
        c.setFillColor(colors.Color(0.92, 0.92, 0.92))
        c.rect(20 * mm, y - 2 * mm, w - 40 * mm, 7 * mm, stroke=0, fill=1)
        c.setFillColor(colors.black)
        c.setFont(bold, 9)
        for x, t in cols:
            c.drawString(x * mm, y, t)
        c.setFont(font, 9)

    y -= 8 * mm
    header_row(y)
    for i in s["items"]:
        y -= 6.5 * mm
        if y < 45 * mm:  # new page, repeat the table header
            c.setFont(font, 8)
            c.drawString(20 * mm, 15 * mm, "Continued on next page")
            c.showPage()
            y = h - 30 * mm
            header_row(y)
            y -= 6.5 * mm
        c.drawString(22 * mm, y, i["description"])
        c.drawString(112 * mm, y, f"{i['quantity']:g}")
        c.drawString(127 * mm, y, money(i["unit_price"], ms))
        if has_discount:
            c.drawString(152 * mm, y, f"{i['discount_pct']:g}%" if i["discount_pct"] else "")
        c.drawString(170 * mm, y, money(i["line_total"], ms))
        if s["layout"] == "B":
            c.setStrokeColor(colors.Color(0.8, 0.8, 0.8))
            c.line(20 * mm, y - 2 * mm, w - 20 * mm, y - 2 * mm)

    y -= 12 * mm
    rows = [("Subtotal (excl. VAT)", s["subtotal"], False)]
    if not s["no_vat"]:
        rows.append(("VAT @ 15%", s["vat"], False))
    rows.append(("TOTAL DUE" if s["title"] != "CREDIT NOTE" else "TOTAL CREDIT", s["total"], True))
    for text, value, strong in rows:
        c.setFont(bold if strong else font, 10)
        c.drawRightString(160 * mm, y, text)
        c.drawString(170 * mm, y, money(value, ms))
        y -= 6 * mm
    if s["vat_inclusive_lines"]:
        c.setFont(font, 8)
        c.drawString(20 * mm, y - 4 * mm, "Line amounts include VAT.")
    c.setFont(font, 7)
    c.drawString(20 * mm, 12 * mm, "Fictional sample document for testing. Banking: Fictional Bank 000000.")
    c.save()


def render_statement(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    w, h = A4
    c.setFont("Helvetica-Bold", 18)
    c.drawString(20 * mm, h - 25 * mm, "Karoo Office Supplies (Pty) Ltd")
    c.setFont("Helvetica-Bold", 14)
    c.drawRightString(w - 20 * mm, h - 25 * mm, "STATEMENT OF ACCOUNT")
    c.setFont("Helvetica", 10)
    c.drawString(20 * mm, h - 40 * mm, "Account: Demo Client (Pty) Ltd      Statement date: 30 September 2026")
    y = h - 55 * mm
    for row in [("Date", "Reference", "Debit", "Credit", "Balance"),
                ("01/09/2026", "Opening balance", "", "", "R2,300.00"),
                ("05/09/2026", "INV-2026-0139", "R1,150.00", "", "R3,450.00"),
                ("10/09/2026", "Payment - thank you", "", "R2,300.00", "R1,150.00"),
                ("15/09/2026", "INV-2026-0147", "R7,998.25", "", "R9,148.25")]:
        for x, t in zip((20, 45, 95, 125, 155), row):
            c.drawString(x * mm, y, t)
        y -= 7 * mm
    c.setFont("Helvetica-Bold", 11)
    c.drawString(125 * mm, y - 5 * mm, "Amount due: R9,148.25")
    c.save()


def render_letter(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(20 * mm, 270 * mm, "Stellenbosch Book Club: October reminder")
    c.setFont("Helvetica", 11)
    for n, line in enumerate(["Dear members,", "Our next meeting is on Thursday 15 October at 18:30.",
                              "Please bring snacks to share.", "Kind regards, the (fictional) committee"]):
        c.drawString(20 * mm, (255 - n * 8) * mm, line)
    c.save()


# --- Rendering "photos" ----------------------------------------------------


def _font(name, size):
    try:
        return ImageFont.truetype(str(FONTS / name), size)
    except OSError:
        return ImageFont.load_default(size=size)


def render_photo(spec, *, font_file="arial.ttf", width=1654) -> Image.Image:
    """A page of the document as an image (A4 at 200 dpi)."""
    height = round(width * math.sqrt(2))
    img = Image.new("RGB", (width, height), (246, 244, 238))
    d = ImageDraw.Draw(img)
    sizes = {"big": _font(font_file, 52), "normal": _font(font_file, 34), "small": _font(font_file, 28)}
    y = 110
    for size, text in text_lines(spec):
        d.text((100, y), text, fill=(25, 25, 30), font=sizes[size])
        y += {"big": 80, "normal": 54, "small": 46}[size]
    return img


def on_desk(page: Image.Image, angle: float, shadow: bool) -> Image.Image:
    """Put the page on a darker desk, slightly rotated, optionally with a shadow across it."""
    desk = Image.new("RGB", (page.width + 300, page.height + 300), (92, 78, 64))
    rotated = page.rotate(angle, expand=True, fillcolor=(92, 78, 64), resample=Image.BICUBIC)
    desk.paste(rotated, ((desk.width - rotated.width) // 2, (desk.height - rotated.height) // 2))
    if shadow:  # darker towards one corner, like a hand or phone over the page
        mask = Image.linear_gradient("L").resize(desk.size).rotate(35)
        dark = Image.new("RGB", desk.size, (40, 35, 30))
        desk = Image.composite(dark, desk, mask.point(lambda v: int(v * 0.45)))
    return desk


def save_photo(img, path, *, quality=88, exif=None):
    img.save(path, format="JPEG", quality=quality, **({"exif": exif} if exif is not None else {}))


# --- The cases --------------------------------------------------------------


def cases():
    """(case_id, kind, spec or renderer, label). Order matters: case 1 before case 20."""
    d = date
    karoo = invoice("Karoo Office Supplies (Pty) Ltd", "4123456789", "INV-2026-0147", d(2026, 9, 15), d(2026, 10, 15),
                    [item("A4 copy paper, 80gsm (box of 5 reams)", 4, 289.00), item("Toner cartridge, black", 2, 1150.00),
                     item("Ergonomic office chair", 1, 3499.00)])
    specs = [
        ("case_01_clean", "pdf", karoo, label_for(karoo, notes="Baseline clean invoice.")),
    ]

    def add(case_id, kind, spec, **label_kw):
        specs.append((case_id, kind, spec, label_for(spec, **label_kw)))

    add("case_02_clean_layout_b", "pdf", invoice(
        "Umhlanga Print & Signs (Pty) Ltd", "4234567890", "UPS-7781", d(2026, 9, 10), d(2026, 10, 10),
        [item("Vinyl banner 3m x 1m", 2, 650.00), item("A5 flyers, full colour (1000)", 1, 1240.00),
         item("Design fee", 1, 850.00)], layout="B"), notes="Different layout: title left, supplier right.")
    add("case_03_clean_layout_c", "pdf", invoice(
        "Garden Route Catering CC", "4345678901", "GRC/2026/315", d(2026, 9, 18), d(2026, 10, 2),
        [item("Platters, finger food (serves 20)", 3, 780.00), item("Coffee and tea station", 1, 450.00),
         item("Waitron, per hour", 6, 120.00), item("Delivery", 1, 180.00)], layout="C", date_style="iso"),
        notes="Serif font, centred header, ISO dates.")
    add("case_04_sa_number_format", "pdf", invoice(
        "Boland Bakery Wholesale CC", "4987654321", "BBW/0932", d(2026, 9, 3), d(2026, 10, 3),
        [item("Sourdough loaves (crate of 20)", 3, 540.00), item("Rusks, buttermilk 1kg", 12, 89.50),
         item("Delivery fee", 1, 150.00)], money_style="za", date_style="slash"),
        allowed_flags=["invoice_date", "due_date"],
        notes="Amounts written 'R 1 234,56'. Dates printed dd/mm/yyyy, which is ambiguous: "
              "flagging them for a check is acceptable caution.")
    add("case_05_faded_vat_number", "pdf", invoice(
        "Stellenbosch Wine Logistics (Pty) Ltd", "4456789012", "SWL-2231", d(2026, 9, 12), d(2026, 10, 12),
        [item("Pallet transport, local", 2, 1450.00), item("Cold storage, per week", 3, 380.00)], faded_vat=True),
        allowed_flags=["supplier_vat_number"], notes="VAT number printed very pale; a flag on it is acceptable.")
    add("case_06_payment_terms_due_date", "pdf", invoice(
        "Paarl Paper Products CC", "4567890123", "PPP-0456", d(2026, 9, 8), 30,
        [item("Brown paper bags (500)", 4, 210.00), item("Printed labels (1000)", 2, 395.00)]),
        expected_flags=["due_date"], notes="Due shown as '30 days': the date must be calculated AND flagged (M4 regression).")
    add("case_07_vat_inclusive_lines", "pdf", invoice(
        "Overberg Farm Supplies (Pty) Ltd", "4678901234", "OFS-11820", d(2026, 9, 14), d(2026, 10, 14),
        [item("Chicken feed 50kg", 6, 420.00), item("Fencing wire 50m", 4, 365.00), item("Water trough", 1, 1290.00)],
        vat_inclusive_lines=True),
        notes="Line prices and amounts include VAT; lines add up to the total. No line_maths flags expected.")
    add("case_08_bad_line_maths", "pdf", invoice(
        "Cape Fresh Produce (Pty) Ltd", "4555666777", "CFP-10233", d(2026, 9, 22), d(2026, 10, 22),
        [item("Tomatoes, 10kg box", 5, 180.00), item("Onions, 10kg bag", 4, 95.00, printed_total=350.00),
         item("Butternut, 15kg bag", 3, 140.00)]),
        expected_flags=["lines_add_up", "line_maths[2]"], notes="Line 2 printed as 350.00 instead of 380.00.")
    add("case_09_total_wrong", "pdf", invoice(
        "Karoo Office Supplies (Pty) Ltd", "4123456789", "INV-2026-0152", d(2026, 9, 21), d(2026, 10, 21),
        [item("Whiteboard markers (box)", 5, 95.00), item("Lever arch files", 20, 42.00)], total_adjust=100.00),
        expected_flags=["total_adds_up"], notes="Printed total is R100 more than subtotal + VAT.")
    add("case_10_zero_rated_items", "pdf", invoice(
        "Winelands Wholesale Foods (Pty) Ltd", "4789012345", "WWF-8812", d(2026, 9, 16), d(2026, 10, 16),
        [item("Brown bread (zero-rated)", 40, 16.50, vatable=False), item("Maize meal 10kg (zero-rated)", 10, 89.00, vatable=False),
         item("Dishwashing liquid 5L", 6, 115.00), item("Paper towels (case)", 4, 245.00)]),
        expected_flags=["vat_rate_matches"], notes="Mixed zero-rated and standard-rated items: VAT below 15% of subtotal.")
    add("case_11_no_vat_number_small_supplier", "pdf", invoice(
        "Sipho's Garden Services", None, "SGS-044", d(2026, 9, 19), d(2026, 9, 30),
        [item("Garden maintenance, September", 1, 1800.00), item("Refuse removal", 2, 150.00)],
        title="INVOICE", no_vat=True),
        expected_flags=["vat_amount"],
        notes="Not VAT-registered: no VAT line printed, so vat_amount is empty and flagged as missing "
              "(a person decides). The absent VAT number should ideally NOT be flagged.")
    add("case_12_long_invoice_per_line_vat", "pdf", invoice(
        "Midrand Hardware Depot (Pty) Ltd", "4890123456", "MHD-55102", d(2026, 9, 17), d(2026, 10, 17),
        [item(f"{name}", q, u) for name, q, u in [
            ("Wood screws 4x40 (200)", 3, 84.99), ("Wall plugs 6mm (100)", 5, 37.49), ("Masking tape 48mm", 12, 29.99),
            ("Paint roller 230mm", 4, 64.95), ("PVA paint white 5L", 3, 389.99), ("Sandpaper P120 (10)", 6, 42.49),
            ("Extension cord 10m", 2, 199.99), ("Safety glasses", 10, 34.95), ("Work gloves (pair)", 10, 49.99),
            ("Spirit level 600mm", 2, 149.99), ("Drill bits HSS set", 1, 329.99), ("Silicone sealant", 8, 69.99),
            ("Cable ties (100)", 4, 24.99), ("Measuring tape 5m", 3, 89.99)]], vat_per_line=True),
        notes="14 lines; VAT calculated and rounded per line, so it differs from 15% x subtotal by a few cents.")
    add("case_13_line_discounts", "pdf", invoice(
        "Tygerberg Tech Supplies (Pty) Ltd", "4901234567", "TTS-3390", d(2026, 9, 11), d(2026, 10, 11),
        [item("27in monitor", 2, 3299.00, discount_pct=10), item("USB-C docking station", 2, 1899.00),
         item("Wireless keyboard + mouse", 4, 649.00, discount_pct=5)]),
        expected_flags=["line_maths[1]", "line_maths[3]"],
        notes="KNOWN LIMITATION: discounted lines make qty x unit price differ from the line total, so line_maths flags them.")
    add("case_14_future_invoice_date", "pdf", invoice(
        "Knysna Timber Traders CC", "4012345678", "KTT-7765", d(2026, 10, 20), d(2026, 11, 19),
        [item("Pine planks 38x114 (3m)", 20, 89.00), item("Deck screws (500)", 2, 245.00)]),
        expected_flags=["invoice_date_plausible"], notes="Invoice dated after the eval's 'today' (2026-09-30).")
    add("case_15_photo_skew_shadow", "photo_skew", invoice(
        "Mzansi Electrical Supplies (Pty) Ltd", "4135792468", "MES-2209", d(2026, 9, 20), d(2026, 10, 20),
        [item("LED downlight 9W", 24, 54.00), item("Cable 2.5mm twin+earth (100m)", 2, 1450.00),
         item("DB board 12-way", 1, 689.00)]),
        notes="Photo: page rotated 2.5 degrees on a desk with a shadow.")
    add("case_16_photo_blurry_low_res", "photo_blurry", invoice(
        "Durban Office Furniture (Pty) Ltd", "4246813579", "DOF-9031", d(2026, 9, 9), d(2026, 10, 9),
        [item("Office desk 1600mm", 2, 2450.00), item("Filing cabinet 3-drawer", 1, 1790.00),
         item("Visitor chair", 4, 695.00)]),
        allowed_flags=[f.name for f in DOC_TYPE.fields],
        notes="Degraded photo: extraction may be uncertain, but anything wrong must be FLAGGED.")
    add("case_17_photo_sideways_gps", "photo_sideways", invoice(
        "Highveld Hardware (Pty) Ltd", "4111222333", "HH-5521", d(2026, 9, 18), d(2026, 10, 18),
        [item("Wood screws, box of 200", 3, 85.00), item("Cordless drill 18V", 1, 1899.00)], money_style="za"),
        notes="Stored sideways with an EXIF rotation note and fake GPS.")
    add("case_18_two_pages", "pdf", invoice(
        "Cape Builders Warehouse (Pty) Ltd", "4357911246", "CBW-120045", d(2026, 9, 23), d(2026, 10, 23),
        [item(f"Building material item {n:02d}", (n % 4) + 1, 45.00 + n * 12.5) for n in range(1, 31)]),
        notes="30 lines spread over two pages; totals on page 2.")
    specs.append(("case_19_not_an_invoice_letter", "letter", None,
                  not_an_invoice_label("A club newsletter, not an invoice.")))
    dup = label_for(karoo, expected_flags=["not_a_duplicate"], notes="A photo of case 1: same invoice, different file.")
    specs.append(("case_20_duplicate_photo_of_case_01", "photo_skew", karoo, dup))

    credit = invoice("Karoo Office Supplies (Pty) Ltd", "4123456789", "CN-2026-0012", d(2026, 9, 25), d(2026, 9, 25),
                     [item("Return: Toner cartridge, black", -1, 1150.00)], title="CREDIT NOTE")
    specs.append(("case_21_credit_note", "pdf", credit,
                  not_an_invoice_label("A credit note (negative amounts): must not be treated as an invoice to pay.")))
    specs.append(("case_22_supplier_statement", "statement", None,
                  not_an_invoice_label("A statement listing several invoices and a payment.")))
    quote = invoice("Winelands Stationers CC", "4222333444", "Q-2026-118", d(2026, 9, 26), d(2026, 10, 26),
                    [item("Printer paper A4 (box)", 10, 320.00), item("Ballpoint pens (50)", 5, 145.00)], title="QUOTATION")
    specs.append(("case_23_quote", "pdf", quote, not_an_invoice_label("A quotation, not a tax invoice.")))
    add("case_24_handwritten_photo", "photo_handwritten", invoice(
        "Bongani Plumbing", "4468024680", "BP-017", d(2026, 9, 24), d(2026, 10, 8),
        [item("Geyser element replaced", 1, 650.00), item("Call-out fee", 1, 350.00)]),
        allowed_flags=[f.name for f in DOC_TYPE.fields], notes="Handwriting-style font, photographed with a slight skew.")
    add("case_25_foreign_currency_usd", "pdf", invoice(
        "CloudDesk Software Inc.", None, "CDS-2026-88341", d(2026, 9, 1), d(2026, 9, 1),
        [item("Team plan, 5 seats (monthly)", 5, 12.00), item("Extra storage 100GB", 1, 9.99)],
        title="INVOICE", currency="USD", money_style="usd", no_vat=True),
        expected_flags=["currency_is_zar", "vat_amount"],
        notes="USD, no VAT line: flagged visibly for currency and for the missing VAT amount, not passed silently.")
    return specs


# --- Self-check and writing -----------------------------------------------------


def self_check(case_id, label):
    """The M2 check flags on the LABEL values must equal the expected check flags."""
    if not label["document_matches_type"]:
        return
    answer = {k: {"value": v, "confidence": "high", "note": ""} for k, v in label["fields"].items()}
    answer["line_items"] = [dict(r, confidence="high") for r in label["line_items"]]
    flags, _ = run_checks(DOC_TYPE, answer, today=AS_OF)  # duplicate check is skipped here (no memory)
    fired = {f.field for f in flags}
    expected = {f for f in label["expected_flags"]
                if f.split("[")[0] in CHECK_NAMES and f != "not_a_duplicate"}
    if fired != expected:
        raise SystemExit(f"SELF-CHECK FAILED for {case_id}: checks fired {sorted(fired)}, label expects {sorted(expected)}")


def main() -> int:
    (OUT / "docs").mkdir(parents=True, exist_ok=True)
    (OUT / "labels").mkdir(parents=True, exist_ok=True)
    manifest = {"as_of": AS_OF.isoformat(), "document_type": "supplier_invoice",
                "note": "Fictional, generated by scripts/make_eval_set.py. Cases run in this order.", "cases": []}

    for case_id, kind, spec, label in cases():
        self_check(case_id, label)
        ext = ".pdf" if kind in ("pdf", "letter", "statement") else ".jpg"
        doc = OUT / "docs" / f"{case_id}{ext}"
        if kind == "pdf":
            render_pdf(doc, spec)
        elif kind == "letter":
            render_letter(doc)
        elif kind == "statement":
            render_statement(doc)
        elif kind == "photo_skew":
            save_photo(on_desk(render_photo(spec), angle=2.5, shadow=True), doc)
        elif kind == "photo_blurry":
            small = render_photo(spec).resize((760, 1075)).filter(ImageFilter.GaussianBlur(1.2))
            save_photo(small, doc, quality=55)
        elif kind == "photo_sideways":
            exif = Image.Exif()
            exif[0x0112] = 6  # "rotate 90 degrees to view"
            exif[0x8825] = {1: "S", 2: (33.0, 55.0, 12.0), 3: "E", 4: (18.0, 25.0, 30.0)}  # fake GPS
            save_photo(render_photo(spec).rotate(90, expand=True), doc, exif=exif)
        elif kind == "photo_handwritten":
            page = render_photo(spec, font_file="Inkfree.ttf")
            save_photo(on_desk(page, angle=-1.8, shadow=False), doc)
        label_path = OUT / "labels" / f"{case_id}.json"
        label_path.write_text(json.dumps(label, indent=2), encoding="utf-8")
        manifest["cases"].append({"id": case_id, "document": f"docs/{doc.name}", "label": f"labels/{label_path.name}"})
        print(f"  {case_id:<42} {doc.name}")

    (OUT / "manifest.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    print(f"\n{len(manifest['cases'])} cases written to {OUT.relative_to(ROOT)} (self-check passed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
