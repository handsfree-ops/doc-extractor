"""Creates fictional sample invoices for testing and demos.

Never use real client invoices for demos or commit them to GitHub (POPIA).
These are made up: the companies and numbers are fictional.

    python scripts/make_sample_invoice.py
"""

from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

OUT = Path(__file__).resolve().parents[1] / "samples"


def rands(x: float, sa_style: bool) -> str:
    if sa_style:  # "R 1 234,56": the format that trips up simple parsers
        whole, cents = f"{x:,.2f}".split(".")
        return "R " + whole.replace(",", " ") + "," + cents
    return f"R{x:,.2f}"


def make_invoice(
    filename, supplier, vat_no, inv_no, inv_date, due, items, sa_style=False, faded_vat_no=False, misprint=None,
    out_dir=OUT,
):
    """misprint=(line_number, printed_amount) prints one line total wrongly on purpose.
    The subtotal, VAT and total stay correct, so only the line checks should fail."""
    if (out_dir / filename).exists():
        # Regenerating would change the file's bytes (PDFs embed a timestamp),
        # which changes its document_id. Delete the file first to rebuild it.
        print(f"Skipped {out_dir.name}/{filename} (already exists)")
        return
    out_dir.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(out_dir / filename), pagesize=A4)
    w, h = A4
    y = h - 25 * mm

    c.setFont("Helvetica-Bold", 18)
    c.drawString(20 * mm, y, supplier)
    c.setFont("Helvetica", 9)
    c.drawString(20 * mm, y - 6 * mm, "12 Fictional Road, Paarl, 7646  |  accounts@example.co.za")
    if faded_vat_no:
        c.setFillColor(colors.Color(0.78, 0.78, 0.78))  # pale, hard to read
    c.drawString(20 * mm, y - 11 * mm, f"VAT No: {vat_no}")
    c.setFillColor(colors.black)

    c.setFont("Helvetica-Bold", 16)
    c.drawRightString(w - 20 * mm, y, "TAX INVOICE")
    c.setFont("Helvetica", 10)
    c.drawRightString(w - 20 * mm, y - 7 * mm, f"Invoice no: {inv_no}")
    c.drawRightString(w - 20 * mm, y - 12 * mm, f"Date: {inv_date}")
    c.drawRightString(w - 20 * mm, y - 17 * mm, f"Due: {due}")

    y -= 32 * mm
    c.setFont("Helvetica-Bold", 10)
    c.drawString(20 * mm, y, "Bill to:")
    c.setFont("Helvetica", 10)
    c.drawString(20 * mm, y - 5 * mm, "Demo Client (Pty) Ltd, 1 Sample Street, Stellenbosch")

    y -= 18 * mm
    c.setFillColor(colors.Color(0.93, 0.93, 0.93))
    c.rect(20 * mm, y - 2 * mm, w - 40 * mm, 8 * mm, stroke=0, fill=1)
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 10)
    for x, label in [(22, "Description"), (120, "Qty"), (140, "Unit price"), (170, "Amount")]:
        c.drawString(x * mm, y, label)

    c.setFont("Helvetica", 10)
    subtotal = 0.0
    for line_no, (desc, qty, price) in enumerate(items, start=1):
        y -= 8 * mm
        amount = round(qty * price, 2)
        subtotal += amount
        printed = misprint[1] if misprint and misprint[0] == line_no else amount
        c.drawString(22 * mm, y, desc)
        c.drawString(120 * mm, y, str(qty))
        c.drawString(140 * mm, y, rands(price, sa_style))
        c.drawString(170 * mm, y, rands(printed, sa_style))

    vat = round(subtotal * 0.15, 2)
    total = round(subtotal + vat, 2)
    y -= 14 * mm
    for label, val, bold in [("Subtotal (excl. VAT)", subtotal, False), ("VAT @ 15%", vat, False), ("TOTAL DUE", total, True)]:
        c.setFont("Helvetica-Bold" if bold else "Helvetica", 10)
        c.drawRightString(160 * mm, y, label)
        c.drawString(170 * mm, y, rands(val, sa_style))
        y -= 6 * mm

    c.setFont("Helvetica", 8)
    c.drawString(20 * mm, 20 * mm, "Banking: Fictional Bank, Acc 000000000, Branch 000000. Fictional sample document.")
    c.save()
    print(f"Created {out_dir.name}/{filename}  (subtotal {subtotal:.2f}, VAT {vat:.2f}, total {total:.2f})")


if __name__ == "__main__":
    make_invoice(
        "sample_invoice.pdf",
        "Karoo Office Supplies (Pty) Ltd", "4123456789", "INV-2026-0147", "15 September 2026", "15 October 2026",
        [("A4 copy paper, 80gsm (box of 5 reams)", 4, 289.00),
         ("Toner cartridge, black", 2, 1150.00),
         ("Ergonomic office chair", 1, 3499.00)],
    )
    make_invoice(
        "sample_invoice_tricky.pdf",
        "Boland Bakery Wholesale CC", "4987654321", "BBW/0932", "03/09/2026", "30 days",
        [("Sourdough loaves (crate of 20)", 3, 540.00),
         ("Rusks, buttermilk 1kg", 12, 89.50),
         ("Delivery fee", 1, 150.00)],
        sa_style=True, faded_vat_no=True,
    )
    # Milestone 2: line 2 should be 4 x 95.00 = 380.00 but is printed as 350.00,
    # so the lines don't add up to the (correct) subtotal of 1700.00.
    make_invoice(
        "sample_invoice_bad_maths.pdf",
        "Cape Fresh Produce (Pty) Ltd", "4555666777", "CFP-10233", "22 September 2026", "22 October 2026",
        [("Tomatoes, 10kg box", 5, 180.00),
         ("Onions, 10kg bag", 4, 95.00),
         ("Butternut, 15kg bag", 3, 140.00)],
        misprint=(2, 350.00),
    )
