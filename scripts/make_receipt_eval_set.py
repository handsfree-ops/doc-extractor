"""Builds the RECEIPT evaluation set (Milestone 6): 14 FICTIONAL receipts + correct answers.

    python scripts/make_receipt_eval_set.py
    python -m extractor.eval --client demo_expenses

Writes evals/receipt/ (manifest.yaml, docs/, labels/), the same layout as
the invoice set. Each receipt and its label come from the same description,
and a SELF-CHECK runs the real validation checks (receipt.yaml) on every
label: the check flags that fire must equal the label's expected flags.

Everything is made up. Never put real receipts in here.
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import yaml
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "evals" / "receipt"
AS_OF = date(2026, 10, 9)  # the fixed "today" for date checks
FONTS = Path("C:/Windows/Fonts")

sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).parent))
from extractor.config import load_document_type  # noqa: E402
from extractor.validation import run_checks  # noqa: E402
from make_eval_set import invoice, item, render_pdf as render_invoice_pdf  # noqa: E402  (case 10)

DOC_TYPE = load_document_type("receipt")
CHECK_NAMES = {c.name for c in DOC_TYPE.validation}
VAT_FRACTION = 15 / 115  # VAT share of a VAT-inclusive amount
WIDTH = 42  # characters per line on a thermal slip


# --- Describing a receipt -------------------------------------------------------


def line(desc, total, qty=1, vatable=True, printed_as=None):
    """desc: the item name AS PRINTED. printed_as: the full text shown (e.g. '2 x Bread @ 16.50').
    qty defaults to 1: an item printed without a quantity means one of it."""
    return {"description": desc, "quantity": qty, "line_total": total, "vatable": vatable,
            "printed_as": printed_as or desc}


def receipt(merchant, vat_no, number, when: date, time, lines, *, currency="ZAR", show_vat=True, tip=None,
            rounding=None, payment="card", category="other", title="TAX INVOICE", address="14 Fictional Rd, Stellenbosch"):
    goods = [ln for ln in lines]
    all_lines = list(goods)
    if tip is not None:
        all_lines.append(line("Tip", tip, qty=None, vatable=False))
    if rounding is not None:
        all_lines.append(line("Rounding", rounding, qty=None, vatable=False))
    total = round(sum(ln["line_total"] for ln in all_lines), 2)
    vat = round(sum(ln["line_total"] for ln in goods if ln["vatable"]) * VAT_FRACTION, 2) if show_vat else None
    return dict(merchant=merchant, vat_no=vat_no, number=number, date=when, time=time, lines=all_lines,
                currency=currency, vat=vat, tip=tip, payment=payment, category=category, title=title,
                total=total, address=address)


def label_for(r, expected_flags=(), allowed_flags=(), notes=""):
    fields = {
        "merchant_name": r["merchant"], "merchant_vat_number": r["vat_no"], "receipt_number": r["number"],
        "transaction_date": r["date"].isoformat(), "transaction_time": r["time"], "currency": r["currency"],
        "total_amount": r["total"], "vat_amount": r["vat"], "tip_amount": r["tip"],
        "payment_method": r["payment"], "category": r["category"],
    }
    lines = [{"description": ln["description"], "quantity": ln["quantity"], "line_total": ln["line_total"]}
             for ln in r["lines"]]
    return {"document_matches_type": True, "fields": fields, "line_items": lines,
            "expected_flags": list(expected_flags), "allowed_flags": list(allowed_flags), "notes": notes}


def wrong_type_label(notes):
    return {"document_matches_type": False, "fields": {}, "line_items": [],
            "expected_flags": ["document"], "allowed_flags": [], "notes": notes}


# --- Writing it out the way a slip shows it ----------------------------------------


def money(x, currency):
    symbol = {"ZAR": "R", "EUR": "EUR "}[currency]
    return f"{'-' if x < 0 else ''}{symbol}{abs(x):,.2f}"


def two_cols(left, right):
    return left[: WIDTH - len(right) - 1].ljust(WIDTH - len(right)) + right


def slip_lines(r):
    """The receipt as text lines of a thermal till slip."""
    out = [r["merchant"].upper().center(WIDTH), r["address"].center(WIDTH)]
    if r["vat_no"]:
        out.append(f"VAT No: {r['vat_no']}".center(WIDTH))
    out += [r["title"].center(WIDTH), "",
            two_cols(f"Slip No: {r['number']}", f"{r['date'].strftime('%d %b %Y')} {r['time'] or ''}".strip()),
            "-" * WIDTH]
    for ln in r["lines"]:
        if ln["description"] in ("Tip", "Rounding"):
            continue
        out.append(two_cols(ln["printed_as"], money(ln["line_total"], r["currency"])))
    out.append("-" * WIDTH)
    if r["tip"] is not None:
        goods = round(r["total"] - r["tip"], 2)
        out += [two_cols("SUBTOTAL", money(goods, r["currency"])), two_cols("Tip", money(r["tip"], r["currency"]))]
    rounding = next((ln for ln in r["lines"] if ln["description"] == "Rounding"), None)
    if rounding:
        out.append(two_cols("Rounding", money(rounding["line_total"], r["currency"])))
    out.append(two_cols("TOTAL", money(r["total"], r["currency"])))
    if r["vat"] is not None:
        out.append(two_cols("VAT incl. 15%", money(r["vat"], r["currency"])))
    out += [two_cols(r["payment"].upper(), money(r["total"], r["currency"])), "", "Thank you!".center(WIDTH)]
    return out


def _font(name, size):
    try:
        return ImageFont.truetype(str(FONTS / name), size)
    except OSError:
        return ImageFont.load_default(size=size)


def render_slip(r, *, ink=(30, 30, 30), paper=(250, 249, 244)) -> Image.Image:
    """A thermal till slip (about 80mm wide) as an image."""
    lines = slip_lines(r)
    font = _font("consola.ttf", 26)
    img = Image.new("RGB", (640, 80 + 36 * len(lines)), paper)
    d = ImageDraw.Draw(img)
    for n, text in enumerate(lines):
        d.text((30, 40 + n * 36), text, fill=ink, font=font)
    return img


def on_desk(images, angle=2.0) -> Image.Image:
    """One or more slips lying on a desk, photographed slightly rotated."""
    pad = 120
    w = sum(i.width for i in images) + pad * (len(images) + 1)
    h = max(i.height for i in images) + 2 * pad
    desk = Image.new("RGB", (w, h), (88, 74, 60))
    x = pad
    for i in images:
        desk.paste(i, (x, pad))
        x += i.width + pad
    return desk.rotate(angle, expand=True, fillcolor=(88, 74, 60), resample=Image.BICUBIC)


def save_jpg(img, path, quality=88):
    img.save(path, format="JPEG", quality=quality)


def render_slip_pdf(path, r):
    """An e-receipt as a narrow PDF (like an emailed till slip)."""
    lines = slip_lines(r)
    page_h = (30 + 5 * len(lines)) * mm
    c = canvas.Canvas(str(path), pagesize=(80 * mm, page_h), invariant=1)
    c.setFont("Courier", 7.4)
    for n, text in enumerate(lines):
        c.drawString(4 * mm, page_h - (12 + 5 * n) * mm, text)
    c.save()


def render_paid_online_invoice(path):
    c = canvas.Canvas(str(path), pagesize=(210 * mm, 297 * mm), invariant=1)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(20 * mm, 270 * mm, "CloudDesk Software SA (Pty) Ltd")
    c.setFont("Helvetica", 9)
    c.drawString(20 * mm, 264 * mm, "VAT No: 4559988776  |  billing@example.co.za")
    c.setFont("Helvetica-Bold", 14)
    c.drawRightString(190 * mm, 270 * mm, "TAX INVOICE  CDS-77120")
    c.setFillColorRGB(0.1, 0.55, 0.2)
    c.setFont("Helvetica-Bold", 22)
    c.drawRightString(190 * mm, 255 * mm, "PAID")
    c.setFillColorRGB(0, 0, 0)
    c.setFont("Helvetica", 10)
    for n, text in enumerate(["Invoice date: 28 Sep 2026", "Paid by card on 28 Sep 2026 at 09:15. Thank you!",
                              "", "Team plan, 5 seats (September)            Amount (incl. VAT): R1,150.00",
                              "", "TOTAL PAID: R1,150.00", "VAT included (15%): R150.00"]):
        c.drawString(20 * mm, (235 - 7 * n) * mm, text)
    c.save()


# --- The cases ------------------------------------------------------------------


def cases():
    d = date
    fresh = receipt("Fresh Basket Supermarket", "4441112223", "0045812", d(2026, 10, 2), "17:42", [
        line("Milk 2L", 32.99), line("Bread white", 33.00, qty=2, printed_as="2 x Bread white @ 16.50"),
        line("Coffee 250g", 89.99), line("Apples 1.5kg", 31.47)], category="groceries")
    out = [("case_01_clean_e_receipt", "pdf", fresh, label_for(fresh, notes="Baseline e-receipt (PDF)."))]

    def add(case_id, kind, r, **kw):
        out.append((case_id, kind, r, label_for(r, **kw)))

    add("case_02_thermal_photo", "photo", receipt(
        "Mzansi Coffee Co.", "4552223334", "1187", d(2026, 10, 5), "08:31", [
            line("Cappuccino", 64.00, qty=2, printed_as="2 x Cappuccino @ 32.00"), line("Blueberry muffin", 34.50)],
        category="meals"), notes="Thermal slip photographed on a desk.")
    add("case_03_faded_thermal", "photo_faded", receipt(
        "Stellies Shuttle Services", "4663334445", "SS-2291", d(2026, 9, 30), "06:05", [
            line("Airport transfer to CPT", 450.00)], category="travel"),
        allowed_flags=[f.name for f in DOC_TYPE.fields], notes="Very faded thermal print: flags anywhere are acceptable.")
    add("case_04_fuel_slip", "photo", receipt(
        "Karoo Fuel Stop", "4774445556", "88213", d(2026, 10, 6), "15:20", [
            line("UNL95 45.32 L @ R23.10", 1046.89, qty=45.32)],
        show_vat=False, category="fuel"), notes="Decimal quantity (litres); no VAT line printed.")
    add("case_05_restaurant_tip", "photo", receipt(
        "The Olive Tree Bistro", "4885556667", "T12-0931", d(2026, 10, 3), "20:47", [
            line("Grilled hake", 145.00), line("Greek salad", 89.00),
            line("Sparkling water", 50.00, qty=2, printed_as="2 x Sparkling water @ 25.00")],
        tip=30.00, category="meals"),
        expected_flags=["vat_rate_matches"], notes="Total includes a R30 tip (no VAT on tips): the VAT check fails, correctly.")
    add("case_06_zero_rated_groceries", "photo", receipt(
        "Fresh Basket Supermarket", "4441112223", "0046107", d(2026, 10, 7), "18:05", [
            line("Brown bread 700g", 17.99, vatable=False), line("Maize meal 2.5kg", 42.99, vatable=False),
            line("Dishwashing liquid 750ml", 34.99), line("Toothpaste 100ml", 29.99)], category="groceries"),
        expected_flags=["vat_rate_matches"], notes="Some zero-rated basic foods: VAT below 15/115 of the total.")
    add("case_07_titled_tax_invoice", "photo", receipt(
        "Paper Trail Stationers", "4996667778", "PT-55021", d(2026, 10, 1), "11:12", [
            line("A4 paper ream", 130.00, qty=2, printed_as="2 x A4 paper ream @ 65.00"),
            line("Highlighters 4pk", 54.99)], category="stationery", title="TAX INVOICE"),
        notes="A normal SA till slip titled TAX INVOICE: still a receipt.")
    card_slip = receipt("Bean There Cafe", None, "004512", d(2026, 10, 4), "08:14",
                        [line("Purchase", 68.50, qty=None)], show_vat=False, category="meals",
                        title="CARD SLIP - CUSTOMER COPY")
    add("case_08_card_slip_only", "card_slip", card_slip,
        notes="Card-machine slip only: one 'PURCHASE' amount, no VAT line, masked card number (never recorded).")
    add("case_09_cash_rounding", "photo", receipt(
        "Kwik Corner Shop", "4117778889", "77810", d(2026, 10, 6), "19:58", [
            line("Cold drink 2L", 24.99), line("Chips 125g", 17.49), line("Chocolate slab", 21.99),
            line("Batteries AA 4pk", 22.99)], rounding=-0.06, payment="cash", category="groceries"),
        notes="Cash: total rounded down to the nearest 10c, with a printed rounding line.")
    out.append(("case_10_supplier_invoice_unpaid", "invoice", None,
                wrong_type_label("A supplier invoice requesting payment (due date, bank details): not a receipt.")))
    dup = label_for(fresh, expected_flags=["not_a_duplicate"], notes="A photo of case 1: the same slip claimed twice.")
    out.append(("case_11_duplicate_photo_of_case_01", "photo", fresh, dup))
    add("case_12_foreign_receipt_eur", "photo", receipt(
        "Cafe Rossio", None, "R-2210", d(2026, 9, 29), "13:02", [
            line("Tosta mista", 4.50), line("Galao", 3.60, qty=2, printed_as="2 x Galao @ 1.80")],
        currency="EUR", show_vat=False, category="meals", title="FATURA-RECIBO", address="Rua Fictícia 1, Lisboa"),
        expected_flags=["currency_is_zar"], notes="A business-trip receipt in EUR.")
    out.append(("case_13_two_receipts_one_photo", "two_slips", None,
                wrong_type_label("Two different receipts in one photo: must be rejected, not merged.")))
    paid = receipt("CloudDesk Software SA (Pty) Ltd", "4559988776", "CDS-77120", d(2026, 9, 28), "09:15", [
        line("Team plan, 5 seats (September)", 1150.00, qty=None)], category="other")  # "5 seats": quantity debatable
    add("case_14_paid_online_invoice", "paid_invoice", paid, notes="An online invoice clearly marked PAID (card): counts as a receipt.")
    return out


# --- Self-check and writing ---------------------------------------------------------


def self_check(case_id, label):
    if not label["document_matches_type"]:
        return
    answer = {k: {"value": v, "confidence": "high", "note": ""} for k, v in label["fields"].items()}
    answer["line_items"] = [dict(r, confidence="high") for r in label["line_items"]]
    flags, _ = run_checks(DOC_TYPE, answer, today=AS_OF)
    fired = {f.field for f in flags}
    expected = {f for f in label["expected_flags"] if f.split("[")[0] in CHECK_NAMES and f != "not_a_duplicate"}
    if fired != expected:
        raise SystemExit(f"SELF-CHECK FAILED for {case_id}: checks fired {sorted(fired)}, label expects {sorted(expected)}")


def main() -> int:
    (OUT / "docs").mkdir(parents=True, exist_ok=True)
    (OUT / "labels").mkdir(parents=True, exist_ok=True)
    manifest = {"as_of": AS_OF.isoformat(), "document_type": "receipt",
                "note": "Fictional, generated by scripts/make_receipt_eval_set.py. Cases run in this order.", "cases": []}
    for case_id, kind, r, label in cases():
        self_check(case_id, label)
        ext = ".pdf" if kind in ("pdf", "invoice", "paid_invoice") else ".jpg"
        doc = OUT / "docs" / f"{case_id}{ext}"
        if kind == "pdf":
            render_slip_pdf(doc, r)
        elif kind == "photo":
            save_jpg(on_desk([render_slip(r)], angle=1.5), doc)
        elif kind == "photo_faded":
            faded = render_slip(r, ink=(170, 168, 160)).filter(ImageFilter.GaussianBlur(0.8))
            save_jpg(on_desk([faded], angle=-1.2), doc, quality=70)
        elif kind == "card_slip":
            lines = ["BEAN THERE CAFE".center(WIDTH), "CARD SLIP - CUSTOMER COPY".center(WIDTH), "",
                     two_cols("Trans No: 004512", "04 Oct 2026 08:14"), "VISA  **** **** **** 4821",
                     "PURCHASE", two_cols("AMOUNT", "R68.50"), "", "APPROVED".center(WIDTH),
                     "PIN VERIFIED".center(WIDTH)]
            img = Image.new("RGB", (640, 80 + 36 * len(lines)), (250, 249, 244))
            draw = ImageDraw.Draw(img)
            for n, text in enumerate(lines):
                draw.text((30, 40 + n * 36), text, fill=(30, 30, 30), font=_font("consola.ttf", 26))
            save_jpg(on_desk([img], angle=2.2), doc)
        elif kind == "invoice":
            render_invoice_pdf(doc, invoice(
                "Winelands Office Cleaning CC", "4222999111", "WOC-3317", date(2026, 10, 1), 30,
                [item("Office cleaning, September", 1, 2400.00)]))
        elif kind == "two_slips":
            a = receipt("Mzansi Coffee Co.", "4552223334", "1201", date(2026, 10, 6), "08:12",
                        [line("Flat white", 34.00)], category="meals")
            b = receipt("Karoo Fuel Stop", "4774445556", "88290", date(2026, 10, 6), "17:44",
                        [line("Unleaded 95", 692.30, qty=29.97, printed_as="UNL95 29.97 L @ R23.10")], show_vat=False)
            save_jpg(on_desk([render_slip(a), render_slip(b)], angle=1.0), doc)
        elif kind == "paid_invoice":
            render_paid_online_invoice(doc)
        label_path = OUT / "labels" / f"{case_id}.json"
        label_path.write_text(json.dumps(label, indent=2), encoding="utf-8")
        manifest["cases"].append({"id": case_id, "document": f"docs/{doc.name}", "label": f"labels/{label_path.name}"})
        print(f"  {case_id:<38} {doc.name}")
    (OUT / "manifest.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    print(f"\n{len(manifest['cases'])} cases written to {OUT.relative_to(ROOT)} (self-check passed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
