# Milestone 4: as-built review (inbox folder processing)

**Status:** v2. Reviewed; all review changes made (section 0). 78 offline tests pass. **Not yet committed.** Sections 1–9 below are the original v1 as-built description, kept for the record. Where they differ from section 0, section 0 wins.

---

## 0. Changes made after the review (v2)

**Must-fix items (all done):**
1. **Retention never deletes `failed/`.** It now applies to `processed/` only. There's a **new "Failed" sheet** in the workbook (File, Failed at in local time, Reason, "Still in failed/ folder" Yes/No). To feed it, folder mode writes a small record per failed file to `output/<client>/failed/<timestamp>_<name>.json`, because the workbook is built from `output/`, which doesn't know where the inbox is. "Failed" is now a reserved sheet name.
2. **Record-keeping warning** added next to `retention_days` in `demo_client.yaml` (the config template), in `config.py` and in `docs/MILESTONES.md` (M4). `demo_client` stays at 30 days.
3. **Non-invoice noise:** when `document_matches_type` is false, only the `document` flag is raised. There are no missing-field flags, every check shows `skipped: not a <type>`, and no duplicate fingerprint is recorded.
4. **Langfuse exception leak:** in `tracing.py` only, both context managers catch exceptions inside the span, call `update(level="ERROR", status_message=<class name>)` and re-raise **after** the span has closed, so no exception message or stack trace passes through OpenTelemetry. (The installed `langfuse` 4.15.6 `update()` accepts `level` and `status_message`.) There's a test with a fake Langfuse that records anything passing through: the fake supplier name never reaches it, and only `ExtractionError` does.
5. **Prices and model ID, checked live on 2026-09-30:**
   - The pricing page lists **Claude Sonnet 5 at $2 / $10 per MTok** (a footnote says the launch price became the standard price; the planned rise to $3/$15 on 1 Sept 2026 was cancelled) and Claude Sonnet 5.5 also at $2 / $10. `models.yaml` was correct for the configured model; `claude-sonnet-5-5` was added.
   - **`client.models.list()` output**, using the project's key: `claude-sonnet-5-5` (Claude Sonnet 5.5), `claude-opus-5-5`, `claude-fable-5-1`, `claude-opus-5`, **`claude-sonnet-5`** (Claude Sonnet 5), `claude-fable-5`, `claude-opus-4-8`, `claude-opus-4-7`, `claude-sonnet-4-6`, `claude-opus-4-6`, `claude-opus-4-5-20251101`, `claude-haiku-4-5-20251001`, `claude-sonnet-4-5-20250929`.
   - **Correction:** in M1, Claude Code stated that `claude-sonnet-5-5` "was never a valid model ID" and switched the config to `claude-sonnet-5`. **That was wrong**, because its model information was out of date. `claude-sonnet-5` is valid and is what all runs so far have used. Switching to Sonnet 5.5 isn't a one-line change, though: the pricing page lists no token count for forced `tool_choice` (`any`/`tool`) on Sonnet 5.5, the same as Opus 5.5, where forced tool choice returns a 400. `llm.py` relies on forced tool choice. **Proposal:** compare Sonnet 5 and Sonnet 5.5 in M5's evaluation, and migrate `llm.py` (e.g. `tool_choice: auto` + `strict: true`, or structured outputs) only if 5.5 is better.

**Improvements (done):**
6. **Null-with-note rule (generic):** a field with a null value but a note is flagged (*"Something was seen but not recorded: <note>"*). **Adjustment:** the old schema told Claude to write notes like "not on document" for missing fields, which would have flagged every absent optional field. The note description and system prompt now say: *field not on the document → empty note; saw something related but couldn't record it → explain in the note.* **This prompt change needs a small real rerun to confirm** (planned: the letter, the SA-format invoice and the 3 failed files).
7. **`--debug`:** unexpected exceptions re-raise with the full stack trace. Without it, the summary note shows the exception **class and file:line in our code**, never the message.

**Future notes (not done):**
- **M7:** a lock file in the client's inbox to prevent concurrent runs (the duplicate store's JSON isn't safe for concurrent writers); `pillow-heif` for iPhone HEIC photos arriving by email or WhatsApp.
- Optional, low priority: keep PNG screenshots as PNG (still re-saved without metadata).

---

## 1. Background for the reviewer

**The project.** A configurable document data extraction product for a small South African AI automation agency (HandsFree Ops). A PDF or photo goes in. Claude (`claude-sonnet-5`, Anthropic Python SDK 1.x, forced tool use) returns structured fields. Uncertain or inconsistent fields are flagged for human review. One codebase serves many clients and document types, which differ only in YAML config.

**The owner** is a beginner programmer on Windows, so simple, readable code is preferred.

**Architecture rules:**
- No client- or document-specific logic in Python; that goes in YAML.
- All Claude calls go through `llm.py`. All Langfuse tracing goes through `tracing.py`.
- **POPIA:** document content, file names and extracted values never reach Langfuse or logs unless `trace_content: true`. `output/` and `inbox/` are gitignored.
- Offline tests with a fake Claude client.

**Already done:**
- **M1:** extraction with confidence levels and Langfuse traces (metadata only).
- **M2:** YAML-driven validation checks (sum, rate, row_product, pattern, date_range, duplicate), an audit trail, and a duplicate memory (hashed fingerprints in `output/<client>/seen_invoices.json`).
- **M3:** an Excel workbook rebuilt from the saved JSON results after each run (Invoices / Line items / Review queue / About sheets, yellow cells with hover reasons, formula-injection safe).

## 2. Milestone 4 goal (from docs/MILESTONES.md)

> `--folder inbox/demo_client` processes every file; moves each to `processed/` or `failed/`; shrinks huge phone photos before sending; prints a run summary (count, flagged, cost estimate). Add a retention setting that deletes originals after N days.
> **Test:** drop 10 files (a mix of PDFs, photos, one non-invoice, one corrupt file) → nothing crashes; the non-invoice is flagged, the corrupt one lands in `failed/`.

## 3. What was built

### 3.1 Folder mode (`src/extractor/batch.py`, new)
`python -m extractor.cli --folder inbox/demo_client --client demo_client`
- Processes every file **directly inside** the folder, sorted by name. Sub-folders, hidden files (`.`), Office lock files (`~$`), `desktop.ini`, `Thumbs.db` and `.DS_Store` are ignored.
- **Afterwards, each file is moved:**
  - extracted (including flagged documents and non-invoices) → `inbox/<client>/processed/`
  - a problem with the file itself → `inbox/<client>/failed/`, plus `<name>.error.txt` (a timestamp and the reason)
  - not the file's fault → **left in the inbox** to be retried next run
- **Name clashes:** if `processed/a.pdf` already exists, the new file becomes `a_2.pdf`, `a_3.pdf` and so on. Nothing is ever overwritten.
- After moving, the file's modification time is set to the processing time (`os.utime`), so retention counts from processing, not from when the scan was created.
- The workbook (M3) is rebuilt once at the end of the run, as in single-file mode.
- Single-file mode (`cli.py file1.pdf file2.jpg`) still works and never moves files. You give either files or `--folder`, not both.

### 3.2 Three kinds of error (`src/extractor/llm.py`)
Anthropic SDK exceptions are translated in `llm.py`, since all Claude calls live there:

| Kind | Raised as | Anthropic errors | Batch behaviour |
|---|---|---|---|
| The file's fault | `ExtractionError` (existing) | `BadRequestError` (e.g. "The PDF specified was not valid"), HTTP 413 | → `failed/` with a note |
| Temporary | `TemporaryAPIError` (new) | `APIConnectionError`/timeouts, `RateLimitError`, other `APIStatusError` (5xx, 529 overloaded) | Left in the inbox. **3 in a row stop the batch**; the rest stay in the inbox. |
| Stop everything | `FatalAPIError` (new) | `AuthenticationError`, `PermissionDeniedError`, `NotFoundError` (e.g. a wrong model ID), and `BadRequestError` whose message contains **"credit balance"** | Batch stops immediately; this file and the rest stay in the inbox |

- Pre-API file problems from `files.py` (`InputFileError`: empty, too big, unsupported extension, not a real PDF, unreadable image) also go to `failed/`, **without a Claude call**.
- Any **other unexpected exception** (a bug) leaves that file in the inbox, adds a note to the summary and **continues with the next file**, so one bad file can't sink the batch.
- The SDK already retries transient errors (`max_retries=3`) before any of this happens.
- **Known fragility:** "credit ran out" arrives as a 400 `BadRequestError`, the same type as a bad file. The only way to tell them apart is matching "credit balance" in the message. If Anthropic changes that wording, a credit problem would send files to `failed/` instead of stopping. They wouldn't be lost, just misfiled. A test pins the current behaviour.

### 3.3 Photo cleaning (`src/extractor/files.py`)
Every image (not PDFs) is opened with Pillow, then:
1. turned upright using the EXIF orientation tag (`ImageOps.exif_transpose`)
2. shrunk so the longest side is at most `max_image_px` (client config, **default 2000**, allowed range 500–8000; `thumbnail()` never enlarges)
3. converted to RGB and **re-saved as JPEG (quality 90) without EXIF**, which removes GPS location, camera details and other hidden data before anything is sent to Anthropic.

The media type sent is therefore always `image/jpeg`. **`document_id` is still the SHA-256 of the original file bytes**, so duplicate detection and reruns behave as before. A damaged image raises `InputFileError` → `failed/`.

**PDFs:** a cheap check that the bytes start with `%PDF-`. That catches renamed or garbage files with no API call. Damaged PDFs that pass this check are rejected by the API (400) → `failed/`.

### 3.4 Run summary and cost estimate
After a folder run, the summary shows: processed (and how many need review), failed, left for retry, total input and output tokens, **estimated cost in US$**, the number of files deleted by retention, any notes, and why the batch stopped early (if it did). Prices per model live in a new `configs/models.yaml` (US$ per million tokens: `claude-sonnet-5` 2.00/10.00, `claude-haiku-4-5-20251001` 1.00/5.00). A model that isn't listed shows "cost unknown". The exit code is 1 only if the batch stopped early; failed files are an expected outcome.

### 3.5 Retention (POPIA data minimisation)
- The client config gets `retention_days`. **Default: none, which means never delete.** This was an explicit decision by the owner: opt-in per client. `demo_client` sets 30.
- At the end of every folder run, files in `processed/` **and** `failed/` whose modification time is older than `retention_days` are deleted. **The inbox itself and the extracted results (JSON, workbook, duplicate memory) are never touched.**
- Only counts are printed, never file names. A file that can't be deleted (e.g. it's open) is skipped and tried again next run.

### 3.6 Test inbox generator (`scripts/make_test_inbox.py`, new)
It creates fictional files in `inbox/<client>/`, skipping any that already exist: 3 copies of the existing samples, a new invoice PDF, a 4032×3024 "phone photo" stored **sideways with fake GPS EXIF**, a letter (not an invoice), a PDF cut off at a third of its size, an empty PDF and a `.docx`. With the owner's own M1 phone photo, that makes 10. (`make_sample_invoice.make_invoice` got an `out_dir` parameter so it could be reused.)

### 3.7 A prompt fix found during the real run (config only)
M2 added to the YAML instructions: *"Copy every number exactly as printed… Never correct or recalculate totals."* In the M4 run, Claude also stopped calculating a due date from payment terms ("30 days"). It returned `null` with a note, and because `due_date` is optional, **nothing was flagged**, so the due date was silently lost. The fix is one line in `supplier_invoice.yaml`:
> *"Exception: if the due date is given as payment terms (e.g. '30 days'), calculate due_date from the invoice date, set its confidence to 'medium' and say so in the note. This is the one allowed calculation."*

A rerun confirmed it: `due_date 2026-10-03 [medium]`, flagged for review.

## 4. Files changed

| File | Change |
|---|---|
| `src/extractor/batch.py` (**new**) | Folder mode, moving, error handling, retention, cost estimate |
| `src/extractor/llm.py` | `TemporaryAPIError`, `FatalAPIError`, `_classify()`; the API call is wrapped |
| `src/extractor/files.py` | `clean_image()`; `%PDF-` check; `load_document(..., max_image_px)` |
| `src/extractor/pipeline.py` | Passes `client.max_image_px` to `load_document` |
| `src/extractor/cli.py` | `--folder`, live progress, run summary; single-file mode also handles the new error types |
| `src/extractor/config.py` | `max_image_px`, `retention_days` on the client config; `ModelPrice` plus `load_model_prices()` |
| `configs/models.yaml` (**new**) | Prices |
| `configs/clients/demo_client.yaml` | `max_image_px: 2000`, `retention_days: 30` |
| `configs/document_types/supplier_invoice.yaml` | The due-date exception line (3.7) |
| `pyproject.toml` | `pillow>=10.1` becomes a runtime dependency |
| `scripts/make_test_inbox.py` (**new**), `scripts/make_sample_invoice.py` | Test inbox; `out_dir` parameter |
| `tests/test_milestone4.py` (**new**) | 25 tests |
| `CLAUDE.md` | Layout and commands |

## 5. Tests (72 in total, all passing; 25 new, all offline)

- **Photos:** large → shrunk to 2000 px; small → not enlarged; EXIF orientation 6 → upright; GPS and camera EXIF removed (checked by reading the cleaned bytes back); damaged JPEG → `InputFileError`; `document_id` = hash of the original bytes; the cleaned image is sent as `image/jpeg`.
- **PDF check:** a zip renamed to `.pdf` → `InputFileError`.
- **Error sorting,** using **real SDK exception objects** (built with `httpx2` responses): 400 "Could not process PDF" → `ExtractionError`; 400 "credit balance is too low" → `FatalAPIError`; 401 → `FatalAPIError`; 429, 500 and a connection error → `TemporaryAPIError`.
- **Mixed inbox:** a good invoice, an empty PDF, a `.docx`, a PDF the fake Claude rejects with a 400, a non-invoice and a `desktop.ini` → correct folders and notes; the non-invoice is flagged; `desktop.ini` is left alone; the empty file and `.docx` cause **no** Claude call; token totals are right.
- A temporary error leaves the file in the inbox and continues; 3 in a row stop the batch (the remaining files aren't attempted).
- No credit → stops, the file isn't moved to `failed/`, and the remaining files stay.
- An unexpected exception in one file → that file stays, the next one is processed, and there's a note.
- Name clash → `a_2.pdf`; the original isn't overwritten.
- **Retention:** deletes only old files in `processed/` and `failed/`; keeps recent ones; never touches the inbox, even an old file waiting there; `None` deletes nothing; a 400-day-old scan processed today isn't deleted (the mtime is reset on move).
- Cost estimate maths; an unknown model → `None`. CLI: neither files nor `--folder`, or both → error.

## 6. Real run (the milestone test), 10 files, ~US$0.11

| File | Result |
|---|---|
| `invoice_01_clean.pdf` (byte copy of the M1 sample) | processed, no flags. It's the same `document_id`, so it's treated as a **rerun, not a duplicate** |
| `invoice_02_sa_format.pdf` | processed; the due-date issue in 3.7 was found here, then fixed |
| `invoice_03_bad_maths.pdf` | processed, flagged `lines_add_up` and `line_maths[2]` |
| `invoice_04_new_supplier.pdf` | processed, no flags |
| `invoice_05_phone_photo.jpg` (sideways, 4032×3024, GPS) | processed, all fields correct, high confidence; 6,761 input tokens |
| `invoice_photo.jpeg` (M1 photo) | processed, flagged `not_a_duplicate` (duplicate of the M1 PDF) |
| `letter_06_not_an_invoice.pdf` | processed, flagged `document` plus 6 × "required field missing" |
| `invoice_07_damaged.pdf` | **failed/**: the API returned 400 "The PDF specified was not valid" |
| `invoice_08_empty.pdf` | **failed/**, no API call |
| `notes_09.docx` | **failed/**, no API call |

The summary showed 7 processed (3 needing review), 3 failed, 0 left for retry, 34,588 in / 4,230 out tokens, ~US$0.111. The workbook rebuilt with 7 documents. The inbox was left empty, and `failed/` contains the 3 files plus their notes.

## 7. Decisions made without a prior review (please check)

1. **Every image is re-encoded as JPEG**, even small PNG screenshots, so that metadata is always stripped. Is JPEG quality 90 fine for documents, or should PNG screenshots stay PNG?
2. **"Credit ran out" is detected by message text** (see 3.2).
3. **The threshold of 3 consecutive temporary errors** to stop a batch.
4. **Unexpected exceptions are caught per file** and the batch carries on. This avoids a crash, but could hide a bug. It's reported in the summary and printed.
5. **Retention uses the file modification time**, reset when a file is moved. A person who later copies or touches a file in `processed/` would restart its clock.
6. **`failed/` files are deleted by retention too** (the owner chose this), so a failed file nobody looks at within 30 days is gone. The error note goes with it, since it's in the same folder.

## 8. Known issues and possible follow-ups (not done)

- **A non-invoice creates noisy flags:** the letter produced 7 Review-queue rows ("not an invoice" + 6 × "required field missing"). Proposal: when `document_matches_type` is false, raise only the `document` flag and skip the missing-field flags and checks.
- **Langfuse and exceptions:** when the Claude call raises inside a traced span, Langfuse/OpenTelemetry may record the exception message on the trace. Today those messages contain no document content (e.g. "The PDF specified was not valid", or our own messages without values), and file-level errors (`InputFileError`, which *does* contain the file path) are raised **before** a trace starts. A future error message that includes a file name or value could leak into Langfuse, though. Should there be a guard or test?
- **Two runs at the same time** on the same inbox (e.g. a scheduled run plus a manual one) aren't protected against: files could be processed twice, and the duplicate memory's JSON file isn't safe for concurrent writers. Out of scope until M7, when runs become automated.
- The "File" column in the workbook shows the file name from the **latest** run of a document.

## 9. Questions for the reviewer

1. Is the three-way split of errors (file problem / temporary / stop) right, and is anything misclassified?
2. Are the photo-cleaning choices sound (JPEG q90, 2000 px, always re-encode)?
3. Is retention safe enough as implemented (opt-in, mtime-based, `processed/` + `failed/`)?
4. Should the non-invoice flag noise (section 8) be fixed now, before committing M4, or in M5?
5. Is the Langfuse exception concern (section 8) real, and if so, what's the simplest safe fix?
6. Anything else you'd change before M4 is committed?
