"""The one place that talks to the Claude API.

Keeping this in its own small file means that if you ever swap models or
providers, only this file changes.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from .schema import TOOL_NAME


class ExtractionError(RuntimeError):
    """Claude's reply couldn't be used."""


@dataclass
class LLMResult:
    data: dict            # the filled-in tool input (our extracted fields)
    input_tokens: int
    output_tokens: int
    duration_s: float
    stop_reason: str


def make_client() -> Any:
    """Create the Anthropic client. It reads ANTHROPIC_API_KEY from the environment."""
    import anthropic  # imported here so tests can run without the package

    # max_retries: the SDK automatically retries brief network errors and
    # rate limits, so a one-off hiccup doesn't fail a document.
    return anthropic.Anthropic(max_retries=3)


def call_claude(
    client: Any,
    *,
    model: str,
    max_tokens: int,
    system_prompt: str,
    content_block: dict,
    tool: dict,
) -> LLMResult:
    started = time.perf_counter()
    response = client.messages.create(
        model=model,
        max_tokens=max_tokens,
        # No `temperature` here: Claude Sonnet 5 rejects it. Consistent answers
        # come from forcing the structured tool below instead.
        system=system_prompt,
        tools=[tool],
        tool_choice={"type": "tool", "name": TOOL_NAME},  # force a structured answer
        messages=[
            {
                "role": "user",
                "content": [
                    content_block,
                    {"type": "text", "text": "Extract the data from this document."},
                ],
            }
        ],
    )
    duration = time.perf_counter() - started

    if response.stop_reason == "max_tokens":
        raise ExtractionError(
            "Claude ran out of space before finishing (very long document?). Increase max_tokens in the client config."
        )

    tool_blocks = [b for b in response.content if getattr(b, "type", None) == "tool_use" and b.name == TOOL_NAME]
    if not tool_blocks:
        raise ExtractionError(f"Claude did not return structured data (stop_reason={response.stop_reason}).")

    return LLMResult(
        data=dict(tool_blocks[0].input),
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
        duration_s=round(duration, 2),
        stop_reason=response.stop_reason,
    )
