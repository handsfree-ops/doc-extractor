# Milestone 8 plan: deploy, go-live checklist and demo

**Status:** proposal (v1). **Nothing is built yet.** Please review it critically.

---

## 1. Background for the reviewer

**The project.** A configurable document data extraction product for a small South African AI automation agency (HandsFree Ops). Documents arrive by email; Claude (`claude-sonnet-5`) extracts structured fields with confidence levels; YAML-driven checks flag anything uncertain or inconsistent; results land in a Google Sheet and the reviewer is emailed when something needs a person. One codebase serves many clients and document types (config only). There are two document types so far: supplier invoices and receipts.

**The owner** is a beginner programmer on Windows, and the only person running the agency. So the plan must be simple to operate, with step-by-step docs.

**Architecture rules:** no client- or document-specific logic in Python; all Claude calls go through `llm.py`; all Langfuse calls go through `tracing.py`; **POPIA** (no content, file names or values in Langfuse or logs unless `trace_content: true`; `output/` and `inbox/` never committed); offline tests; secrets only in `.env`.

**What exists (M1–M7, committed):**
- **The Python engine:** extraction, checks, duplicate memory (a JSON file), Excel workbook, inbox mode, and the eval command (invoices 189/189 and receipts 132/132 fields on synthetic sets).
- **A web API (FastAPI)**, `POST /extract/{client_id}`: an `X-API-Key` check, a client-ID allow-pattern, upload limits, a random temp name that's deleted afterwards, a daily cap per client (429), one document at a time (a lock, 1 worker), and error codes without content.
- **`docker-compose.yml`:** `extractor` (the API) plus `n8n` pinned to 2.42.6, both published on 127.0.0.1 only; n8n keeps no data from successful runs and keeps failed runs for 72 h; `N8N_ENCRYPTION_KEY` in `.env`; volumes for `output/` and n8n data.
- **n8n workflows** (`n8n/workflows/*.json`): IMAP trigger (test Gmail with an app password) → attachment filter (types, a >10 guard, small-image skip) → API → Google Sheet (service account, **RAW** cell format, append-or-update on `document_id`) → minimal reviewer email; failed files get a "failed" row plus an email; an error workflow emails the agency.
- **Verified live (M7)**, on the owner's laptop: emailed invoice → Sheet row within about a minute; two attachments → two rows; a resend updates the row; a damaged PDF gives a failed row with a plain-language reason; an email without an attachment is ignored.

**Notes carried into M8 from earlier reviews:**
- Real client mailboxes need **OAuth**: many SA SMEs use **Microsoft 365** (no basic-auth IMAP), so use n8n's Outlook/Microsoft nodes, or Gmail OAuth for Google Workspace.
- **Per-client API keys and HTTPS.**
- **The operator agreement** names Google, Anthropic, Langfuse and the hosting provider as **sub-processors**, with data stored outside SA.
- **Spam filtering** on intake mailboxes (the first M7 test email went to Spam).
- Stage C of M7 (corrections → private eval cases) starts with the first pilot client.
- **Not yet tested live:** the signature-logo filter, the >10-attachments guard, and the daily cap via email.

## 2. Milestone 8 goal (from docs/MILESTONES.md)

> Deploy the container (Railway/Render to start, or AWS `af-south-1` Cape Town for clients who want data in SA), with that client's own API keys and Langfuse project. Write the go-live checklist. Record the demo (see `DEMO.md`).

## 3. Key decision: where and how to host

| Option | Pros | Cons |
|---|---|---|
| **A. A small Linux VPS running the same `docker compose`** (e.g. Hetzner/DigitalOcean in the EU, or an SA VPS provider) + **Caddy** for automatic HTTPS | **The same setup as the laptop**, so nothing new to learn; cheap (about US$5–10/month); full control; can be in SA if a client needs it | The owner must look after a server: updates, firewall, backups |
| **B. A PaaS (Railway / Render)** | No server admin; easy HTTPS | n8n needs persistent storage and a different deployment shape per service; a separate config from the laptop; data usually in the US/EU; costs grow with services |
| **C. AWS `af-south-1` (Cape Town), EC2** | Data stored in SA | The most complex for a beginner (VPC, security groups, IAM); higher cost |

**Proposal: Option A**, with the provider and region chosen per client. The default is an EU VPS; an SA VPS or AWS `af-south-1` is used if a client requires local storage.

**An honest residency note:** hosting in SA only keeps **stored** data (result JSON, the n8n database, backups) in SA. Every document is still **processed** by Anthropic (US) and traced to Langfuse (EU, metadata only). The operator agreement must say so whichever host is chosen.

## 4. Key decision: one deployment per client

**Proposal: each client gets its own deployment** (its own VPS, or at least its own compose project with separate volumes and `.env`), with:
- its own **Anthropic workspace** + key + monthly spend limit
- its own **Langfuse project** + keys
- its own `EXTRACTOR_API_KEY` and `N8N_ENCRYPTION_KEY`
- its own client YAML, Google Sheet (in **the client's** Google account) and intake mailbox

**Why:** the simplest isolation (one client's data, keys and failures can never reach another's), clear costs per client, and an easy offboarding (delete one server). Multi-tenant hosting waits until there are enough clients to justify it.

The **agency's own demo/staging deployment** (with `demo_client` and the test mailbox) is built first, and is what M8 actually deploys.

## 5. Stage A: deploy the agency's staging/demo server

**What changes in the repo:**
- **`docker-compose.prod.yml`** (an override file; the laptop setup is unchanged):
  - a **Caddy** service: HTTPS for **n8n only**, on a subdomain (e.g. `n8n.<agency-domain>`), with automatic Let's Encrypt certificates
  - n8n gets `N8N_HOST`, `N8N_PROTOCOL=https`, `WEBHOOK_URL`, `N8N_EDITOR_BASE_URL` and a secure cookie (needed for OAuth callbacks in Stage B)
  - **The API isn't published at all:** n8n reaches it on the internal Docker network. (That removes the need for public per-client API keys; each deployment still has its own key.)
- **`deploy/` scripts and docs:** server setup (create a non-root user, **SSH keys only**, firewall allowing 22/80/443 only, automatic security updates, Docker install), `.env` with `chmod 600`, and the deploy command: `git pull && docker compose -f docker-compose.yml -f docker-compose.prod.yml up --build -d`.
- **n8n security:** a strong owner password **plus n8n's built-in MFA**; only HTTPS; a check that public sign-up is closed.
- **Backups:** a nightly copy of the `output/` folder and the n8n data volume (and the encryption key in Bitwarden). These are encrypted, kept for 14 days, and stored with the same provider in the same region. Restoring is tested once. POPIA: backups contain personal information, so they follow the same retention.
- **Monitoring:**
  - Docker restart policies and health checks (already there)
  - a free external **uptime check** on the n8n URL (e.g. UptimeRobot)
  - the existing **error-alert workflow**
  - a **daily heartbeat**: n8n emails the agency "still alive, N documents yesterday" (counts only)
  - a **disk-space alert**

**The domain:** buy one (e.g. a `.co.za`, about R150/year) or use a subdomain of the agency's existing domain.

## 6. Stage B: client onboarding (the go-live checklist and OAuth intake)

**`docs/GO_LIVE_CHECKLIST.md`** (new), a step-by-step runbook for each new client. Sections:

1. **Agreement and POPIA:** a signed operator agreement naming the sub-processors (Anthropic US, Langfuse EU, Google, the host and region); the retention decision (with the SARS 5-year warning: this system isn't the archive); whether `trace_content` stays off (the default).
2. **Accounts and keys:** an Anthropic workspace + key (expiry date + calendar reminder) + spend limit; a Langfuse project; a new `EXTRACTOR_API_KEY` and `N8N_ENCRYPTION_KEY`; everything in Bitwarden.
3. **Config:** the client YAML (document type, `max_documents_per_day`, timezone, allowed extensions incl. `.heic` if they use iPhones, retention).
4. **Intake mailbox via OAuth:**
   - **Microsoft 365:** an app registration in the client's Microsoft Entra ID (the client's admin consents), n8n's **Microsoft Outlook Trigger** credential, and a dedicated shared mailbox.
   - **Google Workspace:** a Gmail OAuth credential.
   - Both need n8n's public HTTPS callback URL (Stage A).
5. **Spam and allowed senders:** filters for the client's known suppliers; "check the Spam folder" goes into the reviewer's routine.
6. **The Sheet:** in the client's Google account, shared with the service account (they can revoke it), the header row, **Cell Format RAW**, and "Column to match on" = `document_id`.
7. **Acceptance test:** 20–50 of the client's own documents (with consent), the eval-style comparison, and a review of flags with the client. **Go live only after sign-off.**
8. **Handover:** a reviewer quick guide (what the flags mean, what to do with "failed", forwarding to reprocess).
9. **Offboarding:** revoke keys, delete the server and backups after the agreed period, and give the client their Sheet.

**Proving OAuth needs a real Microsoft 365 or Workspace tenant.** Proposal: write the steps now, and **verify them with the first pilot client** (or with a free Microsoft 365 developer tenant if one is easy to get). Stage A keeps the IMAP test mailbox for the demo.

## 7. Stage C: the demo recording

Update `docs/DEMO.md` for the M7 flow and record it:
- Forward 6–8 fictional invoices (PDFs, a real **phone photo of a printed invoice**, a messy one) to the demo mailbox.
- The Google Sheet fills in within about a minute.
- A flagged row and the reviewer's email: "your team checks two instead of typing eight".
- Optionally, the Langfuse dashboard for technical buyers.

Recorded at 1080p, with fictional data only, and a 30-second cut for LinkedIn. **This uses the deployed server**, so the demo doesn't depend on the laptop being on.

**Also live-tested in Stage C:** the signature-logo filter, the >10-attachments guard and the daily cap via email (on the staging server, with fictional files).

## 8. Files that change

| File | Change |
|---|---|
| `docker-compose.prod.yml` (**new**) | Caddy, n8n public-URL settings, no published API port |
| `deploy/Caddyfile`, `deploy/SERVER_SETUP.md`, `deploy/backup.sh` (**new**) | Server setup, HTTPS, backups |
| `n8n/workflows/heartbeat.json` (**new**) | The daily "still alive" email (counts only) |
| `docs/GO_LIVE_CHECKLIST.md` (**new**) | The client onboarding runbook |
| `docs/DEMO.md` | Updated for the email → Sheet flow |
| `docs/SETUP.md`, `CLAUDE.md`, `docs/MILESTONES.md` | Deploy commands, status |
| `src/` | **No changes expected.** If one is needed (e.g. a heartbeat count endpoint), it's flagged in review first. |

## 9. How we'll know M8 is done

1. **Stage A:** the staging server runs the stack. n8n is reachable **only** at `https://n8n.<domain>` (with a valid certificate and MFA login); the API isn't reachable from the internet (checked from outside); a test email → Sheet row works **with the laptop switched off**; a backup is taken and a test restore works; the uptime check and heartbeat emails arrive.
2. **Stage B:** `GO_LIVE_CHECKLIST.md` is complete and walked through once for `demo_client` as a dry run.
3. **Stage C:** the demo is recorded from the server, and the three not-yet-live-tested guards are tested live.
4. Commit.

## 10. Questions for the reviewer

1. Hosting: a VPS + docker compose + Caddy (Option A), or would you choose a PaaS (B) for a beginner running it alone? Which EU provider and which SA option would you suggest?
2. One deployment per client: is that right at this stage, or is a single shared server with separate compose projects per client acceptable for the first 2–3 clients?
3. Should n8n's editor be public (HTTPS + MFA, needed for OAuth callbacks), or reachable only through a private tunnel (e.g. Tailscale), with OAuth done another way?
4. OAuth intake: is writing the Microsoft 365/Workspace steps now, and verifying them with the first pilot, acceptable?
5. Backups: is a nightly encrypted copy kept for 14 days enough? Where should it be stored to keep it simple but safe?
6. Anything missing from the go-live checklist for SA SMEs (e.g. POPIA's Information Officer registration, breach-notification steps, the client's own records)?
