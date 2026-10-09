"""Command-line entry point.

Usage (from the project folder, with the virtual environment active):

    python -m extractor.cli samples/sample_invoice.pdf --client demo_client
    python -m extractor.cli --folder inbox/demo_client --client demo_client

It prints a readable summary, saves the full result as JSON under
output/<client_id>/json/, and rebuilds the Excel workbook
output/<client_id>/<client_id>_results.xlsx.
With --folder, files are also moved to processed/ or failed/ (see batch.py).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dotenv import load_dotenv

from .batch import BatchSummary, InboxBusyError, estimate_cost, run_folder
from .config import load_client, load_model_info
from .files import InputFileError
from .llm import ExtractionError, FatalAPIError, TemporaryAPIError, make_client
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


def print_batch_summary(s: BatchSummary, model: str) -> None:
    prices = load_model_info()
    cost = estimate_cost(model, s.input_tokens, s.output_tokens, prices)
    cost_text = f"~US${cost:.3f} (estimate)" if cost is not None else "cost unknown (model not in configs/models.yaml)"
    print("=" * 60)
    print("Run summary")
    print(f"  Processed:          {s.processed}  ({s.flagged} need review)")
    print(f"  Failed:             {s.failed}  (moved to failed/, with a note)")
    print(f"  Left for retry:     {s.left_for_retry}")
    print(f"  Tokens:             {s.input_tokens} in / {s.output_tokens} out, {cost_text}")
    if s.deleted_by_retention:
        print(f"  Retention:          deleted {s.deleted_by_retention} old original file(s)")
    for note in s.notes:
        print(f"  ⚠ {note}")
    if s.stopped_early:
        print(f"  ✗ STOPPED EARLY: {s.stopped_early}")
    print("=" * 60)


def _report(kind: str, path: Path, detail) -> None:
    """Live progress while a folder is processed."""
    if kind == "processed":
        print_summary(detail)
    elif kind == "failed":
        print(f"\n✗ {path.name} → failed/: {detail}", file=sys.stderr)
    elif kind == "retry":
        print(f"\n↻ {path.name} left in the inbox: {detail}", file=sys.stderr)
    else:
        print(f"\n⚠ {detail}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract structured data from documents.")
    parser.add_argument("files", nargs="*", help="PDF or image file(s) to process")
    parser.add_argument("--folder", help="process every file in this inbox folder, then sort them")
    parser.add_argument("--client", required=True, help="client_id, matching configs/clients/<client_id>.yaml")
    parser.add_argument("--debug", action="store_true", help="crash with a full stack trace on unexpected errors")
    args = parser.parse_args(argv)
    if bool(args.files) == bool(args.folder):
        parser.error("give either file(s) or --folder, not both")

    load_dotenv()  # reads API keys from the .env file into the environment
    client, doc_type = load_client(args.client)
    tracer = Tracer()
    print(f"Client: {client.display_name} | Document type: {doc_type.name} | Model: {client.model}")
    print(f"Langfuse tracing: {'ON' if tracer.enabled else 'OFF (no LANGFUSE keys in .env)'}")

    anthropic_client = make_client()
    failures = 0
    if args.folder:
        try:
            summary = run_folder(args.folder, client, doc_type, anthropic_client=anthropic_client, tracer=tracer,
                                 report=_report, debug=args.debug)
        except InboxBusyError as exc:
            print(f"✗ {exc}", file=sys.stderr)
            return 1
        print_batch_summary(summary, client.model)
        failures = 1 if summary.stopped_early else 0  # failed files are expected; a stopped run isn't
    else:
        for path in args.files:
            try:
                result = process_document(path, client, doc_type, anthropic_client=anthropic_client, tracer=tracer)
                print_summary(result)
            except (InputFileError, ExtractionError, TemporaryAPIError) as exc:
                failures += 1
                print(f"\n✗ {path}: {exc}", file=sys.stderr)
            except FatalAPIError as exc:
                failures += 1
                print(f"\n✗ STOPPED: {exc}", file=sys.stderr)
                break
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
