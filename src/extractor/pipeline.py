"""The pipeline: file in -> structured, review-flagged result out.

Steps for one document:
  1. Load and check the file.
  2. Send it to Claude with the schema built from the document-type config.
  3. Decide which fields need a human to look at them.
  4. Save the result as JSON.

Milestone 2 adds maths checks (lines add up, VAT is 15%...) at step 3.
Milestone 3 adds the spreadsheet at step 4.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import PROJECT_ROOT, ClientConfig, DocumentType
from .files import load_document
from .llm import call_claude
from .schema import build_system_prompt, build_tool
from .tracing import Tracer


@dataclass
class ReviewFlag:
    field: str
    reason: str


def find_review_flags(doc_type: DocumentType, data: dict) -> list[ReviewFlag]:
    """Milestone 1 rules: flag anything Claude isn't sure about or couldn't find."""
    flags: list[ReviewFlag] = []

    if data.get("document_matches_type") is False:
        flags.append(ReviewFlag("document", f"Does not look like a {doc_type.name.replace('_', ' ')}"))

    for field in doc_type.fields:
        item = data.get(field.name) or {}
        value, confidence = item.get("value"), item.get("confidence", "low")
        note = (item.get("note") or "").strip()
        if field.required and value in (None, ""):
            flags.append(ReviewFlag(field.name, "Required field missing"))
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
) -> dict:
    doc = load_document(path, client.allowed_extensions, client.max_file_mb)

    # What Langfuse sees about the input. Never the file itself unless allowed.
    input_summary = {"document_id": doc.document_id, "media_type": doc.media_type, "size_kb": doc.size_kb}
    if client.trace_content:
        input_summary["file_name"] = doc.path.name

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

        flags = find_review_flags(doc_type, llm.data)
        result = {
            "document_id": doc.document_id,
            "source_file": doc.path.name,
            "client_id": client.client_id,
            "document_type": doc_type.name,
            "extracted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "model": client.model,
            "needs_review": bool(flags),
            "review_flags": [{"field": f.field, "reason": f.reason} for f in flags],
            "fields": {f.name: llm.data.get(f.name) for f in doc_type.fields},
            "line_items": llm.data.get("line_items", []),
            "usage": {"input_tokens": llm.input_tokens, "output_tokens": llm.output_tokens, "seconds": llm.duration_s},
        }

        # The trace output: review outcome only (safe), plus values if allowed.
        run.update(
            output={
                "needs_review": result["needs_review"],
                "flag_count": len(flags),
                "flagged_fields": [f.field for f in flags],
                **({"fields": result["fields"]} if client.trace_content else {}),
            }
        )

    if save:
        result["saved_to"] = str(save_result(result, client))
    return result


def save_result(result: dict, client: ClientConfig) -> Path:
    out_dir = PROJECT_ROOT / client.output_dir / client.client_id / "json"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{result['document_id']}.json"
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    return out_path
