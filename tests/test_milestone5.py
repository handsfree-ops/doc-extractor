"""Milestone 5 tests: the evaluation.

Offline and free. A fake Claude answers from the eval set's own labels, so we
can check the scoring (and that labels, YAML checks and scoring agree).
"""

import copy
import importlib.util
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from extractor.config import PROJECT_ROOT, load_client
from extractor.eval import load_eval_set, run_eval, same_value, select_cases
from extractor.schema import TOOL_NAME
from extractor.tracing import Tracer

EVAL_SET = PROJECT_ROOT / "evals" / "supplier_invoice"
NOW = datetime(2026, 9, 30, 10, 0, tzinfo=timezone.utc)


def perfect_answer(label):
    """What a perfect extraction of this case looks like, in Claude's answer format."""
    if not label["document_matches_type"]:
        client, doc_type = load_client("demo_client")
        answer = {f.name: {"value": None, "confidence": "low", "note": ""} for f in doc_type.fields}
        return answer | {"line_items": [], "document_matches_type": False}
    answer = {k: {"value": v, "confidence": "high", "note": ""} for k, v in label["fields"].items()}
    if "due_date" in label["expected_flags"]:  # calculated from payment terms: medium + a note
        answer["due_date"] = {"value": label["fields"]["due_date"], "confidence": "medium",
                              "note": "Calculated from payment terms"}
    answer["line_items"] = [dict(r, confidence="high") for r in label["line_items"]]
    answer["document_matches_type"] = True
    return answer


class FakeClaude:
    """Answers in order (the eval runs cases in manifest order)."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.messages = self

    def create(self, **kwargs):
        block = SimpleNamespace(type="tool_use", name=TOOL_NAME, input=self.answers.pop(0))
        return SimpleNamespace(content=[block], stop_reason="tool_use",
                               usage=SimpleNamespace(input_tokens=1000, output_tokens=200))


class SpyTracer(Tracer):
    """Records scores instead of sending them."""

    def __init__(self):
        super().__init__(enabled=False)
        self.scores = []

    def score(self, trace_id, name, value, comment=None):
        self.scores.append((name, value, comment))


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    """Eval runs write under tmp_path, never into the real project folders."""
    monkeypatch.setattr("extractor.pipeline.PROJECT_ROOT", tmp_path)
    return tmp_path


def run(answers, tmp_path, cases=None, tracer=None):
    client, doc_type = load_client("demo_client")
    tracer = tracer or SpyTracer()
    report = run_eval(client, doc_type, ["claude-sonnet-5"], EVAL_SET, anthropic_client=FakeClaude(answers),
                      tracer_for=lambda model, run_id: tracer, case_filter=cases, now=NOW,
                      reports_dir=tmp_path / "reports", progress=lambda *a: None)
    return report, report["models"][0], tracer


# --- Comparing values ---------------------------------------------------------


def test_same_value_rules():
    assert same_value("number", 1234.56, 1234.564)  # within a cent
    assert not same_value("number", 1234.56, 1234.58)
    assert same_value("number", None, None)
    assert not same_value("number", None, 12.0)
    assert same_value("date", "2026-09-15", "2026-09-15") and not same_value("date", "2026-09-16", "2026-09-15")
    assert same_value("string", "KAROO OFFICE SUPPLIES (PTY) LTD", "Karoo Office Supplies Pty Ltd")
    assert not same_value("string", "Karoo Office Suppliers", "Karoo Office Supplies")


def test_cases_can_be_selected_but_keep_their_order():
    _, cases = load_eval_set(EVAL_SET)
    assert [c.number for c in select_cases(cases, "20,1")] == [1, 20]


# --- The whole eval set with perfect answers ------------------------------------


def test_perfect_answers_score_perfectly_on_the_whole_set(isolated):
    """Labels, YAML checks and scoring must all agree: perfect answers -> perfect scores."""
    _, cases = load_eval_set(EVAL_SET)
    assert len(cases) == 25
    report, m, _ = run([perfect_answer(c.label) for c in cases], isolated)

    assert m["missed_errors"] == []
    assert m["fields_correct"] == m["fields_total"] > 0
    assert m["needless_flags"] == []
    assert m["expected_flags_missing"] == []  # incl. the duplicate (case 20) and the due date (case 6)
    assert m["expected_flags_raised"] == m["expected_flags_total"]
    assert m["unexpected_flags"] == []
    assert m["wrong_type_rejected"] == m["wrong_type_total"] == 4
    assert m["line_cells_correct"] == m["line_cells_total"]
    assert m["review_mismatches"] == []
    # No errors made -> the headline states accuracy only, no empty "0 missed errors"
    assert m["headline"] == "189/189 fields correct on the 25-case synthetic eval set (2026-09-30, claude-sonnet-5)"


# --- Planted mistakes -----------------------------------------------------------


def test_planted_mistakes_are_scored_as_missed_caught_or_needless(isolated):
    _, cases = load_eval_set(EVAL_SET)
    answers = [perfect_answer(c.label) for c in cases[:3]]
    answers[0]["supplier_name"]["value"] = "Karoo Office Suppliers"  # wrong, and nothing can catch it
    answers[1]["total_amount"]["value"] = 1.00  # wrong, and total_adds_up will flag it
    answers[2]["invoice_number"]["confidence"] = "medium"  # correct, but flagged anyway
    _, m, _ = run(answers, isolated, cases="1,2,3")

    assert [(e["case"], e["field"]) for e in m["missed_errors"]] == [("case_01_clean", "supplier_name")]
    assert m["caught_errors"] >= 1
    assert ("case_03_clean_layout_c", "invoice_number") in m["needless_flags"]
    assert m["headline"] == ("25/27 fields correct on the 3-case synthetic eval set (2026-09-30, claude-sonnet-5); "
                             "1 of 2 extraction errors flagged for review")


def test_no_usable_answer_counts_as_reliability_not_field_errors(isolated):
    _, cases = load_eval_set(EVAL_SET)
    no_tool_call = SimpleNamespace(content=[], stop_reason="end_turn", usage=SimpleNamespace(input_tokens=1, output_tokens=1))

    class SilentClaude(FakeClaude):
        def create(self, **kwargs):
            return no_tool_call

    client, doc_type = load_client("demo_client")
    report = run_eval(client, doc_type, ["claude-sonnet-5"], EVAL_SET, anthropic_client=SilentClaude([]),
                      tracer_for=lambda m, r: SpyTracer(), case_filter="1", now=NOW, progress=lambda *a: None)
    m = report["models"][0]
    assert m["failed_cases"] == [("case_01_clean", "ExtractionError")]
    assert m["fields_total"] == 0 and m["missed_errors"] == []


# --- Reports, isolation, Langfuse -------------------------------------------------


def test_report_files_isolation_and_scores(isolated):
    _, cases = load_eval_set(EVAL_SET)
    tracer = SpyTracer()
    report, m, _ = run([perfect_answer(c.label) for c in cases[:2]], isolated, cases="1,2", tracer=tracer)

    md = (isolated / "reports" / f"{report['run_id']}.md").read_text(encoding="utf-8")
    assert "synthetic eval set" in md and "Missed errors" in md
    assert json.loads((isolated / "reports" / f"{report['run_id']}.json").read_text(encoding="utf-8"))["cases"] == 2

    # Results went to evals/runs/<run>/..., never to the client's own output folder
    assert not (isolated / "output").exists()
    assert list((isolated / "evals" / "runs").rglob("*.json"))

    # Langfuse gets numbers only
    names = {name for name, _, _ in tracer.scores}
    assert {"field_accuracy", "missed_errors", "needless_flags", "expected_flags_missing"} <= names
    assert all(isinstance(value, (int, float)) for _, value, _ in tracer.scores)


# --- Stage B: models that can't be forced to call the tool ----------------------------


def test_model_capabilities_come_from_models_yaml():
    from extractor.llm import supports_forced_tool_choice

    assert supports_forced_tool_choice("claude-sonnet-5") is True
    assert supports_forced_tool_choice("claude-haiku-4-5-20251001") is True
    assert supports_forced_tool_choice("claude-sonnet-5-5") is False
    assert supports_forced_tool_choice("some-future-model") is True  # not listed: assume yes


def _call(model, fake):
    from extractor.llm import call_claude
    from extractor.schema import build_system_prompt, build_tool

    _, doc_type = load_client("demo_client")
    tool = build_tool(doc_type)
    call_claude(fake, model=model, max_tokens=10, system_prompt=build_system_prompt(doc_type),
                content_block={"type": "text", "text": "x"}, tool=tool)
    return tool


def test_unforceable_model_gets_auto_choice_and_a_strict_tool():
    fake = FakeClaude([perfect_answer(load_eval_set(EVAL_SET)[1][0].label)])
    sent = {}
    original = fake.create
    fake.create = lambda **kw: (sent.update(kw), original(**kw))[1]
    original_tool = _call("claude-sonnet-5-5", fake)

    assert sent["tool_choice"] == {"type": "auto"}
    tool = sent["tools"][0]
    assert tool["strict"] is True
    objects = []

    def collect(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                objects.append(node)
            for v in node.values():
                collect(v)
        elif isinstance(node, list):
            for v in node:
                collect(v)

    collect(tool["input_schema"])
    assert objects and all(o.get("additionalProperties") is False for o in objects)
    assert "additionalProperties" not in original_tool["input_schema"]  # the original form is untouched
    assert "calling the record_extraction tool" in sent["messages"][0]["content"][1]["text"]


def test_forceable_model_still_uses_forced_choice():
    fake = FakeClaude([perfect_answer(load_eval_set(EVAL_SET)[1][0].label)])
    sent = {}
    original = fake.create
    fake.create = lambda **kw: (sent.update(kw), original(**kw))[1]
    _call("claude-sonnet-5", fake)
    assert sent["tool_choice"] == {"type": "tool", "name": TOOL_NAME}
    assert "strict" not in sent["tools"][0]


def test_reply_without_a_tool_call_is_an_extraction_error():
    from extractor.llm import ExtractionError

    class ChattyClaude:
        messages = None

        def __init__(self):
            self.messages = self

        def create(self, **kw):
            text = SimpleNamespace(type="text", text="Here is the data: ...")
            return SimpleNamespace(content=[text], stop_reason="end_turn",
                                   usage=SimpleNamespace(input_tokens=1, output_tokens=1))

    with pytest.raises(ExtractionError, match="did not return structured data"):
        _call("claude-sonnet-5-5", ChattyClaude())


# --- Robustness: malformed answers, crashes, rescoring ----------------------------------


def test_field_sent_as_json_text_is_decoded_and_garbage_is_flagged_not_crashed():
    from extractor.schema import normalise_answer

    _, doc_type = load_client("demo_client")
    answer = perfect_answer(load_eval_set(EVAL_SET)[1][0].label)
    answer["supplier_name"] = json.dumps(answer["supplier_name"])  # an object sent as TEXT
    answer["invoice_number"] = "INV-2026-0147"  # a bare string instead of {value, confidence}
    answer["line_items"] = json.dumps(answer["line_items"])
    clean, problems = normalise_answer(doc_type, answer)

    assert clean["supplier_name"]["value"] == "Karoo Office Supplies (Pty) Ltd"  # decoded
    assert clean["invoice_number"] == {"value": None, "confidence": "low",
                                       "note": "The answer for this field came back in an unexpected format."}
    assert len(clean["line_items"]) == 3
    assert "supplier_name: came back as text, decoded" in problems
    assert "invoice_number: unexpected format, ignored" in problems
    assert not any("INV-2026" in p for p in problems)  # problems name fields, never values


def test_malformed_answer_goes_through_the_pipeline_and_is_flagged(isolated):
    _, cases = load_eval_set(EVAL_SET)
    answer = perfect_answer(cases[0].label)
    answer["invoice_number"] = "INV-2026-0147"  # wrong shape
    _, m, _ = run([answer], isolated, cases="1")
    assert m["failed_cases"] == []  # no crash
    assert m["missed_errors"] == []  # the broken field is flagged ("Required field missing")
    assert m["answer_shape_problems"] == [("case_01_clean", 1)]


def test_an_unexpected_crash_in_one_case_does_not_lose_the_run(isolated, monkeypatch):
    _, cases = load_eval_set(EVAL_SET)
    calls = {"n": 0}
    real = __import__("extractor.eval", fromlist=["process_document"]).process_document

    def sometimes_broken(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise AttributeError("a bug")
        return real(*a, **kw)

    monkeypatch.setattr("extractor.eval.process_document", sometimes_broken)
    _, m, _ = run([perfect_answer(c.label) for c in cases[1:2]], isolated, cases="1,2")
    assert m["failed_cases"] == [("case_01_clean", "unexpected AttributeError")]
    assert m["fields_correct"] == 9  # case 2 was still scored


def test_rescore_rebuilds_a_report_from_saved_results_without_calling_claude(isolated):
    from extractor.eval import rescore

    _, cases = load_eval_set(EVAL_SET)
    report, first, _ = run([perfect_answer(c.label) for c in cases[:3]], isolated, cases="1,2,3")
    client, doc_type = load_client("demo_client")
    again = rescore(client, doc_type, [report["run_id"]], EVAL_SET, now=NOW,
                    reports_dir=isolated / "reports", progress=lambda *a: None)
    m = again["models"][0]
    assert m["model"] == "claude-sonnet-5"
    assert m["fields_correct"] == first["fields_correct"] == 27
    # Cases that weren't in the saved run are reported as such, not silently skipped
    assert len(m["failed_cases"]) == 22 and m["failed_cases"][0][1] == "not in the saved run"
    assert (isolated / "reports" / f"{again['run_id']}.md").exists()


# --- The generator's self-check -----------------------------------------------------


def _generator():
    spec = importlib.util.spec_from_file_location("make_eval_set", PROJECT_ROOT / "scripts" / "make_eval_set.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_label_on_disk_passes_the_self_check():
    gen = _generator()
    _, cases = load_eval_set(EVAL_SET)
    for case in cases:
        gen.self_check(case.id, case.label)  # raises SystemExit if a label disagrees with the checks


def test_self_check_catches_a_wrong_label():
    gen = _generator()
    _, cases = load_eval_set(EVAL_SET)
    bad = copy.deepcopy(cases[7].label)  # case 8: bad line maths
    bad["expected_flags"] = []  # "forgot" the expected flags
    with pytest.raises(SystemExit, match="SELF-CHECK FAILED"):
        gen.self_check(cases[7].id, bad)
