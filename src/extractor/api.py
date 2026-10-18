"""The web API (Milestone 7): lets n8n (or any tool) send one document at a time.

    uvicorn extractor.api:app --port 8000 --workers 1     (Docker does this for you)

Endpoints:
    GET  /health                  -> {"status": "ok"}  (no secrets, no client data)
    POST /extract/{client_id}     -> upload ONE file (form field "file"), get the result as JSON
         header: X-API-Key: <EXTRACTOR_API_KEY from .env>

Status codes, so the caller (n8n) knows what to do:
    200 processed          401 bad/missing API key      404 unknown client
    413 file too large     422 a problem with THIS file (damaged, empty, wrong type)
    429 daily cap reached  503 temporary (try again)    500 needs a person (key/credit/model, or a bug)

Safety:
  * client_id must look like ^[a-z0-9_-]+$ and have a config file, so a URL can
    never point outside configs/ or output/.
  * The upload is saved under a RANDOM name (plus a checked extension), processed,
    and deleted. The original name is only used as display text in the result.
  * One document at a time (a lock), because the duplicate memory is a plain
    JSON file. Run uvicorn with ONE worker. (Move to SQLite if volume grows.)
  * Error replies give the error type and a short message, never document content.
    The API never logs uploads or results.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, File, Header, Request, UploadFile
from fastapi.responses import JSONResponse

from .config import CONFIG_DIR, load_client
from .files import MEDIA_TYPES, InputFileError
from .llm import ExtractionError, FatalAPIError, TemporaryAPIError, make_client
from .pipeline import client_output_dir, process_document
from .tracing import Tracer
from .validation import local_today

CLIENT_ID = re.compile(r"^[a-z0-9_-]+$")
CHUNK_BYTES = 1024 * 1024
# A first, cheap guard before the upload is even read: no request may be larger
# than this (per-client max_file_mb is checked afterwards, while reading).
MAX_REQUEST_MB = float(os.getenv("EXTRACTOR_MAX_REQUEST_MB", "30"))


def _error(status: int, kind: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"status": "error", "error": kind, "message": message})


def _bump_daily_count(client, cap: int | None) -> bool:
    """Count one more document for today. Returns False (and doesn't count) if the cap is reached."""
    path = client_output_dir(client) / "daily_counts.json"
    today = local_today(client.timezone).isoformat()
    counts = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if cap is not None and counts.get(today, 0) >= cap:
        return False
    counts = {today: counts.get(today, 0) + 1}  # keep only today: the file never grows
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(counts), encoding="utf-8")
    return True


def create_app(*, anthropic_client: Any = None, tracer: Tracer | None = None, api_key: str | None = None,
               config_dir: Path = CONFIG_DIR) -> FastAPI:
    """Build the app. Tests pass a fake Claude, a tracer and a key; normally they come from .env."""
    # No /docs page: this is an internal service, not a public website.
    app = FastAPI(title="doc-extractor", docs_url=None, redoc_url=None, openapi_url=None)
    processing = threading.Lock()  # one document at a time
    shared: dict[str, Any] = {"claude": anthropic_client, "tracer": tracer}

    def claude():
        if shared["claude"] is None:
            shared["claude"] = make_client()
        return shared["claude"]

    def get_tracer() -> Tracer:
        if shared["tracer"] is None:
            shared["tracer"] = Tracer()
        return shared["tracer"]

    @app.middleware("http")
    async def reject_huge_requests(request: Request, call_next):
        # Refuse obviously oversized uploads before reading them at all.
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_REQUEST_MB * 1024 * 1024:
            return _error(413, "FileTooLarge", f"Uploads are limited to {MAX_REQUEST_MB:g} MB.")
        return await call_next(request)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    # A plain "def" (not async): the slow Claude call then runs in a worker thread,
    # so /health keeps answering while a document is being processed.
    @app.post("/extract/{client_id}")
    def extract(client_id: str, file: UploadFile = File(...), x_api_key: str | None = Header(default=None)):
        expected = api_key if api_key is not None else os.getenv("EXTRACTOR_API_KEY", "")
        if not expected:
            return _error(503, "NotConfigured", "EXTRACTOR_API_KEY is not set on the server.")
        if not x_api_key or not secrets.compare_digest(x_api_key, expected):
            return _error(401, "Unauthorized", "Missing or wrong X-API-Key header.")

        if not CLIENT_ID.fullmatch(client_id) or not (config_dir / "clients" / f"{client_id}.yaml").is_file():
            return _error(404, "UnknownClient", "No such client.")
        client, doc_type = load_client(client_id, config_dir)

        ext = Path(file.filename or "").suffix.lower()
        if ext not in client.allowed_extensions or ext not in MEDIA_TYPES:
            return _error(422, "UnsupportedFileType",
                          f"'{ext or 'no extension'}' files are not accepted for this client.")

        # Save under a random name, checking the size while reading.
        limit = client.max_file_mb * 1024 * 1024
        fd, tmp_name = tempfile.mkstemp(suffix=ext, prefix="upload_")
        tmp = Path(tmp_name)
        try:
            size = 0
            with os.fdopen(fd, "wb") as out:
                while chunk := file.file.read(CHUNK_BYTES):
                    size += len(chunk)
                    if size > limit:
                        return _error(413, "FileTooLarge", f"This client accepts files up to {client.max_file_mb:g} MB.")
                    out.write(chunk)

            with processing:
                if not _bump_daily_count(client, client.max_documents_per_day):
                    return _error(429, "DailyCapReached",
                                  f"The daily limit of {client.max_documents_per_day} documents was reached.")
                try:
                    result = process_document(tmp, client, doc_type, anthropic_client=claude(), tracer=get_tracer(),
                                              source_name=file.filename)
                finally:
                    get_tracer().flush()
        except (InputFileError, ExtractionError) as exc:
            message = str(exc).replace(str(tmp), "the uploaded file")  # never show server paths
            # The reply ends up in front of a bookkeeper (Google Sheet, reviewer email):
            # drop Anthropic's technical details ("(Error code: 400 - {...})") and say what to do.
            message = message.split(" (Error code")[0].strip()
            return _error(422, type(exc).__name__, f"{message} Ask the sender for a readable copy.")
        except TemporaryAPIError:
            return _error(503, "TemporaryAPIError", "Claude is temporarily unavailable. Try again shortly.")
        except FatalAPIError as exc:
            return _error(500, "FatalAPIError", str(exc))
        except Exception as exc:  # a bug: report the type only (the message could contain content)
            print(f"[api] unexpected {type(exc).__name__}", file=sys.stderr)
            return _error(500, "UnexpectedError", f"Unexpected {type(exc).__name__}; see the server logs.")
        finally:
            tmp.unlink(missing_ok=True)  # never keep the upload

        result.pop("saved_to", None)  # a server path: not the caller's business
        result["status"] = "processed"
        result["duplicate_of"] = next((f["duplicate_of"] for f in result["review_flags"] if f.get("duplicate_of")), None)
        return result

    return app


load_dotenv()  # local runs read .env; in Docker the same values come from env_file
app = create_app()
