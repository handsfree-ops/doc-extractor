# doc-extractor

**AI document data extraction for South African small businesses.** Supplier invoices and receipts come in by email (PDFs or phone photos); structured data comes out in a Google Sheet or Excel workbook; anything uncertain or inconsistent is flagged for a person to check.

> *Your team stops typing invoices. They only check the few the system isn't sure about.*

Built by **HandsFree Ops** as a reusable product: one codebase, with each client and document type defined in YAML config.

---

## What it does

- **Reads documents with Claude:** PDFs and photos (including sideways, blurry and iPhone HEIC photos). Every field comes back with a confidence level.
- **Checks the results:** YAML-defined checks catch values that are confidently *wrong*: lines that don't add up, VAT that isn't 15%, a total ≠ subtotal + VAT, an invalid VAT-number format, implausible dates, duplicates and foreign currency.
- **Flags for review, with reasons:** e.g. *"Line 2: 4 × 95.00 = 380.00 but the line total is 350.00. Check the original."* A reviewer checks a few documents instead of typing all of them.
- **Delivers where people work:** a Google Sheet (via email intake and n8n) or an Excel workbook with a review queue.
- **Handles real-world mess:** damaged or empty files, non-invoices (letters, credit notes, statements, quotes), several attachments per email, and resends (no duplicate rows).
- **Privacy by design (POPIA):** monitoring sees metadata only, never document content; photo GPS data is stripped; nothing client-related is ever committed.

## Status

| Milestone | | Status |
|---|---|---|
| M0–M1 | Setup; one document → structured data with confidence and tracing | ✅ |
| M2 | Validation checks (maths, VAT, dates, duplicates) | ✅ |
| M3 | Excel workbook with review queue | ✅ |
| M4 | Inbox folder: batch processing, error sorting, photo cleaning, retention | ✅ |
| M5 | Evaluation: measured accuracy, model comparison | ✅ |
| M6 | Receipts as a second document type, **zero code changes** | ✅ |
| M7 | Email → web API → Google Sheet → reviewer alerts (Docker + n8n) | ✅ |
| **M8** | **Deploy to a server, go-live checklist, demo video** | ⬜ **next** |

**Left in M8:** review the [M8 plan](docs/milestones/M8_PLAN.md); deploy a staging server (Docker Compose + HTTPS, backups, monitoring); write the client go-live checklist (operator agreement, per-client keys, Microsoft 365 / Google OAuth mailboxes, acceptance test); record the demo. Details in [`docs/MILESTONES.md`](docs/MILESTONES.md).

## Results (synthetic eval sets)

| Document type | Result |
|---|---|
| Supplier invoices | **189/189 fields correct** on the 25-case synthetic eval set (2026-09-30, claude-sonnet-5) |
| Receipts | **132/132 fields correct** on the 14-case synthetic receipt eval set (2026-10-09, claude-sonnet-5) |
| Safety net (from Haiku 4.5, which made errors) | **47 of 48 extraction errors flagged for review**; the one miss was a confident, validly formatted VAT-number misread |

The eval sets are fictional, so real documents will score lower. A client's real proof is an acceptance test on their own documents. Model comparison: [`docs/milestones/M5_RESULTS.md`](docs/milestones/M5_RESULTS.md).

## How it works

```
 email (n8n)  ─┐
 inbox folder ─┼─▶  load & clean file ─▶ Claude (structured answer) ─▶ confidence flags
 one file     ─┘     (type/size checks,                                 + YAML checks
                      photo upright, GPS                                + duplicate memory
                      stripped)                                               │
                                                                              ▼
                    Langfuse (metadata only) ◀── trace        JSON result per document
                                                                              │
                              Google Sheet + reviewer email  ◀──┬─────────────┘
                              Excel workbook (review queue)  ◀──┘
```

- **Config, not code:** `configs/document_types/*.yaml` defines fields, instructions, checks and the spreadsheet layout; `configs/clients/*.yaml` defines the model, limits, timezone, retention and privacy settings. A new client or document type needs no Python changes (proven in M6).
- **One place for each integration:** all Claude calls go through `src/extractor/llm.py`, all tracing through `src/extractor/tracing.py`.

## Quick start (local)

**Needs:** Windows/macOS/Linux, Python 3.12, an Anthropic API key, and (optional) Langfuse keys. Step-by-step setup: [`docs/SETUP.md`](docs/SETUP.md).

```bash
python -m venv .venv                     # Windows with several Pythons: py -3.12 -m venv .venv
.venv\Scripts\activate                   # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
copy .env.example .env                   # then fill in your keys (never commit .env)
pytest                                   # 126 offline tests, no API cost
```

**Run it:**

| Task | Command |
|---|---|
| One document | `python -m extractor.cli samples/sample_invoice.pdf --client demo_client` |
| A whole inbox folder | `python -m extractor.cli --folder inbox/demo_client --client demo_client` |
| Rebuild the Excel workbook (free) | `python -m extractor.spreadsheet --client demo_client` |
| Measure accuracy (about US$0.45) | `python -m extractor.eval --client demo_client` |
| Receipts eval | `python -m extractor.eval --client demo_expenses` |
| Web API + n8n (Docker) | `docker compose up --build -d` → API `localhost:8000/health`, n8n `localhost:5678` |

Email intake (n8n, test mailbox, Google Sheet, alerts): [`docs/SETUP.md`](docs/SETUP.md) Part D. The n8n workflows are in [`n8n/workflows/`](n8n/workflows/).

## Add a client or document type

- **Client:** copy `configs/clients/demo_client.yaml`, rename it, change `client_id`, `display_name` and the limits.
- **Document type:** copy `configs/document_types/supplier_invoice.yaml` (or `receipt.yaml`), then edit the fields, instructions, checks and spreadsheet columns. Build a small eval set for it before trusting it.
- **Any change to prompts or YAML instructions:** run the eval and compare with the last report in `evals/reports/` before committing.

## Privacy and security (POPIA)

- Langfuse receives **metadata only** (tokens, timings, flag names), never document content, values or file names, unless a client explicitly sets `trace_content: true`. Error messages are kept out of traces too.
- Photos are re-saved without metadata (e.g. GPS) before being sent to Claude.
- The web API checks an API key, accepts only known client IDs, limits upload size and daily volume, deletes every upload after processing, and is published on `localhost` only.
- n8n keeps no data from successful runs, and keeps failed runs for 72 hours.
- `.env`, `output/`, `inbox/` and real client documents are git-ignored. The samples and eval sets are **fictional**.
- Retention (deleting originals) is opt-in per client, because SA businesses generally must keep invoices for 5 years (SARS).
- Clients are the responsible party, the agency is the operator; Anthropic (US), Langfuse (EU), Google and the host are sub-processors. See [`docs/PLAN.md`](docs/PLAN.md). *This is practical guidance, not legal advice.*

## Project structure

```
configs/            clients/*.yaml, document_types/*.yaml, models.yaml (prices + capabilities)
src/extractor/      the engine: pipeline, llm, validation, spreadsheet, batch, eval, api, ...
tests/              126 offline tests (fake Claude, no API cost)
evals/              fictional eval sets (invoices, receipts) + committed reports
n8n/workflows/      email intake + error-alert workflows (no credentials)
scripts/            sample / eval-set / test-inbox generators, backfill tool
samples/            fictional sample invoices
docs/               SETUP, PLAN, MILESTONES, DEMO; docs/milestones/ = per-milestone plans
Dockerfile, docker-compose.yml
```

## Documentation

| Read this | For |
|---|---|
| [`docs/SETUP.md`](docs/SETUP.md) | Accounts and software, step by step (Part D: Docker, n8n, email, Google Sheet) |
| [`docs/PLAN.md`](docs/PLAN.md) | Architecture, tool choices, POPIA |
| [`docs/MILESTONES.md`](docs/MILESTONES.md) | What each milestone built, what's left, the backlog |
| [`docs/milestones/`](docs/milestones/) | The detailed plan and review changes for each milestone |
| [`docs/DEMO.md`](docs/DEMO.md) | The 2-minute client demo script |
| [`CLAUDE.md`](CLAUDE.md) | The rules Claude Code follows in this repo |

---

*Private repository, © HandsFree Ops. All documents in this repository are fictional.*
