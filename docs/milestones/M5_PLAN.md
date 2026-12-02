# Milestone 5 plan: evaluation (prove the accuracy)

**Status:** v2, approved with changes. **Section 0 supersedes the v1 text below wherever they differ.**

---

## 0. Changes after review (v2)

**M4 rerun confirmed:** the null-with-note check ran before the M4 commit. The letter got only the `document` flag; the SA-format invoice's due date was calculated and flagged at medium confidence; a clean invoice got **no** flags (so the note-instruction change adds no noise); and the 3 bad files went back to `failed/` and appear on the Failed sheet.

**Two stages, each committed separately:**
- **Stage A, the baseline:** the eval set, the scorer, the shared `review_map`, reports and Langfuse scores, running **`claude-sonnet-5` only**. **No changes to `llm.py`.** Commit.
- **Stage B, the comparison:** step 0 (a capability check per model), the `forced_tool_choice` capability in `models.yaml` plus `llm.py`, then the three-model run measured against the Stage A baseline. Commit.

**The eval set grows to 25 cases.** Five SA-specific cases are added:

| # | Case | Expected behaviour | Config change needed |
|---|---|---|---|
| 21 | Credit note (negative amounts) | `document` flag: not a supplier invoice (processing it as one could mean paying a credit) | YAML `description` + instruction: credit notes, statements and quotes/pro formas are **not** supplier invoices → `document_matches_type: false` |
| 22 | Supplier statement listing several invoices | `document` flag | Same instruction |
| 23 | Quote / pro forma invoice | `document` flag (not a tax invoice) | Same instruction |
| 24 | Handwritten-style invoice (Ink Free font), photographed with a slight skew | Extraction measured normally; expected flags as labelled | none |
| 25 | USD invoice from an overseas software supplier, no SA VAT | `currency = USD`; flagged `currency_is_zar` and `vat_rate_matches` (VAT 0% ≠ 15%). The VAT checks **fail visibly** instead of passing silently. | (a) a new YAML check `currency_is_zar` (existing `pattern` type, `^ZAR$`, hint: "Foreign-currency invoice: confirm the exchange rate and VAT treatment"); (b) an instruction: "If no VAT is charged at all (e.g. a foreign supplier), set vat_amount to 0." |

These are prompt and YAML changes, so the Stage A baseline is run **after** them (they're part of the baseline).

**Case 20 (duplicate)** is a **photo rendering** of case 1, so its bytes and `document_id` are different, and it's a genuine duplicate, not a rerun. The eval processes cases **in manifest order**, so case 1 always runs before case 20.

**Cases 7 and 13 (VAT-inclusive lines; the discount column):** each label states its expected `line_maths` flags explicitly. The discount case is expected to raise `line_maths[n]` (quantity × unit price ≠ discounted line total). That's documented as a **known limitation**; no new check type for now.

**Generator self-check:** for every case, the generator runs the real M2 checks (`validation.run_checks`) on the **label values**. The check flags that fire must equal the label's expected check flags exactly, otherwise generation stops with an error. Flags that come from confidence or type (`due_date` from payment terms, `document`) are listed in the label but can't be self-checked this way.

**Scoring and reporting:**
- **Counts are always shown next to percentages** (e.g. "216/225 fields (96.0%)").
- **Reliability is counted separately:** cases where the model returned no structured answer, or the call failed, don't count as field errors.
- **The recommendation rule:** a difference of 1–3 field errors between models is treated as **a tie**; the decision then rests on missed errors, reliability and cost.
- **Headline wording, always:** *"0 missed errors on the 25-case synthetic eval set (2026-09-30, claude-sonnet-5)"*, never a general guarantee. Every report also states that synthetic documents give optimistic results.
- **Strings:** compared ignoring case, whitespace **and punctuation**.

**Langfuse:** the environment is set when the eval run's tracer is **created** (`Langfuse(environment="eval")` / `LANGFUSE_TRACING_ENVIRONMENT`, both confirmed in the installed SDK 4.15.6). Scores use `create_score(trace_id=…, name=…, value=…)` (confirmed). The trace ID is captured inside `tracing.py`.

**Process:** a standing rule added to `CLAUDE.md`: *"Any change to prompts or YAML instructions → run `python -m extractor.eval --client demo_client --models <current model>` and compare with the last committed report before committing."*

**Pilot note for clients:** the real proof for a client is an acceptance test on 20–50 of their own documents (with consent) during the pilot. The synthetic set is our internal regression net.

---

## 1. Background for the reviewer

**The project.** A configurable document data extraction product for a small South African AI automation agency (HandsFree Ops). A PDF or photo goes in. Claude returns structured fields via a forced tool call (`tool_choice: {"type": "tool"}`), each field as `{value, confidence: high|medium|low, note}`, plus `line_items` and `document_matches_type`. Uncertain or inconsistent fields are flagged for human review. One codebase serves many clients and document types, which differ only in YAML config.

**The owner** is a beginner programmer on Windows, so simple, readable code is preferred.

**Architecture rules:**
- No client- or document-specific logic in Python.
- All Claude calls go through `llm.py`. All Langfuse calls go through `tracing.py`.
- **POPIA:** no document content, file names or extracted values reach Langfuse or logs unless `trace_content: true`. `output/` and `inbox/` are gitignored.
- Offline tests with a fake Claude client.

**What exists (M1–M4, committed):**
- `pipeline.process_document(path, client, doc_type, *, anthropic_client, tracer, save=True, today=None)` → a result dict with `fields`, `line_items`, `review_flags` (`{field, reason, duplicate_of?}`), `checks` (audit trail), `needs_review` and `usage`. It saves JSON to `output/<client_id>/json/` and records duplicate fingerprints in `output/<client_id>/seen_invoices.json`. The output folder comes from `client.output_dir`.
- **Review flags** come from three places:
  - **Confidence rules (M1):** a required field is missing; the value is present but confidence isn't high; the value is null but a note is present ("seen but not recorded"); a low-confidence line item (`line_items[n]`); `document` (wrong type → the only flag).
  - **YAML checks (M2):** `sum`, `rate`, `row_product` (per-row flags like `line_maths[2]`), `pattern`, `date_range` and `duplicate`.
  - The mapping from "flag name" to "which fields it concerns" already exists in `spreadsheet.py` (`_marks_for` / `_fields_a_check_uses`), and is used for yellow cells.
- **Models:** all runs so far used **`claude-sonnet-5`** ($2/$10 per MTok). `claude-sonnet-5-5` (Claude Sonnet 5.5, also $2/$10) exists too; it was wrongly called invalid in M1. The pricing page lists no forced-`tool_choice` token count for Sonnet 5.5 (the same as Opus 5.5, where forced tool choice returns a 400), so Sonnet 5.5 probably **can't use our current forced-tool approach** without changes to `llm.py`. `claude-haiku-4-5-20251001` ($1/$5) supports forced tool choice.
- **Lesson from M4:** a prompt change made for one purpose ("never recalculate totals") silently broke another field (the due date from payment terms). Only a lucky manual run caught it. M5 should catch this kind of regression automatically.

## 2. Milestone 5 goal (from docs/MILESTONES.md)

> **Add:** `evals/supplier_invoice/` with 15–20 invoices and the correct answers (JSON). An `eval` command that reports accuracy per field, and **flag quality**: were the wrong fields flagged? were correct ones needlessly flagged? Push scores to Langfuse. Compare `claude-sonnet-5` vs `claude-haiku-4-5-20251001` on accuracy and cost.
> **Why it matters:** "97% of fields correct, every error caught by the review queue" is what wins clients. It's also your safety net when you change prompts.
> **Test:** the eval runs and prints a table.

**Proposed addition:** compare **three** models: `claude-sonnet-5` (current), `claude-sonnet-5-5` (originally intended) and `claude-haiku-4-5-20251001` (cheaper). See section 7.

## 3. The eval set: 20 fictional documents with known answers

**How it's made:** a script, `scripts/make_eval_set.py`, generates every document **and its answer file from the same source data**, so the labels are exact by construction. No real client documents are used (POPIA). The documents and labels are committed to Git; they're fictional and small.

**Layout:**
```
evals/supplier_invoice/
  manifest.yaml          # the list of cases, plus "as_of: 2026-09-30" (the fixed "today" for date checks)
  docs/case_01_clean.pdf ...
  labels/case_01_clean.json ...
```

**A label file** holds what a careful human would record from the document as printed, plus what *should* be flagged:
```json
{
  "document_matches_type": true,
  "fields": {"supplier_name": "Karoo Office Supplies (Pty) Ltd", "supplier_vat_number": "4123456789",
             "invoice_date": "2026-09-15", "due_date": "2026-10-15", "total_amount": 7998.25, "...": "..."},
  "line_items": [{"description": "...", "quantity": 4, "unit_price": 289.0, "line_total": 1156.0}],
  "expected_flags": ["lines_add_up", "line_maths[2]"],
  "notes": "Line 2 is misprinted on purpose."
}
```
`expected_flags` lists flags that are **correct to raise even when the extraction is perfect**: document errors (bad maths, a future date), a due date calculated from payment terms, a non-invoice, and duplicates.

**Planned cases** (roughly 20; each tests something specific):

| # | Case | What it tests |
|---|---|---|
| 1–3 | Clean invoices, different layouts and suppliers | The baseline |
| 4 | SA number format ("R 1 234,56") | Number parsing |
| 5 | Faded VAT number | Hard-to-read fields |
| 6 | Due date as "30 days" | Payment terms → calculated date, expected `due_date` flag (the M4 regression) |
| 7 | Line totals printed incl. VAT | `equals_any` on the total |
| 8 | Wrong line total (bad maths) | Expected `lines_add_up` + `line_maths[n]` |
| 9 | Total ≠ subtotal + VAT | Expected `total_adds_up` |
| 10 | Mixed zero-rated items (VAT < 15%) | Expected `vat_rate_matches` |
| 11 | No VAT number (small supplier) | An absent optional field must **not** be flagged |
| 12 | 12+ line items, per-line rounding | Tolerance; long tables |
| 13 | Line discount column | `line_maths` with a discount |
| 14 | Invoice dated in the future | Expected `invoice_date_plausible` |
| 15 | Photo: slight rotation + shadow | Real-world photo quality |
| 16 | Photo: low resolution + blur | Degraded input: extraction may fail, but **must be flagged** |
| 17 | Photo: sideways (EXIF) with GPS | Orientation fix |
| 18 | Two-page invoice | Multi-page PDFs |
| 19 | Not an invoice (letter) | Expected `document` only |
| 20 | A second copy of case 1 (different file) | Expected `not_a_duplicate` |

**Honest limitation:** synthetic documents are cleaner and more uniform than real ones. The scores will be optimistic. Real, anonymised documents (with client consent) should be added later, and M7's reviewer corrections are planned to become new eval cases.

## 4. Scoring

**Field correctness,** decided generically by field **type** (from the YAML):

| Type | Correct when |
|---|---|
| `number` / `integer` | Within 0.01 of the label (both null counts as correct) |
| `date` | The same ISO date |
| `string` | Equal after normalising case and whitespace. **Question for the reviewer:** should punctuation be ignored too (e.g. "Pty Ltd" vs "(Pty) Ltd")? |

**Line items:** row count, plus each row's number fields compared **by position**. This is reported separately from the top-level fields.

**Flag quality,** per field, per document. A field is "flagged" if any review flag concerns it. The flag → field mapping is **moved out of `spreadsheet.py` into a shared function**, so the workbook and the eval use exactly the same logic.

| | Flagged | Not flagged |
|---|---|---|
| **Extracted correctly** | Needless review (costs a person's time), unless it was in `expected_flags` | ✓ Good |
| **Extracted wrongly** | ✓ **Caught**: the review queue did its job | ✗ **MISSED: the dangerous case** |

**Headline numbers per model:**
1. **Field accuracy:** % of fields correct, overall and per field.
2. **Missed errors:** wrong values that weren't flagged. **The target is 0.** This backs up the sales claim "every error caught by the review queue".
3. **Needless flags:** correct values flagged without being expected (the review workload).
4. **Expected flags raised:** % of `expected_flags` that fired.
5. **Documents:** needs-review agreement (expected vs actual).
6. **Cost per document** and average latency.

## 5. The eval command

```
python -m extractor.eval --client demo_client --models claude-sonnet-5,claude-sonnet-5-5,claude-haiku-4-5-20251001
```
- For each model, a **copy of the client config with the model swapped** (`client.model_copy(update={"model": ...})`) runs every case through the **real** `process_document`, so exactly the production path is measured.
- **Isolation:** each run uses a fresh output folder, `evals/runs/<run_id>/<model>/` (gitignored), via `client.output_dir`. So eval results never mix into the client's real output, workbook or duplicate memory, and case 20's duplicate is detected against case 1 inside the eval run only. `today` is the manifest's `as_of` date, so the date checks give the same answers next year.
- **Prints a table:** per-field accuracy per model, the headline numbers, and every **missed error** listed by case and field, so they can be investigated.
- **Saves a report,** `evals/reports/<run_id>.json` plus `.md`. Committed to Git, so accuracy can be compared over time (all the data is fictional).
- `--cases 1,6,8` runs a subset, which is cheap when iterating on one problem.
- **Cost:** about 20 docs × (1.6 + 1.6 + 0.8) US cents ≈ **US$0.80 for a full three-model run**. `--models claude-sonnet-5` alone costs about US$0.30.

## 6. Langfuse

- Eval traces use the Langfuse **environment `eval`** and the tags `eval`, `eval_run:<run_id>` and `model:<id>`, so they can be filtered separately from client traffic. The client's own tags stay as they are.
- **Scores** are attached to each eval document's trace through `tracing.py`: `field_accuracy` (0–1), `missed_errors` (count), `needless_flags` (count), plus the run summary. (The exact Langfuse 4.x API, e.g. `create_score` vs `span.score`, will be checked against the installed SDK when building.)
- Content stays out of Langfuse even for eval runs (`trace_content: false`). The data is fictional, but keeping one rule everywhere is simpler and safer.

## 7. Supporting Sonnet 5.5 (a change to `llm.py`)

Forced tool choice probably returns a 400 on Sonnet 5.5. Proposal: a **per-model capability in `configs/models.yaml`**, not an `if model == ...` in the code:
```yaml
claude-sonnet-5-5:
  input: 2.00
  output: 10.00
  forced_tool_choice: false   # use tool_choice "auto" + strict tool schema + an instruction to call the tool
```
`llm.py` reads this. When it's false, it uses `tool_choice: {"type": "auto"}`, `strict: true` on the tool and a clear instruction, and it treats "no tool call in the reply" as an `ExtractionError`, as it does today.
- **Step 0 when building:** one tiny API call per model (less than 1 US cent) to confirm the actual behaviour before relying on it.
- `strict: true` may need small schema adjustments (e.g. `additionalProperties: false`, and every property listed as required).
- If Sonnet 5.5 wins on accuracy, switching `demo_client` to it becomes a one-line config change, backed by numbers.

**Alternative:** use structured outputs (`output_config.format`) for every model instead of tool calls. That's cleaner long-term, but it changes the production path for the current model too, so it's riskier to do inside M5. The eval would make that switch measurable later.

## 8. Files that change

| File | Change |
|---|---|
| `scripts/make_eval_set.py` (**new**) | Generates the 20 documents and labels (reusing `make_invoice`; Pillow for photo degradations) |
| `evals/supplier_invoice/…` (**new**, committed) | Documents, labels and the manifest |
| `src/extractor/eval.py` (**new**) | Runs the cases, scores them, prints the table, writes reports, sends scores |
| `src/extractor/review_map.py` (**new**) | The shared "which fields does this flag concern" logic, moved from `spreadsheet.py` |
| `src/extractor/spreadsheet.py` | Uses `review_map` (no behaviour change; the M3 tests guard it) |
| `src/extractor/tracing.py` | Environment and tags for eval runs; `score()` |
| `src/extractor/llm.py`, `config.py`, `configs/models.yaml` | The `forced_tool_choice` capability (section 7) |
| `.gitignore` | `evals/runs/` |
| `tests/test_milestone5.py` (**new**) | Offline tests |
| `CLAUDE.md`, `docs/MILESTONES.md` | Commands; the three-model comparison |

## 9. Tests (offline, fake Claude)

- **Scoring:** numbers within 0.01; dates; string normalisation; null vs null; line items by position.
- **The 2×2 flag table:** a wrong-and-unflagged field counts as **missed**; a correct-and-flagged field counts as **needless**, unless it's expected.
- **The shared flag → field mapping** gives the same result as before (the M3 workbook tests still pass).
- **An eval run with a fake Claude** that answers perfectly except for one planted error in one case → exactly that error is reported, and the report files are written.
- **Isolation:** after an eval run, the client's real `output/` folder is untouched.
- A fixed `as_of` date is used for the date checks.
- **`forced_tool_choice: false`** sends `tool_choice: auto` + `strict`, and a reply without a tool call → `ExtractionError`.
- The **generator** creates the documents and labels, and every label passes a self-check (e.g. the labelled numbers add up where the case says they should).

## 10. How we'll know M5 is done

1. `pytest` passes.
2. `make_eval_set.py` creates the set; the documents look right (spot-checked).
3. **Step 0:** a capability check per model (less than 1 US cent).
4. A full eval run on 3 models (about US$0.80) prints the table and writes the report. Scores are visible in Langfuse under the `eval` environment.
5. **Missed errors are investigated.** Each one is either fixed (via a prompt or check change in YAML, then re-evaluated) or documented as a known limitation.
6. A written recommendation: which model for `demo_client`, with numbers.
7. Commit (including the report).

## 11. Questions for the reviewer

1. Is a synthetic eval set acceptable for now, given its optimism bias, with real anonymised cases added later?
2. Is the 2×2 flag-quality scoring right, with `expected_flags` for document-level errors? Is "missed errors = 0" the right headline target?
3. String comparison: should punctuation be ignored when comparing (e.g. supplier names)?
4. Sonnet 5.5: a `forced_tool_choice` capability in `models.yaml` (section 7), or switch everything to structured outputs now?
5. Langfuse: are scores on traces plus environment `eval` enough, or should this use Langfuse Datasets/Experiments?
6. Should eval reports (fictional data only) be committed to Git to track accuracy over time?
7. Anything missing from the 20 cases that SA small businesses commonly send (e.g. credit notes, statements, handwritten invoices, multi-currency)?
