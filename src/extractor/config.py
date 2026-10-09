"""Loading and checking configuration files.

Two kinds of config:
  * Document type (configs/document_types/*.yaml): WHAT fields to extract.
  * Client (configs/clients/*.yaml): WHO it is for and HOW it runs.

We use pydantic models so that a typo in a YAML file gives a clear error
straight away, instead of a confusing crash halfway through a run.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Literal, Union
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# The project root is two folders up from this file: src/extractor/config.py
PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "configs"

FieldType = Literal["string", "number", "integer", "date"]


class FieldSpec(BaseModel):
    """One field to extract, e.g. invoice_number."""

    name: str
    type: FieldType = "string"
    description: str
    required: bool = False
    # False: still extracted (and scored in evals), but uncertainty about it doesn't
    # raise a review flag. For suggestions that aren't printed on the document
    # (e.g. an expense category). A missing REQUIRED field is still flagged.
    flag_on_confidence: bool = True

    @field_validator("name")
    @classmethod
    def name_is_simple(cls, v: str) -> str:
        if not v.replace("_", "").isalnum() or v != v.lower():
            raise ValueError(f"field name '{v}' must be lowercase letters, digits and underscores")
        return v


class LineItemSpec(BaseModel):
    """The repeating rows on a document (e.g. invoice line items)."""

    enabled: bool = False
    fields: list[FieldSpec] = Field(default_factory=list)


# --- Validation checks (Milestone 2) -----------------------------------
# Each check type below is generic: the YAML says which fields it looks at.
# extra="forbid" means a misspelled option (e.g. "tolerence") is an error,
# not silently ignored.


class _Check(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str  # shows up in review flags, e.g. "lines_add_up"
    hint: str = ""  # optional extra explanation added to the flag, e.g. "may include zero-rated items"


class SumCheck(_Check):
    """The `add` values added together should match one of `equals_any`."""

    check: Literal["sum"]
    add: list[str]  # field names; "line_items.<field>" sums that field over all rows
    equals_any: list[str]
    tolerance: float = 0.02
    tolerance_per_line: float = 0.0  # extra allowance per line item, for per-line rounding


class RateCheck(_Check):
    """`field` should be about `rate` x `of` (e.g. VAT = 15% of subtotal)."""

    check: Literal["rate"]
    field: str
    of: str
    rate: float
    tolerance: float = 0.02
    tolerance_per_line: float = 0.0


class RowProductCheck(_Check):
    """On every line item, the `multiply` fields multiplied should equal `equals`."""

    check: Literal["row_product"]
    multiply: list[str]  # line-item field names, e.g. [quantity, unit_price]
    equals: str
    tolerance: float = 0.02


class PatternCheck(_Check):
    """`field` should match a regular expression."""

    check: Literal["pattern"]
    field: str
    pattern: str

    @field_validator("pattern")
    @classmethod
    def pattern_compiles(cls, v: str) -> str:
        try:
            re.compile(v)
        except re.error as exc:
            raise ValueError(f"pattern '{v}' is not a valid regular expression: {exc}") from exc
        return v


class DateRangeCheck(_Check):
    """`field` (a date) shouldn't be in the future or too old."""

    check: Literal["date_range"]
    field: str
    max_days_in_future: int = 0
    max_days_old: int = 365


class DuplicateCheck(_Check):
    """Flag a document if any key set was already seen in a different file."""

    check: Literal["duplicate"]
    key_sets: list[list[str]]


# The "check:" value in the YAML decides which of the types above is used.
ValidationCheck = Annotated[
    Union[SumCheck, RateCheck, RowProductCheck, PatternCheck, DateRangeCheck, DuplicateCheck],
    Field(discriminator="check"),
]


# --- Spreadsheet output (Milestone 3) --------------------------------------

# Sheet names the workbook always uses; the documents sheet can't clash with them.
FIXED_SHEETS = ("Line items", "Review queue", "Failed", "About")


class SpreadsheetSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    documents_sheet: str = "Documents"  # e.g. "Invoices"
    key_columns: list[str] = Field(default_factory=list)  # fields that identify a document to a person

    @field_validator("documents_sheet")
    @classmethod
    def valid_sheet_name(cls, v: str) -> str:
        if not v or len(v) > 31 or any(ch in v for ch in "[]:*?/\\"):
            raise ValueError(f"sheet name '{v}' must be 1-31 characters without any of []:*?/\\")
        if v.lower() in (s.lower() for s in FIXED_SHEETS):
            raise ValueError(f"sheet name '{v}' clashes with a built-in sheet ({', '.join(FIXED_SHEETS)})")
        return v


class DocumentType(BaseModel):
    name: str
    description: str
    instructions: str = ""
    fields: list[FieldSpec]
    line_items: LineItemSpec = Field(default_factory=LineItemSpec)
    validation: list[ValidationCheck] = Field(default_factory=list)
    spreadsheet: SpreadsheetSpec = Field(default_factory=SpreadsheetSpec)

    @model_validator(mode="after")
    def key_columns_are_known_fields(self) -> "DocumentType":
        top = {f.name for f in self.fields}
        for name in self.spreadsheet.key_columns:
            if name not in top:
                raise ValueError(f"spreadsheet key_columns refers to unknown field '{name}'")
        return self

    @model_validator(mode="after")
    def checks_use_known_fields(self) -> "DocumentType":
        """Catch typos: every field a check mentions must exist in this document type."""
        top = {f.name for f in self.fields}
        rows = {f.name for f in self.line_items.fields} if self.line_items.enabled else set()
        seen_names: set[str] = set()

        def need(check_name: str, ref: str, allowed: set[str], kind: str) -> None:
            if ref not in allowed:
                raise ValueError(f"validation check '{check_name}' refers to unknown {kind} '{ref}'")

        for c in self.validation:
            if c.name in seen_names:
                raise ValueError(f"two validation checks are both named '{c.name}'")
            seen_names.add(c.name)

            if isinstance(c, SumCheck):
                for ref in c.add:
                    if ref.startswith("line_items."):
                        need(c.name, ref.removeprefix("line_items."), rows, "line-item field")
                    else:
                        need(c.name, ref, top, "field")
                for ref in c.equals_any:
                    need(c.name, ref, top, "field")
            elif isinstance(c, RateCheck):
                need(c.name, c.field, top, "field")
                need(c.name, c.of, top, "field")
            elif isinstance(c, RowProductCheck):
                for ref in [*c.multiply, c.equals]:
                    need(c.name, ref, rows, "line-item field")
            elif isinstance(c, (PatternCheck, DateRangeCheck)):
                need(c.name, c.field, top, "field")
            elif isinstance(c, DuplicateCheck):
                for key_set in c.key_sets:
                    for ref in key_set:
                        need(c.name, ref, top, "field")
        return self


class ClientConfig(BaseModel):
    client_id: str
    display_name: str
    document_type: str
    model: str = "claude-sonnet-5"
    max_tokens: int = 4096
    allowed_extensions: list[str] = [".pdf", ".jpg", ".jpeg", ".png", ".webp"]
    max_file_mb: float = 20
    output_dir: str = "output"
    trace_content: bool = False
    # Used to decide what "today" is (e.g. for "invoice date is in the future").
    # Not the computer's clock, because a server often runs in UTC.
    timezone: str = "Africa/Johannesburg"
    # Photos larger than this (longest side, in pixels) are shrunk before sending.
    max_image_px: int = Field(default=2000, ge=500, le=8000)
    # Delete original files from inbox/<client>/processed after this many days.
    # None (the default) means never delete. failed/ and extracted results are
    # always kept. Only enable if the client keeps originals elsewhere (SARS: 5 years).
    retention_days: int | None = Field(default=None, ge=1)
    # Cost/abuse guard for automatic intake (the web API): at most this many
    # documents per day. None (the default) means no cap. The Anthropic
    # workspace spend limit stays the final backstop.
    max_documents_per_day: int | None = Field(default=None, ge=1)

    @field_validator("timezone")
    @classmethod
    def timezone_exists(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except Exception as exc:
            raise ValueError(f"unknown timezone '{v}' (use a name like 'Africa/Johannesburg')") from exc
        return v

    @field_validator("client_id")
    @classmethod
    def client_id_is_simple(cls, v: str) -> str:
        if not v.replace("_", "").replace("-", "").isalnum() or v != v.lower():
            raise ValueError("client_id must be lowercase letters, digits, '-' or '_'")
        return v

    @field_validator("allowed_extensions")
    @classmethod
    def lowercase_extensions(cls, v: list[str]) -> list[str]:
        return [e.lower() if e.startswith(".") else "." + e.lower() for e in v]


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)  # safe_load never runs code hidden in YAML
    if not isinstance(data, dict):
        raise ValueError(f"{path} should contain key: value pairs")
    return data


def load_document_type(name: str, config_dir: Path = CONFIG_DIR) -> DocumentType:
    return DocumentType(**_read_yaml(config_dir / "document_types" / f"{name}.yaml"))


class ModelInfo(BaseModel):
    """One entry in configs/models.yaml: price and what the model supports."""

    model_config = ConfigDict(extra="forbid")
    input: float = Field(ge=0)  # US dollars per million input tokens
    output: float = Field(ge=0)
    # Can the model be FORCED to call our tool (tool_choice "tool")? Some newer
    # models refuse that; llm.py then uses tool_choice "auto" + a strict tool.
    forced_tool_choice: bool = True


def load_model_info(config_dir: Path = CONFIG_DIR) -> dict[str, ModelInfo]:
    """Everything in configs/models.yaml, by model ID."""
    path = config_dir / "models.yaml"
    if not path.exists():
        return {}
    return {model: ModelInfo(**info) for model, info in _read_yaml(path).items()}


def load_client(client_id: str, config_dir: Path = CONFIG_DIR) -> tuple[ClientConfig, DocumentType]:
    """Load a client's config plus the document type it uses."""
    client = ClientConfig(**_read_yaml(config_dir / "clients" / f"{client_id}.yaml"))
    if client.client_id != client_id:
        raise ValueError(
            f"clients/{client_id}.yaml says client_id: {client.client_id}. The file name and client_id must match."
        )
    return client, load_document_type(client.document_type, config_dir)
