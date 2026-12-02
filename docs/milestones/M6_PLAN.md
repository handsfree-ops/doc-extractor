# Milestone 6 plan: a second document type (receipts) with zero Python changes

**Status:** v2, approved with changes. **Section 0 supersedes the v1 text below wherever they differ.**

---

## 0. Changes after review (v2)

**Pre-work commit** (generic code, before M6). This gains one item, a new generic per-field option:
- **`flag_on_confidence: false`** (default `true`). The field is still extracted and scored in evals, but a non-high confidence (or "seen but not recorded") **doesn't raise a review flag**. A *required* field that's missing is still flagged. It's used for `category`, which is a suggestion, not something printed on the receipt.
- The other pre-work items are unchanged: generic eval wording; `SeenInvoices` → `SeenDocuments` with an automatic file migration; and the eval headline "X/Y fields correct" plus "A of B extraction errors flagged". Also the `CLAUDE.md` standing-rule wording, which still says "N missed errors".

**Receipt type changes (all config):**
- **Cash rounding:** `lines_add_up` tolerance **0.10** (SA cash totals are rounded down to the nearest 10c, so the difference can be up to 9c). Instruction: record a printed rounding line as a line item.
- **Tips:** a new optional field, **`tip_amount`** (number). Instruction: a tip goes in `tip_amount` (and stays a line item if it's printed in the list). The `vat_rate_matches` hint adds: "…or the total includes a tip, which carries no VAT."
- **Duplicate key sets:** `[merchant_name, receipt_number]` and **`[merchant_name, transaction_date, transaction_time, total_amount]`** (with the time, two R35 coffees on the same day aren't flagged).
- **Several receipts in one photo:** instruction → `document_matches_type: false`, and say so in the note. A new eval case.
- **Paid online invoices:** a supplier invoice **clearly marked as paid** (e.g. "PAID", a card payment confirmation) counts as a receipt for expense purposes. One that requests payment doesn't. A new eval case.
- **`category`:** kept, with `flag_on_confidence: false`. **No employee name** is ever extracted: the claimant will come from the intake channel in M7.
- `rate: 0.130435` of the total (15/115) and `max_days_old: 90` (configurable) are both confirmed.

**Eval set: 14 cases** (12 from v1 + **13: several receipts in one photo** → `document`; **14: a paid online invoice** → a valid receipt). In case 4 (the fuel slip), **no VAT line is printed**, so VAT is empty and nothing is flagged; this avoids depending on VAT-rate details for fuel that haven't been confirmed.

**Future note** (to `docs/MILESTONES.md`, not built): SA rules on what makes a slip valid for **claiming input VAT** (e.g. a supplier VAT number, and fuller tax-invoice details above a certain amount) could become checks that say "VAT on this receipt probably can't be claimed". **The thresholds must be confirmed with an accountant before building.**

---

## 1. Background for the reviewer

**The project.** A configurable document data extraction product for a small South African AI automation agency (HandsFree Ops). A PDF or photo goes in. Claude (`claude-sonnet-5`) returns structured fields (`{value, confidence, note}` per field, plus line items and `document_matches_type`). Uncertain or inconsistent fields are flagged for human review. One codebase serves many clients and document types, which differ only in YAML config.

**The owner** is a beginner programmer on Windows, so simple, readable code is preferred.

**Architecture rules:** no client- or document-specific logic in Python; all Claude calls go through `llm.py`; all Langfuse calls go through `tracing.py`; **POPIA** (no content, file names or values reach Langfuse or logs unless `trace_content: true`; `output/` and `inbox/` are gitignored); offline tests with a fake Claude.

**What exists (M1–M5, committed):**
- Document types are YAML: fields (types `string | number | integer | date`, `required`), `line_items`, `instructions`, `validation` (the generic check types `sum`, `rate`, `row_product`, `pattern`, `date_range`, `duplicate`, each with an optional `hint`) and `spreadsheet` (`documents_sheet`, `key_columns`).
- Client YAML: `document_type`, `model`, `max_tokens`, `allowed_extensions`, `max_file_mb`, `max_image_px`, `timezone`, `retention_days`, `trace_content`, `output_dir`.
- Single-file and `--folder` inbox modes; the Excel workbook; a duplicate memory; an eval command that works on any `evals/<document_type>/` set with a manifest and labels.
- **Invoice eval:** 189/189 fields correct on the 25-case synthetic set (claude-sonnet-5).

## 2. Milestone 6 goal (from docs/MILESTONES.md)

> **Add:** `configs/document_types/receipt.yaml` and a new client config that uses it. **No Python changes allowed.** If you find you need one, turn it into a config option.
> **Test:** receipts extract correctly and the invoice tests still pass. This is the proof your product is reusable.

## 3. Pre-work: generic wording, as a separate small commit *before* M6

Searching the Python code for invoice-specific wording found **no invoice logic**, only naming leftovers. Fixing them *first*, in their own commit, keeps M6 itself a clean "zero Python changes" proof:

| Leftover | Fix |
|---|---|
| The eval report says "Non-invoices rejected", and the progress line "rejected as not an invoice" | "Wrong document type rejected" / "rejected as not a <document_type>" |
| The duplicate memory is `SeenInvoices`, stored in `seen_invoices.json` | `SeenDocuments`, `seen_documents.json`. **Migration:** if the old file exists and the new one doesn't, it's renamed automatically on first use, so demo_client keeps its memory. |
| **The eval headline** (the next step agreed in the M5 review) | Report "X/Y fields correct" and, when a model made errors, "A of B extraction errors flagged", never an empty "0 missed errors" |

The offline tests are updated to match, and pytest must pass. (The invoice eval doesn't need rerunning: no prompts or YAML change.)

## 4. The receipt document type (`configs/document_types/receipt.yaml`)

**What counts as a receipt:** proof that a purchase was **paid** at the point of sale, such as a till slip, a card-machine slip or an e-receipt. **SA nuance:** many SA till slips are titled "TAX INVOICE", so the title can't be the deciding factor. A **supplier invoice asking for payment** (a due date, bank details, "amount due") is **not** a receipt. The same goes for quotes, statements and delivery notes.

**Use case:** employee expense claims and petty cash for SA small businesses.

**Fields:**

| Field | Type | Required | Notes |
|---|---|---|---|
| `merchant_name` | string | yes | The business that sold the goods |
| `merchant_vat_number` | string | no | SA: 10 digits starting with 4 |
| `receipt_number` | string | no | Slip, transaction or invoice number |
| `transaction_date` | date | yes | |
| `transaction_time` | string | no | HH:MM (helps duplicate detection) |
| `currency` | string | yes | ZAR if "R" |
| `total_amount` | number | yes | The amount paid, including VAT |
| `vat_amount` | number | no | SA slips usually show "VAT incl." |
| `payment_method` | string | no | cash / card / EFT / other. **Never** card numbers. |
| `category` | string | no | A suggested expense category from a fixed list in the instructions (fuel, meals, travel, stationery, groceries, other), for the bookkeeper |

**Line items:** `description`, `quantity` (often not shown → null), `line_total`.

**POPIA instructions:** *"Never record card numbers (even partly masked), account numbers, loyalty-card numbers or customer names."* Receipts often carry these, and none of them are needed.

**Checks (all existing generic types, no new Python):**

| Check | Type | Setting |
|---|---|---|
| `lines_add_up` | `sum` | `add: [line_items.line_total]`, `equals_any: [total_amount]`, `tolerance: 0.05` (SA cash rounding to 10c), `tolerance_per_line: 0.01` |
| `vat_rate_matches` | `rate` | `field: vat_amount`, `of: total_amount`, `rate: 0.130435` (15/115: the VAT share of a VAT-inclusive total), hint about zero-rated items |
| `vat_number_format` | `pattern` | `^4\d{9}$` |
| `currency_is_zar` | `pattern` | `^ZAR$`, hint: "foreign receipt, confirm the exchange rate" |
| `receipt_date_plausible` | `date_range` | `max_days_in_future: 0`, `max_days_old: 90` (expense claims are usually recent; configurable) |
| `not_a_duplicate` | `duplicate` | key sets `[merchant_name, receipt_number]` and `[merchant_name, transaction_date, total_amount]` (the same slip claimed twice) |

**Spreadsheet:** `documents_sheet: Receipts`, `key_columns: [merchant_name, transaction_date, total_amount, category]`.

## 5. The new client config (`configs/clients/demo_expenses.yaml`)

`client_id: demo_expenses`, `document_type: receipt`, `model: claude-sonnet-5`, `timezone: Africa/Johannesburg`, `trace_content: false`, `max_image_px: 2000`, **no retention** (the default). The same template comments as demo_client, including the SARS record-keeping warning.

## 6. The receipt eval set (`evals/receipt/`, 12 fictional cases)

A **separate generator script**, `scripts/make_receipt_eval_set.py`. Scripts are tooling, not product code, so this doesn't break the zero-Python rule. It uses the same approach as the invoice set: documents and labels from one description, plus a **self-check** that runs the real checks on every label.

| # | Case | Tests |
|---|---|---|
| 1 | Clean supermarket e-receipt (PDF) | Baseline |
| 2 | Till slip photo (narrow thermal style) | Thermal layout |
| 3 | Faded thermal slip photo | Hard-to-read print |
| 4 | Fuel slip: 45.32 L @ R23.10 | Decimal quantities |
| 5 | Restaurant bill with a service/tip line | Lines must include the tip to add up |
| 6 | Groceries with zero-rated items | Expected `vat_rate_matches` |
| 7 | Till slip titled "TAX INVOICE" | Still a receipt (SA nuance) |
| 8 | Card-machine slip only (no items) | Line checks skip; total only |
| 9 | Cash receipt with 10c rounding line | The `tolerance: 0.05` |
| 10 | Supplier **invoice** with due date and bank details | Expected `document` (not a receipt) |
| 11 | Photo of receipt 1 (a different file) | Expected `not_a_duplicate` |
| 12 | Foreign receipt (EUR, a business trip) | Expected `currency_is_zar` |

**The eval command runs unchanged:** `python -m extractor.eval --client demo_expenses` (about US$0.20).

## 7. Files that change

| File | Change |
|---|---|
| **Pre-work commit** | `eval.py`, `validation.py`, `pipeline.py`, tests: the wording, naming and headline (section 3) |
| **M6 commit (no Python):** `configs/document_types/receipt.yaml`, `configs/clients/demo_expenses.yaml` (**new**) | The receipt type and client |
| `scripts/make_receipt_eval_set.py`, `evals/receipt/…` (**new**) | The receipt eval set (tooling and data) |
| `tests/test_milestone6.py` (**new**) | Offline tests (below); tests aren't product code |
| `docs/MILESTONES.md`, `CLAUDE.md` | Docs and commands |

**If a Python change turns out to be needed during M6,** I'll stop, describe it, and turn it into a config option (per the milestone rule), rather than quietly editing code.

## 8. Tests (offline)

- `receipt.yaml` and `demo_expenses.yaml` load and validate (every field referenced by checks and key columns exists).
- **Perfect answers across the whole receipt eval set → perfect scores** (the same "labels, checks and scoring agree" test as M5).
- The self-check on every receipt label.
- The receipt workbook: a sheet called "Receipts" with the key columns.
- **All existing invoice tests still pass**, unchanged (the M6 goal).
- A POPIA spot check: with a fake Claude answer containing a card number in a note, nothing about it reaches the tracer. (The existing guard, now shown to hold for a second document type.)

## 9. How we'll know M6 is done

1. The pre-work commit: pytest passes.
2. M6: `git diff --stat` for the M6 commit shows **no changes under `src/`**.
3. pytest passes (all invoice tests unchanged, plus the new receipt tests).
4. The real receipt eval (about US$0.20): report accuracy as "X/Y fields correct on the 12-case synthetic receipt eval set (date, model)", and if there are any errors, "A of B errors flagged". Investigate every missed error.
5. A small `--folder` run with a few receipts into `inbox/demo_expenses/`, and the workbook shows a "Receipts" sheet.
6. Commit.

## 10. Questions for the reviewer

1. Is it right to do the wording and naming fixes as a separate pre-work commit, so M6 itself stays zero-Python?
2. Is the receipt definition right, especially "SA till slips titled TAX INVOICE are still receipts" and "supplier invoices asking for payment are not"?
3. Fields: is `category` (a suggested expense category) useful, or out of scope? Is anything missing for SA expense claims (e.g. a tip, the employee's name; although POPIA suggests *not* extracting names)?
4. The VAT check on receipts: is `rate: 0.130435` of the **total** (15/115) the right way to express "VAT included" with the existing `rate` check?
5. Are the duplicate key sets right for expense claims (the same slip claimed twice, possibly as a photo and a PDF)?
6. Is 90 days a sensible default for `max_days_old` on expense receipts?
