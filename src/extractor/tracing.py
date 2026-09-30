"""Langfuse tracing, wrapped so the rest of the code stays simple.

What gets traced per document:
  * a trace named "extract:<document_type>", tagged "client:<client_id>",
    with client_id and document_id in metadata (so you can filter per client)
  * a child "generation" for the Claude call: model, token usage, timing
  * the review outcome (needs_review, how many fields flagged)

POPIA: unless the client config says trace_content: true, the document
itself and the extracted values are never sent to Langfuse. Only
metadata is.

If the LANGFUSE_* keys aren't set, tracing switches itself off and the
program still works. That keeps local experiments easy.
"""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from typing import Any, Iterator


class _NoOpObservation:
    def update(self, **kwargs: Any) -> None:
        pass


def _mark_error(observation: Any, exc: BaseException) -> None:
    """Mark a trace step as failed using only the error's TYPE, never its message.

    POPIA: an error message could one day contain a file name or a value.
    If an exception passed through a Langfuse/OpenTelemetry span, its full
    message and stack trace would be recorded on the trace. So we catch it
    inside the span, record just the class name, and re-raise it outside.
    """
    try:
        observation.update(level="ERROR", status_message=type(exc).__name__)
    except Exception:
        pass  # tracing must never break extraction


class Tracer:
    def __init__(self, enabled: bool | None = None):
        if enabled is None:
            enabled = bool(os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY"))
        self.enabled = enabled
        self._langfuse = None
        if self.enabled:
            try:
                from langfuse import get_client

                self._langfuse = get_client()
            except Exception as exc:  # tracing must never break extraction
                print(f"[tracing] Langfuse disabled: {exc}", file=sys.stderr)
                self.enabled = False

    @contextmanager
    def document_run(
        self, *, client_id: str, document_type: str, document_id: str, input_summary: dict
    ) -> Iterator[Any]:
        """Wraps the whole processing of one document in one trace."""
        if not self.enabled:
            yield _NoOpObservation()
            return

        from langfuse import propagate_attributes

        error: BaseException | None = None
        with self._langfuse.start_as_current_observation(
            as_type="span", name=f"extract:{document_type}", input=input_summary
        ) as span:
            # propagate_attributes stamps these onto the trace and every
            # child observation, so filtering by client works everywhere.
            with propagate_attributes(
                trace_name=f"extract:{document_type}",
                user_id=client_id,  # lets you use Langfuse's "Users" view as a per-client view
                session_id=document_id,
                tags=[f"client:{client_id}", f"doctype:{document_type}"],
                metadata={"client_id": client_id, "document_type": document_type, "document_id": document_id},
            ):
                try:
                    yield span
                except Exception as exc:  # see _mark_error: keep the message out of the trace
                    error = exc
                    _mark_error(span, exc)
        if error is not None:
            raise error

    @contextmanager
    def llm_call(self, *, model: str, input_summary: dict) -> Iterator[Any]:
        """Wraps a single Claude call as a Langfuse 'generation'."""
        if not self.enabled:
            yield _NoOpObservation()
            return
        error: BaseException | None = None
        with self._langfuse.start_as_current_observation(
            as_type="generation", name="claude-extract", model=model, input=input_summary
        ) as generation:
            try:
                yield generation
            except Exception as exc:  # see _mark_error
                error = exc
                _mark_error(generation, exc)
        if error is not None:
            raise error

    def flush(self) -> None:
        """Send any buffered traces before the program exits."""
        if self.enabled and self._langfuse is not None:
            self._langfuse.flush()
