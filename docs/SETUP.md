# Setup guide: accounts and software

Budget about 1–2 hours. Do the steps in order. Store every password and key in your password manager as you go.

---

## Part A: Accounts

### A1. Password manager + 2FA (first!)
Pick Bitwarden or 1Password. Turn on two-factor authentication (an authenticator app, not SMS) for every account below.

### A2. GitHub
1. Sign up at github.com (use your business email if you have it).
2. Settings → Password and authentication → enable 2FA.
3. You'll create a **private** repository for this project in Part C.

### A3. Anthropic (Claude API), separate from your Claude.ai subscription
1. Go to **console.anthropic.com** and sign up.
2. **Billing**: add a card and buy a small amount of prepaid credit (testing this project costs very little per invoice).
3. **Settings → Limits**: set a monthly spend limit you're comfortable with.
4. **Workspaces**: create one called `dev`. Later each client gets its own workspace with its own key and limit (per your client-isolation plan).
5. **API Keys → Create Key** in the `dev` workspace, name it `doc-extractor-dev`. Copy it straight into your password manager: it's shown only once.

### A4. Langfuse (tracing)
1. Go to **cloud.langfuse.com** (the **EU** region; better for POPIA) and sign up. The free tier is enough for now.
2. Create an organisation (your agency name) and a project called `doc-extractor-dev`.
3. Project **Settings → API Keys → Create**. Save the public key (`pk-lf-...`) and secret key (`sk-lf-...`).
4. Later: one Langfuse project per client, so their traces and access are separate.

---

## Part B: Software on your laptop

### B1. Python 3.12
- **Windows:** python.org → Downloads → Python 3.12.x installer. **Tick "Add python.exe to PATH"** on the first screen.
- **Mac:** python.org → Downloads → macOS installer.
- Check: open a terminal (Windows: PowerShell) and run `python --version` (Mac: `python3 --version`).

### B2. Git
- **Windows:** git-scm.com → Download → accept the defaults.
- **Mac:** run `git --version`; if missing, macOS offers to install it.
- Tell Git who you are:
  ```
  git config --global user.name "Your Name"
  git config --global user.email "you@yourdomain.co.za"
  ```

### B3. VS Code
code.visualstudio.com → install → open it → Extensions (left sidebar) → install **Python** (by Microsoft).

### B4. Claude Code
Follow the official install steps at **docs.claude.com/en/docs/claude-code/setup** for your OS, then run `claude` in a terminal and log in.

### B5. Later (not needed until Milestone 7)
Docker Desktop and n8n. Skip them for now.

---

## Part C: Get this project running

1. **Get the code:** clone it from GitHub (`git clone https://github.com/handsfree-ops/doc-extractor.git`) somewhere sensible, e.g. `Documents/Automations/`.
2. **Open it in VS Code:** File → Open Folder → pick `doc-extractor`. Open the built-in terminal: View → Terminal.
3. **Create a virtual environment**: a private box of libraries just for this project:
   ```
   python -m venv .venv
   ```
   (Mac: `python3 -m venv .venv`)
   *Windows with more than one Python installed (e.g. MSYS2)?* `python` may start the wrong one, and the venv then has a `bin` folder instead of `Scripts`. Use the official Python explicitly: `py -3.12 -m venv .venv`.
4. **Activate it** (do this every time you open a new terminal):
   - Windows: `.venv\Scripts\activate`
   - Mac: `source .venv/bin/activate`

   Your prompt now starts with `(.venv)`.
   *Windows error "running scripts is disabled"?* Run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, answer Y, try again.
5. **Install the project and its libraries:**
   ```
   pip install -e ".[dev]"
   ```
6. **Add your keys:** copy `.env.example` to a new file called `.env` and paste in your Anthropic and Langfuse keys.
7. **Run the free offline tests** (no API calls):
   ```
   pytest
   ```
   Expect all tests to pass (126 as of Milestone 7).
8. **Put it on GitHub (private)** (only when starting a new repository; skip this if you cloned it):
   ```
   git init
   git add .
   git commit -m "Milestone 1: first extraction"
   ```
   Then on github.com: New repository → name `doc-extractor` → **Private** → create, and run the two "push an existing repository" commands it shows you.
   Check that `.env` did **not** appear on GitHub. (`.gitignore` prevents it.)

You're ready to run it: see the commands in the [README](../README.md) and the status in [`MILESTONES.md`](MILESTONES.md). For the web API, n8n email intake and the Google Sheet, continue with Part D.

---

## Part D: Milestone 7 setup (Docker, the web API and n8n)

**Stage A: Docker and the API** (do this first)

### D1. Docker Desktop
1. docker.com → Download **Docker Desktop for Windows** → install with the defaults (it uses **WSL 2**; allow it to install or enable it if asked) → **restart** the computer.
2. Open Docker Desktop once and wait until it says the engine is running. (It must be running whenever you use `docker compose`.)
3. Licence: Docker Desktop is free for small businesses under Docker's licence terms. Check the current terms when installing.
4. Check: in the VS Code terminal, `docker --version` and `docker compose version` both print a version.

### D2. Two new secrets in `.env`
1. Generate two long random values (run it twice; the venv must be active):
   ```
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
2. Add them to `.env` (see `.env.example`): `EXTRACTOR_API_KEY=` (the first one) and `N8N_ENCRYPTION_KEY=` (the second one).
3. **Save both in Bitwarden** ("doc-extractor: EXTRACTOR_API_KEY" and "n8n encryption key"). **Never change or lose `N8N_ENCRYPTION_KEY`:** n8n uses it to encrypt the credentials it stores.

### D3. Start everything
```
docker compose up --build -d
```
The first time, this downloads and builds for a few minutes. Then:
- `docker compose ps` shows **extractor** and **n8n** as running ("healthy" for the extractor after about 30 s).
- http://localhost:8000/health in a browser shows `{"status":"ok"}`.
- http://localhost:5678 shows n8n's first-time setup page (you'll use it in Stage B).

Both are reachable **only from this computer** (`127.0.0.1`), not from your network.

### D4. Test the API with a fictional invoice (about 2 US cents)
Replace `<your key>` with your `EXTRACTOR_API_KEY`:
```
curl.exe -s -H "X-API-Key: <your key>" -F "file=@samples/sample_invoice.pdf" http://localhost:8000/extract/demo_client
```
You get the extracted data back as JSON. (In PowerShell, use `curl.exe`, not `curl`.)

### D5. Everyday Docker commands
- Stop: `docker compose down` (your n8n data is kept in a Docker volume)
- After changing Python code: `docker compose up --build -d`
- After changing only `configs/`: `docker compose restart extractor`
- See the API's log: `docker compose logs -f extractor` (Ctrl+C to stop watching)

### POPIA notes for Docker and n8n
- The image never contains `.env`, `inbox/`, `output/` or test documents (`.dockerignore`).
- The API deletes every upload after processing. Results go to `output/` (gitignored), as for command-line runs.
- **n8n keeps each run's data (including attachments and the API's reply) unless told otherwise.** `docker-compose.yml` sets it to keep **nothing** from successful runs and to keep failed runs for **72 hours** only, with automatic pruning (`EXECUTIONS_DATA_*` settings). Don't change these without a reason.

**Stage B: email intake, Google Sheet and alerts**

### D6. A dedicated test mailbox (never a personal one)
1. Create a new Gmail account (e.g. `handsfreeops.test@gmail.com`). Save the password in Bitwarden.
2. Turn on **2-Step Verification** (myaccount.google.com → Security). Add a recovery phone and recovery email.
   *Brand-new accounts may show "We couldn't verify it's you" for a few days: stop retrying, use the account normally from the same browser/Wi-Fi, try again later.*
3. Create an **app password**: https://myaccount.google.com/apppasswords → name `n8n` → save the 16 letters (no spaces) in Bitwarden.
4. IMAP is always on for new Gmail accounts (Settings → Forwarding and POP/IMAP shows no on/off switch).
5. **Spam:** a new mailbox puts emails with attachments into Spam, and **n8n only reads the Inbox**. For every expected sender: search `from:<sender>` → filter icon → **Create filter** → **Never send it to Spam**.

### D7. Google Sheet + service account (no billing needed)
1. console.cloud.google.com → New project `doc-extractor-dev` → enable **Google Sheets API** and **Google Drive API**.
2. IAM & Admin → Service Accounts → Create `n8n-sheets` (no roles) → Keys → Add key → JSON. Paste the file's contents into a **Bitwarden secure note**, then delete the downloaded file.
3. Create the Sheet, rename the tab to `Results`, and paste the header row (tab-separated):
   `document_id status needs_review received_at sender file_name flags supplier_name supplier_vat_number invoice_number invoice_date due_date currency subtotal_excl_vat vat_amount total_amount duplicate_of`
4. **Share** the Sheet with the service account's email as **Editor** (untick "Notify people").
   For a real client: the Sheet lives in **the client's own** Google account; they share it with the service account and can revoke it any time.

### D8. n8n: owner account and credentials
Open http://localhost:5678, create the owner account (password in Bitwarden). Then **Overview → Credentials → Create credential**, using these exact names (the workflow files refer to them):

| Credential type | Name | Settings |
|---|---|---|
| Google Service Account API | `Google Sheets (service account)` | Email from the key; Private Key = everything from `-----BEGIN PRIVATE KEY-----` to `-----END PRIVATE KEY-----\n` (without the quotes) |
| Header Auth | `Extractor API key` | Name `X-API-Key`, Value = `EXTRACTOR_API_KEY` from `.env` |
| IMAP | `Test mailbox (IMAP)` | user = mailbox address, password = app password, host `imap.gmail.com`, port 993, SSL on |
| SMTP | `Test mailbox (SMTP)` | user = mailbox address, password = app password, host `smtp.gmail.com`, port 465, SSL on |

### D9. Import and connect the workflows
1. **Create → Workflow → ⋯ (top left, next to the name) → Import from File…**: first `n8n/workflows/error_alerts.json`, then `n8n/workflows/invoice_intake.json`. Save each.
2. **Error alerts:** in "Alert the agency", set the SMTP credential, From = mailbox, To = the agency's alert address → Save → **Publish** (an error workflow must be published before it can be selected).
3. **Invoice intake:**
   - **Write to Google Sheet:** credential; Document = the Sheet's URL (By URL); Sheet = `Results`; Mapping Column Mode = **Map Automatically**; **Column to match on = `document_id`** (n8n clears this whenever the Document changes: re-pick it); Options → **Cell Format = "Let n8n format"** (RAW: the default would let a formula in a document run).
   - **Reviewer alerts:** put the Sheet URL in `SHEET_LINK` at the top of the code.
   - **Email the reviewer / Alert the agency:** SMTP credential, From = mailbox, To = reviewer / agency address.
   - **New email:** IMAP credential. Then switch on the three email nodes (click a node, press **D**).
   - **⋯ → Settings → Error Workflow** = "doc-extractor: error alerts" → Save.
   - **Ctrl+S → Publish.** From now on n8n checks the mailbox every minute while Docker runs.

### D10. Testing
- **Without email:** in the intake workflow, click the orange **Execute workflow** button **next to "Test with sample invoices"** (the small ▶ on a node runs only that one node). It sends the 3 PDFs in `samples/` through the API into the Sheet.
- **With email:** send a fictional invoice to the mailbox; a row appears within about a minute. A flagged or failed document also emails the reviewer (check Spam the first time).
- **Troubleshooting:** the workflow's **Executions** tab shows failed runs (kept 72 h). Successful runs are not saved (POPIA). To see one while debugging, temporarily set ⋯ → Settings → *Save successful production executions* = Save, then set it back to **Do not save** and Publish again.

### D11. Reprocessing an email
n8n reacts to **newly arriving** emails and marks them read when it fetches them. An email moved out of Spam, or marked unread, is **not** picked up again. **To reprocess: forward the original email to the mailbox.** The Sheet updates the existing row (matched on `document_id`) instead of adding a duplicate.

---

## Using Claude Code on this project
In the VS Code terminal, inside the project folder, run `claude`. It reads `CLAUDE.md` automatically, so it knows the architecture rules and that you're learning. Good first prompts:
- "Explain how a document flows through this project, file by file."
- "Run the tests and explain what each one checks."
- "Let's start Milestone 2. Read docs/MILESTONES.md and propose a plan before writing code."
