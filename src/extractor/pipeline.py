"""The pipeline: file in -> structured, review-flagged result out.

Steps for one document:
  1. Load and check the file.
  2. Send it to Claude with the schema built from the document-type config.
  3. Decide which fields need a human to look at them:
     a. Claude's own confidence (Milestone 1)
     b. the validation checks from the YAML (Milestone 2, see validation.py)
  4. Save the result as JSON, and remember it for the duplicate check.

Milestone 3 adds the spreadsheet at step 4.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .config import PROJECT_ROOT, ClientConfig, DocumentType, DuplicateCheck
from .files import load_document
from .llm import call_claude
from .schema import build_system_prompt, build_tool, normalise_answer
from .tracing import Tracer
from .validation import ReviewFlag, SeenDocuments, local_today, run_checks


def is_wrong_document_type(data: dict) -> bool:
    return data.get("document_matches_type") is False


def find_review_flags(doc_type: DocumentType, data: dict) -> list[ReviewFlag]:
    """Milestone 1 rules: flag anything Claude isn't sure about or couldn't find."""
    if is_wrong_document_type(data):
        # One clear flag is enough. "Required field missing" x 6 for a letter
        # that was never an invoice would just be noise in the review queue.
        return [ReviewFlag("document", f"Does not look like a {doc_type.name.replace('_', ' ')}")]

    flags: list[ReviewFlag] = []
    for field in doc_type.fields:
        item = data.get(field.name) or {}
        value, confidence = item.get("value"), item.get("confidence", "low")
        note = (item.get("note") or "").strip()
        if field.required and value in (None, ""):
            flags.append(ReviewFlag(field.name, "Required field missing" + (f": {note}" if note else "")))
        elif not field.flag_on_confidence:
            continue  # a suggestion, not printed on the document: don't flag uncertainty
        elif value in (None, "") and note:
            # Claude saw something it couldn't record as a value (e.g. "30 days"
            # instead of a date). Without this, it would be silently dropped.
            flags.append(ReviewFlag(field.name, f"Something was seen but not recorded: {note}"))
        elif value not in (None, "") and confidence != "high":
            flags.append(ReviewFlag(field.name, f"{confidence} confidence" + (f": {note}" if note else "")))

    for i, row in enumerate(data.get("line_items") or [], start=1):
        if row.get("confidence", "low") != "high":
            flags.append(ReviewFlag(f"line_items[{i}]", f"{row.get('confidence', 'low')} confidence"))

    return flags


def process_document(
    path: str | Path,
    client: ClientConfig,
    doc_type: DocumentType,
    *,
    anthropic_client: Any,
    tracer: Tracer,
    save: bool = True,
    today: date | None = None,  # tests pass a fixed date; normally "today" in the client's timezone
    source_name: str | None = None,  # the original file name, if the file was saved under another name (web API)
) -> dict:
    doc = load_document(path, client.allowed_extensions, client.max_file_mb, client.max_image_px)
    today = today or local_today(client.timezone)
    # Display name only (never used as a path): the base name, kept short.
    display_name = Path(source_name).name[:200] if source_name else doc.path.name
    # The duplicate memory is only needed if this document type has a duplicate check.
    uses_duplicates = any(isinstance(c, DuplicateCheck) for c in doc_type.validation)
    seen = SeenDocuments(seen_documents_path(client)) if uses_duplicates else None

    # What Langfuse sees about the input. Never the file itself unless allowed.
    input_summary = {"document_id": doc.document_id, "media_type": doc.media_type, "size_kb": doc.size_kb}
    if client.trace_content:
        input_summary["file_name"] = display_name

    with tracer.document_run(
        client_id=client.client_id,
        document_type=doc_type.name,
        document_id=doc.document_id,
        input_summary=input_summary,
    ) as run:
        with tracer.llm_call(model=client.model, input_summary=input_summary) as generation:
            llm = call_claude(
                anthropic_client,
                model=client.model,
                max_tokens=client.max_tokens,
                system_prompt=build_system_prompt(doc_type),
                content_block=doc.to_content_block(),
                tool=build_tool(doc_type),
            )
            generation.update(
                output=llm.data if client.trace_content else {"fields_returned": len(llm.data)},
                usage_details={"input": llm.input_tokens, "output": llm.output_tokens},
                metadata={"duration_s": llm.duration_s, "stop_reason": llm.stop_reason},
            )

        # Make sure the answer has the expected shape before anything reads it.
        # A malformed field becomes "empty, low confidence" and gets flagged, not a crash.
        data, answer_problems = normalise_answer(doc_type, llm.data)

        flags = find_review_flags(doc_type, data)
        wrong_type = is_wrong_document_type(data)
        if wrong_type:
            # Checks only make sense on the right kind of document.
            check_statuses = {c.name: f"skipped: not a {doc_type.name}" for c in doc_type.validation}
        else:
            check_flags, check_statuses = run_checks(
                doc_type, data, today=today, document_id=doc.document_id, seen=seen
            )
            flags += check_flags
        result = {
            "document_id": doc.document_id,
            "source_file": display_name,
            "client_id": client.client_id,
            "document_type": doc_type.name,
            "extracted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "model": client.model,
            "needs_review": bool(flags),
            "review_flags": [_flag_entry(f) for f in flags],
            "checks": check_statuses,  # audit trail: what was verified (local only, never traced)
            "fields": {f.name: data.get(f.name) for f in doc_type.fields},
            "line_items": data.get("line_items", []),
            "answer_problems": answer_problems,  # repairs to Claude's answer shape (field names only)
            "usage": {"input_tokens": llm.input_tokens, "output_tokens": llm.output_tokens, "seconds": llm.duration_s},
        }

        # The trace output: review outcome only (safe), plus values if allowed.
        run.update(
            output={
                "needs_review": result["needs_review"],
                "flag_count": len(flags),
                "flagged_fields": [f.field for f in flags],
                "answer_problems": len(answer_problems),  # a count only
                **({"fields": result["fields"]} if client.trace_content else {}),
            }
        )

    if save:
        result["saved_to"] = str(save_result(result, client))
        # Only remember the document once its result is safely saved
        # (and never a document of the wrong type: it isn't an invoice to match against).
        if seen is not None and not wrong_type:
            seen.record(doc_type, data, doc.document_id, today)
    return result


def _flag_entry(flag: ReviewFlag) -> dict:
    entry = {"field": flag.field, "reason": flag.reason}
    if flag.duplicate_of:
        entry["duplicate_of"] = flag.duplicate_of
    return entry


def client_output_dir(client: ClientConfig) -> Path:
    """output/<client_id>/: everything produced for one client (never committed)."""
    return PROJECT_ROOT / client.output_dir / client.client_id


def seen_documents_path(client: ClientConfig) -> Path:
    """Where the duplicate memory for this client lives."""
    path = client_output_dir(client) / "seen_documents.json"
    # Before M6 the file was called seen_invoices.json: carry it over once,
    # so clients keep their duplicate history.
    old = path.with_name("seen_invoices.json")
    if old.exists() and not path.exists():
        old.rename(path)
    return path


def save_result(result: dict, client: ClientConfig) -> Path:
    out_dir = client_output_dir(client) / "json"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{result['document_id']}.json"
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    return out_path
