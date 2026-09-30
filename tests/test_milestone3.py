"""Milestone 3 tests: the Excel workbook.

Offline and free. Each test writes a few saved results (JSON) into a
temporary folder, builds the workbook, then REOPENS the saved .xlsx file
and checks what Excel would actually see.
"""

import json
import shutil
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook
from pydantic import ValidationError

from extractor import cli
from extractor.config import PROJECT_ROOT, DocumentType, load_client
from extractor.pipeline import process_document
from extractor.schema import TOOL_NAME
from extractor.spreadsheet import WorkbookLockedError, build_workbook, workbook_path
from extractor.tracing import Tracer

NOW = datetime(2026, 9, 30, 10, 0, tzinfo=timezone.utc)


def f(v, c="high", note=""):
    return {"value": v, "confidence": c, "note": note}


def saved_result(doc_id, when="2026-09-29T21:17:26+00:00", flags=(), checks=None, doc_type="supplier_invoice", **overrides):
    """A result shaped like pipeline.py saves it. overrides replace field values."""
    fields = {
        "supplier_name": f("Karoo Office Supplies (Pty) Ltd"),
        "supplier_vat_number": f("4123456789"),
        "invoice_number": f(f"INV-{doc_id}"),
        "invoice_date": f("2026-09-15"),
        "due_date": f("2026-10-15"),
        "currency": f("ZAR"),
        "subtotal_excl_vat": f(6955.00),
        "vat_amount": f(1043.25),
        "total_amount": f(7998.25),
    }
    for name, value in overrides.items():
        fields[name] = f(value)
    result = {
        "document_id": doc_id, "source_file": f"{doc_id}.pdf", "client_id": "demo_client",
        "document_type": doc_type, "extracted_at": when, "model": "claude-sonnet-5",
        "needs_review": bool(flags), "review_flags": list(flags), "fields": fields,
        "line_items": [
            {"description": "Paper", "quantity": 4, "unit_price": 289.0, "line_total": 1156.0, "confidence": "high"},
            {"description": "Toner", "quantity": 2, "unit_price": 1150.0, "line_total": 2200.0, "confidence": "high"},
        ],
        "usage": {"input_tokens": 1, "output_tokens": 1, "seconds": 1},
    }
    if checks is not None:
        result["checks"] = checks
    return result


@pytest.fixture
def env(monkeypatch, tmp_path):
    """demo_client with its output folder inside a temporary directory."""
    monkeypatch.setattr("extractor.pipeline.PROJECT_ROOT", tmp_path)
    client, doc_type = load_client("demo_client")
    json_dir = tmp_path / "output" / "demo_client" / "json"
    json_dir.mkdir(parents=True)

    def save(*results):
        for r in results:
            (json_dir / f"{r['document_id']}.json").write_text(json.dumps(r), encoding="utf-8")

    def build():
        build_workbook(client, doc_type, now=NOW)
        return load_workbook(workbook_path(client))

    return SimpleNamespace(client=client, doc_type=doc_type, save=save, build=build, tmp=tmp_path)


def col(ws, header):
    """Column number of a header in row 1."""
    for cell in ws[1]:
        if cell.value == header:
            return cell.column
    raise KeyError(header)


def row_of(ws, document_id, start=2):
    for r in range(start, ws.max_row + 1):
        if ws.cell(r, 1).value == document_id:
            return r
    raise KeyError(document_id)


def is_yellow(cell):
    return str(cell.fill.fgColor.rgb).endswith("FFEB9C")


# --- Rows and filtering -----------------------------------------------------


def test_one_row_per_document_other_types_left_out(env):
    env.save(saved_result("aaa"), saved_result("bbb", when="2026-09-29T22:00:00+00:00"),
             saved_result("rec", doc_type="receipt"))
    ws = env.build()["Invoices"]
    assert [ws.cell(r, 1).value for r in range(2, ws.max_row + 1)] == ["aaa", "bbb"]

    # Reprocessing a document overwrites its JSON, so still one row each
    env.save(saved_result("aaa", when="2026-09-30T08:00:00+00:00"))
    ws = env.build()["Invoices"]
    assert ws.max_row == 3


def test_headers_in_row_1_and_about_sheet(env):
    env.save(saved_result("aaa"))
    wb = env.build()
    assert wb.sheetnames == ["Invoices", "Line items", "Review queue", "Failed", "About"]
    assert wb["Invoices"]["A1"].value == "Document ID"
    assert wb["Line items"]["A1"].value == "Document ID"
    assert wb["Review queue"]["A1"].value == "Document ID"
    about = " ".join(str(c.value) for row in wb["About"].iter_rows() for c in row if c.value)
    assert "overwritten" in about and "Demo Client" in about


# --- Cell types -------------------------------------------------------------


def test_numbers_dates_and_local_time(env):
    env.save(saved_result("aaa"))
    ws = env.build()["Invoices"]
    r = row_of(ws, "aaa")
    total = ws.cell(r, col(ws, "total_amount"))
    assert total.value == 7998.25 and total.number_format == "#,##0.00"
    assert ws.cell(r, col(ws, "invoice_date")).value == datetime(2026, 9, 15)  # a real date
    # 21:17 UTC is 23:17 in Johannesburg, stored without a timezone
    assert ws.cell(r, col(ws, "Processed at")).value == datetime(2026, 9, 29, 23, 17, 26)
    assert ws.cell(r, col(ws, "Needs review")).value == "No"


def test_a_number_that_arrived_as_text_is_kept_as_yellow_text(env):
    env.save(saved_result("aaa", total_amount="1 234,56"))
    ws = env.build()["Invoices"]
    cell = ws.cell(row_of(ws, "aaa"), col(ws, "total_amount"))
    assert cell.value == "1 234,56" and cell.data_type == "s"
    assert is_yellow(cell) and "not a valid number" in cell.comment.text


# --- Yellow and comments ---------------------------------------------------


def test_yellow_cells_follow_the_flags(env):
    flags = [
        {"field": "due_date", "reason": "medium confidence: calculated from '30 days'"},
        {"field": "lines_add_up", "reason": "line totals add up to 3356.00 ..."},
        {"field": "line_maths[2]", "reason": "Line 2: 2 x 1150 = 2300.00 but line_total is 2200.00 ..."},
    ]
    env.save(saved_result("aaa", flags=flags, checks={"lines_add_up": "failed", "line_maths": "failed: line_maths[2]"}))
    wb = env.build()
    ws = wb["Invoices"]
    r = row_of(ws, "aaa")
    cell = lambda h: ws.cell(r, col(ws, h))

    assert is_yellow(cell("due_date")) and "30 days" in cell("due_date").comment.text
    # lines_add_up is a sum check naming subtotal and total in the YAML
    assert is_yellow(cell("subtotal_excl_vat")) and is_yellow(cell("total_amount"))
    assert "lines_add_up" in cell("total_amount").comment.text
    assert is_yellow(cell("check: lines_add_up"))
    assert not is_yellow(cell("supplier_name")) and cell("supplier_name").comment is None

    lines = wb["Line items"]
    line_col = col(lines, "Line")
    line1 = next(rr for rr in range(2, lines.max_row + 1) if lines.cell(rr, line_col).value == 1)
    line2 = next(rr for rr in range(2, lines.max_row + 1) if lines.cell(rr, line_col).value == 2)
    assert is_yellow(lines.cell(line2, col(lines, "line_total")))
    assert "2300.00" in lines.cell(line2, col(lines, "line_total")).comment.text
    assert not is_yellow(lines.cell(line1, col(lines, "line_total")))
    # Line items show which invoice they belong to
    assert lines.cell(line2, col(lines, "invoice_number")).value == "INV-aaa"


def test_duplicate_marks_duplicate_of_not_the_data(env):
    dup_flag = {"field": "not_a_duplicate", "reason": "supplier_name + invoice_number match ...",
                "duplicate_of": "firstcopy0000001"}
    env.save(saved_result("aaa", flags=[dup_flag], checks={"not_a_duplicate": "failed"}))
    ws = env.build()["Invoices"]
    r = row_of(ws, "aaa")
    assert ws.cell(r, col(ws, "Duplicate of")).value == "firstcopy0000001"
    assert is_yellow(ws.cell(r, col(ws, "Duplicate of")))
    assert is_yellow(ws.cell(r, col(ws, "Needs review")))
    assert not is_yellow(ws.cell(r, col(ws, "invoice_number")))
    assert not is_yellow(ws.cell(r, col(ws, "supplier_name")))


# --- Review queue -----------------------------------------------------------


def test_review_queue_has_one_row_per_flag_for_flagged_documents_only(env):
    env.save(
        saved_result("clean"),
        saved_result("flagged", flags=[{"field": "due_date", "reason": "medium confidence"},
                                       {"field": "vat_number_format", "reason": "not in the expected format"}]),
    )
    ws = env.build()["Review queue"]
    assert [ws.cell(r, 1).value for r in range(2, ws.max_row + 1)] == ["flagged", "flagged"]
    assert [ws.cell(r, col(ws, "Flag")).value for r in (2, 3)] == ["due_date", "vat_number_format"]
    assert ws.cell(2, col(ws, "supplier_name")).value == "Karoo Office Supplies (Pty) Ltd"
    assert ws.cell(2, col(ws, "total_amount")).value == 7998.25
    assert ws.cell(3, col(ws, "Reason")).value == "not in the expected format"


# --- Safety ------------------------------------------------------------------


def test_formula_in_a_document_stays_plain_text_after_saving(env):
    evil = '=HYPERLINK("http://evil.example","click me")'
    env.save(saved_result("aaa", supplier_name=evil))
    wb = env.build()  # saved to disk and reopened
    for ws, header in [(wb["Invoices"], "supplier_name"), (wb["Line items"], "supplier_name")]:
        cell = ws.cell(2, col(ws, header))
        assert cell.value == evil
        assert cell.data_type == "s"  # "f" would mean Excel runs it as a formula


def test_old_results_without_checks_still_build(env):
    old = saved_result("m1result")  # saved before Milestone 2: no "checks" key
    env.save(old)
    ws = env.build()["Invoices"]
    r = row_of(ws, "m1result")
    assert ws.cell(r, col(ws, "check: lines_add_up")).value is None
    assert ws.cell(r, col(ws, "Duplicate of")).value is None


def test_unreadable_result_file_is_skipped_and_counted(env):
    env.save(saved_result("aaa"))
    (env.tmp / "output" / "demo_client" / "json" / "broken.json").write_text("{not json", encoding="utf-8")
    summary = build_workbook(env.client, env.doc_type, now=NOW)
    assert summary.documents == 1 and summary.unreadable == 1


def test_locked_workbook_gives_a_clear_error_and_leaves_no_temp_file(env, monkeypatch):
    env.save(saved_result("aaa"))

    def excel_has_it_open(src, dst):
        raise PermissionError("in use")

    monkeypatch.setattr("extractor.spreadsheet.os.replace", excel_has_it_open)
    with pytest.raises(WorkbookLockedError, match="open in Excel"):
        build_workbook(env.client, env.doc_type, now=NOW)
    assert list((env.tmp / "output" / "demo_client").glob("*.tmp.xlsx")) == []


def test_cli_does_not_crash_when_workbook_is_locked(monkeypatch, capsys):
    def locked(*a, **kw):
        raise WorkbookLockedError("Couldn't update demo_client_results.xlsx: it's probably open in Excel.")

    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    monkeypatch.setattr(cli, "Tracer", lambda: Tracer(enabled=False))
    monkeypatch.setattr(cli, "make_client", lambda: None)
    monkeypatch.setattr(cli, "process_document", lambda *a, **kw: saved_result("aaa") | {"saved_to": "x"})
    monkeypatch.setattr(cli, "build_workbook", locked)
    assert cli.main(["whatever.pdf", "--client", "demo_client"]) == 0  # results were saved: not a failure
    assert "open in Excel" in capsys.readouterr().err


# --- Config ----------------------------------------------------------------


def test_unknown_key_column_is_a_clear_error(env):
    raw = env.doc_type.model_dump()
    raw["spreadsheet"]["key_columns"].append("supplier_nmae")
    with pytest.raises(ValidationError, match="unknown field 'supplier_nmae'"):
        DocumentType(**raw)


def test_sheet_name_cannot_clash_with_built_in_sheets(env):
    raw = env.doc_type.model_dump()
    raw["spreadsheet"]["documents_sheet"] = "Review queue"
    with pytest.raises(ValidationError, match="clashes"):
        DocumentType(**raw)


# --- duplicate_of is saved by the pipeline -------------------------------------


def test_pipeline_saves_duplicate_of(env):
    answer = {name: dict(item) for name, item in saved_result("x")["fields"].items()}
    answer["line_items"] = [{"description": "Paper", "quantity": 1, "unit_price": 7998.25 / 1.15,
                             "line_total": 6955.0, "confidence": "high"}]
    answer["document_matches_type"] = True

    class FakeClaude:
        messages = None

        def __init__(self):
            self.messages = self

        def create(self, **kw):
            block = SimpleNamespace(type="tool_use", name=TOOL_NAME, input=answer)
            return SimpleNamespace(content=[block], stop_reason="tool_use", usage=SimpleNamespace(input_tokens=1, output_tokens=1))

    sample = PROJECT_ROOT / "samples" / "sample_invoice.pdf"
    copy_of_sample = env.tmp / "photo_of_same_invoice.pdf"
    shutil.copy(sample, copy_of_sample)
    with open(copy_of_sample, "ab") as fh:
        fh.write(b"\n% different bytes")

    run = lambda p: process_document(p, env.client, env.doc_type, anthropic_client=FakeClaude(),
                                     tracer=Tracer(enabled=False), today=date(2026, 9, 30))
    first = run(sample)
    second = run(copy_of_sample)
    dup = [fl for fl in second["review_flags"] if fl["field"] == "not_a_duplicate"]
    assert dup and dup[0]["duplicate_of"] == first["document_id"]
