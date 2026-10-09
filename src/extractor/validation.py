"""Validation checks (Milestone 2): catch Claude being confidently wrong.

After Claude answers, we run the checks listed under `validation:` in the
document-type YAML. Python only knows the general KINDS of check:

  sum          these values added up should match one of those fields
  rate         this field should be about X% of that field
  row_product  on each line item, e.g. quantity x unit price = line total
  pattern      this field should match a regular expression
  date_range   this date shouldn't be in the future or too old
  duplicate    have we already seen this document in a different file?

Every check ends up "passed", "failed: ..." or "skipped: <why>". That list
is saved in the output JSON (the audit trail), so a reviewer can see what
was verified, not just what failed. Failures also become review flags.

A check is SKIPPED, never failed, when a value it needs is missing:
missing required fields are already flagged by the Milestone 1 rules.

POPIA: flag reasons and statuses contain amounts. They go into the local
output JSON and the terminal only, never to Langfuse.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import (
    DateRangeCheck,
    DocumentType,
    DuplicateCheck,
    PatternCheck,
    RateCheck,
    RowProductCheck,
    SumCheck,
)

CHECK_ORIGINAL = "This may be a misread or an error on the document itself. Check the original."


@dataclass
class ReviewFlag:
    field: str
    reason: str
    duplicate_of: str | None = None  # duplicate check only: document_id of the first copy


class _Skip(Exception):
    """Raised inside a check when a value it needs is missing."""


# --- Small helpers ------------------------------------------------------


def local_today(tz_name: str, now: datetime | None = None) -> date:
    """Today's date in the client's timezone (not the computer's clock)."""
    now = now or datetime.now(timezone.utc)
    return now.astimezone(ZoneInfo(tz_name)).date()


def _number(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def _field_value(data: dict, name: str) -> Any:
    """Top-level fields come back as {"value": ..., "confidence": ...}."""
    item = data.get(name)
    return item.get("value") if isinstance(item, dict) else None


def _need_number(data: dict, name: str) -> float:
    n = _number(_field_value(data, name))
    if n is None:
        raise _Skip(f"{name} missing")
    return n


def _rows(data: dict) -> list[dict]:
    return [r for r in (data.get("line_items") or []) if isinstance(r, dict)]


def _money(x: float) -> float:
    """Round to cents so floating-point noise (0.1 + 0.2) never matters."""
    return round(x, 2)


def _tolerance(check: SumCheck | RateCheck, data: dict) -> float:
    # Suppliers often round per line, so allow a little more on long documents.
    return max(check.tolerance, check.tolerance_per_line * len(_rows(data)))


def _with_hint(reason: str, check, ending: str = CHECK_ORIGINAL) -> str:
    """Reason + the optional YAML hint + what the reviewer should do."""
    return " ".join(part for part in [reason, check.hint.strip(), ending] if part)


def _label(ref: str) -> str:
    if ref.startswith("line_items."):
        return f"the line items' {ref.removeprefix('line_items.')} values"
    return ref


# --- The check types ----------------------------------------------------
# Each returns None if it passed, or a reason string if it failed.


def _check_sum(check: SumCheck, data: dict) -> str | None:
    total = 0.0
    for ref in check.add:
        if ref.startswith("line_items."):
            field = ref.removeprefix("line_items.")
            rows = _rows(data)
            if not rows:
                raise _Skip("no line items")
            for i, row in enumerate(rows, start=1):
                n = _number(row.get(field))
                if n is None:
                    raise _Skip(f"line {i} has no {field}")
                total += n
        else:
            total += _need_number(data, ref)
    total = _money(total)

    targets = {}
    for ref in check.equals_any:
        n = _number(_field_value(data, ref))
        if n is not None:
            targets[ref] = _money(n)
    if not targets:
        raise _Skip(f"{' and '.join(check.equals_any)} missing")

    tol = _tolerance(check, data)
    if any(abs(total - t) <= tol + 1e-9 for t in targets.values()):
        return None

    added = " + ".join(_label(r) for r in check.add)
    if len(targets) == 1:
        (ref, t), = targets.items()
        found = f"but {ref} is {t:.2f} (difference {abs(total - t):.2f})."
    else:
        found = "which matches neither " + " nor ".join(f"{r} ({t:.2f})" for r, t in targets.items()) + "."
    return _with_hint(f"{added} add up to {total:.2f}, {found}", check)


def _check_rate(check: RateCheck, data: dict) -> str | None:
    value = _money(_need_number(data, check.field))
    base = _money(_need_number(data, check.of))
    if base == 0:
        raise _Skip(f"{check.of} is zero")
    expected = _money(base * check.rate)
    if abs(value - expected) <= _tolerance(check, data) + 1e-9:
        return None
    actual_pct = value / base * 100
    return _with_hint(
        f"{check.field} is {value:.2f}, which is {actual_pct:.1f}% of {check.of}; "
        f"expected {check.rate * 100:g}% ({expected:.2f}).",
        check,
    )


def _check_row_product(check: RowProductCheck, data: dict) -> list[ReviewFlag] | str:
    """Returns one flag per failing row, or a skip/pass status string."""
    rows = _rows(data)
    if not rows:
        raise _Skip("no line items")
    flags, checked = [], 0
    for i, row in enumerate(rows, start=1):
        factors = [_number(row.get(f)) for f in check.multiply]
        expected = _number(row.get(check.equals))
        if expected is None or any(f is None for f in factors):
            continue  # this row can't be checked; others still can
        checked += 1
        product = 1.0
        for f in factors:
            product *= f
        product, expected = _money(product), _money(expected)
        if abs(product - expected) > check.tolerance + 1e-9:
            flags.append(
                ReviewFlag(
                    f"{check.name}[{i}]",
                    _with_hint(
                        f"Line {i}: {' x '.join(check.multiply)} = {product:.2f} "
                        f"but {check.equals} is {expected:.2f}.",
                        check,
                    ),
                )
            )
    if checked == 0:
        raise _Skip("no line item has all the values needed")
    if flags:
        return flags
    if checked < len(rows):
        return f"passed ({len(rows) - checked} line(s) skipped: missing values)"
    return "passed"


def _check_pattern(check: PatternCheck, data: dict) -> str | None:
    value = _field_value(data, check.field)
    if value in (None, ""):
        raise _Skip(f"{check.field} missing")
    if re.search(check.pattern, str(value).strip()):
        return None
    return _with_hint(f"{check.field} '{value}' is not in the expected format.", check)


def _check_date_range(check: DateRangeCheck, data: dict, today: date) -> str | None:
    value = _field_value(data, check.field)
    if value in (None, ""):
        raise _Skip(f"{check.field} missing")
    try:
        d = date.fromisoformat(str(value))
    except ValueError:
        return _with_hint(f"{check.field} '{value}' is not a valid date (expected YYYY-MM-DD).", check)
    days_ahead = (d - today).days
    if days_ahead > check.max_days_in_future:
        return _with_hint(f"{check.field} {d} is {days_ahead} day(s) in the future.", check)
    days_old = (today - d).days
    if days_old > check.max_days_old:
        return _with_hint(
            f"{check.field} {d} is {days_old} days old (more than {check.max_days_old}).", check
        )
    return None


# --- Duplicate detection ------------------------------------------------


def _normalise(v: Any) -> str:
    """So 'INV-2026/0147' matches 'inv 2026 0147', and 1000 matches 1000.00."""
    n = _number(v)
    if n is not None and not isinstance(v, str):
        return f"{n:.2f}"
    return re.sub(r"[\W_]+", "", str(v).lower())


def _fingerprint(check: DuplicateCheck, key_set: list[str], data: dict) -> str | None:
    """A scrambled code for one key set's values, or None if any is missing."""
    values = [_field_value(data, f) for f in key_set]
    if any(v in (None, "") for v in values):
        return None
    text = "|".join([check.name, ",".join(key_set), *(_normalise(v) for v in values)])
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def duplicate_fingerprints(check: DuplicateCheck, data: dict) -> list[str]:
    """One fingerprint per key set whose values are all present."""
    prints = [_fingerprint(check, ks, data) for ks in check.key_sets]
    return [fp for fp in prints if fp]


class SeenDocuments:
    """Remembers which documents a client has already processed.

    Stored in output/<client_id>/seen_documents.json as
    {fingerprint: {"first_document_id": ..., "first_seen": "YYYY-MM-DD"}}.

    Honesty note: hashing low-variety values like invoice numbers is data
    minimisation, not real protection (they could be guessed), and the
    output JSON next to this file holds the full values anyway.

    If M4/M7 ever process documents in parallel, move this to SQLite:
    a plain JSON file can't safely be written by two processes at once.
    """

    def __init__(self, path: Path):
        self.path = path
        self.entries: dict[str, dict] = {}
        if path.exists():
            try:
                self.entries = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path} is damaged ({exc}). Fix or delete it, then run the backfill script.") from exc

    def find(self, fingerprint: str) -> dict | None:
        return self.entries.get(fingerprint)

    def record(self, doc_type: DocumentType, data: dict, document_id: str, seen_on: date) -> None:
        """Remember this document's fingerprints (keeps the FIRST sighting)."""
        changed = False
        for check in doc_type.validation:
            if isinstance(check, DuplicateCheck):
                for fp in duplicate_fingerprints(check, data):
                    if fp not in self.entries:
                        self.entries[fp] = {"first_document_id": document_id, "first_seen": seen_on.isoformat()}
                        changed = True
        if changed:
            self._save()

    def _save(self) -> None:
        # Write to a temporary file, then swap it in, so a crash halfway
        # through can never leave a half-written (corrupt) file behind.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.entries, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)


def _check_duplicate(
    check: DuplicateCheck, data: dict, document_id: str, seen: SeenDocuments | None
) -> ReviewFlag | None:
    if seen is None:
        raise _Skip("no record of past documents available")
    if not duplicate_fingerprints(check, data):
        raise _Skip("key fields missing")
    for key_set in check.key_sets:
        fp = _fingerprint(check, key_set, data)
        entry = seen.find(fp) if fp else None
        # The same file processed again is a re-run, not a duplicate.
        if entry and entry["first_document_id"] != document_id:
            reason = _with_hint(
                f"{' + '.join(key_set)} match a document already processed on {entry['first_seen']} "
                f"(document {entry['first_document_id']}).",
                check,
                ending="Check it isn't the same document sent twice before approving it.",
            )
            # duplicate_of is kept as data too, so the spreadsheet can show it in its own column
            return ReviewFlag(check.name, reason, duplicate_of=entry["first_document_id"])
    return None


# --- Running all checks -------------------------------------------------


def run_checks(
    doc_type: DocumentType,
    data: dict,
    *,
    today: date,
    document_id: str = "",
    seen: SeenDocuments | None = None,
) -> tuple[list[ReviewFlag], dict[str, str]]:
    """Run every configured check. Returns (review flags, audit trail)."""
    flags: list[ReviewFlag] = []
    statuses: dict[str, str] = {}

    for check in doc_type.validation:
        try:
            if isinstance(check, RowProductCheck):
                outcome = _check_row_product(check, data)
                if isinstance(outcome, list):
                    flags.extend(outcome)
                    statuses[check.name] = "failed: " + ", ".join(f.field for f in outcome)
                else:
                    statuses[check.name] = outcome
                continue

            if isinstance(check, DuplicateCheck):
                flag = _check_duplicate(check, data, document_id, seen)
                if flag:
                    flags.append(flag)
                statuses[check.name] = "failed" if flag else "passed"
                continue

            if isinstance(check, SumCheck):
                reason = _check_sum(check, data)
            elif isinstance(check, RateCheck):
                reason = _check_rate(check, data)
            elif isinstance(check, PatternCheck):
                reason = _check_pattern(check, data)
            elif isinstance(check, DateRangeCheck):
                reason = _check_date_range(check, data, today)
            else:  # a new check type was added to config.py but not here
                raise _Skip(f"unknown check type {type(check).__name__}")

            if reason is None:
                statuses[check.name] = "passed"
            else:
                flags.append(ReviewFlag(check.name, reason))
                statuses[check.name] = "failed"
        except _Skip as skip:
            statuses[check.name] = f"skipped: {skip}"

    return flags, statuses
