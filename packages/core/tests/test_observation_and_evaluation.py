# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""Tests for run traces, evaluator contracts, reports and VersionGate comparisons."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from utter_core.evaluate import (
    AgentEvaluator,
    Criterion,
    EvalCase,
    EvalSuite,
    EvaluationRequest,
)
from utter_core.improve.gate import VersionGate
from utter_core.observe.trace import BlobStore, RunTrace, TraceRecorder


def _fake_event(payload: dict, *, input_value=None, output=None, dependencies=None):
    return SimpleNamespace(
        to_dict=lambda: payload,
        input=input_value,
        output=output,
        dependencies=dependencies or {},
    )


def _request() -> tuple[EvaluationRequest, EvalSuite]:
    criteria = [
        Criterion(id="exact", statement="Final value must be ECHO", blocking=True),
        Criterion(id="non_empty", statement="Value is not empty", weight=1.0),
    ]
    suite = EvalSuite(
        suite_id="demo-suite",
        workflow_id="demo",
        criteria=criteria,
        cases=[EvalCase(case_id="case1", source_run_id="r1")],
    )
    request = EvaluationRequest(
        evaluation_id="eval-1",
        workflow_id="demo",
        workflow_version=1,
        run_id="r1",
        feedback="The output should be uppercase.",
        criteria=criteria,
        current={"Echo": {"derived": {"value": "ECHO"}}},
        expected={"Echo": {"derived": {"value": "ECHO"}}},
        baseline={"Echo": {"derived": {"value": "echo"}}},
        epoch=suite.epoch("agent"),
        candidate_id="cand-1",
    )
    return request, suite


def test_trace_recorder_writes_jsonl_blobs_and_metadata(tmp_path: Path) -> None:
    root = tmp_path / "wf"
    recorder = TraceRecorder(
        root,
        workflow_id="demo",
        workflow_version=2,
        plan_digest="plan-digest",
        node_metadata={"Echo": {"node_id": "n1", "version": 3, "source_digest": "abc"}},
        blob_threshold=1000,
    )
    large = "x" * 2000
    output = SimpleNamespace(card={"label": "Echo"}, derived={"value": "hello"})
    payload = {
        "protocol_version": 1,
        "status": "completed",
        "workflow_id": "demo",
        "request_id": "run-1",
        "trace_id": "run-1",
        "step_id": "Echo",
        "node_kind": "WorkflowStepNode",
        "node_class": "Echo",
        "attempt": 1,
        "loop_iteration": 0,
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:00:01Z",
        "duration_ms": 1.5,
        "input": large,
        "input_digest": "input-digest",
        "dependencies": {},
        "dependency_digests": {},
        "output": {"card": {"label": "Echo"}, "derived": {"value": "hello"}, "digest": "out-digest"},
        "output_digest": "out-digest",
        "error": None,
        "state": {"reads": [], "writes": ["Echo"], "deleted": [], "before_keys": [], "after_keys": ["Echo"]},
    }
    recorder.record_step(_fake_event(payload, input_value=b"binary-payload", output=output))

    trace_path = root / "runs" / "run-1" / "trace.jsonl"
    assert trace_path.is_file()
    raw = json.loads(trace_path.read_text(encoding="utf-8").splitlines()[0])
    assert raw["workflow_version"] == 2 and raw["plan_digest"] == "plan-digest"
    assert raw["node"] == {"node_id": "n1", "version": 3, "source_digest": "abc"}
    assert raw["input"] == {"$text": {"sha256": hashlib.sha256(large.encode()).hexdigest(), "size": 2000}}
    blobs = root / "runs" / "run-1" / "blobs"
    assert (blobs / hashlib.sha256(b"binary-payload").hexdigest()).is_file()
    assert (blobs / hashlib.sha256(large.encode()).hexdigest()).is_file()

    trace = RunTrace.load(root, "run-1")
    assert trace.restore(raw["input"]) == large
    assert trace.run_id == "run-1" and trace.workflow_version == 2
    node = trace.node("Echo")
    assert node is not None and node["output"]["derived"] == {"value": "hello"}
    assert node["state"]["writes"] == ["Echo"] and node["node"]["version"] == 3
    assert trace.final_nodes() == ["Echo"]
    assert trace.final_outputs() == {"Echo": node["output"]}
    summary = RunTrace.summary(root, "run-1")
    assert summary == {"available": True, "path": "runs/run-1/trace.jsonl", "event_count": 1}
    restored = RunTrace.from_dict(trace.to_dict())
    assert restored.node("Echo") is not None and restored.workflow_version == 2
    assert BlobStore(blobs).read(hashlib.sha256(large.encode()).hexdigest()) == large.encode()


def test_agent_evaluator_exposes_contract_and_builds_reports() -> None:
    request, _suite = _request()
    evaluator = AgentEvaluator()
    assert evaluator.evaluate(request) is None

    contract = evaluator.contract(request)
    assert contract["stage"] == "evaluation" and contract["evaluation_id"] == "eval-1"
    context = contract["context"]
    assert context["feedback"] == request.feedback
    assert context["true_result"] == request.expected
    assert context["current_result"] == request.current
    assert context["baseline_result"] == request.baseline
    assert [item["id"] for item in context["criteria"]] == ["exact", "non_empty"]
    assert contract["contract"]["instructions"]
    assert contract["contract"]["schema"]["results"]

    submission = {
        "results": [
            {"criterion_id": "exact", "score": 1.0, "pass": True, "evidence": "matches expected"},
            {"criterion_id": "non_empty", "score": 1.0, "pass": True},
        ],
        "baseline_results": [
            {"criterion_id": "exact", "score": 0.0, "pass": False},
            {"criterion_id": "non_empty", "score": 1.0, "pass": True},
        ],
    }
    outcome = evaluator.collect(request, submission)
    candidate, baseline = outcome["candidate"], outcome["baseline"]
    assert candidate["overall_score"] == 1.0 and candidate["blocking_passed"] is True
    assert candidate["criterion_scores"]["exact"]["blocking"] is True
    assert candidate["eval_id"] == "eval-1" and candidate["evaluator"] == "agent"
    assert candidate["epoch"] == request.epoch and candidate["candidate_id"] == "cand-1"
    assert baseline is not None
    assert baseline["overall_score"] == 0.5 and baseline["blocking_passed"] is False
    assert baseline["eval_id"] == "eval-1-baseline"

    empty = evaluator.collect(request, {})["candidate"]
    assert empty["evaluable"] is False and empty["blocking_passed"] is False
    assert evaluator.collect(request, {"results": submission["results"]})["baseline"] is None


def test_version_gate_promotes_only_non_regressing_improvements() -> None:
    request, _suite = _request()
    evaluator = AgentEvaluator()
    candidate = evaluator.collect(request, {
        "results": [
            {"criterion_id": "exact", "score": 1.0, "pass": True},
            {"criterion_id": "non_empty", "score": 1.0, "pass": True},
        ],
        "baseline_results": [
            {"criterion_id": "exact", "score": 0.0, "pass": False},
            {"criterion_id": "non_empty", "score": 1.0, "pass": True},
        ],
    })
    hard_ok = {"hard_checks": {"contract": True, "test": True, "runtime": True, "graph": True}, "findings": []}
    gate = VersionGate(min_gain=0.0)

    decision = gate.evaluate(hard_ok, candidate["candidate"], candidate["baseline"])
    assert decision["decision"] == "promote" and decision["reason"] == "better"
    assert decision["comparison"]["delta"] == 0.5
    assert gate.apply(None, "cand-1", {"decision": "rejected"})["promoted"] is False

    equal = gate.evaluate(hard_ok, candidate["candidate"], candidate["candidate"])
    assert equal["decision"] == "rejected" and equal["reason"] == "no_improvement"
    stalled = gate.evaluate(hard_ok, candidate["baseline"], candidate["baseline"])
    assert stalled["decision"] == "rejected" and stalled["reason"] == "blocking_failed"

    blocking_base = {
        **candidate["baseline"],
        "criterion_scores": {
            "exact": {"score": 1.0, "pass": True, "blocking": True},
            "non_empty": {"score": 0.0, "pass": False, "blocking": False},
        },
        "overall_score": 0.5,
    }
    blocking_cand = {
        **candidate["candidate"],
        "criterion_scores": {
            "exact": {"score": 0.0, "pass": False, "blocking": True},
            "non_empty": {"score": 1.0, "pass": True, "blocking": False},
        },
        "overall_score": 0.9,
    }
    blocked = gate.compare(blocking_cand, blocking_base)
    assert blocked["better"] is False and blocked["reason"] == "blocking_regression"
    assert blocked["criterion_id"] == "exact"

    other_epoch = {**candidate["candidate"], "epoch": {**candidate["candidate"]["epoch"], "suite_version": 2}}
    assert gate.compare(other_epoch, candidate["baseline"])["reason"] == "epoch_mismatch"
    assert gate.compare(candidate["candidate"], None)["reason"] == "baseline_evaluation_missing"

    hard_failed_candidate = {**hard_ok, "findings": [{"rule_id": "node.test_failed"}]}
    failed = gate.evaluate(hard_failed_candidate, candidate["candidate"], candidate["baseline"])
    assert failed["decision"] == "rejected" and failed["reason"] == "hard_gate_failed"
    unevaluated = gate.evaluate(hard_ok, None, candidate["baseline"])
    assert unevaluated["reason"] == "candidate_not_evaluated"
