"""Turning a document-type config into (a) a JSON schema and (b) a prompt.

We ask Claude to answer by "calling a tool" whose input schema we build here.
Forcing a tool call is a reliable way to get back structured JSON that
matches our fields exactly, instead of free text we'd have to parse.

Every top-level field comes back as:
    {"value": ..., "confidence": "high" | "medium" | "low", "note": "..."}
The confidence is what drives the human-review flag.
"""

from __future__ import annotations

from .config import DocumentType, FieldSpec

TOOL_NAME = "record_extraction"

CONFIDENCE_LEVELS = ["high", "medium", "low"]

_JSON_TYPES = {
    "string": {"type": ["string", "null"]},
    "number": {"type": ["number", "null"]},
    "integer": {"type": ["integer", "null"]},
    "date": {"type": ["string", "null"], "description": "YYYY-MM-DD"},
}


def _value_schema(field: FieldSpec) -> dict:
    schema = dict(_JSON_TYPES[field.type])
    schema["description"] = field.description + (" (format YYYY-MM-DD)" if field.type == "date" else "")
    return schema


def build_tool_schema(doc_type: DocumentType) -> dict:
    """Build the JSON schema Claude must fill in."""
    properties: dict = {}
    for field in doc_type.fields:
        properties[field.name] = {
            "type": "object",
            "properties": {
                "value": _value_schema(field),
                "confidence": {"type": "string", "enum": CONFIDENCE_LEVELS},
                "note": {
                    "type": "string",
                    "description": (
                        "Short reason if confidence is not high (e.g. 'blurry', 'partly cut off'). "
                        "Empty if high. Also empty if the field simply isn't on the document. "
                        "If you saw something related that you couldn't record as the value, say what."
                    ),
                },
            },
            "required": ["value", "confidence"],
        }

    required = [f.name for f in doc_type.fields]

    if doc_type.line_items.enabled:
        row_props = {f.name: _value_schema(f) for f in doc_type.line_items.fields}
        row_props["confidence"] = {"type": "string", "enum": CONFIDENCE_LEVELS}
        properties["line_items"] = {
            "type": "array",
            "description": "One entry per row in the document's item table, in order.",
            "items": {
                "type": "object",
                "properties": row_props,
                "required": [f.name for f in doc_type.line_items.fields] + ["confidence"],
            },
        }
        required.append("line_items")

    properties["document_matches_type"] = {
        "type": "boolean",
        "description": f"True if this really is a {doc_type.name.replace('_', ' ')}.",
    }
    required.append("document_matches_type")

    return {"type": "object", "properties": properties, "required": required}


def build_tool(doc_type: DocumentType) -> dict:
    return {
        "name": TOOL_NAME,
        "description": f"Record the data extracted from a {doc_type.name.replace('_', ' ')}.",
        "input_schema": build_tool_schema(doc_type),
    }


def build_system_prompt(doc_type: DocumentType) -> str:
    """The standing instructions sent with every document."""
    return f"""You are a careful data-entry specialist. You extract data from documents exactly as written.

Document type: {doc_type.name}
{doc_type.description.strip()}

General rules:
- Only record what you can actually see in the document. Never guess or invent values.
- If a field is not on the document, set value to null, confidence to "low" and leave the note empty.
- If you can see something related to a field but can't record it as its value, set value to null and explain in the note (a person will review it).
- Confidence:
  - "high": clearly printed and unambiguous.
  - "medium": readable but you had to interpret (unclear layout, partly cut off, handwriting).
  - "low": missing, illegible, or a best guess.
- Dates: YYYY-MM-DD. Numbers: plain decimals with a dot, no currency symbols or thousands separators.
- If the document is not a {doc_type.name.replace('_', ' ')}, set document_matches_type to false.
- Always answer by calling the {TOOL_NAME} tool.

Rules for this document type:
{doc_type.instructions.strip() or "(none)"}"""
