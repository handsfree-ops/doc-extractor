"""Milestone 2 tests: validation checks, audit trail, duplicate memory.

All offline: no API key, no cost. "Today" is fixed so the tests never
depend on the real date.
"""

import copy
import json
import shutil
from contextlib import contextmanager
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from extractor.config import PROJECT_ROOT, ClientConfig, DocumentType, load_client
from extractor.pipeline import process_document
from extractor.schema import TOOL_NAME
from extractor.tracing import Tracer
from extractor.validation import SeenDocuments, local_today, run_checks

TODAY = date(2026, 9, 30)
SAMPLE = PROJECT_ROOT / "samples" / "sample_invoice.pdf"


def f(v, c="high", note=""):
    return {"value": v, "confidence": c, "note": note}


def correct_invoice():
    """A fully consistent invoice: every check should pass."""
    return {
        "supplier_name": f("Karoo Office Supplies (Pty) Ltd"),
        "supplier_vat_number": f("4123456789"),
        "invoice_number": f("INV-2026-0147"),
        "invoice_date": f("2026-09-15"),
        "due_date": f("2026-10-15"),
        "currency": f("ZAR"),
        "subtotal_excl_vat": f(6955.00),
        "vat_amount": f(1043.25),
        "total_amount": f(7998.25),
        "line_items": [
            {"description": "A4 copy paper", "quantity": 4, "unit_price": 289.0, "line_total": 1156.0, "confidence": "high"},
            {"description": "Toner", "quantity": 2, "unit_price": 1150.0, "line_total": 2300.0, "confidence": "high"},
            {"description": "Chair", "quantity": 1, "unit_price": 3499.0, "line_total": 3499.0, "confidence": "high"},
        ],
        "document_matches_type": True,
    }


@pytest.fixture
def doc_type():
    return load_client("demo_client")[1]


def check(doc_type, data, **kw):
    """Run all checks; return (flags as {name: reason}, audit trail)."""
    flags, statuses = run_checks(doc_type, data, today=kw.pop("today", TODAY), **kw)
    return {fl.field: fl.reason for fl in flags}, statuses


# --- A correct invoice ---------------------------------------------------


def test_correct_invoice_passes_every_check(doc_type):
    flags, statuses = check(doc_type, correct_invoice())
    assert flags == {}
    for name in ["lines_add_up", "total_adds_up", "vat_rate_matches", "line_maths", "vat_number_format", "invoice_date_plausible"]:
        assert statuses[name] == "passed", name
    # No duplicate memory was given, so that check is skipped (and says why)
    assert statuses["not_a_duplicate"].startswith("skipped")


# --- sum ------------------------------------------------------------------


def test_lines_not_adding_up_are_flagged_even_when_confident(doc_type):
    data = correct_invoice()
    data["line_items"][1]["line_total"] = 2200.0  # printed wrong; Claude still "high"
    flags, statuses = check(doc_type, data)
    assert "lines_add_up" in flags
    assert "6855.00" in flags["lines_add_up"] and "Check the original" in flags["lines_add_up"]
    assert statuses["lines_add_up"] == "failed"


def test_lines_including_vat_match_the_total(doc_type):
    data = correct_invoice()
    for row in data["line_items"]:  # lines shown VAT-inclusive
        row["line_total"] = round(row["line_total"] * 1.15, 2)
        row["unit_price"] = round(row["unit_price"] * 1.15, 2)
    flags, _ = check(doc_type, data)
    assert "lines_add_up" not in flags


def test_one_cent_difference_is_fine(doc_type):
    data = correct_invoice()
    data["line_items"][0]["line_total"] = 1156.01
    data["line_items"][0]["unit_price"] = 289.0025
    flags, _ = check(doc_type, data)
    assert "lines_add_up" not in flags


def test_no_line_items_skips_line_checks(doc_type):
    data = correct_invoice()
    data["line_items"] = []
    flags, statuses = check(doc_type, data)
    assert "lines_add_up" not in flags
    assert statuses["lines_add_up"] == "skipped: no line items"
    assert statuses["line_maths"] == "skipped: no line items"


def test_a_row_with_no_line_total_skips_the_sum(doc_type):
    data = correct_invoice()
    data["line_items"][2]["line_total"] = None
    flags, statuses = check(doc_type, data)
    assert "lines_add_up" not in flags
    assert statuses["lines_add_up"] == "skipped: line 3 has no line_total"


def test_subtotal_plus_vat_not_equal_total_is_flagged(doc_type):
    data = correct_invoice()
    data["total_amount"] = f(7898.25)
    flags, _ = check(doc_type, data)
    assert "total_adds_up" in flags


# --- rate -----------------------------------------------------------------


def test_wrong_vat_rate_is_flagged_with_helpful_reason(doc_type):
    data = correct_invoice()
    data["vat_amount"] = f(680.00)  # ~9.8%
    data["total_amount"] = f(7635.00)
    flags, _ = check(doc_type, data)
    assert "9.8%" in flags["vat_rate_matches"]
    assert "zero-rated" in flags["vat_rate_matches"]  # the hint from the YAML


def test_per_line_rounding_on_a_long_invoice_is_allowed(doc_type):
    data = correct_invoice()
    data["line_items"] = [
        {"description": f"item {i}", "quantity": 1, "unit_price": 10.33, "line_total": 10.33, "confidence": "high"}
        for i in range(10)
    ]
    data["subtotal_excl_vat"] = f(103.30)
    data["vat_amount"] = f(15.45)  # 15% of 103.30 is 15.495; per-line rounding gave 15.45
    data["total_amount"] = f(118.75)
    flags, _ = check(doc_type, data)
    assert "vat_rate_matches" not in flags


def test_missing_vat_skips_vat_checks(doc_type):
    data = correct_invoice()
    data["vat_amount"] = f(None, "low")
    _, statuses = check(doc_type, data)
    assert statuses["vat_rate_matches"] == "skipped: vat_amount missing"
    assert statuses["total_adds_up"] == "skipped: vat_amount missing"


# --- row_product ---------------------------------------------------------


def test_wrong_row_is_pinpointed(doc_type):
    data = correct_invoice()
    data["line_items"][1]["line_total"] = 2200.0
    flags, statuses = check(doc_type, data)
    assert "line_maths[2]" in flags and "discount" in flags["line_maths[2]"]
    assert statuses["line_maths"] == "failed: line_maths[2]"


def test_row_missing_unit_price_is_skipped_not_flagged(doc_type):
    data = correct_invoice()
    data["line_items"][0]["unit_price"] = None
    flags, statuses = check(doc_type, data)
    assert not any(k.startswith("line_maths") for k in flags)
    assert statuses["line_maths"].startswith("passed (1 line(s) skipped")


# --- pattern ----------------------------------------------------------------


def test_vat_number_format(doc_type):
    data = correct_invoice()
    data["supplier_vat_number"] = f("412345678")  # 9 digits
    flags, _ = check(doc_type, data)
    assert "vat_number_format" in flags


# --- date_range ---------------------------------------------------------------


def test_future_invoice_date_is_flagged(doc_type):
    data = correct_invoice()
    data["invoice_date"] = f("2026-10-01")
    flags, _ = check(doc_type, data)
    assert "1 day(s) in the future" in flags["invoice_date_plausible"]


def test_very_old_invoice_date_is_flagged(doc_type):
    data = correct_invoice()
    data["invoice_date"] = f("2025-09-01")
    flags, _ = check(doc_type, data)
    assert "invoice_date_plausible" in flags


def test_today_uses_the_client_timezone():
    # 23:30 UTC on 30 Sept is already 01:30 on 1 Oct in Johannesburg
    late_utc = datetime(2026, 9, 30, 23, 30, tzinfo=timezone.utc)
    assert local_today("Africa/Johannesburg", now=late_utc) == date(2026, 10, 1)
    assert local_today("UTC", now=late_utc) == date(2026, 9, 30)


# --- duplicate -----------------------------------------------------------


def test_duplicates(doc_type, tmp_path):
    seen = SeenDocuments(tmp_path / "seen_documents.json")
    first = correct_invoice()
    seen.record(doc_type, first, "doc-A", TODAY)

    # Same file processed again: a re-run, not a duplicate
    flags, statuses = check(doc_type, first, document_id="doc-A", seen=seen)
    assert "not_a_duplicate" not in flags and statuses["not_a_duplicate"] == "passed"

    # A different file of the same invoice (e.g. a phone photo)
    flags, _ = check(doc_type, first, document_id="doc-B", seen=seen)
    assert "doc-A" in flags["not_a_duplicate"]

    # Supplier name read differently, but same invoice number + total
    renamed = copy.deepcopy(first)
    renamed["supplier_name"] = f("Karoo Office Supplies")
    flags, _ = check(doc_type, renamed, document_id="doc-C", seen=seen)
    assert "not_a_duplicate" in flags

    # Invoice number written with different punctuation and case
    repunct = copy.deepcopy(first)
    repunct["invoice_number"] = f("inv 2026/0147")
    repunct["total_amount"] = f(1.00)  # so only the supplier+number key can match
    flags, _ = check(doc_type, repunct, document_id="doc-D", seen=seen)
    assert "not_a_duplicate" in flags

    # A genuinely different invoice is fine
    other = copy.deepcopy(first)
    other["invoice_number"] = f("INV-2026-0999")
    other["total_amount"] = f(50.00)
    flags, _ = check(doc_type, other, document_id="doc-E", seen=seen)
    assert "not_a_duplicate" not in flags


def test_duplicate_store_keeps_no_raw_values(doc_type, tmp_path):
    path = tmp_path / "seen_documents.json"
    SeenDocuments(path).record(doc_type, correct_invoice(), "doc-A", TODAY)
    stored = path.read_text(encoding="utf-8")
    assert "Karoo" not in stored and "0147" not in stored and "7998" not in stored
    assert json.loads(stored)  # valid JSON, and it survives reloading:
    assert SeenDocuments(path).entries == json.loads(stored)


def test_flag_on_confidence_false_suppresses_uncertainty_flags_only():
    from extractor.pipeline import find_review_flags

    dt = DocumentType(name="t", description="t", fields=[
        {"name": "category", "description": "a suggestion", "flag_on_confidence": False},
        {"name": "label", "description": "required suggestion", "required": True, "flag_on_confidence": False},
        {"name": "amount", "type": "number", "description": "normal field"},
    ])
    answer = {
        "category": {"value": "meals", "confidence": "medium", "note": "guessed from items"},
        "label": {"value": None, "confidence": "low", "note": ""},
        "amount": {"value": 5.0, "confidence": "medium", "note": ""},
        "document_matches_type": True,
    }
    flagged = {fl.field for fl in find_review_flags(dt, answer)}
    assert "category" not in flagged  # uncertain suggestion: no flag
    assert "label" in flagged  # but a missing REQUIRED field is still flagged
    assert "amount" in flagged  # normal fields behave as before

    answer["category"] = {"value": None, "confidence": "low", "note": "could not tell"}
    assert "category" not in {fl.field for fl in find_review_flags(dt, answer)}  # no "seen but not recorded"


def test_old_seen_invoices_file_is_carried_over(monkeypatch, tmp_path):
    from extractor.pipeline import seen_documents_path

    monkeypatch.setattr("extractor.pipeline.PROJECT_ROOT", tmp_path)
    client, _ = load_client("demo_client")
    folder = tmp_path / "output" / "demo_client"
    folder.mkdir(parents=True)
    (folder / "seen_invoices.json").write_text('{"abc": {"first_document_id": "doc-A", "first_seen": "2026-09-29"}}')
    path = seen_documents_path(client)
    assert path.name == "seen_documents.json" and not (folder / "seen_invoices.json").exists()
    assert SeenDocuments(path).find("abc")["first_document_id"] == "doc-A"  # history kept


# --- config validation ---------------------------------------------------


def test_check_with_unknown_field_is_a_clear_error(doc_type):
    raw = doc_type.model_dump()
    raw["validation"].append({"name": "typo", "check": "pattern", "field": "supplier_vat_numbr", "pattern": "x"})
    with pytest.raises(ValidationError, match="unknown field 'supplier_vat_numbr'"):
        DocumentType(**raw)


def test_misspelled_check_option_is_a_clear_error(doc_type):
    raw = doc_type.model_dump()
    raw["validation"][0]["tolerence"] = 0.05
    with pytest.raises(ValidationError, match="tolerence"):
        DocumentType(**raw)


# --- Through the whole pipeline ------------------------------------------


class FakeClaude:
    """Stands in for anthropic.Anthropic() and always gives the same answer."""

    def __init__(self, answer):
        self.answer = answer
        self.messages = self

    def create(self, **kwargs):
        block = SimpleNamespace(type="tool_use", name=TOOL_NAME, input=self.answer)
        return SimpleNamespace(content=[block], stop_reason="tool_use", usage=SimpleNamespace(input_tokens=1, output_tokens=1))


@pytest.fixture
def pipeline_env(monkeypatch, tmp_path):
    """Run the pipeline with output/ inside a temporary folder."""
    monkeypatch.setattr("extractor.pipeline.PROJECT_ROOT", tmp_path)
    client, doc_type = load_client("demo_client")

    def run(path, answer, tracer=None):
        return process_document(
            path, client, doc_type, anthropic_client=FakeClaude(answer),
            tracer=tracer or Tracer(enabled=False), today=TODAY,
        )

    return run, tmp_path


def test_audit_trail_is_saved_in_the_output_json(pipeline_env):
    run, tmp_path = pipeline_env
    result = run(SAMPLE, correct_invoice())
    saved = json.loads(open(result["saved_to"], encoding="utf-8").read())
    assert saved["checks"]["lines_add_up"] == "passed"
    assert saved["checks"]["not_a_duplicate"] == "passed"
    assert saved["needs_review"] is False


def test_duplicate_across_two_files_through_the_pipeline(pipeline_env):
    run, tmp_path = pipeline_env
    run(SAMPLE, correct_invoice())

    # Re-running the very same file is not a duplicate
    assert "not_a_duplicate" not in [f["field"] for f in run(SAMPLE, correct_invoice())["review_flags"]]

    # A different file (think: a phone photo) with the same invoice is
    other_file = tmp_path / "same_invoice_other_file.pdf"
    shutil.copy(SAMPLE, other_file)
    with open(other_file, "ab") as fh:
        fh.write(b"\n% different bytes, so a different document_id")
    flagged = [f["field"] for f in run(other_file, correct_invoice())["review_flags"]]
    assert "not_a_duplicate" in flagged


def test_failed_checks_send_no_amounts_to_the_tracer(pipeline_env):
    """POPIA guard: check names may reach Langfuse; amounts and reasons may not."""
    run, _ = pipeline_env
    recorded = []

    class Spy:
        def update(self, **kw):
            recorded.append(kw)

    class SpyTracer(Tracer):
        def __init__(self):
            self.enabled = True

        @contextmanager
        def document_run(self, **kw):
            recorded.append(kw)
            yield Spy()

        @contextmanager
        def llm_call(self, **kw):
            recorded.append(kw)
            yield Spy()

    bad = correct_invoice()
    bad["line_items"][1]["line_total"] = 2200.0
    result = run(SAMPLE, bad, tracer=SpyTracer())
    assert result["needs_review"] is True

    traced = json.dumps(recorded, default=str)
    assert "lines_add_up" in traced  # the check NAME is fine to trace
    for secret in ["6855", "2200", "6955", "Check the original", "Karoo"]:
        assert secret not in traced, secret


def test_backfill_remembers_the_earliest_copy(monkeypatch, tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("backfill", PROJECT_ROOT / "scripts" / "backfill_seen_documents.py")
    backfill_script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backfill_script)
    monkeypatch.setattr("extractor.pipeline.PROJECT_ROOT", tmp_path)

    json_dir = tmp_path / "output" / "demo_client" / "json"
    json_dir.mkdir(parents=True)
    invoice = correct_invoice()
    # Two saved results of the same invoice; the photo was processed later
    for doc_id, when in [("photo", "2026-09-29T21:34:05+00:00"), ("pdf", "2026-09-29T21:17:26+00:00")]:
        result = {
            "document_id": doc_id, "extracted_at": when,
            "fields": {k: v for k, v in invoice.items() if k not in ("line_items", "document_matches_type")},
            "line_items": invoice["line_items"],
        }
        (json_dir / f"{doc_id}.json").write_text(json.dumps(result), encoding="utf-8")

    read, added = backfill_script.backfill("demo_client")
    assert read == 2 and added == 2  # two key sets -> two fingerprints, both from the same invoice
    store = SeenDocuments(tmp_path / "output" / "demo_client" / "seen_documents.json")
    assert {e["first_document_id"] for e in store.entries.values()} == {"pdf"}

    # Running it again adds nothing
    assert backfill_script.backfill("demo_client") == (2, 0)


def test_unknown_timezone_is_a_clear_error():
    with pytest.raises(ValidationError, match="unknown timezone"):
        ClientConfig(client_id="x", display_name="X", document_type="supplier_invoice", timezone="Mars/Olympus")
