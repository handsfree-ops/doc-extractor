"""Milestone 7 Stage A tests: the web API, HEIC photos and the inbox lock.

Offline and free: FastAPI's test client + a fake Claude.
"""

import inspect
import io
import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import anthropic
import httpx2
from extractor import api as api_module
from extractor.api import create_app
from extractor.batch import LOCK_NAME, InboxBusyError, run_folder
from extractor.config import PROJECT_ROOT, load_client
from extractor.eval import load_eval_set
from extractor.files import load_document
from extractor.schema import TOOL_NAME
from extractor.tracing import Tracer

KEY = "test-key-123"
INVOICE = PROJECT_ROOT / "evals" / "supplier_invoice" / "docs" / "case_01_clean.pdf"
REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def perfect_invoice_answer():
    label = load_eval_set(PROJECT_ROOT / "evals" / "supplier_invoice")[1][0].label
    answer = {k: {"value": v, "confidence": "high", "note": ""} for k, v in label["fields"].items()}
    return answer | {"line_items": [dict(r, confidence="high") for r in label["line_items"]],
                     "document_matches_type": True}


class FakeClaude:
    """Answers with a perfect invoice, or raises whatever it's given."""

    def __init__(self, *script):
        self.script = list(script) or [perfect_invoice_answer()]
        self.messages = self

    def create(self, **kwargs):
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, Exception):
            raise item
        block = SimpleNamespace(type="tool_use", name=TOOL_NAME, input=item)
        return SimpleNamespace(content=[block], stop_reason="tool_use",
                               usage=SimpleNamespace(input_tokens=1000, output_tokens=200))


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr("extractor.pipeline.PROJECT_ROOT", tmp_path)
    return tmp_path


def client_for(*script, api_key=KEY):
    app = create_app(anthropic_client=FakeClaude(*script), tracer=Tracer(enabled=False), api_key=api_key)
    return TestClient(app)


def post(c, client_id="demo_client", path=INVOICE, name=None, key=KEY, content=None):
    data = content if content is not None else path.read_bytes()
    headers = {"X-API-Key": key} if key else {}
    return c.post(f"/extract/{client_id}", files={"file": (name or path.name, data)}, headers=headers)


# --- Basics ----------------------------------------------------------------


def test_health():
    assert client_for().get("/health").json() == {"status": "ok"}


def test_extract_is_a_plain_function_so_health_stays_responsive():
    endpoint = next(r.endpoint for r in create_app(api_key=KEY).routes if getattr(r, "path", "") == "/extract/{client_id}")
    assert not inspect.iscoroutinefunction(endpoint)  # runs in FastAPI's threadpool


def test_good_invoice_is_extracted(isolated):
    r = post(client_for(), name="Supplier Invoice Sept.pdf")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "processed" and body["needs_review"] is False
    assert body["fields"]["total_amount"]["value"] == 7998.25
    assert body["source_file"] == "Supplier Invoice Sept.pdf"  # the original name, as display text only
    assert "saved_to" not in body  # no server paths in replies
    assert (isolated / "output" / "demo_client" / "json" / f"{body['document_id']}.json").exists()


# --- Security ---------------------------------------------------------------


def test_api_key_is_required():
    c = client_for()
    assert post(c, key=None).status_code == 401
    assert post(c, key="wrong").status_code == 401


def test_api_refuses_everything_when_no_key_is_configured():
    assert post(client_for(api_key=""), key="anything").status_code == 503


@pytest.mark.parametrize("bad_id", ["..%2F..%2Fsecrets", "Demo_Client", "no_such_client", "demo client"])
def test_unknown_or_unsafe_client_ids_get_404(bad_id):
    assert post(client_for(), client_id=bad_id).status_code == 404


def test_upload_is_saved_under_a_random_name_and_deleted(isolated, monkeypatch):
    seen = []
    real_mkstemp = api_module.tempfile.mkstemp

    def spy(**kw):
        fd, name = real_mkstemp(**kw)
        seen.append(name)
        return fd, name

    monkeypatch.setattr(api_module.tempfile, "mkstemp", spy)
    post(client_for(), name="..\\..\\evil name.pdf")
    assert len(seen) == 1 and "evil" not in seen[0] and seen[0].endswith(".pdf")
    assert not os.path.exists(seen[0])  # deleted after processing


def test_file_larger_than_the_client_limit_gets_413(isolated, monkeypatch):
    real = api_module.load_client
    monkeypatch.setattr(api_module, "load_client",
                        lambda cid, cfg: (lambda c, d: (c.model_copy(update={"max_file_mb": 0.001}), d))(*real(cid, cfg)))
    assert post(client_for()).status_code == 413  # read in chunks, stopped at the limit


def test_obviously_huge_request_is_refused_before_reading(monkeypatch):
    monkeypatch.setattr(api_module, "MAX_REQUEST_MB", 0.0001)
    r = post(client_for())
    assert r.status_code == 413 and r.json()["error"] == "FileTooLarge"


# --- Error kinds -------------------------------------------------------------


def test_file_problems_are_422_without_server_paths(isolated):
    c = client_for()
    empty = post(c, name="empty.pdf", content=b"")
    assert empty.status_code == 422 and "upload_" not in empty.json()["message"]
    assert post(c, name="notes.docx", content=b"PK fake").status_code == 422


def test_damaged_file_reason_is_plain_language(isolated):
    rejected = anthropic.BadRequestError(
        "Error code: 400 - {'type': 'error', 'error': {'message': 'The PDF specified was not valid.'}}",
        response=httpx2.Response(400, request=REQUEST), body=None)
    r = post(client_for(rejected))
    message = r.json()["message"]
    assert r.status_code == 422
    assert "Error code" not in message and "{" not in message  # no technical dump for the bookkeeper
    assert message.endswith("Ask the sender for a readable copy.")


def test_temporary_problem_is_503(isolated):
    r = post(client_for(anthropic.APIConnectionError(request=REQUEST)))
    assert r.status_code == 503


def test_fatal_problem_is_500(isolated):
    no_credit = anthropic.BadRequestError("Your credit balance is too low",
                                          response=httpx2.Response(400, request=REQUEST), body=None)
    r = post(client_for(no_credit))
    assert r.status_code == 500 and r.json()["error"] == "FatalAPIError"


def test_unexpected_error_reports_type_only(isolated):
    r = post(client_for(RuntimeError("Karoo Office Supplies owes R7998.25")))
    assert r.status_code == 500 and r.json()["error"] == "UnexpectedError"
    assert "Karoo" not in r.text and "7998" not in r.text


def test_daily_cap(isolated, monkeypatch):
    real = api_module.load_client
    monkeypatch.setattr(api_module, "load_client",
                        lambda cid, cfg: (lambda c, d: (c.model_copy(update={"max_documents_per_day": 1}), d))(*real(cid, cfg)))
    c = client_for()
    assert post(c).status_code == 200
    second = post(c)
    assert second.status_code == 429 and second.json()["error"] == "DailyCapReached"


# --- HEIC photos ----------------------------------------------------------------


def test_heic_photo_is_converted_and_stripped(tmp_path):
    exif = Image.Exif()
    exif[0x8825] = {1: "S", 2: (33.0, 55.0, 0.0), 3: "E", 4: (18.0, 25.0, 0.0)}  # GPS
    path = tmp_path / "photo.heic"
    try:
        Image.new("RGB", (400, 300), "white").save(path, format="HEIF", exif=exif)
    except (KeyError, OSError, ValueError) as exc:  # no HEIF encoder in this build
        pytest.skip(f"can't write HEIC here: {exc}")
    doc = load_document(path, [".heic"], 20)
    assert doc.media_type == "image/jpeg"
    assert len(Image.open(io.BytesIO(doc.data)).getexif()) == 0


def test_heic_is_refused_unless_the_client_allows_it(tmp_path):
    from extractor.files import InputFileError

    (tmp_path / "photo.heic").write_bytes(b"x")
    with pytest.raises(InputFileError, match="allowed_extensions"):
        load_document(tmp_path / "photo.heic", [".pdf", ".jpg"], 20)


# --- Inbox lock ------------------------------------------------------------------------


def _run(inbox):
    client, doc_type = load_client("demo_client")
    return run_folder(inbox, client, doc_type, anthropic_client=FakeClaude(), tracer=Tracer(enabled=False))


def test_second_run_on_the_same_inbox_is_refused(isolated, tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / LOCK_NAME).write_text("pid 1 started just now")
    with pytest.raises(InboxBusyError, match="already processing"):
        _run(inbox)
    assert (inbox / LOCK_NAME).exists()  # the other run's lock is left alone


def test_stale_lock_is_taken_over_and_released(isolated, tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    lock = inbox / LOCK_NAME
    lock.write_text("pid 1 started long ago")
    old = (datetime.now(timezone.utc) - timedelta(hours=2)).timestamp()
    os.utime(lock, (old, old))
    summary = _run(inbox)
    assert any("old lock" in n for n in summary.notes)
    assert not lock.exists()  # released at the end


def test_lock_is_released_after_a_normal_run(isolated, tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    _run(inbox)
    assert not (inbox / LOCK_NAME).exists()
