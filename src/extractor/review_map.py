"""Which fields does a review flag concern?

Shared by the workbook (which cells turn yellow) and the evaluation (was a
wrongly extracted field flagged?), so both always agree. Everything is
worked out from the YAML config; nothing is invoice-specific.

A flag's "field" can be:
  a field name             e.g. due_date (low confidence, missing, ...)
  a check name             e.g. lines_add_up (a YAML validation check)
  <name>[n]                e.g. line_maths[2] or line_items[3] (one line item)
  document / anything else the document as a whole
"""

from __future__ import annotations

import re
from collections import defaultdict

from .config import DateRangeCheck, DocumentType, DuplicateCheck, PatternCheck, RateCheck, SumCheck

# Keys for "places" a flag can point at:
#   ("field", name) | ("check", name) | ("duplicate_of",) | ("needs_review",)
Place = tuple


def fields_a_check_uses(check) -> list[str]:
    """Top-level fields that a failed check casts doubt on."""
    if isinstance(check, SumCheck):
        return [r for r in check.add if not r.startswith("line_items.")] + list(check.equals_any)
    if isinstance(check, RateCheck):
        return [check.field, check.of]
    if isinstance(check, (PatternCheck, DateRangeCheck)):
        return [check.field]
    return []  # duplicate: the data isn't wrong; row_product: points at a line instead


def flag_places(flags: list[dict], doc_type: DocumentType) -> tuple[dict[Place, list[dict]], dict[int, list[dict]]]:
    """Returns (document-level places -> flags, line number -> flags)."""
    checks = {c.name: c for c in doc_type.validation}
    fields = {f.name for f in doc_type.fields}
    places: dict[Place, list[dict]] = defaultdict(list)
    lines: dict[int, list[dict]] = defaultdict(list)

    for flag in flags or []:
        name = str(flag.get("field", ""))
        row_flag = re.fullmatch(r"(.+)\[(\d+)\]", name)  # e.g. line_maths[2] or line_items[3]

        if row_flag:
            base, line = row_flag.group(1), int(row_flag.group(2))
            lines[line].append(flag)
            if base in checks:
                places[("check", base)].append(flag)
        elif name in fields:
            places[("field", name)].append(flag)
        elif name in checks:
            check = checks[name]
            places[("check", name)].append(flag)
            if isinstance(check, DuplicateCheck):
                places[("duplicate_of",)].append(flag)
                places[("needs_review",)].append(flag)
            for field in fields_a_check_uses(check):
                places[("field", field)].append(flag)
        else:  # "document" (not the expected type), or anything unexpected
            places[("needs_review",)].append(flag)
    return places, lines
