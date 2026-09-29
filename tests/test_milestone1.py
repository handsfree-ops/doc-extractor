"""Offline tests: no API key, no cost. A fake Claude client returns canned answers.

Run with:  pytest
"""

import json
from datetime import date
from types import SimpleNamespace

import pytest

from extractor.config import PROJECT_ROOT, load_client
from extractor.files import InputFileError, load_document
from extractor.pipeline import find_review_flags, process_document
from extractor.schema import TOOL_NAME, build_system_prompt, build_tool_schema
from extractor.tracing import Tracer

SAMPLE = PROJECT_ROOT / "samples" / "sample_invoice.pdf"
TODAY = date(2026, 9, 30)  # fixed, so date checks don't depend on when tests run


def good_answer():
    f = lambda v, c="high", note="": {"value": v, "confidence": c, "note": note}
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
            {"description": "Toner cartridge", "quantity": 2, "unit_price": 1150.0, "line_total": 2300.0, "confidence": "high"},
            {"description": "Office chair", "quantity": 1, "unit_price": 3499.0, "line_total": 3499.0, "confidence": "high"},
        ],
        "document_matches_type": True,
    }


class FakeAnthropic:
    """Pretends to be anthropic.Anthropic(); records what it was sent."""

    def __init__(self, answer, stop_reason="tool_use"):
        self.answer, self.stop_reason, self.sent = answer, stop_reason, None
        self.messages = self

    def create(self, **kwargs):
        self.sent = kwargs
        block = SimpleNamespace(type="tool_use", name=TOOL_NAME, input=self.answer)
        return SimpleNamespace(
            content=[block], stop_reason=self.stop_reason, usage=SimpleNamespace(input_tokens=1500, output_tokens=400)
        )


@pytest.fixture
def demo():
    return load_client("demo_client")


def test_config_loads(demo):
    client, doc_type = demo
    assert client.client_id == "demo_client"
    assert doc_type.name == "supplier_invoice"
    assert client.trace_content is False  # privacy-safe default


def test_schema_has_every_configured_field(demo):
    _, doc_type = demo
    schema = build_tool_schema(doc_type)
    for field in doc_type.fields:
        assert field.name in schema["properties"]
    assert "line_items" in schema["properties"]
    assert "Rules for this document type" in build_system_prompt(doc_type)


def test_rejects_unsupported_file(tmp_path):
    bad = tmp_path / "invoice.docx"
    bad.write_bytes(b"x")
    with pytest.raises(InputFileError):
        load_document(bad, [".pdf"], 20)


def test_confident_invoice_needs_no_review(demo):
    _, doc_type = demo
    assert find_review_flags(doc_type, good_answer()) == []


def test_uncertain_and_missing_fields_are_flagged(demo):
    _, doc_type = demo
    answer = good_answer()
    answer["supplier_vat_number"] = {"value": "412345678?", "confidence": "medium", "note": "faint print"}
    answer["invoice_number"] = {"value": None, "confidence": "low"}
    flagged = {f.field: f.reason for f in find_review_flags(doc_type, answer)}
    assert "supplier_vat_number" in flagged and "faint print" in flagged["supplier_vat_number"]
    assert flagged["invoice_number"] == "Required field missing"


def test_end_to_end_with_fake_claude(demo, monkeypatch, tmp_path):
    client, doc_type = demo
    monkeypatch.setattr("extractor.pipeline.PROJECT_ROOT", tmp_path)
    fake = FakeAnthropic(good_answer())
    result = process_document(
        SAMPLE, client, doc_type, anthropic_client=fake, tracer=Tracer(enabled=False), today=TODAY
    )

    assert result["needs_review"] is False
    assert result["fields"]["total_amount"]["value"] == 7998.25
    # The PDF went to Claude as a document block, and a structured answer was forced
    assert fake.sent["messages"][0]["content"][0]["type"] == "document"
    assert fake.sent["tool_choice"] == {"type": "tool", "name": TOOL_NAME}
    saved = json.loads((tmp_path / "output" / "demo_client" / "json" / f"{result['document_id']}.json").read_text())
    assert saved["client_id"] == "demo_client"


def test_trace_contains_no_content_by_default(demo, tmp_path, monkeypatch):
    """POPIA guard: with trace_content false, no extracted values reach the tracer."""
    client, doc_type = demo
    monkeypatch.setattr("extractor.pipeline.PROJECT_ROOT", tmp_path)
    recorded = []

    class SpyObservation:
        def update(self, **kw):
            recorded.append(kw)

    from contextlib import contextmanager

    class SpyTracer(Tracer):
        def __init__(self):
            self.enabled = True

        @contextmanager
        def document_run(self, **kw):
            recorded.append(kw)
            yield SpyObservation()

        @contextmanager
        def llm_call(self, **kw):
            recorded.append(kw)
            yield SpyObservation()

        def flush(self):
            pass

    process_document(
        SAMPLE, client, doc_type, anthropic_client=FakeAnthropic(good_answer()), tracer=SpyTracer(), today=TODAY
    )
    everything_traced = json.dumps(recorded, default=str)
    assert "Karoo" not in everything_traced
    assert "sample_invoice.pdf" not in everything_traced
    assert "client_id" in everything_traced  # but the client tag IS there
