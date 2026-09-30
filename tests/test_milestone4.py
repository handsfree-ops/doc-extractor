"""Milestone 4 tests: folder processing, error sorting, photo cleaning, retention.

Offline and free. The fake Claude can be told to fail with REAL Anthropic
SDK errors, so the error sorting is tested exactly as it would happen.
"""

import io
import os
import shutil
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from PIL import Image

from extractor import cli
from extractor.batch import apply_retention, estimate_cost, inbox_files, run_folder
from extractor.config import PROJECT_ROOT, ModelPrice, load_client
from extractor.files import InputFileError, clean_image, load_document
from extractor.llm import ExtractionError, FatalAPIError, TemporaryAPIError, call_claude
from extractor.schema import TOOL_NAME
from extractor.tracing import Tracer

SAMPLE = PROJECT_ROOT / "samples" / "sample_invoice.pdf"
TODAY = date(2026, 9, 30)
NOW = datetime(2026, 9, 30, 10, 0, tzinfo=timezone.utc)
REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


# --- Helpers --------------------------------------------------------------


def f(v, c="high"):
    return {"value": v, "confidence": c, "note": ""}


def invoice_answer(number="INV-1", matches_type=True):
    """A consistent invoice answer; a different number per file avoids duplicate flags."""
    return {
        "supplier_name": f("Karoo Office Supplies (Pty) Ltd"), "supplier_vat_number": f("4123456789"),
        "invoice_number": f(number), "invoice_date": f("2026-09-15"), "due_date": f("2026-10-15"),
        "currency": f("ZAR"), "subtotal_excl_vat": f(100.0), "vat_amount": f(15.0), "total_amount": f(115.0),
        "line_items": [{"description": "x", "quantity": 1, "unit_price": 100.0, "line_total": 100.0, "confidence": "high"}],
        "document_matches_type": matches_type,
    }


def api_error(kind, message="boom"):
    """Build a real Anthropic SDK exception."""
    if kind == "connection":
        return anthropic.APIConnectionError(request=REQUEST)
    status, cls = {
        "bad_request": (400, anthropic.BadRequestError),
        "auth": (401, anthropic.AuthenticationError),
        "rate_limit": (429, anthropic.RateLimitError),
        "server": (500, anthropic.InternalServerError),
    }[kind]
    return cls(message, response=httpx2.Response(status, request=REQUEST), body=None)


class ScriptedClaude:
    """Each call takes the next item: an answer dict, or an exception to raise."""

    def __init__(self, *script):
        self.script = list(script)
        self.messages = self
        self.calls = 0

    def create(self, **kwargs):
        self.calls += 1
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        block = SimpleNamespace(type="tool_use", name=TOOL_NAME, input=item)
        return SimpleNamespace(content=[block], stop_reason="tool_use",
                               usage=SimpleNamespace(input_tokens=1000, output_tokens=200))


def jpeg_bytes(size=(200, 100), exif=None):
    img = Image.new("RGB", size, "white")
    out = io.BytesIO()
    img.save(out, format="JPEG", **({"exif": exif} if exif is not None else {}))
    return out.getvalue()


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr("extractor.pipeline.PROJECT_ROOT", tmp_path)
    client, doc_type = load_client("demo_client")
    inbox = tmp_path / "inbox" / "demo_client"
    inbox.mkdir(parents=True)

    def run(claude, **kw):
        return run_folder(inbox, client, doc_type, anthropic_client=claude,
                          tracer=Tracer(enabled=False), now=NOW, today=TODAY, **kw)

    return SimpleNamespace(client=client, doc_type=doc_type, inbox=inbox, run=run)


def add_pdf(inbox, name, extra=b""):
    """A copy of the sample PDF; extra bytes make each copy a different document."""
    path = inbox / name
    shutil.copy(SAMPLE, path)
    with open(path, "ab") as fh:
        fh.write(b"\n%" + name.encode() + extra)
    return path


def names(folder):
    return sorted(p.name for p in folder.iterdir() if p.is_file()) if folder.exists() else []


# --- Photo cleaning ------------------------------------------------------


def test_large_photos_are_shrunk():
    cleaned = clean_image(jpeg_bytes(size=(4000, 3000)), max_px=2000)
    assert Image.open(io.BytesIO(cleaned)).size == (2000, 1500)


def test_small_photos_are_not_enlarged():
    cleaned = clean_image(jpeg_bytes(size=(800, 600)), max_px=2000)
    assert Image.open(io.BytesIO(cleaned)).size == (800, 600)


def test_sideways_phone_photo_is_turned_upright():
    exif = Image.Exif()
    exif[0x0112] = 6  # "rotate 90 degrees": how phones mark a portrait photo
    cleaned = clean_image(jpeg_bytes(size=(200, 100), exif=exif), max_px=2000)
    assert Image.open(io.BytesIO(cleaned)).size == (100, 200)


def test_gps_and_other_hidden_data_are_removed():
    exif = Image.Exif()
    exif[0x8825] = {1: "S", 2: (33.0, 55.0, 0.0), 3: "E", 4: (18.0, 25.0, 0.0)}  # GPS: Cape Town
    exif[0x010F] = "PhoneMaker"  # camera make
    original = jpeg_bytes(exif=exif)
    assert Image.open(io.BytesIO(original)).getexif()  # the test photo really has metadata
    cleaned = clean_image(original, max_px=2000)
    assert len(Image.open(io.BytesIO(cleaned)).getexif()) == 0


def test_damaged_image_is_a_file_problem(tmp_path):
    bad = tmp_path / "photo.jpg"
    bad.write_bytes(b"\xff\xd8 this is not really a jpeg")
    with pytest.raises(InputFileError, match="can't be read"):
        load_document(bad, [".jpg"], 20)


def test_document_id_comes_from_the_original_photo(tmp_path):
    import hashlib

    photo = tmp_path / "big.png"
    Image.new("RGB", (3000, 3000), "white").save(photo)
    doc = load_document(photo, [".png"], 20, max_image_px=1000)
    assert doc.document_id == hashlib.sha256(photo.read_bytes()).hexdigest()[:16]
    assert doc.media_type == "image/jpeg"  # sent as the cleaned JPG


def test_file_named_pdf_that_is_not_a_pdf(tmp_path):
    fake = tmp_path / "invoice.pdf"
    fake.write_bytes(b"PK\x03\x04 actually a zip")
    with pytest.raises(InputFileError, match="doesn't look like a real PDF"):
        load_document(fake, [".pdf"], 20)


# --- Sorting Claude's errors ---------------------------------------------------


@pytest.mark.parametrize(
    "error, expected",
    [
        (api_error("bad_request", "Could not process PDF"), ExtractionError),
        (api_error("bad_request", "Your credit balance is too low to access the Anthropic API."), FatalAPIError),
        (api_error("auth"), FatalAPIError),
        (api_error("rate_limit"), TemporaryAPIError),
        (api_error("server"), TemporaryAPIError),
        (api_error("connection"), TemporaryAPIError),
    ],
)
def test_claude_errors_are_sorted(error, expected):
    with pytest.raises(expected):
        call_claude(ScriptedClaude(error), model="m", max_tokens=10, system_prompt="s",
                    content_block={"type": "text", "text": "x"}, tool={"name": TOOL_NAME})


# --- Folder processing ---------------------------------------------------------


def test_mixed_inbox_is_sorted_and_nothing_crashes(env):
    add_pdf(env.inbox, "a_invoice.pdf")
    (env.inbox / "b_empty.pdf").write_bytes(b"")
    (env.inbox / "c_notes.docx").write_bytes(b"PK word document")
    add_pdf(env.inbox, "d_corrupt.pdf")  # looks like a PDF; Claude rejects it
    add_pdf(env.inbox, "e_letter.pdf")   # not an invoice
    (env.inbox / "desktop.ini").write_text("[system file]")

    claude = ScriptedClaude(
        invoice_answer("INV-A"),
        api_error("bad_request", "The PDF specified was not valid."),
        invoice_answer("LETTER", matches_type=False),
    )
    s = env.run(claude)

    assert names(env.inbox / "processed") == ["a_invoice.pdf", "e_letter.pdf"]
    assert names(env.inbox / "failed") == [
        "b_empty.pdf", "b_empty.pdf.error.txt", "c_notes.docx", "c_notes.docx.error.txt",
        "d_corrupt.pdf", "d_corrupt.pdf.error.txt",
    ]
    assert "empty" in (env.inbox / "failed" / "b_empty.pdf.error.txt").read_text()
    assert names(env.inbox) == ["desktop.ini"]  # system files are ignored and left alone
    assert (s.processed, s.flagged, s.failed, s.left_for_retry) == (2, 1, 3, 0)  # the letter is flagged
    assert (s.input_tokens, s.output_tokens) == (2000, 400)
    assert claude.calls == 3  # the empty file and .docx never cost a Claude call


def test_temporary_problem_leaves_the_file_for_next_time(env):
    add_pdf(env.inbox, "a.pdf")
    add_pdf(env.inbox, "b.pdf")
    s = env.run(ScriptedClaude(api_error("connection"), invoice_answer("INV-B")))
    assert names(env.inbox) == ["a.pdf"]  # still waiting in the inbox
    assert names(env.inbox / "processed") == ["b.pdf"]
    assert names(env.inbox / "failed") == []
    assert s.left_for_retry == 1 and not s.stopped_early


def test_three_temporary_problems_in_a_row_stop_the_batch(env):
    for n in "abcde":
        add_pdf(env.inbox, f"{n}.pdf")
    claude = ScriptedClaude(*(api_error("server") for _ in range(3)))
    s = env.run(claude)
    assert claude.calls == 3  # d and e were never attempted
    assert names(env.inbox) == ["a.pdf", "b.pdf", "c.pdf", "d.pdf", "e.pdf"]
    assert s.left_for_retry == 5 and "unreachable" in s.stopped_early


def test_no_credit_stops_the_batch_and_moves_nothing(env):
    for n in "abc":
        add_pdf(env.inbox, f"{n}.pdf")
    s = env.run(ScriptedClaude(invoice_answer("INV-A"),
                               api_error("bad_request", "Your credit balance is too low.")))
    assert names(env.inbox / "processed") == ["a.pdf"]
    assert names(env.inbox) == ["b.pdf", "c.pdf"]  # NOT in failed/: they're fine
    assert names(env.inbox / "failed") == []
    assert s.left_for_retry == 2 and "credit" in s.stopped_early


def test_an_unexpected_bug_in_one_file_does_not_stop_the_rest(env):
    add_pdf(env.inbox, "a.pdf")
    add_pdf(env.inbox, "b.pdf")
    s = env.run(ScriptedClaude(ZeroDivisionError("a bug"), invoice_answer("INV-B")))
    assert names(env.inbox) == ["a.pdf"]
    assert names(env.inbox / "processed") == ["b.pdf"]
    assert "ZeroDivisionError" in s.notes[0]


def test_same_name_already_in_processed_is_not_overwritten(env):
    (env.inbox / "processed").mkdir()
    (env.inbox / "processed" / "a.pdf").write_bytes(b"earlier file")
    add_pdf(env.inbox, "a.pdf")
    env.run(ScriptedClaude(invoice_answer("INV-A")))
    assert names(env.inbox / "processed") == ["a.pdf", "a_2.pdf"]
    assert (env.inbox / "processed" / "a.pdf").read_bytes() == b"earlier file"


def test_inbox_files_skips_folders_and_hidden_files(env):
    (env.inbox / "processed").mkdir()
    (env.inbox / ".hidden.pdf").write_bytes(b"x")
    (env.inbox / "~$lockfile.xlsx").write_bytes(b"x")
    (env.inbox / "Thumbs.db").write_bytes(b"x")
    add_pdf(env.inbox, "real.pdf")
    assert [p.name for p in inbox_files(env.inbox)] == ["real.pdf"]


# --- Retention --------------------------------------------------------------


def _age(path, days):
    ts = (NOW - timedelta(days=days)).timestamp()
    os.utime(path, (ts, ts))


def test_retention_deletes_only_old_originals_in_processed(tmp_path):
    inbox = tmp_path / "inbox"
    for sub in ("processed", "failed"):
        (inbox / sub).mkdir(parents=True)
    old_done, new_done = inbox / "processed" / "old.pdf", inbox / "processed" / "new.pdf"
    old_failed, waiting = inbox / "failed" / "old.pdf", inbox / "waiting_but_old.pdf"
    for p in (old_done, new_done, old_failed, waiting):
        p.write_bytes(b"x")
    for p in (old_done, old_failed, waiting):
        _age(p, 31)
    _age(new_done, 5)

    assert apply_retention(inbox, 30, NOW) == 1
    assert not old_done.exists()
    assert new_done.exists()
    assert old_failed.exists()  # failed/ is never auto-deleted: nobody has processed it yet
    assert waiting.exists()  # the inbox itself is never touched


def test_retention_off_means_nothing_is_deleted(tmp_path):
    (tmp_path / "processed").mkdir()
    old = tmp_path / "processed" / "old.pdf"
    old.write_bytes(b"x")
    _age(old, 3650)
    assert apply_retention(tmp_path, None, NOW) == 0 and old.exists()


def test_moved_files_count_from_processing_time_not_creation_time(env):
    path = add_pdf(env.inbox, "a.pdf")
    _age(path, 400)  # an old scan that only arrives today
    s = env.run(ScriptedClaude(invoice_answer("INV-A")))
    assert (env.inbox / "processed" / "a.pdf").exists()  # not deleted by the 30-day retention
    assert s.deleted_by_retention == 0


# --- Changes from the M4 review ---------------------------------------------------


def test_failed_files_appear_on_the_failed_sheet(env):
    from openpyxl import load_workbook

    from extractor.spreadsheet import build_workbook, workbook_path

    (env.inbox / "empty.pdf").write_bytes(b"")
    env.run(ScriptedClaude())
    build_workbook(env.client, env.doc_type, now=NOW)
    ws = load_workbook(workbook_path(env.client))["Failed"]
    assert ws["A1"].value == "File"
    assert ws["A2"].value == "empty.pdf" and "empty" in ws["C2"].value
    assert ws["D2"].value == "Yes"  # still waiting in failed/ for a person


def test_non_invoice_gets_one_flag_no_checks_and_is_not_remembered(env):
    from extractor.pipeline import seen_invoices_path

    add_pdf(env.inbox, "letter.pdf")
    letter = {name: {"value": None, "confidence": "low", "note": ""} for name in invoice_answer()
              if name not in ("line_items", "document_matches_type")}
    letter |= {"line_items": [], "document_matches_type": False}
    captured = {}
    env.run(ScriptedClaude(letter), report=lambda kind, path, d: captured.setdefault(kind, d))
    result = captured["processed"]
    assert [fl["field"] for fl in result["review_flags"]] == ["document"]
    assert all(s.startswith("skipped: not a supplier_invoice") for s in result["checks"].values())
    assert not seen_invoices_path(env.client).exists()  # nothing recorded for duplicates


def test_value_seen_but_not_recorded_is_flagged(env):
    from extractor.pipeline import find_review_flags

    answer = invoice_answer()
    answer["due_date"] = {"value": None, "confidence": "low", "note": "Due shown as '30 days'"}
    answer["supplier_vat_number"] = {"value": None, "confidence": "low", "note": ""}  # simply not there
    flags = {fl.field: fl.reason for fl in find_review_flags(env.doc_type, answer)}
    assert "30 days" in flags["due_date"]
    assert "supplier_vat_number" not in flags  # absent optional fields stay quiet


def test_error_messages_never_reach_langfuse(monkeypatch):
    """POPIA guard: an error inside a trace records only its class name."""
    import contextlib

    import langfuse

    seen_by_langfuse = []

    class FakeObservation:
        def update(self, **kw):
            seen_by_langfuse.append(kw)

    class FakeLangfuse:
        @contextlib.contextmanager
        def start_as_current_observation(self, **kw):
            try:
                yield FakeObservation()
            except BaseException as exc:  # what OpenTelemetry would record
                seen_by_langfuse.append({"exception_passed_through": str(exc)})
                raise

    monkeypatch.setattr(langfuse, "propagate_attributes", lambda **kw: contextlib.nullcontext())
    tracer = Tracer(enabled=False)
    tracer.enabled, tracer._langfuse = True, FakeLangfuse()

    secret = "Claude couldn't read Karoo Office Supplies invoice INV-2026-0147"
    with pytest.raises(ExtractionError, match="Karoo"):  # the error still reaches our code...
        with tracer.document_run(client_id="c", document_type="t", document_id="d", input_summary={}):
            with tracer.llm_call(model="m", input_summary={}):
                raise ExtractionError(secret)

    traced = str(seen_by_langfuse)
    assert "Karoo" not in traced and "INV-2026" not in traced  # ...but never reaches Langfuse
    assert {"level": "ERROR", "status_message": "ExtractionError"} in seen_by_langfuse


def test_unexpected_error_note_has_class_and_place_not_message(env):
    add_pdf(env.inbox, "a.pdf")
    s = env.run(ScriptedClaude(RuntimeError("secret supplier name")))
    assert "RuntimeError at llm.py:" in s.notes[0]
    assert "secret supplier name" not in s.notes[0]


def test_debug_mode_lets_unexpected_errors_crash(env):
    add_pdf(env.inbox, "a.pdf")
    with pytest.raises(RuntimeError, match="a bug"):
        env.run(ScriptedClaude(RuntimeError("a bug")), debug=True)


# --- Cost estimate and command line --------------------------------------------------


def test_cost_estimate():
    prices = {"claude-sonnet-5": ModelPrice(input=2.0, output=10.0)}
    assert estimate_cost("claude-sonnet-5", 4779, 637, prices) == pytest.approx(0.016, abs=0.0001)
    assert estimate_cost("some-other-model", 1, 1, prices) is None


def test_cli_needs_files_or_folder_but_not_both():
    with pytest.raises(SystemExit):
        cli.main(["--client", "demo_client"])
    with pytest.raises(SystemExit):
        cli.main(["a.pdf", "--folder", "inbox/demo_client", "--client", "demo_client"])
