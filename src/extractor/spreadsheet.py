"""The Excel workbook (Milestone 3): a readable report of every result.

The workbook is REBUILT from the saved JSON results (output/<client>/json/)
every time. The JSON files are the source of truth; the workbook is only a
view of them. That keeps things simple and self-healing: if the workbook is
open in Excel during a run, the JSON is still saved and the workbook simply
catches up next time. The downside: edits made in the workbook are lost on
the next rebuild (the About sheet says so).

Sheets:
  <documents sheet>  one row per document (name from YAML, e.g. "Invoices")
  Line items         one row per line item
  Review queue       one row per review flag, only for flagged documents
  Failed             files that couldn't be processed (folder mode), and why
  About              what this workbook is and when it was made

Yellow cells have a comment (hover over them) saying why they're yellow.

Rebuild by hand (no Claude calls, free):
    python -m extractor.spreadsheet --client demo_client
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .config import (
    ClientConfig,
    DateRangeCheck,
    DocumentType,
    DuplicateCheck,
    PatternCheck,
    RateCheck,
    RowProductCheck,
    SumCheck,
    load_client,
)
from .pipeline import client_output_dir

YELLOW = PatternFill("solid", fgColor="FFEB9C")
BOLD = Font(bold=True)
MONEY = "#,##0.00"
DATE = "yyyy-mm-dd"
DATETIME = "yyyy-mm-dd hh:mm"


class WorkbookLockedError(Exception):
    """The workbook couldn't be replaced, almost always because it's open in Excel."""


@dataclass
class WorkbookSummary:
    path: Path
    documents: int
    need_review: int
    unreadable: int


# --- 1. Reading the saved results -------------------------------------------


def _load_results(client: ClientConfig, doc_type: DocumentType) -> tuple[list[dict], int]:
    """All saved results for this client and document type, oldest first."""
    results, unreadable = [], 0
    for path in (client_output_dir(client) / "json").glob("*.json"):
        try:
            r = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            unreadable += 1
            continue
        if isinstance(r, dict) and r.get("document_type") == doc_type.name:
            results.append(r)
    results.sort(key=lambda r: r.get("extracted_at", ""))
    return results, unreadable


def _load_failures(client: ClientConfig) -> list[dict]:
    """Failure records written by folder mode (batch.py), oldest first."""
    failures = []
    for path in (client_output_dir(client) / "failed").glob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if isinstance(record, dict):
            failures.append(record)
    failures.sort(key=lambda r: r.get("failed_at", ""))
    return failures


# --- 2. Where the yellow goes -------------------------------------------------
# Marks are collected first as {cell key: [reasons]}, then applied while writing.
# Cell keys: ("field", name) | ("check", name) | ("duplicate_of",) | ("needs_review",)


def _fields_a_check_uses(check) -> list[str]:
    """Top-level fields to highlight when this check fails."""
    if isinstance(check, SumCheck):
        return [r for r in check.add if not r.startswith("line_items.")] + list(check.equals_any)
    if isinstance(check, RateCheck):
        return [check.field, check.of]
    if isinstance(check, (PatternCheck, DateRangeCheck)):
        return [check.field]
    return []  # duplicate: the data isn't wrong; row_product: marks the line instead


def _marks_for(result: dict, doc_type: DocumentType) -> tuple[dict, dict]:
    """Returns (document-sheet marks, line-item marks {line number: [reasons]})."""
    checks = {c.name: c for c in doc_type.validation}
    fields = {f.name for f in doc_type.fields}
    doc_marks: dict[tuple, list[str]] = defaultdict(list)
    line_marks: dict[int, list[str]] = defaultdict(list)

    for flag in result.get("review_flags") or []:
        name, reason = str(flag.get("field", "")), str(flag.get("reason", ""))
        note = f"{name}: {reason}"
        row_flag = re.fullmatch(r"(.+)\[(\d+)\]", name)  # e.g. line_maths[2] or line_items[3]

        if row_flag:
            base, line = row_flag.group(1), int(row_flag.group(2))
            line_marks[line].append(note)
            if base in checks:
                doc_marks[("check", base)].append(note)
        elif name in fields:
            doc_marks[("field", name)].append(note)
        elif name in checks:
            check = checks[name]
            doc_marks[("check", name)].append(note)
            if isinstance(check, DuplicateCheck):
                doc_marks[("duplicate_of",)].append(note)
                doc_marks[("needs_review",)].append(note)
            for field in _fields_a_check_uses(check):
                doc_marks[("field", field)].append(note)
        else:  # "document" (not the expected type), or anything unexpected
            doc_marks[("needs_review",)].append(note)
    return doc_marks, line_marks


# --- 3. Writing cells safely --------------------------------------------------


def _put(ws, row: int, col: int, value, *, kind: str = "text", reasons: list[str] | None = None):
    """Write one cell with the right type. kind: text | number | integer | date | datetime.

    Anything from a document that isn't the expected type is written as
    text and marked yellow, instead of crashing the whole rebuild.
    """
    reasons = list(reasons or [])
    cell = ws.cell(row=row, column=col)

    if value is None or value == "":
        pass
    elif kind in ("number", "integer") and isinstance(value, (int, float)) and not isinstance(value, bool):
        cell.value = value
        cell.number_format = MONEY if kind == "number" else "0"
    elif kind == "date" and _as_date(value):
        cell.value = _as_date(value)
        cell.number_format = DATE
    elif kind == "datetime" and isinstance(value, datetime):
        cell.value = value
        cell.number_format = DATETIME
    else:
        if kind in ("number", "integer", "date"):
            reasons.append(f"'{value}' is not a valid {kind}, so it was kept as text.")
        _put_text(cell, value)

    if reasons:
        cell.fill = YELLOW
        cell.comment = Comment("\n\n".join(reasons), "doc-extractor", width=320, height=160)
    return cell


def _put_text(cell, value) -> None:
    # SAFETY: a value like "=HYPERLINK(...)" would become a live formula.
    # Setting data_type AFTER the value forces Excel to show it as plain text.
    cell.value = str(value)
    cell.data_type = "s"


def _as_date(value) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def _field_value(result: dict, name: str):
    item = (result.get("fields") or {}).get(name)
    return item.get("value") if isinstance(item, dict) else None


def _processed_at(result: dict, tz: str) -> datetime | str:
    """UTC timestamp -> the client's local time, without timezone (Excel can't store one)."""
    raw = result.get("extracted_at", "")
    try:
        dt = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return raw
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ZoneInfo(tz)).replace(tzinfo=None)


def _duplicate_of(result: dict) -> str:
    for flag in result.get("review_flags") or []:
        if flag.get("duplicate_of"):
            return flag["duplicate_of"]
    return ""


def _header(ws, headers: list[str]) -> None:
    for col, title in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.font = BOLD
    ws.freeze_panes = "A2"


def _finish(ws) -> None:
    """Filters on every column and sensible column widths."""
    if ws.max_row >= 1 and ws.max_column >= 1:
        ws.auto_filter.ref = ws.dimensions
    for col in range(1, ws.max_column + 1):
        longest = max((len(str(c.value)) for c in ws[get_column_letter(col)] if c.value is not None), default=8)
        ws.column_dimensions[get_column_letter(col)].width = min(max(longest + 2, 10), 60)


# --- 4. The sheets -------------------------------------------------------


def _documents_sheet(ws, results, doc_type, tz):
    fields = doc_type.fields
    check_names = [c.name for c in doc_type.validation]
    _header(ws, ["Document ID", "File", "Processed at", "Needs review", "Flag count", "Duplicate of"]
            + [f.name for f in fields] + [f"check: {n}" for n in check_names])

    for row, r in enumerate(results, start=2):
        marks, _ = _marks_for(r, doc_type)
        _put(ws, row, 1, r.get("document_id"))
        _put(ws, row, 2, r.get("source_file"))
        _put(ws, row, 3, _processed_at(r, tz), kind="datetime")
        _put(ws, row, 4, "Yes" if r.get("needs_review") else "No", reasons=marks.get(("needs_review",)))
        _put(ws, row, 5, len(r.get("review_flags") or []), kind="integer")
        _put(ws, row, 6, _duplicate_of(r), reasons=marks.get(("duplicate_of",)))
        col = 7
        for f in fields:
            _put(ws, row, col, _field_value(r, f.name), kind=f.type, reasons=marks.get(("field", f.name)))
            col += 1
        statuses = r.get("checks") or {}
        for name in check_names:
            _put(ws, row, col, statuses.get(name), reasons=marks.get(("check", name)))
            col += 1
    _finish(ws)


def _key_values(ws, row, col, r, doc_type) -> int:
    """Write the key columns (supplier, invoice number, ...) and return the next column."""
    types = {f.name: f.type for f in doc_type.fields}
    for name in doc_type.spreadsheet.key_columns:
        _put(ws, row, col, _field_value(r, name), kind=types[name])
        col += 1
    return col


def _line_items_sheet(ws, results, doc_type):
    item_fields = doc_type.line_items.fields
    _header(ws, ["Document ID", *doc_type.spreadsheet.key_columns, "Line", *(f.name for f in item_fields), "confidence"])
    row = 2
    for r in results:
        _, line_marks = _marks_for(r, doc_type)
        for n, item in enumerate(r.get("line_items") or [], start=1):
            if not isinstance(item, dict):
                continue
            reasons = line_marks.get(n)
            _put(ws, row, 1, r.get("document_id"))
            col = _key_values(ws, row, 2, r, doc_type)
            _put(ws, row, col, n, kind="integer", reasons=reasons)
            for f in item_fields:
                col += 1
                _put(ws, row, col, item.get(f.name), kind=f.type, reasons=reasons)
            _put(ws, row, col + 1, item.get("confidence"), reasons=reasons)
            row += 1
    _finish(ws)


def _review_queue_sheet(ws, results, doc_type):
    _header(ws, ["Document ID", "File", *doc_type.spreadsheet.key_columns, "Flag", "Reason"])
    row = 2
    for r in results:
        if not r.get("needs_review"):
            continue
        for flag in r.get("review_flags") or []:
            _put(ws, row, 1, r.get("document_id"))
            _put(ws, row, 2, r.get("source_file"))
            col = _key_values(ws, row, 3, r, doc_type)
            _put(ws, row, col, flag.get("field"))
            _put(ws, row, col + 1, flag.get("reason"))
            row += 1
    _finish(ws)
    ws.column_dimensions[get_column_letter(ws.max_column)].width = 90  # reasons are long


def _failed_sheet(ws, failures, tz):
    """Files a person still needs to deal with: they were never extracted."""
    _header(ws, ["File", "Failed at", "Reason", "Still in failed/ folder"])
    for row, f in enumerate(failures, start=2):
        still_there = bool(f.get("moved_to")) and Path(f["moved_to"]).exists()
        _put(ws, row, 1, f.get("file"))
        _put(ws, row, 2, _processed_at({"extracted_at": f.get("failed_at", "")}, tz), kind="datetime")
        _put(ws, row, 3, f.get("reason"))
        _put(ws, row, 4, "Yes" if still_there else "No",
             reasons=["Not processed yet: fix the file or ask the client for a new copy."] if still_there else None)
    _finish(ws)
    ws.column_dimensions["C"].width = 90


def _about_sheet(ws, client, doc_type, generated: datetime, documents: int, need_review: int, unreadable: int):
    lines = [
        ("Document extraction results", ""),
        ("Client", client.display_name),
        ("Document type", doc_type.name),
        ("Generated", generated.strftime("%Y-%m-%d %H:%M") + f" ({client.timezone})"),
        ("Documents", documents),
        ("Needing review", need_review),
        ("", ""),
        ("Important", "This workbook is rebuilt from the saved results every time documents are "
                      "processed. Any edits made here are overwritten."),
        ("Yellow cells", "Something needs a human to check it. Hover over a yellow cell to see why."),
        ("Review queue", "One row per issue, for documents that need review."),
        ("Failed", "Files that couldn't be processed at all (damaged, empty, wrong type). They are never "
                   "deleted automatically: fix them or ask the client for a new copy."),
        ("Duplicate of", "If filled in, this document is a copy of an earlier one: leave it out when adding up totals."),
    ]
    if unreadable:
        lines.append(("Skipped", f"{unreadable} saved result file(s) could not be read."))
    for row, (label, text) in enumerate(lines, start=1):
        ws.cell(row=row, column=1, value=label).font = BOLD
        if isinstance(text, str):
            _put_text(ws.cell(row=row, column=2), text)  # client name comes from config, still keep it text
        else:
            ws.cell(row=row, column=2, value=text)
    ws["A1"].font = Font(bold=True, size=14)
    ws.column_dimensions["A"].width = 18
    ws.column_dimensions["B"].width = 100


# --- 5. Building and saving -------------------------------------------------


def workbook_path(client: ClientConfig) -> Path:
    return client_output_dir(client) / f"{client.client_id}_results.xlsx"


def build_workbook(client: ClientConfig, doc_type: DocumentType, *, now: datetime | None = None) -> WorkbookSummary:
    """Rebuild the client's workbook from all saved results."""
    results, unreadable = _load_results(client, doc_type)
    need_review = sum(1 for r in results if r.get("needs_review"))
    generated = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(client.timezone))

    wb = Workbook()
    docs_ws = wb.active
    docs_ws.title = doc_type.spreadsheet.documents_sheet
    _documents_sheet(docs_ws, results, doc_type, client.timezone)
    _line_items_sheet(wb.create_sheet("Line items"), results, doc_type)
    _review_queue_sheet(wb.create_sheet("Review queue"), results, doc_type)
    _failed_sheet(wb.create_sheet("Failed"), _load_failures(client), client.timezone)
    _about_sheet(wb.create_sheet("About"), client, doc_type, generated, len(results), need_review, unreadable)

    path = workbook_path(client)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Save next to the real file (same drive), then swap it in.
    tmp = path.with_name(path.stem + ".tmp.xlsx")
    wb.save(tmp)
    try:
        os.replace(tmp, path)
    except PermissionError as exc:
        tmp.unlink(missing_ok=True)  # don't leave leftovers in output/
        raise WorkbookLockedError(
            f"Couldn't update {path.name}: it's probably open in Excel. Close it and it will update on the "
            f"next run (or run: python -m extractor.spreadsheet --client {client.client_id})."
        ) from exc
    return WorkbookSummary(path, len(results), need_review, unreadable)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rebuild a client's Excel workbook from saved results.")
    parser.add_argument("--client", required=True, help="client_id, matching configs/clients/<client_id>.yaml")
    args = parser.parse_args(argv)
    client, doc_type = load_client(args.client)
    try:
        s = build_workbook(client, doc_type)
    except WorkbookLockedError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1
    print(f"Workbook: {s.path}  ({s.documents} document(s), {s.need_review} need review)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
