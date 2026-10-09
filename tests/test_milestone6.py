"""Milestone 6 tests: receipts, a second document type built with config only.

Offline and free. The same proofs as for invoices, now for receipts.
"""

import importlib.util
import json
from contextlib import contextmanager
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from extractor.config import PROJECT_ROOT, load_client
from extractor.eval import load_eval_set, run_eval
from extractor.pipeline import process_document
from extractor.schema import TOOL_NAME
from extractor.tracing import Tracer

RECEIPT_SET = PROJECT_ROOT / "evals" / "receipt"
NOW = datetime(2026, 10, 9, 10, 0, tzinfo=timezone.utc)


def perfect_answer(label, doc_type):
    if not label["document_matches_type"]:
        empty = {f.name: {"value": None, "confidence": "low", "note": ""} for f in doc_type.fields}
        return empty | {"line_items": [], "document_matches_type": False}
    answer = {k: {"value": v, "confidence": "high", "note": ""} for k, v in label["fields"].items()}
    answer["line_items"] = [dict(r, confidence="high") for r in label["line_items"]]
    answer["document_matches_type"] = True
    return answer


class FakeClaude:
    def __init__(self, answers):
        self.answers = list(answers)
        self.messages = self

    def create(self, **kwargs):
        block = SimpleNamespace(type="tool_use", name=TOOL_NAME, input=self.answers.pop(0))
        return SimpleNamespace(content=[block], stop_reason="tool_use",
                               usage=SimpleNamespace(input_tokens=800, output_tokens=150))


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr("extractor.pipeline.PROJECT_ROOT", tmp_path)
    return tmp_path


# --- Config ----------------------------------------------------------------


def test_receipt_client_and_document_type_load():
    client, doc_type = load_client("demo_expenses")
    assert client.document_type == "receipt" and doc_type.name == "receipt"
    assert client.retention_days is None  # never deletes unless a client opts in
    fields = {f.name: f for f in doc_type.fields}
    assert fields["category"].flag_on_confidence is False  # a suggestion: never flagged for uncertainty
    assert "tip_amount" in fields
    assert doc_type.spreadsheet.documents_sheet == "Receipts"


def test_invoice_client_is_unchanged_by_m6():
    client, doc_type = load_client("demo_client")
    assert doc_type.name == "supplier_invoice" and len(doc_type.fields) == 9


# --- The receipt eval set ----------------------------------------------------------


def test_perfect_answers_score_perfectly_on_the_receipt_set(isolated):
    """Labels, receipt.yaml checks and scoring all agree."""
    client, doc_type = load_client("demo_expenses")
    _, cases = load_eval_set(RECEIPT_SET)
    assert len(cases) == 14
    report = run_eval(client, doc_type, ["claude-sonnet-5"], RECEIPT_SET,
                      anthropic_client=FakeClaude([perfect_answer(c.label, doc_type) for c in cases]),
                      tracer_for=lambda m, r: Tracer(enabled=False), now=NOW, progress=lambda *a: None)
    m = report["models"][0]
    assert m["missed_errors"] == [] and m["needless_flags"] == [] and m["unexpected_flags"] == []
    assert m["fields_correct"] == m["fields_total"] == 12 * 11  # 12 receipts x 11 fields
    assert m["expected_flags_missing"] == []  # incl. the duplicate (case 11) and the tip (case 5)
    assert m["wrong_type_rejected"] == m["wrong_type_total"] == 2  # unpaid invoice + two slips in one photo
    assert m["line_cells_correct"] == m["line_cells_total"]
    assert m["headline"] == "132/132 fields correct on the 14-case synthetic eval set (2026-10-09, claude-sonnet-5)"


def test_every_receipt_label_passes_the_self_check():
    spec = importlib.util.spec_from_file_location("make_receipt_eval_set",
                                                  PROJECT_ROOT / "scripts" / "make_receipt_eval_set.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    _, cases = load_eval_set(RECEIPT_SET)
    for case in cases:
        gen.self_check(case.id, case.label)


def test_uncertain_category_is_never_flagged(isolated):
    client, doc_type = load_client("demo_expenses")
    _, cases = load_eval_set(RECEIPT_SET)
    answer = perfect_answer(cases[0].label, doc_type)
    answer["category"] = {"value": "groceries", "confidence": "low", "note": "guessed from the items"}
    result = process_document(cases[0].document, client, doc_type, anthropic_client=FakeClaude([answer]),
                              tracer=Tracer(enabled=False), today=date(2026, 10, 9))
    assert result["needs_review"] is False


# --- Workbook and privacy ---------------------------------------------------------


def test_receipt_workbook_has_a_receipts_sheet(isolated):
    from openpyxl import load_workbook

    from extractor.spreadsheet import build_workbook, workbook_path

    client, doc_type = load_client("demo_expenses")
    _, cases = load_eval_set(RECEIPT_SET)
    process_document(cases[0].document, client, doc_type,
                     anthropic_client=FakeClaude([perfect_answer(cases[0].label, doc_type)]),
                     tracer=Tracer(enabled=False), today=date(2026, 10, 9))
    build_workbook(client, doc_type, now=NOW)
    wb = load_workbook(workbook_path(client))
    assert wb.sheetnames[0] == "Receipts"
    headers = [c.value for c in wb["Receipts"][1]]
    assert "merchant_name" in headers and "tip_amount" in headers and "check: lines_add_up" in headers
    assert wb["Receipts"].cell(2, headers.index("total_amount") + 1).value == 187.45


def test_a_card_number_mentioned_by_claude_never_reaches_the_tracer(isolated):
    """POPIA spot check for the second document type."""
    client, doc_type = load_client("demo_expenses")
    _, cases = load_eval_set(RECEIPT_SET)
    answer = perfect_answer(cases[7].label, doc_type)  # case 8: the card slip
    answer["payment_method"] = {"value": "card", "confidence": "medium", "note": "VISA **** **** **** 4821"}
    recorded = []

    class Spy:
        def update(self, **kw):
            recorded.append(kw)

    class SpyTracer(Tracer):
        def __init__(self):
            super().__init__(enabled=False)
            self.enabled = True

        @contextmanager
        def document_run(self, **kw):
            recorded.append(kw)
            yield Spy()

        @contextmanager
        def llm_call(self, **kw):
            recorded.append(kw)
            yield Spy()

    result = process_document(cases[7].document, client, doc_type, anthropic_client=FakeClaude([answer]),
                              tracer=SpyTracer(), today=date(2026, 10, 9))
    assert result["needs_review"] is True  # the uncertain payment method is flagged locally...
    traced = json.dumps(recorded, default=str)
    assert "4821" not in traced and "Bean There" not in traced  # ...but nothing sensitive is traced
