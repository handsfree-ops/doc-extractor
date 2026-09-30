"""The one place that talks to the Claude API.

Keeping this in its own small file means that if you ever swap models or
providers, only this file changes.

How we get structured answers: Claude "calls a tool" whose input is our form.
Most models can be FORCED to call it (tool_choice "tool"). Some newer models
refuse forcing (e.g. claude-sonnet-5-5); for those, configs/models.yaml says
forced_tool_choice: false and we use tool_choice "auto" + a strict tool
(the answer must match the form exactly) + a clear instruction.
"""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from .config import load_model_info
from .schema import TOOL_NAME


class ExtractionError(RuntimeError):
    """A problem with THIS document: Claude couldn't read it, or its reply couldn't be used."""


class TemporaryAPIError(RuntimeError):
    """Not the document's fault (network down, Anthropic busy). Try again later."""


class FatalAPIError(RuntimeError):
    """Nothing will work until a person fixes it (bad API key, no credit, unknown model)."""


def _classify(exc: Exception) -> Exception:
    """Turn an Anthropic SDK error into one of our three kinds (see above)."""
    import anthropic

    message = getattr(exc, "message", None) or str(exc)
    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return FatalAPIError(f"The Anthropic API key was rejected. Check ANTHROPIC_API_KEY in .env. ({message})")
    if isinstance(exc, anthropic.NotFoundError):
        return FatalAPIError(f"Model or endpoint not found. Check 'model' in the client config. ({message})")
    if isinstance(exc, anthropic.BadRequestError):
        # Running out of credit comes back as the same error type as a bad
        # file, so the message is the only way to tell them apart.
        if "credit balance" in message.lower():
            return FatalAPIError(f"Your Anthropic credit has run out. Top up in the Console. ({message})")
        return ExtractionError(f"Claude couldn't read this file (it may be damaged). ({message})")
    if isinstance(exc, anthropic.APIStatusError) and exc.status_code == 413:
        return ExtractionError("The file is too large for Claude to accept.")
    if isinstance(exc, (anthropic.APIConnectionError, anthropic.RateLimitError, anthropic.APIStatusError)):
        # Connection problems, timeouts, rate limits, 5xx/overloaded: none are the file's fault.
        return TemporaryAPIError(f"Temporary problem reaching Claude; the file will be retried. ({message})")
    return exc  # something unexpected: let it surface as-is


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


@lru_cache(maxsize=None)
def supports_forced_tool_choice(model: str) -> bool:
    """From configs/models.yaml; models not listed there are assumed to support it."""
    info = load_model_info().get(model)
    return info.forced_tool_choice if info else True


def _strict(schema: dict) -> dict:
    """Strict tools need every object to say additionalProperties: false."""
    schema = copy.deepcopy(schema)

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                node.setdefault("additionalProperties", False)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    return schema


def call_claude(
    client: Any,
    *,
    model: str,
    max_tokens: int,
    system_prompt: str,
    content_block: dict,
    tool: dict,
) -> LLMResult:
    if supports_forced_tool_choice(model):
        tools, tool_choice = [tool], {"type": "tool", "name": TOOL_NAME}  # force a structured answer
        request_text = "Extract the data from this document."
    else:
        strict_tool = dict(tool, input_schema=_strict(tool["input_schema"]), strict=True)
        tools, tool_choice = [strict_tool], {"type": "auto"}
        request_text = f"Extract the data from this document. Answer only by calling the {TOOL_NAME} tool, once."

    started = time.perf_counter()
    try:
        response = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            # No `temperature` here: Claude Sonnet 5 rejects it. Consistent answers
            # come from the structured tool instead.
            system=system_prompt,
            tools=tools,
            tool_choice=tool_choice,
            messages=[
                {
                    "role": "user",
                    "content": [content_block, {"type": "text", "text": request_text}],
                }
            ],
        )
    except Exception as exc:
        classified = _classify(exc)
        if classified is exc:
            raise
        raise classified from exc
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
