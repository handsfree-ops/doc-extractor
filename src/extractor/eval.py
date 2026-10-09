"""Evaluation (Milestone 5): how accurate is the system, and does the review
queue catch its mistakes?

    python -m extractor.eval --client demo_client --models claude-sonnet-5
    python -m extractor.eval --client demo_client --models claude-sonnet-5 --cases 1,6,8
    python -m extractor.eval --client demo_client --rescore 20260930-113404   (free: saved results)

It runs every case in evals/<document_type>/ through the REAL pipeline, compares
the result with the case's correct answers, and reports:

  field accuracy   values read correctly (counts and %)
  MISSED errors    wrong values that were NOT flagged for review  <- the one that matters
  caught errors    wrong values that WERE flagged (the review queue did its job)
  needless flags   correct values flagged anyway (reviewer time wasted)
  expected flags   flags that SHOULD fire (bad maths on the document, wrong document type, ...)
  reliability      cases where no usable answer came back (counted separately)
  cost and speed

Eval runs are isolated: results go to evals/runs/<run_id>/ (not the client's
output/), "today" is the eval set's fixed as_of date, and Langfuse traces use
the "eval" environment. Reports go to evals/reports/ and are committed.

The data is synthetic (fictional documents), so scores are optimistic.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from dotenv import load_dotenv

from .batch import estimate_cost
from .config import PROJECT_ROOT, ClientConfig, DocumentType, load_client, load_model_info
from .files import InputFileError
from .llm import ExtractionError, FatalAPIError, TemporaryAPIError, make_client
from .pipeline import process_document
from .review_map import flag_places
from .tracing import Tracer

EVALS_DIR = PROJECT_ROOT / "evals"
SYNTHETIC_NOTE = (
    "These results come from a synthetic eval set of fictional documents. Real documents are messier, "
    "so real-world accuracy will be lower. For a client, the real proof is an acceptance test on their own documents."
)


# --- Loading the eval set ------------------------------------------------------


@dataclass
class Case:
    number: int  # 1-based position in the manifest
    id: str
    document: Path
    label: dict


def load_eval_set(set_dir: Path) -> tuple[date, list[Case]]:
    manifest = yaml.safe_load((set_dir / "manifest.yaml").read_text(encoding="utf-8"))
    cases = []
    for n, entry in enumerate(manifest["cases"], start=1):
        label = json.loads((set_dir / entry["label"]).read_text(encoding="utf-8"))
        cases.append(Case(n, entry["id"], set_dir / entry["document"], label))
    return date.fromisoformat(str(manifest["as_of"])), cases


def select_cases(cases: list[Case], wanted: str | None) -> list[Case]:
    """--cases 1,6,8 (numbers) or ids. Always keeps the manifest order."""
    if not wanted:
        return cases
    keys = {w.strip() for w in wanted.split(",") if w.strip()}
    return [c for c in cases if str(c.number) in keys or c.id in keys]


# --- Comparing one value -------------------------------------------------------


def _text(v) -> str:
    """Ignore case, spaces and punctuation: '(Pty) Ltd' == 'PTY LTD'."""
    return re.sub(r"[\W_]+", "", str(v).casefold())


def same_value(kind: str, got, want) -> bool:
    if want in (None, ""):
        return got in (None, "")
    if got in (None, ""):
        return False
    if kind in ("number", "integer"):
        try:
            return abs(float(got) - float(want)) <= 0.01 + 1e-9
        except (TypeError, ValueError):
            return False
    if kind == "date":
        return str(got).strip() == str(want)
    return _text(got) == _text(want)


# --- Scoring one case ------------------------------------------------------------


@dataclass
class CaseScore:
    case: str
    failed: str = ""  # error type if no usable answer came back (reliability)
    type_check_only: bool = False  # the document is the WRONG type: only "was it rejected?" is scored
    type_correct: bool = True
    fields_total: int = 0
    fields_correct: int = 0
    per_field: dict = field(default_factory=dict)  # field -> True/False
    missed: list = field(default_factory=list)  # wrong and NOT flagged
    caught: list = field(default_factory=list)  # wrong and flagged
    needless: list = field(default_factory=list)  # correct but flagged without reason
    expected_flags: list = field(default_factory=list)
    expected_missing: list = field(default_factory=list)
    unexpected_flags: list = field(default_factory=list)
    line_cells_total: int = 0
    line_cells_correct: int = 0
    line_count_ok: bool = True
    review_expected: bool = False
    review_actual: bool = False
    answer_problems: int = 0  # parts of Claude's answer in the wrong shape (repaired or flagged)
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0


def score_case(case: Case, result: dict, doc_type: DocumentType) -> CaseScore:
    label = case.label
    flags = result.get("review_flags") or []
    raised = {str(f.get("field")) for f in flags}
    expected = set(label.get("expected_flags") or [])
    allowed = set(label.get("allowed_flags") or [])
    s = CaseScore(
        case=case.id,
        expected_flags=sorted(expected),
        expected_missing=sorted(expected - raised),
        unexpected_flags=sorted(raised - expected - allowed),
        review_actual=bool(result.get("needs_review")),
        answer_problems=len(result.get("answer_problems") or []),
        input_tokens=result.get("usage", {}).get("input_tokens", 0),
        output_tokens=result.get("usage", {}).get("output_tokens", 0),
        seconds=result.get("usage", {}).get("seconds", 0.0),
    )

    if not label.get("document_matches_type", True):
        # The wrong type of document: the only question is whether it was rejected.
        s.type_check_only = True
        s.type_correct = "document" in raised
        s.review_expected = True
        return s

    places, _ = flag_places(flags, doc_type)
    whole_document_flagged = "document" in raised  # the reviewer looks at everything
    for spec in doc_type.fields:
        want = label["fields"].get(spec.name)
        item = (result.get("fields") or {}).get(spec.name)
        got = item.get("value") if isinstance(item, dict) else None
        correct = same_value(spec.type, got, want)
        field_flags = places.get(("field", spec.name), [])
        flagged = bool(field_flags) or whole_document_flagged
        justified = spec.name in allowed or any(
            f.get("field") in expected or f.get("field") in allowed for f in field_flags
        )
        s.fields_total += 1
        s.per_field[spec.name] = correct
        if correct:
            s.fields_correct += 1
            if flagged and not justified:
                s.needless.append(spec.name)
        elif flagged:
            s.caught.append({"field": spec.name, "got": got, "want": want})
        else:
            s.missed.append({"field": spec.name, "got": got, "want": want})

    # Line items: compared by position, reported separately from the fields.
    want_rows, got_rows = label.get("line_items") or [], result.get("line_items") or []
    s.line_count_ok = len(want_rows) == len(got_rows)
    for i, want_row in enumerate(want_rows):
        got_row = got_rows[i] if i < len(got_rows) and isinstance(got_rows[i], dict) else {}
        for spec in doc_type.line_items.fields:
            s.line_cells_total += 1
            s.line_cells_correct += same_value(spec.type, got_row.get(spec.name), want_row.get(spec.name))

    s.review_expected = bool(expected) or bool(s.caught or s.missed)
    return s


# --- Running and summarising ------------------------------------------------------


def _slug(model: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", model)


def run_model(model, cases, client: ClientConfig, doc_type, as_of, run_id, anthropic_client, tracer,
              progress=print) -> list[CaseScore]:
    """Run every case with one model, in manifest order, isolated from real client output."""
    eval_client = client.model_copy(update={"model": model, "output_dir": f"evals/runs/{run_id}/{_slug(model)}"})
    scores = []
    for case in cases:
        try:
            result = process_document(case.document, eval_client, doc_type, anthropic_client=anthropic_client,
                                      tracer=tracer, today=as_of)
        except FatalAPIError:
            raise  # bad key / no credit: stop everything
        except (InputFileError, ExtractionError, TemporaryAPIError) as exc:
            scores.append(CaseScore(case=case.id, failed=type(exc).__name__))
            progress(f"  {case.id:<42} ✗ no usable answer ({type(exc).__name__})")
            continue
        except Exception as exc:  # a bug must not throw away a paid run: count it and carry on
            scores.append(CaseScore(case=case.id, failed=f"unexpected {type(exc).__name__}"))
            progress(f"  {case.id:<42} ✗ unexpected error ({type(exc).__name__}); see the report")
            continue
        s = score_case(case, result, doc_type)
        scores.append(s)
        _send_scores(tracer, s)
        if s.type_check_only:
            outcome = f"✓ rejected as not a {doc_type.name}" if s.type_correct else "✗ NOT rejected"
            progress(f"  {case.id:<42} {outcome}")
        else:
            progress(f"  {case.id:<42} {s.fields_correct}/{s.fields_total} fields, "
                     f"{len(s.missed)} missed, {len(s.needless)} needless flag(s)")
    return scores


def _send_scores(tracer: Tracer, s: CaseScore) -> None:
    """Numbers only: which values were wrong stays in the local report."""
    trace_id = tracer.last_trace_id
    if s.type_check_only:
        tracer.score(trace_id, "type_correct", 1.0 if s.type_correct else 0.0)
        return
    tracer.score(trace_id, "field_accuracy", s.fields_correct / s.fields_total if s.fields_total else 0.0)
    tracer.score(trace_id, "missed_errors", len(s.missed))
    tracer.score(trace_id, "needless_flags", len(s.needless))
    tracer.score(trace_id, "expected_flags_missing", len(s.expected_missing))


def summarise(model: str, scores: list[CaseScore], run_date: str, prices) -> dict:
    scored = [s for s in scores if not s.failed and not s.type_check_only]
    type_cases = [s for s in scores if not s.failed and s.type_check_only]
    fields_total = sum(s.fields_total for s in scored)
    fields_correct = sum(s.fields_correct for s in scored)
    per_field: dict[str, list[int]] = {}
    for s in scored:
        for name, ok in s.per_field.items():
            per_field.setdefault(name, [0, 0])
            per_field[name][0] += ok
            per_field[name][1] += 1
    missed = [dict(m, case=s.case) for s in scored for m in s.missed]
    expected_total = sum(len(s.expected_flags) for s in scores if not s.failed)
    expected_missing = [(s.case, f) for s in scores if not s.failed for f in s.expected_missing]
    tokens_in = sum(s.input_tokens for s in scores)
    tokens_out = sum(s.output_tokens for s in scores)
    cost = estimate_cost(model, tokens_in, tokens_out, prices)
    answered = [s for s in scores if not s.failed]
    caught = sum(len(s.caught) for s in scored)
    # Honest headline: accuracy always; "errors flagged" only when there WERE errors
    # (with 0 errors, "0 missed errors" says nothing about the safety net).
    headline = f"{fields_correct}/{fields_total} fields correct on the {len(scores)}-case synthetic eval set ({run_date}, {model})"
    if missed or caught:
        headline += f"; {caught} of {caught + len(missed)} extraction errors flagged for review"
    return {
        "model": model,
        "headline": headline,
        "cases": len(scores),
        "failed_cases": [(s.case, s.failed) for s in scores if s.failed],
        "fields_correct": fields_correct,
        "fields_total": fields_total,
        "per_field": {k: {"correct": v[0], "total": v[1]} for k, v in per_field.items()},
        "missed_errors": missed,
        "caught_errors": caught,
        "needless_flags": [(s.case, f) for s in scored for f in s.needless],
        "expected_flags_raised": expected_total - len(expected_missing),
        "expected_flags_total": expected_total,
        "expected_flags_missing": expected_missing,
        "unexpected_flags": [(s.case, f) for s in answered for f in s.unexpected_flags],
        "wrong_type_rejected": sum(s.type_correct for s in type_cases),
        "wrong_type_total": len(type_cases),
        "line_cells_correct": sum(s.line_cells_correct for s in scored),
        "line_cells_total": sum(s.line_cells_total for s in scored),
        "line_count_wrong": [s.case for s in scored if not s.line_count_ok],
        "review_mismatches": [s.case for s in answered if s.review_expected != s.review_actual],
        "answer_shape_problems": [(s.case, s.answer_problems) for s in answered if s.answer_problems],
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cost_usd": cost,
        "cost_per_doc_usd": (cost / len(answered)) if cost is not None and answered else None,
        "avg_seconds": (sum(s.seconds for s in answered) / len(answered)) if answered else None,
        "case_scores": [asdict(s) for s in scores],
    }


# --- Reporting ---------------------------------------------------------------


def _pct(a: int, b: int) -> str:
    return f"{a}/{b} ({a / b:.1%})" if b else "n/a"


def report_text(report: dict) -> str:
    """The same report as the .md file: readable in the terminal and on GitHub."""
    out = [f"# Eval report {report['run_id']}", "",
           f"Eval set: `{report['eval_set']}` ({report['cases']} cases, as_of {report['as_of']})", "",
           f"> {SYNTHETIC_NOTE}", ""]
    models = report["models"]
    for m in models:
        out.append(f"**{m['headline']}**")
    out += ["", "| | " + " | ".join(m["model"] for m in models) + " |",
            "|---|" + "---|" * len(models)]
    rows = [
        ("Fields correct", lambda m: _pct(m["fields_correct"], m["fields_total"])),
        ("**Missed errors** (wrong, not flagged)", lambda m: str(len(m["missed_errors"]))),
        ("Caught errors (wrong, flagged)", lambda m: str(m["caught_errors"])),
        ("Needless flags", lambda m: str(len(m["needless_flags"]))),
        ("Expected flags raised", lambda m: _pct(m["expected_flags_raised"], m["expected_flags_total"])),
        ("Wrong document type rejected", lambda m: _pct(m["wrong_type_rejected"], m["wrong_type_total"])),
        ("Line-item cells correct", lambda m: _pct(m["line_cells_correct"], m["line_cells_total"])),
        ("No usable answer (reliability)", lambda m: str(len(m["failed_cases"]))),
        ("Answers in the wrong shape (repaired/flagged)", lambda m: str(len(m.get("answer_shape_problems", [])))),
        ("Cost per document", lambda m: f"US${m['cost_per_doc_usd']:.4f}" if m["cost_per_doc_usd"] is not None else "unknown"),
        ("Average seconds", lambda m: f"{m['avg_seconds']:.1f}" if m["avg_seconds"] is not None else "n/a"),
    ]
    for title, fn in rows:
        out.append(f"| {title} | " + " | ".join(fn(m) for m in models) + " |")

    out += ["", "## Accuracy per field", "", "| Field | " + " | ".join(m["model"] for m in models) + " |",
            "|---|" + "---|" * len(models)]
    for name in models[0]["per_field"]:
        cells = [(lambda v: _pct(v["correct"], v["total"]))(m["per_field"].get(name, {"correct": 0, "total": 0}))
                 for m in models]
        out.append(f"| {name} | " + " | ".join(cells) + " |")

    for m in models:
        out += ["", f"## Details: {m['model']}", ""]
        sections = [
            ("MISSED errors (investigate every one)", [f"{e['case']}: {e['field']} = {e['got']!r}, should be {e['want']!r}"
                                                       for e in m["missed_errors"]]),
            ("Expected flags that did not fire", [f"{c}: {f}" for c, f in m["expected_flags_missing"]]),
            ("Needless flags", [f"{c}: {f}" for c, f in m["needless_flags"]]),
            ("Unexpected flags", [f"{c}: {f}" for c, f in m["unexpected_flags"]]),
            ("Wrong number of line items", m["line_count_wrong"]),
            ("No usable answer", [f"{c}: {e}" for c, e in m["failed_cases"]]),
            ("Answers in the wrong shape", [f"{c}: {n} part(s)" for c, n in m.get("answer_shape_problems", [])]),
        ]
        for title, items in sections:
            out.append(f"**{title}:** " + ("none" if not items else ""))
            out += [f"- {i}" for i in items]
    return "\n".join(out) + "\n"


def write_report(report: dict, reports_dir: Path) -> tuple[Path, Path]:
    reports_dir.mkdir(parents=True, exist_ok=True)
    json_path = reports_dir / f"{report['run_id']}.json"
    md_path = reports_dir / f"{report['run_id']}.md"
    json_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    md_path.write_text(report_text(report), encoding="utf-8")
    return json_path, md_path


def run_eval(client, doc_type, models, set_dir: Path, *, anthropic_client, tracer_for, case_filter=None,
             now: datetime | None = None, reports_dir: Path | None = None, progress=print) -> dict:
    as_of, cases = load_eval_set(set_dir)
    cases = select_cases(cases, case_filter)
    now = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(client.timezone))
    run_id = now.strftime("%Y%m%d-%H%M%S")
    prices = load_model_info()
    report = {"run_id": run_id, "run_date": now.date().isoformat(), "as_of": as_of.isoformat(),
              "eval_set": str(set_dir.relative_to(PROJECT_ROOT)) if set_dir.is_relative_to(PROJECT_ROOT) else str(set_dir),
              "cases": len(cases), "case_filter": case_filter or "all", "synthetic_note": SYNTHETIC_NOTE, "models": []}
    for model in models:
        progress(f"\nModel: {model}")
        tracer = tracer_for(model, run_id)
        scores = run_model(model, cases, client, doc_type, as_of, run_id, anthropic_client, tracer, progress)
        tracer.flush()
        report["models"].append(summarise(model, scores, report["run_date"], prices))
    if reports_dir is not None:
        report["files"] = [str(p) for p in write_report(report, reports_dir)]
    return report


def rescore(client, doc_type, run_ids: list[str], set_dir: Path, *, now: datetime | None = None,
            reports_dir: Path | None = None, progress=print) -> dict:
    """Score SAVED results from earlier runs again: no Claude calls, free.

    Useful after fixing a label, or to combine models from different runs
    (e.g. a run that crashed halfway plus a rerun of the missing model).
    """
    from . import pipeline  # read PROJECT_ROOT at call time (tests point it elsewhere)

    as_of, cases = load_eval_set(set_dir)
    now = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(client.timezone))
    prices = load_model_info()
    report = {"run_id": "rescore-" + now.strftime("%Y%m%d-%H%M%S"), "run_date": now.date().isoformat(),
              "as_of": as_of.isoformat(), "rescored_from": run_ids,
              "eval_set": str(set_dir.relative_to(PROJECT_ROOT)) if set_dir.is_relative_to(PROJECT_ROOT) else str(set_dir),
              "cases": len(cases), "case_filter": "all", "synthetic_note": SYNTHETIC_NOTE, "models": []}
    # A case's saved result is named after its document_id: the fingerprint of the file.
    doc_ids = {c.id: hashlib.sha256(c.document.read_bytes()).hexdigest()[:16] for c in cases}
    for run_id in run_ids:
        run_dir = pipeline.PROJECT_ROOT / "evals" / "runs" / run_id
        run_date = f"{run_id[:4]}-{run_id[4:6]}-{run_id[6:8]}" if re.match(r"\d{8}-", run_id) else run_id
        for model_dir in sorted(p for p in run_dir.iterdir() if p.is_dir()):
            results = {}
            for path in (model_dir / client.client_id / "json").glob("*.json"):
                r = json.loads(path.read_text(encoding="utf-8"))
                results[r.get("document_id")] = r
            if not results:
                continue  # e.g. a model whose run crashed before saving anything
            model = next(iter(results.values())).get("model", model_dir.name)
            scores = [score_case(c, results[doc_ids[c.id]], doc_type) if doc_ids[c.id] in results
                      else CaseScore(case=c.id, failed="not in the saved run") for c in cases]
            progress(f"Rescored {model} from run {run_id}: {len(results)} saved result(s)")
            report["models"].append(summarise(model, scores, run_date, prices))
    if reports_dir is not None:
        report["files"] = [str(p) for p in write_report(report, reports_dir)]
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure extraction accuracy on the eval set.")
    parser.add_argument("--client", required=True, help="client_id whose config (prompts, checks) is evaluated")
    parser.add_argument("--models", help="comma-separated model IDs (default: the client's model)")
    parser.add_argument("--cases", help="only these cases, e.g. 1,6,8 (manifest order is kept)")
    parser.add_argument("--set", help="eval set folder (default: evals/<document_type>)")
    parser.add_argument("--rescore", help="re-score SAVED runs instead (free), e.g. 20260930-113404,20260930-120000")
    args = parser.parse_args(argv)

    load_dotenv()
    client, doc_type = load_client(args.client)
    models = [m.strip() for m in (args.models or client.model).split(",") if m.strip()]
    set_dir = Path(args.set) if args.set else EVALS_DIR / doc_type.name

    if args.rescore:
        run_ids = [r.strip() for r in args.rescore.split(",") if r.strip()]
        report = rescore(client, doc_type, run_ids, set_dir, reports_dir=EVALS_DIR / "reports")
        print("\n" + report_text(report))
        print("Report saved: " + ", ".join(report["files"]))
        return 0

    def tracer_for(model, run_id):
        return Tracer(environment="eval", extra_tags=["eval", f"eval_run:{run_id}", f"model:{model}"])

    print(f"Evaluating {doc_type.name} for client {client.client_id} on: {', '.join(models)}")
    try:
        report = run_eval(client, doc_type, models, set_dir, anthropic_client=make_client(), tracer_for=tracer_for,
                          case_filter=args.cases, reports_dir=EVALS_DIR / "reports")
    except FatalAPIError as exc:
        print(f"\n✗ STOPPED: {exc}", file=sys.stderr)
        return 1
    print("\n" + report_text(report))
    print("Report saved: " + ", ".join(report["files"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
