# Milestones

Each milestone is small, ends with something you can **see working**, and has a test. Don't start the next one until the current one passes. Commit to GitHub at the end of each.

Rough pace if you do a few evenings a week: M1–M3 in week 1–2, M4–M6 in weeks 3–4, M7–M8 in weeks 5–6. That leaves time before your ~2-month first-client target.

---

## M0: Setup ✅ when `pytest` shows 7 passed
Follow `SETUP.md`.

## M1: One invoice → structured JSON, with confidence and tracing  ← **built**
**What it does:** reads one PDF or photo, extracts every configured field with a confidence level, flags uncertain or missing fields, saves JSON, sends a trace to Langfuse tagged with the client ID.

**Test it:**
1. `python scripts/make_sample_invoice.py` (creates two fictional invoices in `samples/`)
2. `python -m extractor.cli samples/sample_invoice.pdf --client demo_client`
   → all fields ✓, "No review needed". Total should be 7998.25.
3. `python -m extractor.cli samples/sample_invoice_tricky.pdf --client demo_client`
   → uses SA formatting ("R 1 234,56") and a faded VAT number. Check that amounts come out as plain numbers (total 3270.60). The faded VAT number *may* be flagged; if Claude still reads it confidently, that's exactly why M2 exists.
4. Print the sample invoice, **photograph it with your phone**, save as JPG, run it. Photos are what clients really send.
5. Open Langfuse → Tracing: you should see `extract:supplier_invoice` traces with tags `client:demo_client`, token usage and the review outcome, and **no invoice content** in them.

**Done when:** all five work. If step 5 fails, ask Claude Code: "Langfuse traces aren't appearing; debug src/extractor/tracing.py". The Langfuse library changes often, and that file is the only place that touches it.

## M2: Validation rules (the trustworthy part)
**Add:** a `validation:` section in the document-type YAML, and code that applies it:
- line items sum to subtotal (within 2 cents)
- subtotal + VAT = total
- VAT = `vat_rate` × subtotal (rate set in config: 15% for SA)
- VAT number matches a pattern (`^4\d{9}$`)
- invoice date isn't in the future or implausibly old
- duplicate check: same supplier + invoice number already processed
Each failure becomes a review flag with a plain-English reason.
**Test:** make a sample invoice whose lines don't add up; it must be flagged even if Claude is "confident".

## M3: Spreadsheet output
**Add:** an Excel workbook per client in `output/<client_id>/`: sheet **Invoices** (one row per document), **Line items**, and **Review queue** (only flagged documents, with reasons). Flagged cells highlighted yellow, with the reason on hover. The workbook is rebuilt from the saved results after every run (so new documents appear and reprocessed ones are updated); it's a report, and edits made in it are overwritten.
**Test:** run 3 invoices; open the workbook; the tricky one is in the Review queue.

## M4: Batch processing and an inbox folder
**Add:** `--folder inbox/demo_client` processes every file; moves each to `processed/` or `failed/`; shrinks huge phone photos before sending; prints a run summary (count, flagged, cost estimate). Add a retention setting that deletes originals after N days.
**Test:** drop 10 files (mix of PDFs, photos, one non-invoice, one corrupt file) → nothing crashes; the non-invoice is flagged, the corrupt one lands in `failed/`.
**Retention warning:** retention only deletes originals from `processed/` (never `failed/`). Only enable it if the client keeps originals elsewhere (e.g. email or their accounting system): this system is not the client's record archive, and SA businesses generally must keep invoices for 5 years (SARS). Confirm with the client and their accountant.

## M5: Evaluation: prove the accuracy
**Add:** `evals/supplier_invoice/` with 15–20 invoices and the correct answers (JSON). An `eval` command that reports accuracy per field, and **flag quality**: were the wrong fields flagged? were correct ones needlessly flagged? Push scores to Langfuse. Compare `claude-sonnet-5` vs `claude-haiku-4-5-20251001` on accuracy and cost.
**Why it matters:** "97% of fields correct, every error caught by the review queue" is what wins clients. It's also your safety net when you change prompts.
**Test:** the eval runs and prints a table.

**Done (2026-09-30):** 25-case synthetic set, `python -m extractor.eval`, model comparison. See `docs/M5_RESULTS.md`: keep `claude-sonnet-5`; Sonnet 5.5 is a ready alternative (revisit at the pilot, after at least two more eval runs); Haiku 4.5 isn't suitable.

### Planned checks and eval work (after M6)
- **Consistency with history (generic check):** if a supplier seen before appears with a **different VAT number** (and later, **different bank details**), flag it. That catches plausible misreads that pass format checks, and it's a well-known invoice-fraud control: changed bank details on a familiar supplier's invoice is a common scam.
- **A VAT number check digit:** a generic `checksum` option on the `pattern` check, if SA VAT numbers have a verifiable check-digit algorithm (confirm against published real numbers first).
- **A "hard" eval tier:** 5–10 cases where Sonnet makes some errors (real crumpled or low-light phone photos, heavy blur, thermal-paper receipts, varied handwriting).
- ~~**Eval headline wording**~~: done in the M6 pre-work.
- **Eval line-item scoring:** treat an empty quantity and 1 as equal for items printed without a quantity (seen in M6: Claude varies between the two from run to run). Optionally compare descriptions more loosely. This is an `eval.py` change, so it's for after M6.

- **"Can VAT on this receipt be claimed?" checks (future, after M6):** SA rules on what makes a slip or invoice valid for claiming input VAT (e.g. a supplier VAT number, and fuller tax-invoice details above a certain amount) could become checks that tell a bookkeeper "VAT on this receipt probably can't be claimed". **The thresholds must be confirmed with an accountant before building.**

## M6: Second document type with zero code changes
**Add:** `configs/document_types/receipt.yaml` and a new client config that uses it. **No Python changes allowed.** If you find you need one, turn it into a config option.
**Test:** receipts extract correctly and the invoice tests still pass. This is the proof your product is reusable.

## M7: Real-world intake and delivery (n8n + a small API)
**Add:** a tiny web API (FastAPI) around the pipeline, packaged with Docker. An n8n workflow: new email with attachment in a shared mailbox → send to the API → append the result to a Google Sheet → email the reviewer if flagged. Your corrections in the sheet become new eval cases.
**Test:** email yourself an invoice; it appears in the Google Sheet within a minute.
**Note:** write values to the Google Sheet as raw text (e.g. `valueInputOption=RAW`), so text from a document that starts with `=` can never run as a formula (same protection as the Excel workbook in M3).
**Done (2026-10-18):** emailed invoices → n8n → API → Google Sheet within about a minute; flagged and failed documents email the reviewer; two attachments → two rows; a resent invoice updates its row (no duplicate); an email without an attachment is ignored; a damaged PDF gives a "failed" row with a plain-language reason. Setup and lessons are in `docs/SETUP.md` Part D (D6–D11): spam filters, no pickup for emails moved out of Spam, reprocess by forwarding. **Not yet tested live** (covered only by the workflow's code): the signature-logo filter, the >10-attachments guard, and the daily cap via email (the cap itself is tested offline).
**Plan:** `docs/M7_PLAN.md`. Stage A (API + Docker) and Stage B (n8n + Sheet + alerts) are in M7. **Stage C (reviewer corrections → private eval cases) moves to after M8,** when a pilot client with consent exists.
**Future eval case:** a document containing prompt-injection text ("ignore your instructions…"). The forced tool call and the maths checks should limit the damage; the eval should prove it.

### Notes for M8 (from the M7 review)
- **Client mailboxes need OAuth:** many SA SMEs use **Microsoft 365**, which doesn't allow basic-auth IMAP, so use n8n's Outlook/Microsoft OAuth nodes (Gmail OAuth for Google Workspace clients). The IMAP + app-password setup is for the M7 test mailbox only.
- **Per-client API keys and HTTPS** for the deployed API.
- **Spam filtering on intake mailboxes:** in the M7 test, the very first emailed invoice landed in the new mailbox's **Spam** folder, so n8n (which reads only the Inbox) never saw it. For each client: add "never send to spam" filters / allowed senders for their suppliers, and include "check the Spam folder" in the go-live checklist and the reviewer's routine.
- **The operator agreement** names Google, Anthropic, Langfuse and the hosting provider as **sub-processors**, with data stored outside SA. The client's Google Sheet lives in the client's own account (they can revoke the service account at any time). Reviewer emails go from and to the client's own mailbox, and never attach the document.

## M8: Deploy and record the demo
**Add:** deploy the container (Railway/Render to start, or AWS `af-south-1` Cape Town for clients who want data in SA), with that client's own API keys and Langfuse project. Write the go-live checklist. Record the demo (see `DEMO.md`).
