"""Loading and checking configuration files.

Two kinds of config:
  * Document type (configs/document_types/*.yaml): WHAT fields to extract.
  * Client (configs/clients/*.yaml): WHO it is for and HOW it runs.

We use pydantic models so that a typo in a YAML file gives a clear error
straight away, instead of a confusing crash halfway through a run.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator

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


class DocumentType(BaseModel):
    name: str
    description: str
    instructions: str = ""
    fields: list[FieldSpec]
    line_items: LineItemSpec = Field(default_factory=LineItemSpec)


class ClientConfig(BaseModel):
    client_id: str
    display_name: str
    document_type: str
    model: str = "claude-sonnet-5-5"
    max_tokens: int = 4096
    allowed_extensions: list[str] = [".pdf", ".jpg", ".jpeg", ".png", ".webp"]
    max_file_mb: float = 20
    output_dir: str = "output"
    trace_content: bool = False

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


def load_client(client_id: str, config_dir: Path = CONFIG_DIR) -> tuple[ClientConfig, DocumentType]:
    """Load a client's config plus the document type it uses."""
    client = ClientConfig(**_read_yaml(config_dir / "clients" / f"{client_id}.yaml"))
    if client.client_id != client_id:
        raise ValueError(
            f"clients/{client_id}.yaml says client_id: {client.client_id}. The file name and client_id must match."
        )
    return client, load_document_type(client.document_type, config_dir)
