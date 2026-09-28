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

1. **Unzip** `doc-extractor.zip` somewhere sensible, e.g. `Documents/agency/doc-extractor`.
2. **Open it in VS Code:** File → Open Folder → pick `doc-extractor`. Open the built-in terminal: View → Terminal.
3. **Create a virtual environment**: a private box of libraries just for this project:
   ```
   python -m venv .venv
   ```
   (Mac: `python3 -m venv .venv`)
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
   Expect `7 passed`.
8. **Put it on GitHub (private):**
   ```
   git init
   git add .
   git commit -m "Milestone 1: first extraction"
   ```
   Then on github.com: New repository → name `doc-extractor` → **Private** → create, and run the two "push an existing repository" commands it shows you.
   Check that `.env` did **not** appear on GitHub. (`.gitignore` prevents it.)

You're ready for Milestone 1's real test. See `MILESTONES.md`.

---

## Using Claude Code on this project
In the VS Code terminal, inside the project folder, run `claude`. It reads `CLAUDE.md` automatically, so it knows the architecture rules and that you're learning. Good first prompts:
- "Explain how a document flows through this project, file by file."
- "Run the tests and explain what each one checks."
- "Let's start Milestone 2. Read docs/MILESTONES.md and propose a plan before writing code."
