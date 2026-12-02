# Milestone 5 results: model comparison and recommendation

**Eval set:** 25 fictional documents (`evals/supplier_invoice/`), as_of 2026-09-30.
**Combined report:** `evals/reports/rescore-20260930-115240.md` (Sonnet runs from `20260930-113404`; Haiku from `20260930-114423`; re-scored after follow-up 1, the case 4 label). The baseline from Stage A is `evals/reports/20260930-112435.md`.

> These results come from a synthetic eval set of fictional documents. Real documents are messier, so real-world accuracy will be lower. For a client, the real proof is an acceptance test on 20–50 of their own documents (with consent) during the pilot.

## Headlines (corrected wording after review)

- **Accuracy:** 189/189 fields correct on the 25-case synthetic eval set (2026-09-30, claude-sonnet-5). The same for claude-sonnet-5-5.
- **The safety net** (the evidence comes from Haiku, which made errors): **47 of 48 extraction errors were flagged for review. The one miss was a confident, validly formatted VAT number misread** (25-case synthetic eval set, 2026-09-30, claude-haiku-4-5-20251001).
- **Not** "0 missed errors" for the Sonnets: with 0 errors, there was nothing to catch, so that statement would be empty. This is the honest summary of what the review queue can and can't catch: it catches errors that make a value uncertain, missing or inconsistent; it can't catch a confident misread that still looks valid.

## Comparison

| | claude-sonnet-5 | claude-sonnet-5-5 | claude-haiku-4-5 |
|---|---|---|---|
| Fields correct | 189/189 | 189/189 | 141/189 (74.6%) |
| **Missed errors** | **0** | **0** | **1** |
| Caught errors | 0 | 0 | 47 |
| Needless flags | 1 | 0 (2 before follow-up 1) | 0 |
| Expected flags raised | 16/16 | 16/16 | 15/16 |
| Non-invoices rejected | 4/4 | 4/4 | 4/4 |
| Line-item cells correct | 380/380 | 380/380 | 380/380 |
| No usable answer | 0 | 0 | 0 |
| Answers in the wrong shape | 0 | 0 | **7 of 25 documents** |
| Cost per document | US$0.0184 | US$0.0182 | US$0.0076 |
| Average seconds | 5.8 | 5.0 | 4.6 |
| How the structured answer is obtained | forced tool call (since M1) | `tool_choice: auto` + strict tool (new in M5) | forced tool call |

## Investigation

**Haiku's missed error (case 24, handwriting):** it read the VAT number as `4468024600` instead of `4468024680`, with **high** confidence. The value has a valid SA format, so the `vat_number_format` check can't catch it. This is the kind of error no format check can catch: a plausible-looking misread. Both Sonnet models read it correctly.

**Haiku's answer shape:** in 7 of 25 documents, Haiku returned some or all fields as bare values without the required `{value, confidence}` wrapper, despite the forced tool call. In M5 Stage B these answers are no longer a crash: they're recorded, the fields are treated as empty and **flagged** (which is why they count as "caught" rather than "missed"). That's safe, but it makes every such document a manual job. The missing `invoice_date_plausible` flag on case 14 is a side effect: its date came back in the wrong shape, so the check had nothing to test.

**Sonnet 5.5's flags on case 4:** it marked the invoice and due dates as medium confidence with the note *"Printed as 03/09/2026; interpreted as DD/MM/YYYY (South African format)."* The dates were correct, but slash dates **are** ambiguous (3 September or 9 March?), so this is correct caution. The label now lists them as `allowed_flags` (follow-up 1, approved), so they no longer count as needless. (Sonnet 5's needless flag was the familiar "no VAT number shown" note on a foreign invoice, case 25.)

**Run-to-run variation:** Sonnet 5's needless flag moved between cases 11 and 25 across two runs of the same config. Differences of 1–3 flags between models are within normal variation.

## Recommendation for demo_client

**Keep `claude-sonnet-5` for now. `claude-sonnet-5-5` is a proven, ready alternative.**

- By the agreed rule, Sonnet 5 and Sonnet 5.5 **tie**: the same accuracy (189/189), the same missed errors (0), the same reliability, the same cost (about US$0.018 per document). The needless-flag difference (1 vs 2) is within run-to-run variation.
- With a tie, **not switching** is the lower-risk choice. Sonnet 5 runs on the forced-tool path used since M1, while Sonnet 5.5 depends on the new `auto` + strict path, which has only one eval run behind it.
- Sonnet 5.5 is about 15% faster. Switching is a one-line config change (`model: claude-sonnet-5-5` in the client YAML), so revisit it after the first client pilot: run the client's acceptance documents on **both** models and pick on real data.
- **Haiku 4.5 isn't suitable** for this document type as currently configured. It costs 41% as much, but reads 25% of fields wrong, returns malformed answers on 28% of documents and had the only missed error. A possible later experiment is Haiku with a strict tool (which should prevent the shape problems), but the handwriting misread would remain.

**Model retirement:** older models are retired eventually, so a move from Sonnet 5 to 5.5 (or a later model) will happen at some point. The eval makes that move low-risk: run it, compare, switch with evidence.

## Follow-ups

1. ✅ Done: `allowed_flags: [invoice_date, due_date]` on case 4 (the ambiguous slash dates), re-scored for free.
2. Later: **strict tools for all models.** Shape errors "despite a forced tool call" suggest the schema isn't enforced without `strict`. This is a production-path change, so it needs a full eval before switching.
3. The pilot acceptance test on real client documents, with both Sonnet models. **Before any switch to Sonnet 5.5, run its eval at least twice more**, so the new `auto` + strict path has more than one run behind it.

## Next steps agreed in review (not done yet)

- **The headline wording in `eval.py`:** the generated headline still says "N missed errors". Change it to report accuracy ("X/Y fields correct") plus, when a model made errors, "A of B extraction errors flagged". Do this next time the eval code is touched.
- **A "hard" eval tier** (next time we touch evals): 5–10 harder cases where Sonnet is expected to make *some* errors (real phone photos of printed invoices: crumpled, low light, angled, partly cut off; heavier blur; faint thermal-paper style; more varied handwriting), so we can measure whether its errors are flagged.
- **An SA VAT number check digit:** find out whether SA VAT numbers have a check-digit algorithm (python-stdnum, official SARS guidance). If they do, add a generic `checksum` option to the `pattern` check type, **verified against several published real VAT numbers first**. It would catch exactly the misread Haiku made.
- **Consistency with history** (a planned generic check, after M6): flag a known supplier that appears with a different VAT number, and later different bank details. See `docs/MILESTONES.md`.
