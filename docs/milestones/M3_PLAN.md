# Milestone 3 plan: spreadsheet output

**Status:** revised after the first review (v2). Not built yet.

---

## 1. Background for the reviewer

**The project.** A configurable document data extraction product for a small South African AI automation agency (HandsFree Ops). A PDF or photo of a document goes in. Claude (`claude-sonnet-5`, Anthropic Python SDK) returns structured fields through a forced tool call. Uncertain or inconsistent fields are flagged for human review. One codebase serves many clients and document types, which differ only in YAML config.

**The owner** is a beginner programmer on Windows, so simple, readable code with short comments is preferred.

**Architecture rules this plan must respect:**
- **No client- or document-specific logic in Python.** Anything specific to invoices lives in `configs/document_types/*.yaml` or `configs/clients/*.yaml`.
- **All Claude calls go through `llm.py`.** All Langfuse tracing goes through `tracing.py`.
- **POPIA:** document content, file names and extracted values never reach Langfuse or any log unless the client sets `trace_content: true`. `output/` and `inbox/` are gitignored.
- **Tests run offline** with a fake Claude client.

**Current state (Milestones 1 and 2 are done).**
- Each processed document is saved as `output/<client_id>/json/<document_id>.json`. `document_id` is the first 16 hex characters of the SHA-256 of the file's bytes, so rerunning the same file overwrites its JSON.
- The saved JSON holds: `document_id`, `source_file`, `client_id`, `document_type`, `extracted_at` (UTC ISO), `model`, `needs_review`, `review_flags` (a list of `{field, reason}`), `checks` (check name → status; absent before M2), `fields` (name → `{value, confidence, note}`), `line_items` (list of row dicts) and `usage`.
- **Review-flag `field` values** take one of these forms: a field name (M1); `line_items[n]` (M1); `document` (M1); a check name, e.g. `lines_add_up` (M2); or `<row_check>[n]`, e.g. `line_maths[2]` (M2).
- The M2 check types are `sum` (`add`, `equals_any`), `rate` (`field`, `of`), `row_product` (`multiply`, `equals`), `pattern` (`field`), `date_range` (`field`) and `duplicate` (`key_sets`). The client config has a `timezone` (default `Africa/Johannesburg`).

## 2. Milestone 3 goal (from docs/MILESTONES.md)

> An Excel workbook per client in `output/<client_id>/`: sheet **Invoices** (one row per document), **Line items**, and **Review queue** (only flagged documents, with reasons). Flagged cells highlighted yellow. New runs append rows.
> **Test:** run 3 invoices; open the workbook; the tricky one is in the Review queue.

## 3. Key decision: rebuild the workbook, rather than append to it (confirmed by review)

The workbook is **rebuilt from all saved JSON results** at the end of every CLI run. The JSON files are the source of truth, and the workbook is a generated view of them.
- It survives Excel's file lock on Windows: the JSON is always saved, and the workbook catches up next time.
- Rerunning a document replaces its row (one JSON per `document_id`).
- Results from before M3 appear automatically.
- Manual edits are overwritten. That's stated on the **About** sheet; reviewer edits belong in M7 (Google Sheet).
- `docs/MILESTONES.md` is updated to say "rebuilds from saved results" instead of "appends rows".
- Only JSON files whose `document_type` matches the client's document type are included, so a future second document type doesn't break the workbook.
- **Speed:** a few thousand documents a year rebuilds in seconds. Revisit at about 20,000 per client, e.g. with one workbook per year.

## 4. Workbook design

**File:** `output/<client_id>/<client_id>_results.xlsx`. It's written to a temporary file first and then renamed into place. **Headers are always in row 1** on every data sheet, so filtering, sorting and importing into accounting software work.

**Key columns:** a configured list (`key_columns`, e.g. supplier, invoice number, date, total) that identifies each document for a person. They appear next to `Document ID` on every data sheet.

**Sheet 1: documents sheet** (named from config, e.g. "Invoices"). One row per document, sorted by processing time:
- `Document ID | File | Processed at | Needs review | Flag count | Duplicate of`
- then one column per configured top-level field (YAML order)
- then one column per configured check, containing its status. This column is blank for results from before M2.
- **Processed at** is `extracted_at` converted to the **client's timezone**, then stored without the timezone, because openpyxl can't write timezone-aware datetimes.
- **Needs review** is `Yes` / `No`.
- **Duplicate of** is the `document_id` of the first copy, when the duplicate check fired. Blank otherwise. It shows anyone summing the total column which rows to leave out.

**Sheet 2: "Line items".** `Document ID | <key columns> | Line | <each configured line-item field> | confidence`.

**Sheet 3: "Review queue".** One row **per flag**, only for flagged documents: `Document ID | File | <key columns> | Flag | Reason`.

**Sheet 4: "About".** What the workbook is, when it was generated (client-local time), which client and document type, that it's rebuilt from saved results and **edits are overwritten**, and what yellow and the cell comments mean. No totals row anywhere: it breaks sorting and imports, and Excel's status bar sums selected cells anyway.

**Cell formats:**
- `number` fields → numeric cells formatted `#,##0.00`. `date` fields → real Excel dates. `integer` fields → numeric. Text → text.
- **Wrong-type values** (e.g. a `number` field that arrived as the text `"1 234,56"`, or an unparseable date) are written as a **safe text cell** and **highlighted yellow** with a comment. They never crash the build.
- Frozen header row, auto-filter on all columns and reasonable column widths.

**Yellow highlighting and hover comments.** Each yellow cell gets an **Excel comment containing the flag reason(s)**, so the reviewer sees why without switching sheets. Where a flag lands is worked out from the YAML config, with nothing hard-coded, and depends on the **check type**:

| Flag | Highlighted |
|---|---|
| A field name (low confidence or missing) | That field's cell |
| `sum` / `rate` / `pattern` / `date_range` check | Every top-level field that check refers to (e.g. `lines_add_up` → subtotal and total) |
| `duplicate` check | **Not** the data fields (the data isn't wrong; it's a copy). The `Duplicate of` and `Needs review` cells instead |
| `line_items[n]` or `<row_check>[n]` | Row *n* of that document on the Line items sheet |
| `document` (not the expected type) | The `Needs review` cell |
| Any failed check | Also its own status cell |

## 5. Small change to M2 code: record which document is the original

`Duplicate of` needs the first document's ID as data, not buried in the reason text. `ReviewFlag` (in `validation.py`) gets an optional `duplicate_of` field. The duplicate check fills it in, and `pipeline.py` saves it in the result JSON's flag entry:
```json
{"field": "not_a_duplicate", "reason": "...", "duplicate_of": "734d5edd042a12f3"}
```
Results saved before this change don't have it, so `Duplicate of` stays blank for them until they're reprocessed.

## 6. Config (keeping invoice-specific wording out of Python)

```yaml
spreadsheet:
  documents_sheet: Invoices            # default: "Documents"
  key_columns: [supplier_name, invoice_number, invoice_date, total_amount]   # default: none
```
This is validated at load time: every name in `key_columns` must be a real top-level field, and sheet names must be valid for Excel (at most 31 characters, none of `[]:*?/\`, and not clashing with "Line items", "Review queue" or "About").

## 7. Safety

- **Formula injection:** text from documents that starts with `=`, `+`, `-` or `@` is written as an explicit string cell (`data_type = "s"`), never as a formula. A test enforces this.
- **Workbook open in Excel:** a `PermissionError` on save is caught. The CLI prints a clear "close it in Excel; it will update next time" message and doesn't crash.
- **Unreadable JSON result file:** skipped, and counted in the output. No content is printed.
- **POPIA:** the workbook is in `output/` (gitignored). Nothing about it is sent to Langfuse. The CLI prints only the path and counts.

## 8. Files that change

| File | Change |
|---|---|
| `pyproject.toml` | Add `openpyxl` |
| `src/extractor/spreadsheet.py` (**new**) | `build_workbook(client, doc_type) -> Path` plus `python -m extractor.spreadsheet --client <id>` |
| `src/extractor/config.py` | Optional `SpreadsheetSpec` on `DocumentType`, with validation |
| `src/extractor/validation.py` | Optional `duplicate_of` on `ReviewFlag`, filled in by the duplicate check |
| `src/extractor/pipeline.py` | Save `duplicate_of` in the flag entry when present |
| `configs/document_types/supplier_invoice.yaml` | The `spreadsheet:` section |
| `src/extractor/cli.py` | Rebuild the workbook once after processing; handle a locked file |
| `tests/test_milestone3.py` (**new**) | Offline tests |
| `docs/MILESTONES.md` | M3 wording: "rebuilds from saved results" |
| `CLAUDE.md` | Layout and commands |

## 9. Tests (offline)

- One row per document; reprocessing doesn't duplicate rows; results of a different `document_type` are left out.
- Numbers are numeric cells, dates are date cells and "Processed at" is client-local time with no timezone attached.
- A number field arriving as text → a text cell, yellow, no crash.
- Yellow and comments: a low-confidence field; the fields of a failed `sum` check; a flagged line-item row. For a duplicate: `Duplicate of` and `Needs review` are yellow, while the data fields aren't. Unflagged cells aren't yellow.
- `Duplicate of` holds the first document's ID.
- The Review queue has only flagged documents, one row per flag, with reasons and key columns. Line items include the key columns.
- Headers are in row 1 on every data sheet; the About sheet exists.
- A supplier name `=HYPERLINK(...)` is stored as a string, not a formula.
- Old results without `checks` or `duplicate_of` still build.
- A locked workbook → a clear message, no exception from the CLI.
- Config: an unknown field in `key_columns` → a clear error at load time.

## 10. How we'll know M3 is done

1. `pytest` passes.
2. Rerun the phone photo once, so its saved result gets the new `duplicate_of` (about US$0.015).
3. `python -m extractor.spreadsheet --client demo_client` builds the workbook (free). In Excel:
   - the Review queue shows the tricky invoice (due date), the bad-maths invoice (`lines_add_up`, `line_maths[2]`) and the photo (`not_a_duplicate`);
   - the photo's row shows `Duplicate of = 734d5edd042a12f3`;
   - yellow cells show their reasons on hover;
   - headers are in row 1.
4. Commit to GitHub.

## 11. Future notes (not built now)

- **M7 (Google Sheets):** the same formula-injection risk exists there. Write values as raw text (e.g. `valueInputOption=RAW`).
- **Linking to the original file** waits until M4 decides where originals are stored.
- **One workbook per year** if a client passes about 20,000 documents.
