# doc-extractor

Configurable AI document data extraction. Documents (PDF or photo) in → structured data out, with uncertain fields flagged for human review. One codebase; each client and document type is a YAML file.

```
python -m extractor.cli samples/sample_invoice.pdf --client demo_client
```

| Read this | For |
|---|---|
| `docs/SETUP.md` | Accounts and software, step by step |
| `docs/PLAN.md` | Architecture, tool choices, POPIA |
| `docs/MILESTONES.md` | The build plan, and how to test each step |
| `docs/DEMO.md` | The 2-minute client demo |
| `CLAUDE.md` | Rules Claude Code follows in this repo |

**Add a client:** copy `configs/clients/demo_client.yaml`, rename it, change `client_id`.
**Add a document type:** copy `configs/document_types/supplier_invoice.yaml` and edit the fields.
