"""Reading an input file and packaging it for the Claude API.

PDFs are sent as a "document" block; photos as an "image" block.
Claude reads both natively, so we don't need separate OCR software.
"""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from pathlib import Path

MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


class InputFileError(ValueError):
    """The file can't be processed (wrong type, too big, empty...)."""


@dataclass
class InputDocument:
    path: Path
    media_type: str
    data: bytes
    document_id: str  # short fingerprint of the file's contents

    @property
    def size_kb(self) -> float:
        return round(len(self.data) / 1024, 1)

    def to_content_block(self) -> dict:
        encoded = base64.standard_b64encode(self.data).decode("ascii")
        block_type = "document" if self.media_type == "application/pdf" else "image"
        return {"type": block_type, "source": {"type": "base64", "media_type": self.media_type, "data": encoded}}


def load_document(path: str | Path, allowed_extensions: list[str], max_file_mb: float) -> InputDocument:
    path = Path(path)
    if not path.is_file():
        raise InputFileError(f"File not found: {path}")

    ext = path.suffix.lower()
    if ext not in allowed_extensions or ext not in MEDIA_TYPES:
        hint = " (iPhone HEIC photos: export as JPG first)" if ext in (".heic", ".heif") else ""
        raise InputFileError(f"'{ext}' files are not supported. Allowed: {', '.join(allowed_extensions)}{hint}")

    data = path.read_bytes()
    if not data:
        raise InputFileError(f"File is empty: {path}")
    if len(data) > max_file_mb * 1024 * 1024:
        raise InputFileError(f"File is {len(data) / 1024 / 1024:.1f} MB; the limit is {max_file_mb} MB")

    # A content fingerprint is used as the document's ID. It lets us spot
    # duplicates later, and lets traces refer to a document without
    # sending its file name (which may contain a person's name) anywhere.
    document_id = hashlib.sha256(data).hexdigest()[:16]
    return InputDocument(path=path, media_type=MEDIA_TYPES[ext], data=data, document_id=document_id)
