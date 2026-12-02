# Milestone 2 plan: validation rules

**Status:** revised after the first review (v2). Not built yet.

---

## 1. Background for the reviewer

**The project.** A configurable document data extraction product for a small South African AI automation agency (HandsFree Ops). A PDF or photo of a document goes in. Claude (model `claude-sonnet-5`, Anthropic Python SDK) returns structured fields through a forced tool call. Any field that is uncertain is flagged for human review. One codebase serves many clients and document types, which differ only in YAML config.

**The owner** is a beginner programmer, so simple, readable code with short comments is preferred over clever code.

**Architecture rules this plan must respect:**
- **No client- or document-specific logic in Python.** Fields, prompts and rules live in `configs/document_types/*.yaml` and `configs/clients/*.yaml`.
- **All Claude API calls go through `src/extractor/llm.py`.** All Langfuse tracing goes through `src/extractor/tracing.py`.
- **POPIA.** Unless a client config sets `trace_content: true`, document content, file names and extracted values never reach Langfuse or any log. `output/` and `inbox/` are gitignored.
- **Tests run offline** with a fake Claude client.

**Current state (Milestone 1 is done).**
- The pipeline is: load file → Claude call (forced tool use, JSON schema built from YAML) → review flags → save JSON to `output/<client_id>/json/<document_id>.json`.
- Each field comes back as `{"value", "confidence": high|medium|low, "note"}`. Line items come back as rows with `description`, `quantity`, `unit_price`, `line_total` and `confidence`.
- `document_id` is the first 16 hex characters of the SHA-256 of the file's bytes.
- The M1 review flags are: a required field is missing; a confidence is not "high"; or the document doesn't match the type.
- Langfuse receives only: document_id, media type, size, tokens, `needs_review`, `flag_count` and `flagged_fields` (names only).
- The model ID is `claude-sonnet-5`. The original `claude-sonnet-5-5` in the config wasn't a valid model ID and was corrected in Milestone 1.

## 2. Milestone 2 goal (from docs/MILESTONES.md)

Checks declared in YAML: line items add up to the subtotal; subtotal + VAT = total; VAT = rate × subtotal; the VAT number matches a pattern; the invoice date is plausible; no duplicates. Each failure becomes a review flag with a plain-English reason.

**Test:** an invoice whose lines don't add up must be flagged, even when Claude is "confident".

## 3. Approach

After Claude answers, the pipeline runs the checks declared in YAML. Python implements only **generic check types**. Fields, rates and patterns come from config.

```yaml
validation:
  - name: lines_add_up
    check: sum
    add: [line_items.line_total]
    equals_any: [subtotal_excl_vat, total_amount]   # lines may be shown excl. or incl. VAT
    tolerance: 0.02
    tolerance_per_line: 0.01                        # allowance for per-line rounding
  - name: total_adds_up
    check: sum
    add: [subtotal_excl_vat, vat_amount]
    equals_any: [total_amount]
    tolerance: 0.02
  - name: vat_rate_matches
    check: rate
    field: vat_amount
    of: subtotal_excl_vat
    rate: 0.15
    tolerance: 0.02
    tolerance_per_line: 0.01
  - name: line_maths
    check: row_product
    multiply: [quantity, unit_price]
    equals: line_total
    tolerance: 0.02
  - name: vat_number_format
    check: pattern
    field: supplier_vat_number
    pattern: '^4\d{9}$'
  - name: invoice_date_plausible
    check: date_range
    field: invoice_date
    max_days_in_future: 0
    max_days_old: 365
  - name: not_a_duplicate
    check: duplicate
    key_sets:                                       # any matching set flags the document
      - [supplier_name, invoice_number]
      - [invoice_number, total_amount]              # catches supplier-name spelling differences
```

**The six generic check types:**

| `check` | Meaning |
|---|---|
| `sum` | The sum of the `add` values matches **any** field in `equals_any`, within the tolerance. `line_items.<field>` means "sum that field over all line items". |
| `rate` | `field` ≈ `rate` × `of`, within the tolerance |
| `row_product` | For each line item, the product of the `multiply` fields ≈ `equals`. One flag per failing row, e.g. `line_maths[2]`. |
| `pattern` | `field` matches the regex |
| `date_range` | `field` is no more than `max_days_in_future` days after today, and no more than `max_days_old` days before it. "Today" is taken in the client's timezone. |
| `duplicate` | Any `key_sets` combination was already seen for this client in a different file |

**Money handling:** all money comparisons round to cents first (`round(x, 2)`) to avoid floating-point surprises.

**Tolerance:** the effective tolerance is `max(tolerance, tolerance_per_line × number_of_line_items)`. This allows for suppliers that round VAT or amounts per line, so long invoices don't get false flags. `tolerance_per_line` is optional and defaults to 0.

**Skipping (never a false flag from missing data):** a check is skipped, and its status recorded, when any value it needs is null or missing. For line-item checks, that also covers an **empty line-items list** and **any row with a null value in the summed field**. Missing required fields are already flagged by the M1 rules.

**Audit trail:** every check's outcome is saved in the output JSON, so a reviewer can see what was verified, not only what failed:
```json
"checks": {
  "lines_add_up": "passed",
  "vat_rate_matches": "skipped: vat_amount missing",
  "line_maths": "failed",
  ...
}
```
This lives only in the local output JSON. The trace is unchanged: names only, no amounts.

**Reason wording:** reasons are plain English, say what was expected and what was found, and **point to the original**, because a failure may be a misread *or* a real error on the invoice. For example:
- `lines_add_up`: *"Line items add up to 6955.00, which matches neither subtotal_excl_vat (6900.00) nor total_amount (7935.00). This may be a misread or an error on the invoice itself. Check the original."*
- `vat_rate_matches`: *"VAT is 9.8% of the subtotal; expected 15%. The invoice may include zero-rated items, the supplier may not be VAT-registered, or a value was misread. Check the original."*
- `line_maths[2]`: *"Quantity × unit price = 2300.00 but the line total is 2200.00. This could be a discount, a misread or an error on the invoice. Check the original."*

**Stopping Claude from "fixing" errors:** add this line to the YAML `instructions`: *"Copy every number exactly as printed, even if the arithmetic on the document is wrong. Never correct or recalculate totals."*

## 4. Timezone

A new client config option, `timezone: Africa/Johannesburg` (the default). The `date_range` check uses today's date in that timezone, not the machine's clock. That matters once the system runs on a server set to UTC.

**Windows note:** Python's `zoneinfo` on Windows has no built-in timezone database, so the `tzdata` package must be added to the dependencies in `pyproject.toml`. Without it, `ZoneInfo("Africa/Johannesburg")` fails on the owner's laptop.

## 5. Duplicate check design

- **Storage:** `output/<client_id>/seen_invoices.json` (gitignored). It maps each fingerprint to `{first_document_id, first_seen_date}`.
- **Fingerprint:** the SHA-256 of the key-set name plus the normalised values. Text is lowercased, and spaces and punctuation are removed, so "INV-2026/0147" matches "INV 2026 0147" and letter case doesn't matter. Amounts are normalised to two decimals.
- **Honesty note, to go in the code comment:** hashing low-variety values like invoice numbers is data minimisation, not real protection. The output JSON with the full values sits in the same folder anyway.
- **Rerunning the same file** (same `document_id`) isn't a duplicate. **A different file with any matching key set** is.
- The fingerprints are recorded only after the result is saved successfully, and only for key sets whose values are all present.
- **Safe writes:** write to a temporary file, then rename it over the original (`os.replace`), so a crash can't leave a half-written file. A code comment will note that this should move to SQLite if M4/M7 introduce concurrent processing.
- **Backfill:** a one-off script, `scripts/backfill_seen_invoices.py --client <id>`, reads the existing `output/<client_id>/json/*.json` files, oldest first by `extracted_at`, and records their fingerprints. This lets documents processed before M2 (e.g. the M1 runs) take part in duplicate detection.

## 6. Files that change

| File | Change |
|---|---|
| `configs/document_types/supplier_invoice.yaml` | The `validation:` section and the "copy numbers exactly" instruction |
| `configs/clients/demo_client.yaml` | `timezone: Africa/Johannesburg` |
| `src/extractor/config.py` | Pydantic models for the six check types; `timezone` on the client config. At load time, every field a check names must exist, and regexes and timezones must be valid, so a typo fails immediately with a clear message. |
| `src/extractor/validation.py` (**new**) | The six check functions, the audit-trail statuses and the fingerprint store. `ReviewFlag` moves here to avoid a circular import. |
| `src/extractor/pipeline.py` | Run the checks after the M1 flags; add `checks` to the result; record fingerprints after saving |
| `scripts/backfill_seen_invoices.py` (**new**) | The one-off backfill described above |
| `scripts/make_sample_invoice.py` | Third fictional invoice, `sample_invoice_bad_maths.pdf`: one printed line total is wrong, while the subtotal, VAT and total are correct |
| `pyproject.toml` | Add the `tzdata` dependency |
| `tests/test_milestone2.py` (**new**) | Offline tests, listed below |
| `CLAUDE.md` | Add the new files to the layout list |

**No changes** to `llm.py`, `tracing.py`, `files.py` or `cli.py`. The CLI already prints every flag and its reason.

## 7. Privacy

Flag reasons and the `checks` audit trail contain amounts, so they stay in the local output JSON and the terminal only. The trace output still holds only `needs_review`, `flag_count` and `flagged_fields` (names such as `lines_add_up`, `line_maths[2]`). A test enforces this.

## 8. Tests (offline, fake Claude)

- A correct invoice passes every check. The existing M1 tests still pass.
- `sum`: lines don't add up → flagged, even with every confidence "high"; lines that add up to the **total** (VAT-inclusive lines) → pass; a 1-cent difference → pass; an **empty line-items list** → skipped; **a row with a null line_total** → skipped.
- `sum`: subtotal + VAT ≠ total → flagged.
- `rate`: VAT at about 9.8% → flagged, and the reason mentions zero-rated items; a small per-line rounding difference on a 10-line invoice → pass.
- `row_product`: a wrong row → `line_maths[n]` flagged; a row with a missing unit price → skipped.
- `pattern`: 9 digits → flagged; `4123456789` → pass.
- `date_range`: tomorrow → flagged; more than 365 days old → flagged. "Now" is passed in; one test checks that 23:30 UTC on the invoice date counts as the *next* day in Johannesburg.
- `duplicate`: the same file twice → not flagged; a different file with the same supplier and invoice number → flagged; a different file with the same invoice number and total but a differently spelled supplier → flagged; the invoice number written with different punctuation → still matches; the stored file doesn't contain the raw values.
- The audit trail: `checks` records passed, failed and skipped-with-reason.
- Config: a check naming a non-existent field raises a clear error; an invalid timezone raises a clear error.
- Privacy: with failing checks, no amounts appear in anything sent to the tracer.
- Backfill: builds the store from sample output JSONs, earliest first.

## 9. How we'll know M2 is done

1. `pytest` passes: the existing tests plus the new ones.
2. A real run on `sample_invoice_bad_maths.pdf` flags `lines_add_up` **and** `line_maths[n]` for the wrong row, even with high confidence (about US$0.02).
3. Run the backfill for `demo_client`, then rerun the M1 phone photo. It should flag `not_a_duplicate`, because it's the same invoice as `sample_invoice.pdf` (about US$0.015).
4. Commit to GitHub.

## 10. Deliberately not doing now

- **A `due_date` ≥ `invoice_date` check:** it doesn't fit the existing check types without adding a new option, so it's left for later.
- **A client-level `vat_rate` override:** added when a non-SA client appears.
- **Severity levels** (error vs warning): later.
- **SQLite for the duplicate store:** only if concurrent processing arrives (M4/M7).
