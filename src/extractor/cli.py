"""Command-line entry point.

Usage (from the project folder, with the virtual environment active):

    python -m extractor.cli samples/sample_invoice.pdf --client demo_client

It prints a readable summary, saves the full result as JSON under
output/<client_id>/json/, and rebuilds the Excel workbook
output/<client_id>/<client_id>_results.xlsx.
"""

from __future__ import annotations

import argparse
import sys

from dotenv import load_dotenv

from .config import load_client
from .files import InputFileError
from .llm import ExtractionError, make_client
from .pipeline import process_document
from .spreadsheet import WorkbookLockedError, build_workbook
from .tracing import Tracer

ICON = {"high": "✓", "medium": "?", "low": "✗"}


def print_summary(result: dict) -> None:
    print(f"\nDocument {result['document_id']}  ({result['source_file']})")
    print("-" * 60)
    for name, item in result["fields"].items():
        item = item or {}
        conf = item.get("confidence", "low")
        print(f"  {ICON.get(conf, '?')} {name:<22} {item.get('value')!s:<34} [{conf}]")
    rows = result["line_items"]
    if rows:
        print(f"\n  Line items: {len(rows)}")
        for row in rows:
            print(f"    - {row.get('description')!s:<34} qty {row.get('quantity')}  total {row.get('line_total')}")
    print()
    if result["needs_review"]:
        print("  ⚠ NEEDS HUMAN REVIEW:")
        for flag in result["review_flags"]:
            print(f"    • {flag['field']}: {flag['reason']}")
    else:
        print("  ✓ All fields confident. No review needed.")
    u = result["usage"]
    print(f"\n  Tokens: {u['input_tokens']} in / {u['output_tokens']} out, {u['seconds']}s")
    if "saved_to" in result:
        print(f"  Saved: {result['saved_to']}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract structured data from a document.")
    parser.add_argument("files", nargs="+", help="PDF or image file(s) to process")
    parser.add_argument("--client", required=True, help="client_id, matching configs/clients/<client_id>.yaml")
    args = parser.parse_args(argv)

    load_dotenv()  # reads API keys from the .env file into the environment
    client, doc_type = load_client(args.client)
    tracer = Tracer()
    print(f"Client: {client.display_name} | Document type: {doc_type.name} | Model: {client.model}")
    print(f"Langfuse tracing: {'ON' if tracer.enabled else 'OFF (no LANGFUSE keys in .env)'}")

    anthropic_client = make_client()
    failures = 0
    for path in args.files:
        try:
            result = process_document(path, client, doc_type, anthropic_client=anthropic_client, tracer=tracer)
            print_summary(result)
        except (InputFileError, ExtractionError) as exc:
            failures += 1
            print(f"\n✗ {path}: {exc}", file=sys.stderr)
    tracer.flush()

    # Rebuild the Excel workbook once, from all saved results (Milestone 3).
    try:
        s = build_workbook(client, doc_type)
        print(f"Workbook: {s.path}  ({s.documents} document(s), {s.need_review} need review)")
    except WorkbookLockedError as exc:
        # Not a failure: the JSON results are saved; the workbook catches up next run.
        print(f"⚠ {exc}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
