# Architecture and tool choices

## The decision in one line
**Build the extraction engine in Python, calling the Claude API directly. Add n8n later only as the "plumbing" that brings documents in and sends results out.** No Agent SDK for this product.

## Why: the options compared

| Option | Good at | Weak at | Verdict |
|---|---|---|---|
| **n8n only** (low-code) | Fast to wire up email/Drive triggers and Google Sheets; visual, easy to show clients | Per-client configuration means copying workflows; hard to version, test and roll out one fix to 50 clients; review/validation logic gets messy in nodes | Good glue, poor product core |
| **Python + Claude API** (this repo) | One codebase + YAML per client; testable; version-controlled in GitHub; full control over prompts, validation, privacy and tracing | You write code (Claude Code does most of it); no visual editor | **Chosen for the core** |
| **Claude Agent SDK** | Open-ended tasks where the steps vary: agent decides what to do next, uses tools, loops | Extraction is a *fixed* path: read → extract → check → save. An agent loop adds cost, latency and unpredictability for no gain | Save it for the inbox-triage or lead-response agents |
| **Hybrid** (Python core + n8n glue) | Best of both: the product stays in code; each client's intake (Gmail, Outlook, WhatsApp, Drive) is a small n8n workflow that calls the engine | Two things to run | **Where we end up by Milestone 7** |

This matches the rule you already adopted: use a plain **workflow** for fixed processes and call the model only at the step that needs judgment (reading the document).

## How it works

```
                 configs/clients/<client>.yaml        configs/document_types/<type>.yaml
                 (who, model, limits, privacy)        (which fields, rules, prompt hints)
                              │                                    │
                              └──────────────┬─────────────────────┘
                                             ▼
 PDF / photo ──► 1. Load & check file ──► 2. Claude reads it ──► 3. Review flags ──► 4. Save
                  (type, size, ID hash)     (forced JSON via        (low confidence,     JSON (M1)
                                             tool call, each         missing required,    Excel (M3)
                                             field has a             maths checks (M2))   Sheets/API (M7)
                                             confidence)
                                             │
                                             ▼
                                  Langfuse trace, tagged client:<id>
                                  (tokens, timing, flags; no document content by default)
```

### Key design choices
- **Configuration, not code, defines a product.** A document type is a YAML file listing fields. A client is a YAML file naming the document type, model and privacy settings. A new client or a new document type (receipts, CVs) should need **zero Python changes**. Milestone 6 proves it.
- **Claude reads PDFs and photos directly.** No separate OCR service to pay for, host or send data to.
- **Structured output by forced tool call.** The schema is generated from the YAML, so Claude must return exactly our fields, each as `{value, confidence, note}`.
- **Two layers of "should a human check this?"**
  1. The model's own confidence per field (Milestone 1). Useful, but a model can be confidently wrong.
  2. Hard checks that don't depend on the model (Milestone 2): do the line items add up to the subtotal? Is VAT 15% of the subtotal? Is the VAT number 10 digits starting with 4? These catch the errors that matter most for invoices.
  Milestone 5 measures whether the flags actually catch the mistakes.
- **Tracing from day one.** Every document is one Langfuse trace tagged `client:<client_id>` and `doctype:<type>`, with the client ID also set as the Langfuse "user", so the Users view becomes a per-client view (cost, volume, errors).

## POPIA and privacy (built in, not bolted on)

Invoices contain personal information: names of sole proprietors, contact details, sometimes bank details. POPIA also protects juristic persons (companies), which is unusual internationally.

| Principle | What the system does |
|---|---|
| **Roles** | Your client is the *responsible party*; you are the *operator* processing on their behalf. You need a written agreement (your data-processing addendum) covering security and what you may do with the data. |
| **Minimality** | Only configured fields are extracted. Langfuse gets metadata only (`trace_content: false` default): no file names, no document, no extracted values. A test checks this. |
| **Cross-border transfer (s72)** | Documents go to Anthropic (US) for processing and traces to Langfuse (choose the **EU** region). Tell clients this in your addendum and rely on appropriate contractual safeguards. Check Anthropic's current commercial terms and data-retention policy and ask about zero-data-retention if a client needs it. |
| **Security** | Keys only in `.env` (never in GitHub); per-client API keys/workspaces with spend limits; client documents and outputs are git-ignored. |
| **Retention** | Decide per client how long originals and outputs are kept, and delete on schedule (added in Milestone 4). |

*This is practical guidance, not legal advice; have your client agreement and addendum reviewed once.*

## What we're deliberately NOT building yet
A web dashboard, a database, user logins, multi-tenant hosting, the command center. Per your launch plan, those come when a paying client needs them.
