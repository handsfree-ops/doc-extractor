# Milestones

The product was built in small milestones. Each one ends with something you can **see working**, has a test, and is committed to GitHub when it passes. Each milestone's detailed plan (and the review changes) is in [`docs/milestones/`](milestones/).

## Status

| | Milestone | Status |
|---|---|---|
| M0 | Setup: accounts, Python, keys, GitHub | ✅ Done |
| M1 | One invoice → structured data, with confidence and tracing | ✅ Done |
| M2 | Validation checks (maths, VAT, dates, duplicates) | ✅ Done |
| M3 | Excel workbook with a review queue | ✅ Done |
| M4 | Inbox folder: batch processing, error sorting, photo cleaning, retention | ✅ Done |
| M5 | Evaluation: measured accuracy and a model comparison | ✅ Done |
| M6 | A second document type (receipts) with zero code changes | ✅ Done |
| M7 | Email intake → web API → Google Sheet → reviewer alerts | ✅ Done |
| M8 | Deploy to a server, go-live checklist, demo video | ⬜ **Not started:** plan written, awaiting review |

Offline test suite: **126 passing** (no API cost).

---

## M0: Setup ✅
Accounts (GitHub organisation `handsfree-ops`, Anthropic Console with a `dev` workspace and spend limit, Langfuse EU), a Python 3.12 virtual environment and keys in `.env`. See [`SETUP.md`](SETUP.md) Parts A–C.

## M1: One document → structured data ✅
Claude reads a PDF or photo and fills in a structured form: every configured field with a confidence level (`high`/`medium`/`low`). Uncertain or missing fields are flagged for review. Results are saved as JSON. Every run is traced in Langfuse with **metadata only**, never document content.
**Verified:** a clean invoice, an SA-formatted invoice ("R 1 234,56") and a phone photo; Langfuse traces contain no invoice content.

## M2: Validation checks ✅
YAML-declared, generic check types (`sum`, `rate`, `row_product`, `pattern`, `date_range`, `duplicate`) catch Claude being *confidently wrong*: lines add up, subtotal + VAT = total, VAT at 15%, quantity × price, VAT-number format, a plausible date, and duplicates (hashed fingerprints). Each check's result is saved as an audit trail.
**Verified:** a deliberately mis-added invoice is flagged even though Claude was confident; a photo of an already-processed invoice is flagged as a duplicate.

## M3: Excel workbook ✅
`output/<client>/<client>_results.xlsx`, **rebuilt** from the saved results after every run: a documents sheet, Line items, a **Review queue** (one row per issue), Failed and About. Yellow cells show the reason on hover, a "Duplicate of" column, and protection against formulas hidden in documents.

## M4: Inbox folder ✅
`--folder inbox/<client>` processes everything and sorts each file into `processed/` or `failed/` (with an `.error.txt`). Errors are sorted into three kinds: a **file problem** → `failed/`; **temporary** → stays in the inbox for retry; **stop everything** (key, credit, model) → nothing moved. Photos are turned upright, shrunk and **stripped of GPS/metadata** before sending. A run summary includes an estimated cost.
**Retention** (opt-in per client) deletes originals from `processed/` only, never `failed/`. ⚠️ Only enable it if the client keeps originals elsewhere: SA businesses generally must keep invoices for 5 years (SARS).

## M5: Evaluation ✅
A 25-case **synthetic** invoice set with known answers, and `python -m extractor.eval`, which reports field accuracy and **flag quality** (errors caught vs missed, needless flags). Scores go to Langfuse (environment `eval`).
**Result:** 189/189 fields correct on the 25-case synthetic eval set (2026-09-30, claude-sonnet-5). Model comparison in [`milestones/M5_RESULTS.md`](milestones/M5_RESULTS.md): **keep `claude-sonnet-5`**; `claude-sonnet-5-5` ties and is a ready alternative; Haiku 4.5 isn't suitable (on Haiku's errors, 47 of 48 were flagged; the one miss was a confident, validly formatted VAT-number misread).

## M6: Receipts with zero code changes ✅
A new document type (`receipt.yaml`) and client (`demo_expenses`) for SA expense claims, built **without changing anything under `src/`**. It covers thermal slips, tips, cash rounding, zero-rated items, card slips, foreign currency, and rejecting non-receipts.
**Result:** 132/132 fields correct on the 14-case synthetic receipt eval set (2026-10-09, claude-sonnet-5).

## M7: Email intake and delivery ✅
- **Stage A:** a FastAPI web API (`POST /extract/{client_id}`) with an API key, safe client IDs, upload limits, a daily cap, one document at a time and errors without content. Docker Compose runs it alongside n8n (pinned, keeping no data from successful runs). Also added: iPhone HEIC photos and an inbox lock.
- **Stage B:** an n8n workflow: email → attachment filter → API → **Google Sheet** (service account, RAW cells, one row per document) → a short reviewer email for flagged or failed documents; an error workflow alerts the agency.
**Verified live:** an emailed invoice appears in the Sheet within about a minute; two attachments → two rows; a resend updates its row; a damaged PDF → a "failed" row with a plain-language reason; an email without an attachment is ignored. Setup and lessons: [`SETUP.md`](SETUP.md) Part D.

---

## M8: Deploy, go-live checklist and demo ⬜

**Goal:** the system runs on a server (not the owner's laptop), each client gets their own isolated setup, there's a repeatable checklist for onboarding a client, and a 2-minute demo video is recorded.

**Plan:** [`milestones/M8_PLAN.md`](milestones/M8_PLAN.md) (proposal v1, **awaiting review**).

**What's left:**
- [ ] Review the M8 plan (Claude chat) and update it to v2
- [ ] **Stage A, the staging server:** a small VPS running the same Docker Compose setup, with Caddy HTTPS for n8n only (the API isn't public); a hardened server (SSH keys, firewall, automatic updates); nightly encrypted backups with a tested restore; an uptime check, a daily heartbeat email and a disk-space alert
- [ ] **Stage B, `GO_LIVE_CHECKLIST.md`:** operator agreement and sub-processors (Anthropic US, Langfuse EU, Google, the host); per-client Anthropic workspace, Langfuse project and keys; **OAuth intake** (Microsoft 365 / Google Workspace; IMAP is for the test mailbox only); spam filters for known senders; the client's own Google Sheet; an acceptance test on 20–50 of the client's documents; handover and offboarding
- [ ] **Stage C, the demo:** update [`DEMO.md`](DEMO.md) for the email → Sheet flow and record it from the server (fictional documents only); live-test the three guards not yet tested live (the signature-logo filter, the >10-attachments guard, the daily cap via email)

---

## Backlog (after M8)

**From reviews, not built yet:**
- **Reviewer corrections → private eval cases** (M7 Stage C): start with the first pilot client, with consent; real documents stay out of Git.
- **Consistency with history:** flag a known supplier appearing with a different VAT number (later, different bank details). That's a common invoice-fraud pattern, and it catches plausible misreads.
- **A VAT number check digit:** a generic `checksum` option on the `pattern` check, *if* SA VAT numbers have a verifiable algorithm (confirm against published numbers first).
- **"Can VAT on this receipt be claimed?" checks:** thresholds must be confirmed with an accountant first.
- **A "hard" eval tier:** 5–10 cases where Sonnet makes some errors (crumpled or low-light photos, heavy blur, thermal paper, varied handwriting).
- **A prompt-injection eval case** ("ignore your instructions…" inside a document).
- **Eval line-item scoring:** treat an empty quantity and 1 as equal.
- **Strict tools for all models** (needs a full eval first), and two more eval runs of Sonnet 5.5 before any model switch.

**Operational reminders:**
- The Anthropic API key `doc-extractor-dev-2` **expires 30 Dec 2026**: renew it (create the new key → `.env` → `docker compose up -d --force-recreate extractor` → test → delete the old one).
- Keep the Anthropic credit topped up (auto-reload is deliberately off; the spend limit is the safety net).
