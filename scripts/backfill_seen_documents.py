"""Fill the duplicate memory from results that were saved before it existed.

The duplicate check (Milestone 2) remembers every document it processes.
Documents processed earlier (e.g. in Milestone 1) aren't in that memory yet.
This reads output/<client_id>/json/*.json, oldest first, and records them.
Safe to run more than once: already-known documents are left as they are.

    python scripts/backfill_seen_documents.py --client demo_client

POPIA: prints counts only, never supplier names, numbers or amounts.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from extractor.config import load_client
from extractor.pipeline import seen_documents_path
from extractor.validation import SeenDocuments


def backfill(client_id: str) -> tuple[int, int]:
    """Returns (results read, new fingerprints recorded)."""
    client, doc_type = load_client(client_id)
    store_path = seen_documents_path(client)
    json_dir = store_path.parent / "json"

    results = []
    for path in json_dir.glob("*.json"):
        try:
            results.append(json.loads(path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            print(f"  skipped an unreadable result file: {path.name}", file=sys.stderr)
    # Oldest first, so the FIRST time we saw an invoice is the one remembered
    results.sort(key=lambda r: r.get("extracted_at", ""))

    seen = SeenDocuments(store_path)
    before = len(seen.entries)
    for r in results:
        # Rebuild the shape Claude originally returned: {field: {"value": ...}, "line_items": [...]}
        data = {**(r.get("fields") or {}), "line_items": r.get("line_items") or []}
        seen_on = datetime.fromisoformat(r["extracted_at"]).date()
        seen.record(doc_type, data, r["document_id"], seen_on)
    return len(results), len(seen.entries) - before


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record already-processed documents for the duplicate check.")
    parser.add_argument("--client", required=True, help="client_id, matching configs/clients/<client_id>.yaml")
    args = parser.parse_args(argv)
    read, added = backfill(args.client)
    print(f"Read {read} saved result(s); recorded {added} new fingerprint(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
