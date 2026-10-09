# Milestone 7 plan: real-world intake and delivery (email → API → Google Sheet → reviewer alert)

**Status:** v2, approved with changes. **Section 0 supersedes the v1 text below wherever they differ.** Building Stage A.

---

## 0. Changes after review (v2)

**Scope:** M7 = **Stage A (API + Docker) and Stage B (n8n + Sheet + alerts).** **Stage C (corrections → private eval cases) moves to after M8**, when a pilot client with consent exists.

**Security and POPIA (Stage A):**
- **`client_id` from the URL is validated** against `^[a-z0-9_-]+$`, and its config file must exist, otherwise **404**. There's a test with `../` in the ID.
- **Upload limits:** the request's `Content-Length` is checked first, then the file is read in chunks and stops at the client's `max_file_mb` → **413**, early. The temp file gets a **random name plus the validated extension only**, never the uploaded name. The uploaded name is passed to the pipeline separately as display text (base name only, at most 200 characters) for the result's "File" column. (A small generic addition: an optional `source_name` on `process_document`.)
- **The daily document cap per client** is a new optional client setting, `max_documents_per_day` (default: no cap). Above the cap, the API returns **429** and doesn't process; n8n alerts the agency. A per-client counter file lives in `output/<client>/`, updated under the processing lock. The Anthropic workspace spend limit remains the final backstop.
- **`/extract` is a plain `def` endpoint** (not `async def`), so the blocking Claude call runs in FastAPI's threadpool and `/health` stays responsive.

**Docker (Stage A):**
- **Ports published on 127.0.0.1 only:** `127.0.0.1:8000:8000` (API) and `127.0.0.1:5678:5678` (n8n). They're reachable from the laptop, not from the network.
- **n8n is pinned to `n8nio/n8n:2.42.6`** (the latest stable release, 9 Oct 2026). **`N8N_ENCRYPTION_KEY`** is in `.env` (and Bitwarden), plus a persistent data volume, so stored credentials survive rebuilds.
- **n8n execution data (POPIA)**, with the variable names checked against the n8n docs: `EXECUTIONS_DATA_SAVE_ON_SUCCESS=none`, `EXECUTIONS_DATA_SAVE_ON_ERROR=all`, `EXECUTIONS_DATA_SAVE_MANUAL_EXECUTIONS=false`, `EXECUTIONS_DATA_PRUNE=true`, `EXECUTIONS_DATA_MAX_AGE=72` (hours). This is documented in SETUP.md's POPIA section.

**Email handling (Stage B):**
- A **maximum of 10 attachments per email**; more → the agency is alerted, and nothing is processed.
- **Inline images and signature logos are skipped** (by content-disposition or content-id, or an image under about 20 KB or 300 px), and so are `.ics`, `winmail.dat` and the like. They're logged as "ignored" counts only.
- **The HTTP Request node timeout is 120 s** (queued documents wait for the lock).
- **"Mark as read only after the Sheet row is written":** check the actual IMAP trigger behaviour in n8n 2.42.6 when building Stage B. If it marks emails read when fetching, the safety net is idempotency (append-or-update by `document_id`) plus an **n8n error workflow** that alerts the agency, so a failed email can be reprocessed by hand. Document whichever is true.
- The milestone test adds: **an email with two invoices attached → two rows**, an email with a signature logo → the logo ignored, and the daily cap.
- **The reviewer email stays minimal:** supplier/merchant, date, total, reasons and a Sheet link. **The document is never attached.** For real clients it's sent from and to the client's own mailbox.

**Notes for M8** (added to MILESTONES.md):
- **OAuth intake:** many SA SMEs use **Microsoft 365**, which doesn't allow basic-auth IMAP, so real client mailboxes need n8n's Outlook/Microsoft OAuth nodes.
- **Per-client API keys and HTTPS.**
- The **operator agreement** names Google, Anthropic, Langfuse and the hosting provider as **sub-processors**, with data stored outside SA.

**Future eval case** (MILESTONES.md, not built): a document containing **prompt-injection text** ("ignore your instructions…"). The forced tool call and the maths checks limit the damage; the eval should prove it.

---

## 1. Background for the reviewer

**The project.** A configurable document data extraction product for a small South African AI automation agency (HandsFree Ops). A PDF or photo goes in; Claude (`claude-sonnet-5`) returns structured fields with confidence levels; YAML-driven checks flag anything uncertain or inconsistent for human review. One codebase serves many clients and document types (config only). **Two document types exist:** supplier invoices (`demo_client`) and receipts (`demo_expenses`, added in M6 with zero `src/` changes).

**The owner** is a beginner programmer on Windows, so simple, readable code is preferred, plus step-by-step setup.

**Architecture rules:** no client- or document-specific logic in Python; all Claude calls go through `llm.py`; all Langfuse calls go through `tracing.py`; **POPIA** (no content, file names or values reach Langfuse or logs unless `trace_content: true`; `output/` and `inbox/` are gitignored); offline tests with a fake Claude; secrets only in `.env`.

**What exists (M1–M6):** `pipeline.process_document()` (one document end to end); the folder/inbox mode with error sorting (file problem → `failed/`, temporary → retry, fatal → stop); the Excel workbook; the duplicate memory (a JSON file per client); the eval command (invoices: 189/189 fields; receipts: 132/132 fields on synthetic sets); `normalise_answer()` (malformed answers are flagged, never a crash); Langfuse tracing with an error-message guard.

**Notes carried over from earlier reviews for M7:**
- A lock against **concurrent runs** (the duplicate store's JSON isn't safe for parallel writers).
- **iPhone HEIC photos** (`pillow-heif`).
- **Write to Google Sheets as raw text** (`valueInputOption=RAW`), so text from a document can never run as a formula.
- **Who submitted a claim** comes from the intake channel (the sender's email), never from the document.

## 2. Milestone 7 goal (from docs/MILESTONES.md)

> A tiny web API (FastAPI) around the pipeline, packaged with Docker. An n8n workflow: new email with attachment in a shared mailbox → send to the API → append the result to a Google Sheet → email the reviewer if flagged. Your corrections in the sheet become new eval cases.
> **Test:** email yourself an invoice; it appears in the Google Sheet within a minute.

## 3. Proposal: three stages, each committed separately

| Stage | Builds | Proven by |
|---|---|---|
| **A: API and Docker** | The FastAPI service, Docker image, `docker-compose.yml`, HEIC support, the processing lock | Offline API tests; `curl` a sample invoice to the running container |
| **B: n8n intake and delivery** | The n8n workflow (email → API → Sheet → alert), Google Sheet setup, an exported workflow JSON in the repo | The milestone test: email a fictional invoice → Sheet row within a minute; a flagged one → a reviewer email |
| **C: Corrections → eval cases** | A script that turns reviewer corrections into **private** eval cases (gitignored) | A correction in the Sheet becomes a case that `extractor.eval` can run |

Each stage is useful on its own. Stage C is the smallest and could slip to after M8 if needed.

## 4. Stage A: the API

**`src/extractor/api.py`** (new), served by uvicorn:

| Endpoint | Purpose |
|---|---|
| `GET /health` | Liveness for Docker/n8n. No secrets, no client data. |
| `POST /extract/{client_id}` | Multipart upload of **one** file → runs `process_document` → returns JSON |

**Request:** the file, plus an `X-API-Key` header. The key is read from `.env` (`EXTRACTOR_API_KEY`) and compared with `secrets.compare_digest`. For M7 there's one internal key (the API is only reachable by n8n on the Docker network). **Per-client keys come in M8** when it's deployed.

**Response** (simplified):
```json
{
  "status": "processed",
  "document_id": "…", "needs_review": true,
  "fields": {"supplier_name": {"value": "…", "confidence": "high"}, "…": "…"},
  "line_items": [...],
  "review_flags": [{"field": "due_date", "reason": "…"}],
  "checks": {...},
  "duplicate_of": null
}
```

**Errors map onto the existing three kinds** (so n8n can react correctly):
- **422:** a file problem (`InputFileError` / `ExtractionError`), with a short message.
- **503:** temporary (`TemporaryAPIError`), so n8n retries.
- **500:** fatal (`FatalAPIError`: key/credit/model), and n8n alerts the agency.

Error bodies give the error **type** and a generic message, never document content.

**Behaviour:**
- The upload is written to a temporary file (with its original extension), processed, and **deleted** afterwards. The original isn't kept by the API: the client's mailbox remains the record (see the SARS note in `MILESTONES.md`).
- `save=True`: the result JSON goes to `output/<client_id>/json/` (a Docker volume), so the duplicate memory and the audit trail keep working, and the workbook can still be rebuilt with `python -m extractor.spreadsheet`.
- **Processing lock:** one document at a time per process (a `threading.Lock` around `process_document`), and uvicorn runs with **1 worker**. That makes the JSON duplicate store safe. A comment notes SQLite as the step up if volume grows.
- **Logging:** uvicorn access logs show the method, path (which contains `client_id`, already a trace tag) and status, but no file names. The app doesn't log uploads or results.
- **The Anthropic client and tracer** are created once at startup. Tests inject a fake Claude (dependency injection through an app factory, `create_app(anthropic_client=…, tracer=…)`).

**Also in Stage A:**
- **HEIC:** `pillow-heif` is registered in `files.py`; `.heic` and `.heif` are added to `MEDIA_TYPES` and converted to JPEG like other photos (EXIF/GPS stripped). Clients opt in through `allowed_extensions` in their YAML.
- **Folder mode lock:** a `.lock` file in the inbox folder, so two `--folder` runs on the same inbox can't overlap. A stale lock older than 1 hour is ignored, with a warning.
- **Dockerfile:** `python:3.12-slim`, installs the package, and runs `uvicorn extractor.api:app --host 0.0.0.0 --port 8000 --workers 1` as a non-root user. **`.dockerignore`** keeps out `.env`, `output/`, `inbox/`, `evals/runs/` and `.venv/`.
- **`docker-compose.yml`:** two services, `extractor` (the API, with `env_file: .env` and a volume for `output/`) and `n8n` (the official image, with a volume for its data). They share an internal network; the API port isn't published to the internet.

## 5. Stage B: n8n workflow and Google Sheet

**Workflow** (exported to `n8n/workflows/invoice_intake.json`, **without credentials**):

1. **Email trigger (IMAP):** polls a **dedicated test mailbox** every minute for unread emails with attachments.
2. **For each attachment** (PDF, JPG, PNG, WEBP, HEIC): `POST` it to `http://extractor:8000/extract/demo_client`.
3. **Google Sheets: "append or update" a row, keyed on `document_id`.** Rerunning the same file updates the row instead of duplicating it. Written with **RAW** input (no formulas). Columns:
   - received at, sender (from the email, **not** the document), the original file name
   - `document_id`, status, needs review (Yes/No), the flags and reasons
   - one column per field
   - empty **"Corrected value"** columns for the key fields, plus a **"Reviewed by" / "Reviewed at"** pair (for Stage C)
4. **If `needs_review`:** send the reviewer an email. It's kept **minimal**: the sender, the file name, the key columns (supplier/merchant, date, total), the reasons, and a link to the Sheet row. The full data stays in the Sheet.
5. **If 422 (file problem):** a Sheet row with status "failed" and the reason, plus an email to the reviewer saying "please ask the sender for a readable copy".
6. **If 503:** n8n's built-in retry (3 tries with backoff), then leave the email **unread** so the next poll tries again. **If 500:** email the agency's alert address.
7. **Mark the email as read** and label it "processed" only after the Sheet row is written.

**Accounts and connections** (proposal; chosen for simplicity for a beginner):
- **Mailbox:** a new, dedicated Gmail account for testing (e.g. `handsfreeops.test@…`), with 2FA, accessed through **IMAP/SMTP with a Gmail app password** stored in n8n credentials (and Bitwarden). That's simpler than setting up a Google OAuth app.
- **Google Sheet:** a **service account** (a Google Cloud project, Sheets API enabled, a JSON key) that the Sheet is **shared** with. The key file lives only in n8n's credential store and Bitwarden, **never in the repo**.
- **n8n:** self-hosted in Docker for M7 (free). n8n Cloud (paid, EU-hosted) remains an option for M8.

**POPIA note:** the Sheet contains extracted values (personal and financial information), as the Excel workbook does. For real clients, the Sheet should live in **the client's own Google account** (the client is the responsible party; the agency is the operator), and the operator agreement should cover Google as a sub-processor. For M7, only fictional documents are used.

## 6. Stage C: corrections → private eval cases

- The reviewer types corrected values into the **"Corrected value"** columns and fills in "Reviewed by".
- `scripts/import_corrections.py --client demo_client --sheet-csv corrections.csv` reads the Sheet (exported as CSV, to keep it simple and avoid more Google credentials in Python). For each reviewed row, it writes a label (extracted values, overridden by the corrections) into **`evals_private/<document_type>/`**, which is **gitignored**, because real client documents can't be committed. The original document must be supplied separately (from the mailbox), **with the client's consent**.
- `python -m extractor.eval --client demo_client --set evals_private/supplier_invoice` then runs on real cases.
- **Fictional test of Stage C:** "correct" one value on a test row, import it, and run the eval on that one case.

## 7. Files that change

| File | Change |
|---|---|
| `src/extractor/api.py` (**new**) | The FastAPI app |
| `src/extractor/files.py` | HEIC support (generic) |
| `src/extractor/batch.py` | Folder-mode lock file |
| `pyproject.toml` | `fastapi`, `uvicorn`, `python-multipart`, `pillow-heif` |
| `Dockerfile`, `.dockerignore`, `docker-compose.yml` (**new**) | Packaging |
| `.env.example` | `EXTRACTOR_API_KEY` |
| `n8n/workflows/invoice_intake.json` (**new**) | The exported workflow, no credentials |
| `scripts/import_corrections.py` (**new**) | Stage C |
| `.gitignore` | `evals_private/` |
| `tests/test_milestone7.py` (**new**) | API tests (fake Claude, FastAPI TestClient): health; auth required; a good file → 200 with fields; a bad file → 422; temporary → 503; fatal → 500; no content in error bodies; the temp file is deleted; one-at-a-time processing; a HEIC photo is converted and its GPS stripped; the folder lock; the corrections import |
| `docs/SETUP.md` | A new **Part D: M7 setup** (Docker Desktop, test Gmail + app password, Google Cloud service account, n8n first run) |
| `CLAUDE.md`, `docs/MILESTONES.md` | Commands; status |

## 8. Setup checklist for the owner (goes into SETUP.md Part D)

1. **Docker Desktop** for Windows (uses WSL2; restart needed). Free for small businesses under Docker's licence terms (to confirm when installing).
2. **A test Gmail account**, with 2FA and an **app password** for IMAP/SMTP. Save both in Bitwarden.
3. **A Google Cloud project:** enable the Google Sheets API, create a service account, download its JSON key and save it in Bitwarden. Create a Sheet and share it with the service account's email.
4. **`EXTRACTOR_API_KEY`** in `.env` (a long random value, also saved in Bitwarden).
5. `docker compose up`, then open n8n at `http://localhost:5678`, create the owner account, add the credentials and import the workflow JSON.

**Also due during M7:** the **Anthropic API key expires around 29 October 2026** and must be renewed.

## 9. How we'll know M7 is done

1. **Stage A:** pytest passes; `docker compose up` starts both services; `curl` with the sample invoice to `localhost` (or via n8n) returns the extracted JSON; Langfuse shows the trace (no content). Commit.
2. **Stage B (the milestone test):** email a fictional invoice to the test mailbox → a Sheet row **within a minute**. Email the bad-maths invoice → a flagged row **and** a reviewer email. Email a damaged PDF → a "failed" row plus an email. Email the same invoice twice → still one row (updated). An email without an attachment → ignored. Commit, including the workflow JSON.
3. **Stage C:** a corrected test row → a private eval case → the eval runs on it. Commit.

## 10. Questions for the reviewer

1. Is the three-stage split right, and is Stage C (corrections → eval cases) in scope for M7, or after M8?
2. Intake: IMAP/SMTP with a Gmail app password (simpler) vs the Gmail OAuth nodes (more "proper", harder for a beginner). Which would you choose for M7, and should it change for M8?
3. Google Sheets: a service account plus sharing, or OAuth? Any POPIA concern with the Sheet in the client's own Google account?
4. API security for M7: one internal API key on a private Docker network. Is that enough until M8 adds per-client keys and HTTPS?
5. Is a single worker plus a process lock acceptable for now (invoice volumes are small), or should the duplicate store move to SQLite in M7?
6. The reviewer alert email: is "minimal content plus a Sheet link" the right balance, or should it contain no extracted values at all?
7. Anything missing for the "email yourself an invoice → Sheet within a minute" test, e.g. handling emails with several attachments, or inline images in the email body?
