"""Reading an input file and packaging it for the Claude API.

PDFs are sent as a "document" block; photos as an "image" block.
Claude reads both natively, so we don't need separate OCR software.

Photos are cleaned before sending (Milestone 4):
  * turned upright (phones store rotation as a separate note, EXIF)
  * shrunk if the longest side is over max_image_px (less upload, lower cost)
  * re-saved as a plain JPG, which drops hidden data such as GPS location
iPhone HEIC photos are opened too (pillow-heif) and converted the same way.
A client only accepts them if .heic is in its allowed_extensions.
"""

from __future__ import annotations

import base64
import hashlib
import io
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

register_heif_opener()  # lets Pillow open .heic/.heif photos

MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".heic": "image/heic",  # always converted to JPEG before sending
    ".heif": "image/heif",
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


def clean_image(data: bytes, max_px: int) -> bytes:
    """Upright, shrunk if needed, re-saved as JPG without hidden data (GPS etc.)."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()  # actually decode it, so a damaged file fails here
            img = ImageOps.exif_transpose(img)  # apply the phone's rotation note
            if img.mode != "RGB":
                img = img.convert("RGB")  # JPG has no transparency
            img.thumbnail((max_px, max_px))  # only ever shrinks, keeps proportions
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=90)  # no exif= argument, so no metadata
            return out.getvalue()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise InputFileError(f"The image can't be read (damaged or not really an image): {exc}") from exc


def load_document(
    path: str | Path, allowed_extensions: list[str], max_file_mb: float, max_image_px: int = 2000
) -> InputDocument:
    path = Path(path)
    if not path.is_file():
        raise InputFileError(f"File not found: {path}")

    ext = path.suffix.lower()
    if ext not in allowed_extensions or ext not in MEDIA_TYPES:
        hint = " (iPhone HEIC photos: add .heic to allowed_extensions, or export as JPG)" if ext in (".heic", ".heif") else ""
        raise InputFileError(f"'{ext}' files are not supported. Allowed: {', '.join(allowed_extensions)}{hint}")

    data = path.read_bytes()
    if not data:
        raise InputFileError(f"File is empty: {path}")
    if len(data) > max_file_mb * 1024 * 1024:
        raise InputFileError(f"File is {len(data) / 1024 / 1024:.1f} MB; the limit is {max_file_mb} MB")

    # A content fingerprint is used as the document's ID. It lets us spot
    # duplicates later, and lets traces refer to a document without
    # sending its file name (which may contain a person's name) anywhere.
    # It's taken from the ORIGINAL bytes, before any photo cleaning.
    document_id = hashlib.sha256(data).hexdigest()[:16]

    media_type = MEDIA_TYPES[ext]
    if media_type == "application/pdf":
        if not data.startswith(b"%PDF-"):
            raise InputFileError("This doesn't look like a real PDF (it may be damaged or renamed).")
    else:
        data, media_type = clean_image(data, max_image_px), "image/jpeg"

    return InputDocument(path=path, media_type=media_type, data=data, document_id=document_id)
