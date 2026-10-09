"""Processing a whole inbox folder (Milestone 4).

    python -m extractor.cli --folder inbox/demo_client --client demo_client

Every file directly inside the folder is processed, then moved:
  processed/  extracted (including ones flagged for review)
  failed/     a problem with the file itself (damaged, empty, wrong type),
              with a <name>.error.txt note saying why
Files are LEFT in the inbox (to retry next run) when the problem isn't the
file's fault: network down, Anthropic busy, API key or credit problems.

Retention (optional, per client): originals in processed/ are deleted after
retention_days. failed/ is never auto-deleted. The extracted results are
always kept.
"""

from __future__ import annotations

import json
import os
import traceback
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .config import ClientConfig, DocumentType, ModelInfo
from .files import InputFileError
from .llm import ExtractionError, FatalAPIError, TemporaryAPIError
from .pipeline import client_output_dir, process_document
from .tracing import Tracer

PROCESSED, FAILED = "processed", "failed"
LOCK_NAME = ".extractor.lock"  # hidden file: inbox_files() ignores it
STALE_LOCK_SECONDS = 3600  # a lock older than this is left over from a crash


class InboxBusyError(RuntimeError):
    """Another run is already processing this inbox."""


def _take_lock(folder: Path, now: datetime) -> tuple[Path, str]:
    """Create the inbox lock file. Returns (lock path, warning or "")."""
    lock = folder / LOCK_NAME
    warning = ""
    if lock.exists():
        age = now.timestamp() - lock.stat().st_mtime
        if age < STALE_LOCK_SECONDS:
            raise InboxBusyError(
                f"Another run is already processing {folder} (started {int(age // 60)} min ago). "
                "Wait for it to finish, or delete the .extractor.lock file if no run is active."
            )
        warning = f"Took over an old lock file ({int(age // 3600)} h old), probably left by a crashed run."
        lock.unlink(missing_ok=True)
    try:
        # O_EXCL: fails if another run created the file in the meantime
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise InboxBusyError(f"Another run just started on {folder}.") from exc
    with os.fdopen(fd, "w") as fh:
        fh.write(f"pid {os.getpid()} started {now.isoformat(timespec='seconds')}\n")
    return lock, warning
MAX_TEMPORARY_ERRORS_IN_A_ROW = 3
# Files that tools like Windows and Excel drop into folders; never documents.
IGNORED_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}


@dataclass
class BatchSummary:
    processed: int = 0
    flagged: int = 0
    failed: int = 0
    left_for_retry: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    deleted_by_retention: int = 0
    stopped_early: str = ""  # why the batch stopped before the end, if it did
    notes: list[str] = field(default_factory=list)  # e.g. a file that couldn't be moved


def inbox_files(folder: Path) -> list[Path]:
    """The files waiting in the inbox (not in sub-folders, no hidden/system files)."""
    return sorted(
        p for p in folder.iterdir()
        if p.is_file()
        and not p.name.startswith((".", "~$"))
        and p.name.lower() not in IGNORED_NAMES
    )


def estimate_cost(model: str, input_tokens: int, output_tokens: int, prices: dict[str, ModelInfo]) -> float | None:
    """US dollars, or None if this model's price isn't in configs/models.yaml."""
    price = prices.get(model)
    if price is None:
        return None
    return (input_tokens * price.input + output_tokens * price.output) / 1_000_000


def _move(path: Path, dest_dir: Path, now: datetime) -> Path:
    """Move a file into dest_dir without overwriting anything there."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    target, n = dest_dir / path.name, 2
    while target.exists():
        target = dest_dir / f"{path.stem}_{n}{path.suffix}"
        n += 1
    os.replace(path, target)
    # Stamp it with the processing time, so retention counts from today.
    ts = now.timestamp()
    os.utime(target, (ts, ts))
    return target


def _record_failure(client: ClientConfig, original_name: str, moved_to: Path | None, reason: str, now: datetime) -> None:
    """Save a small record of a failed file in output/<client>/failed/, so the
    workbook (built from output/) can show it on its "Failed" sheet."""
    out_dir = client_output_dir(client) / "failed"
    out_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "file": original_name,
        "failed_at": now.isoformat(timespec="seconds"),
        "reason": reason,
        "moved_to": str(moved_to) if moved_to else "",
    }
    stamp = now.strftime("%Y%m%dT%H%M%S")
    (out_dir / f"{stamp}_{original_name}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")


def _where(exc: BaseException) -> str:
    """The file and line in OUR code where an unexpected error happened (not its message)."""
    frames = [f for f in traceback.extract_tb(exc.__traceback__) if "extractor" in Path(f.filename).parts]
    return f"{Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else "an unknown place"


def apply_retention(folder: Path, retention_days: int | None, now: datetime) -> int:
    """Delete originals older than retention_days from processed/ ONLY. Returns how many.

    failed/ is never touched: a failed file is a document nobody has processed
    yet, and deleting it unseen would be the worst possible outcome.
    """
    if not retention_days:
        return 0  # None means: never delete
    cutoff = (now - timedelta(days=retention_days)).timestamp()
    deleted = 0
    processed_dir = folder / PROCESSED
    if not processed_dir.is_dir():
        return 0
    for p in processed_dir.iterdir():
        if p.is_file() and p.stat().st_mtime < cutoff:
            try:
                p.unlink()
                deleted += 1
            except OSError:
                pass  # e.g. open in another program; try again next run
    return deleted


def run_folder(
    folder: str | Path,
    client: ClientConfig,
    doc_type: DocumentType,
    *,
    anthropic_client: Any,
    tracer: Tracer,
    now: datetime | None = None,
    today: date | None = None,  # tests pass a fixed date (see process_document)
    report: Callable[[str, Path, Any], None] | None = None,
    debug: bool = False,  # True: let unexpected errors crash with a full stack trace
) -> BatchSummary:
    """Process every file in the inbox folder.

    report(kind, path, detail) is called as things happen, so the CLI can
    print progress. kind is "processed" (detail = result), "failed",
    "retry" or "note" (detail = message).

    Only one run per inbox at a time: a lock file is held while it runs
    (InboxBusyError if another run is active).
    """
    folder = Path(folder)
    if not folder.is_dir():
        raise FileNotFoundError(f"Inbox folder not found: {folder}")
    now = now or datetime.now(timezone.utc)
    report = report or (lambda kind, path, detail: None)
    lock, warning = _take_lock(folder, now)
    try:
        summary = BatchSummary()
        if warning:
            summary.notes.append(warning)
            report("note", folder, warning)
        return _process_inbox(folder, client, doc_type, anthropic_client=anthropic_client, tracer=tracer,
                              now=now, today=today, report=report, debug=debug, summary=summary)
    finally:
        lock.unlink(missing_ok=True)  # always release, even after an error


def _process_inbox(folder, client, doc_type, *, anthropic_client, tracer, now, today, report, debug,
                   summary: BatchSummary) -> BatchSummary:
    """The work of run_folder(), done while holding the inbox lock."""
    files = inbox_files(folder)
    temporary_in_a_row = 0

    def move(path: Path, sub: str) -> Path | None:
        try:
            return _move(path, folder / sub, now)
        except OSError as exc:  # e.g. the file is open in another program
            note = f"{path.name} couldn't be moved to {sub}/ ({exc}); it stays in the inbox."
            summary.notes.append(note)
            report("note", path, note)
            return None

    for i, path in enumerate(files):
        try:
            result = process_document(
                path, client, doc_type, anthropic_client=anthropic_client, tracer=tracer, today=today
            )
        except (InputFileError, ExtractionError) as exc:
            # The file itself is the problem: park it in failed/ with a note.
            temporary_in_a_row = 0
            summary.failed += 1
            target = move(path, FAILED)
            if target is not None:
                target.with_name(target.name + ".error.txt").write_text(
                    f"{now.isoformat(timespec='seconds')}  {exc}\n", encoding="utf-8"
                )
            _record_failure(client, path.name, target, str(exc), now)
            report("failed", path, str(exc))
            continue
        except TemporaryAPIError as exc:
            temporary_in_a_row += 1
            summary.left_for_retry += 1
            report("retry", path, str(exc))
            if temporary_in_a_row >= MAX_TEMPORARY_ERRORS_IN_A_ROW:
                remaining = len(files) - i - 1
                summary.left_for_retry += remaining
                summary.stopped_early = (
                    f"{MAX_TEMPORARY_ERRORS_IN_A_ROW} temporary errors in a row: Claude seems unreachable. "
                    f"{remaining} more file(s) left in the inbox for next time."
                )
                break
            continue
        except FatalAPIError as exc:
            remaining = len(files) - i
            summary.left_for_retry += remaining
            summary.stopped_early = f"{exc} All {remaining} remaining file(s) left in the inbox."
            break
        except Exception as exc:  # an unexpected bug: don't let one file sink the whole batch
            if debug:
                raise  # during development: show the full stack trace
            summary.left_for_retry += 1
            # Class name and location only: the message could contain document content.
            note = (
                f"{path.name}: unexpected error {type(exc).__name__} at {_where(exc)}; left in the inbox. "
                "Run again with --debug to see the details."
            )
            summary.notes.append(note)
            report("note", path, note)
            continue

        temporary_in_a_row = 0
        summary.processed += 1
        summary.flagged += 1 if result["needs_review"] else 0
        summary.input_tokens += result["usage"]["input_tokens"]
        summary.output_tokens += result["usage"]["output_tokens"]
        move(path, PROCESSED)
        report("processed", path, result)

    summary.deleted_by_retention = apply_retention(folder, client.retention_days, now)
    return summary
