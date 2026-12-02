# CLAUDE.md: standing instructions for Claude Code in this repo

## What this project is
A configurable document data extraction product for an AI automation agency.
Documents (PDF or photo) go in, structured fields come out, uncertain fields
are flagged for human review. One codebase serves many clients and document
types; they differ only in YAML config.

## The owner
The owner is a beginner programmer. When making changes:
- Explain what you're about to change and why, in plain language, before editing.
- Keep changes small and focused on the current milestone (see docs/MILESTONES.md).
- After changing code, run `pytest` and show the result.
- Prefer simple, readable code with short comments over clever code.

## Architecture rules (do not break these)
- **No client- or document-specific logic in Python code.** Fields, prompts and
  rules live in `configs/document_types/*.yaml` and `configs/clients/*.yaml`.
  If a new client needs something different, add a config option, not an `if client_id == ...`.
- **All Claude API calls go through `src/extractor/llm.py`.**
- **All Langfuse tracing goes through `src/extractor/tracing.py`.** Every run is
  tagged with `client:<client_id>` and `doctype:<document_type>`.
- **POPIA:** unless `trace_content: true` in the client config, never send document
  content, file names or extracted values to Langfuse or any log. Never commit
  anything in `output/`, `inbox/` or real client documents. Never print API keys.
- Secrets only come from `.env` (never hard-coded, never in YAML).

## Standing rule: evaluate prompt changes
Any change to prompts or YAML instructions (including `schema.py`'s system prompt)
→ run `python -m extractor.eval --client demo_client --models <current model>` and
compare with the last committed report in `evals/reports/` before committing.
Report results as "X/Y fields correct on the N-case synthetic eval set (date, model)",
plus "A of B extraction errors flagged" when the model made errors. Never as a
general guarantee, and never as an empty "0 missed errors" when there were no errors.
For the receipt document type: `python -m extractor.eval --client demo_expenses`.

## Layout
- `src/extractor/config.py`: loads and validates YAML config
- `src/extractor/schema.py`: builds the JSON schema + prompt from a document type
- `src/extractor/files.py`: loads a PDF/image, checks type and size
- `src/extractor/llm.py`: the Claude call (tool use → structured JSON; forced or auto+strict per model, from `configs/models.yaml`)
- `src/extractor/tracing.py`: Langfuse wrapper (switches off if no keys)
- `src/extractor/validation.py`: the YAML-driven checks (sums, VAT rate, duplicates...) + audit trail
- `src/extractor/pipeline.py`: one document end to end + review flags
- `src/extractor/spreadsheet.py`: rebuilds the client's Excel workbook from the saved JSON results
- `src/extractor/batch.py`: `--folder` mode: process an inbox, sort into processed/ and failed/, retention
- `configs/models.yaml`: model prices (for cost estimates) and capabilities (`forced_tool_choice`)
- `src/extractor/review_map.py`: which fields a review flag concerns (shared by workbook and eval)
- `src/extractor/eval.py`: accuracy evaluation on `evals/<document_type>/` (fictional set + labels)
- `src/extractor/cli.py`: `python -m extractor.cli <files> --client <id>`
- `src/extractor/api.py`: the web API (`POST /extract/{client_id}`), run by Docker; see `docker-compose.yml`
- `tests/`: run offline with a fake Claude client (no API cost)
- `n8n/workflows/`: the email-intake and error-alert workflows (exported without credentials)
- `docs/MILESTONES.md`: status of every milestone + backlog; `docs/milestones/M<n>_PLAN.md`: each milestone's plan
  (write the next plan there and wait for the owner's Claude chat review before building)

## Commands
- Run: `python -m extractor.cli samples/sample_invoice.pdf --client demo_client`
- Run a whole inbox: `python -m extractor.cli --folder inbox/demo_client --client demo_client`
  (add `--debug` while developing, so unexpected errors crash with a full stack trace)
- Make a fictional test inbox: `python scripts/make_test_inbox.py`
- Evaluate accuracy (costs ~US$0.45 per model): `python -m extractor.eval --client demo_client --models claude-sonnet-5`
  (subset: `--cases 1,6,8`; rebuild the eval set: `python scripts/make_eval_set.py`)
- Receipts (second document type, client `demo_expenses`): `python -m extractor.eval --client demo_expenses`
  (rebuild the receipt eval set: `python scripts/make_receipt_eval_set.py`)
- Web API + n8n in Docker: `docker compose up --build -d` (API http://localhost:8000/health, n8n http://localhost:5678; setup in docs/SETUP.md Part D)
- Test: `pytest`
- Make a sample invoice: `python scripts/make_sample_invoice.py`
- Rebuild the Excel workbook (free, no Claude calls): `python -m extractor.spreadsheet --client demo_client`
- Rebuild the duplicate memory from saved results: `python scripts/backfill_seen_documents.py --client demo_client`
