"""Fills inbox/<client_id>/ with a realistic, FICTIONAL mix of files (Milestone 4).

    python scripts/make_test_inbox.py              (defaults to demo_client)
    python -m extractor.cli --folder inbox/demo_client --client demo_client

What it creates (existing files are left alone):
  invoice_01_clean.pdf           copy of samples/sample_invoice.pdf
  invoice_02_sa_format.pdf       copy of the tricky SA-format sample
  invoice_03_bad_maths.pdf       copy of the bad-maths sample
  invoice_04_new_supplier.pdf    a new invoice
  invoice_05_phone_photo.jpg     big "phone photo": stored sideways, with fake GPS data
  letter_06_not_an_invoice.pdf   not an invoice at all
  invoice_07_damaged.pdf         a PDF cut off halfway (damaged)
  invoice_08_empty.pdf           an empty file
  notes_09.docx                  a file type we don't accept
Your own invoice_photo.jpeg (from Milestone 1) makes it 10.

Everything here is made up. Never use real client documents for tests.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"
sys.path.insert(0, str(Path(__file__).parent))
from make_sample_invoice import make_invoice  # noqa: E402  (same folder as this script)


def _skip(path: Path) -> bool:
    if path.exists():
        print(f"Skipped {path.name} (already exists)")
        return True
    return False


def copy_sample(sample: str, target: Path) -> None:
    if not _skip(target):
        shutil.copy(SAMPLES / sample, target)
        print(f"Created {target.name}  (copy of samples/{sample})")


def phone_photo(target: Path) -> None:
    """A 4032x3024 photo of an invoice, stored sideways like phones do, with fake GPS."""
    if _skip(target):
        return
    img = Image.new("RGB", (3024, 4032), (245, 243, 238))  # portrait sheet of paper
    draw = ImageDraw.Draw(img)
    big, normal = ImageFont.load_default(size=110), ImageFont.load_default(size=72)
    lines = [
        (big, "Highveld Hardware (Pty) Ltd"),
        (normal, "VAT No: 4111222333"),
        (big, "TAX INVOICE"),
        (normal, "Invoice no: HH-5521"),
        (normal, "Date: 18 September 2026"),
        (normal, "Due: 18 October 2026"),
        (normal, ""),
        (normal, "Wood screws, box of 200   qty 3   R 85,00   R 255,00"),
        (normal, "Cordless drill 18V        qty 1   R 1 899,00   R 1 899,00"),
        (normal, ""),
        (normal, "Subtotal (excl. VAT)   R 2 154,00"),
        (normal, "VAT @ 15%              R 323,10"),
        (big, "TOTAL DUE   R 2 477,10"),
    ]
    y = 250
    for font, text in lines:
        draw.text((180, y), text, fill=(20, 20, 20), font=font)
        y += 190 if font is big else 130
    sideways = img.rotate(90, expand=True)  # stored landscape...
    exif = Image.Exif()
    exif[0x0112] = 6  # ...with a note saying "turn me 90 degrees to view"
    exif[0x010F] = "FictionalPhone"
    exif[0x8825] = {1: "S", 2: (33.0, 55.0, 12.0), 3: "E", 4: (18.0, 25.0, 30.0)}  # fake GPS
    sideways.save(target, format="JPEG", quality=85, exif=exif)
    print(f"Created {target.name}  (4032x3024, sideways, with fake GPS)")


def not_an_invoice(target: Path) -> None:
    if _skip(target):
        return
    c = canvas.Canvas(str(target), pagesize=A4)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(20 * mm, 270 * mm, "Stellenbosch Book Club: October reminder")
    c.setFont("Helvetica", 11)
    for i, line in enumerate([
        "Dear members,",
        "Our next meeting is on Thursday 15 October at 18:30 in the library.",
        "This month we discuss a novel of your choice. Please bring snacks to share.",
        "Kind regards, the (fictional) committee",
    ]):
        c.drawString(20 * mm, (255 - i * 8) * mm, line)
    c.save()
    print(f"Created {target.name}  (a letter, not an invoice)")


def damaged_pdf(target: Path) -> None:
    if _skip(target):
        return
    data = (SAMPLES / "sample_invoice.pdf").read_bytes()
    target.write_bytes(data[: len(data) // 3])  # starts like a PDF, but cut off
    print(f"Created {target.name}  (a PDF cut off at a third of its size)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a fictional test inbox.")
    parser.add_argument("--client", default="demo_client")
    inbox = ROOT / "inbox" / parser.parse_args().client
    inbox.mkdir(parents=True, exist_ok=True)

    copy_sample("sample_invoice.pdf", inbox / "invoice_01_clean.pdf")
    copy_sample("sample_invoice_tricky.pdf", inbox / "invoice_02_sa_format.pdf")
    copy_sample("sample_invoice_bad_maths.pdf", inbox / "invoice_03_bad_maths.pdf")
    make_invoice(
        "invoice_04_new_supplier.pdf",
        "Winelands Stationers CC", "4222333444", "WS-2026-088", "25 September 2026", "25 October 2026",
        [("Printer paper A4 (box)", 2, 320.00), ("Ballpoint pens (50)", 1, 145.00)],
        out_dir=inbox,
    )
    phone_photo(inbox / "invoice_05_phone_photo.jpg")
    not_an_invoice(inbox / "letter_06_not_an_invoice.pdf")
    damaged_pdf(inbox / "invoice_07_damaged.pdf")
    for name, content in [("invoice_08_empty.pdf", b""), ("notes_09.docx", b"PK\x03\x04 fictional word file")]:
        if not _skip(inbox / name):
            (inbox / name).write_bytes(content)
            print(f"Created {name}")

    count = sum(1 for p in inbox.iterdir() if p.is_file())
    print(f"\n{count} file(s) waiting in {inbox.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
