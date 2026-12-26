# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""Candidate overlay, isolated replay, evaluator contracts and VersionGate promotion tests."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from builder_fixtures import Agent, graph_of
from utter_core.builder import BuildSettings, WorkflowBuilder
from utter_core.evaluate.evaluator import Evaluator

REQUIREMENT = """# Requirement analysis

## Background
Echo text.

## Goals
Echo the provided text.

## Scope
One automatic node.

## Functional Details

| node id | meta_node_kind | ext_data.type | purpose | depends |
| --- | --- | --- | --- | --- |
| Echo | WorkflowStepNode | none | Echo the input | - |
"""

CODE = '''from __future__ import annotations

from typing import Any

from ag_ui_workflow.nodes import WorkflowStepNode
from ag_ui_workflow.workflow_types import StepRunOutput


class Echo(WorkflowStepNode):
    STEP_ID = "Echo"
    TITLE = "Echo"
    PROMPT = "Echo"
    DEPENDENCIES: list[str] = []
    INPUT_REQUIRED = False

    def process_input(
        self,
        user_input: str,
        dependency_results: dict[str, StepRunOutput],
        session_state: dict[str, Any],
    ) -> StepRunOutput:
        value = "echo"
        session_state["Echo"] = value
        return StepRunOutput(card={"label": "Echo", "value": value}, derived={"value": value})
'''

TEST = '''import importlib.util
from pathlib import Path


def _node():
    path = Path(__file__).resolve().parents[1] / "Echo.py"
    spec = importlib.util.spec_from_file_location("Echo", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Echo()


def test_identity():
    assert _node().STEP_ID == "Echo"


def test_behavior():
    assert _node().process_input("", {}, {}).derived == {"value": "echo"}
'''


class EchoEvaluator(Evaluator):
    """Test evaluator: scores whether the final derived value equals the expected text."""

    name = "test-echo"

    @staticmethod
    def _value(result: Any) -> Any:
        if isinstance(result, Mapping):
            derived = result.get("derived")
            if isinstance(derived, Mapping) and "value" in derived:
                return derived["value"]
            for item in result.values():
                found = EchoEvaluator._value(item)
                if found is not None:
                    return found
        return None

    def evaluate(self, request) -> Mapping[str, Any]:
        expected = request.expected

        def score(result: Any) -> dict[str, Any]:
            observed = self._value(result)
            passed = observed == expected
            return {
                "criterion_id": "exact",
                "score": 1.0 if passed else 0.0,
                "pass": passed,
                "evidence": observed,
            }

        submission: dict[str, Any] = {"results": [score(request.current)]}
        if request.baseline is not None:
            submission["baseline_results"] = [score(request.baseline)]
        return submission


def _build(builder: WorkflowBuilder) -> str:
    workflow_id = builder.create_workflow("echo-improve", brief="Echo text")["workflow_id"]
    graph = graph_of(("Echo", []))
    builder.begin_build(workflow_id, "Echo text")
    script = {
        "requirement:requirement": [{"requirement": REQUIREMENT}],
        "graph:graph": [{"graph": graph}],
        "node:Echo": [{"code": CODE, "test": TEST}],
    }
    Agent(builder, workflow_id, script).run()
    assert builder.get_build_state(workflow_id)["status"] == "completed"
    return workflow_id


def _write_trace(store, workflow_id: str, run_id: str, version: int, value: str) -> dict:
    root = store.directory / "runs" / run_id
    root.mkdir(parents=True, exist_ok=True)
    event = {
        "protocol_version": 1,
        "status": "completed",
        "workflow_id": workflow_id,
        "workflow_version": version,
        "plan_digest": "",
        "request_id": run_id,
        "trace_id": run_id,
        "run_id": run_id,
        "step_id": "Echo",
        "node_kind": "WorkflowStepNode",
        "node_class": "Echo",
        "attempt": 1,
        "loop_iteration": 0,
        "loop_iterations": {},
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:00:01Z",
        "duration_ms": 1.0,
        "input": "",
        "input_digest": "in-digest",
        "dependencies": {},
        "dependency_digests": {},
        "output": {
            "card": {"label": "Echo", "value": value},
            "derived": {"value": value},
            "digest": "out-digest",
        },
        "output_digest": "out-digest",
        "error": None,
        "state": {
            "reads": [], "writes": ["Echo"], "deleted": [],
            "before_keys": [], "after_keys": ["Echo"],
        },
        "node": {},
    }
    (root / "trace.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
    (root / "trace.json").write_text(json.dumps({
        "schema_version": 1,
        "run_id": run_id,
        "trace_id": run_id,
        "workflow_id": workflow_id,
        "workflow_version": version,
        "plan_digest": "",
        "node_metadata": {},
    }) + "\n", encoding="utf-8")
    return {
        "schema_version": 1,
        "protocol_version": 1,
        "run_id": run_id,
        "trace_id": run_id,
        "workflow_id": workflow_id,
        "workflow_version": version,
        "plan_digest": "",
        "nodes": [{
            "step_id": "Echo",
            "status": "completed",
            "workflow_id": workflow_id,
            "workflow_version": version,
            "input": "",
            "input_digest": "in-digest",
            "dependencies": {},
            "dependency_digests": {},
            "output": event["output"],
            "output_digest": "out-digest",
            "state": event["state"],
            "error": None,
            "attempt": 1,
            "loop_iteration": 0,
            "timing": {},
        }],
        "edges": [],
    }


def test_structure_candidate_can_add_a_node_and_promote_a_new_graph(tmp_path: Path) -> None:
    builder = WorkflowBuilder(storage_dir=tmp_path / "workflows", settings=BuildSettings(max_attempts=3))
    try:
        workflow_id = _build(builder)
        store = builder.store(workflow_id)
        baseline_trace = _write_trace(store, workflow_id, "run-1", 1, "echo")
        builder.create_eval_suite(
            workflow_id,
            "upper-suite",
            criteria=[{"id": "exact", "statement": "Final value must be ECHO.", "blocking": True}],
            cases=[{
                "case_id": "case1",
                "source_run_id": "run-1",
                "split": "gate",
                "inputs": {"Echo": ""},
            }],
        )
        opened = builder.begin_improvement(
            workflow_id,
            "Add an uppercase node after Echo",
            suite_id="upper-suite",
            run_id="run-1",
            trace=baseline_trace,
            expected="ECHO",
            budget={"max_candidates": 2},
        )
        task = opened["open_task"]
        graph = graph_of(("Echo", []), ("Upper", ["Echo"]))
        upper_code = '''from __future__ import annotations

from typing import Any

from ag_ui_workflow.nodes import WorkflowStepNode
from ag_ui_workflow.workflow_types import StepRunOutput


class Upper(WorkflowStepNode):
    STEP_ID = "Upper"
    TITLE = "Upper"
    PROMPT = "Upper"
    DEPENDENCIES: list[str] = ["Echo"]
    INPUT_REQUIRED = False

    def process_input(
        self,
        user_input: str,
        dependency_results: dict[str, StepRunOutput],
        session_state: dict[str, Any],
    ) -> StepRunOutput:
        value = dependency_results["Echo"].derived["value"].upper()
        return StepRunOutput(card={"label": "Upper", "value": value}, derived={"value": value})
'''
        upper_test = '''import importlib.util
from pathlib import Path

from ag_ui_workflow.workflow_types import StepRunOutput


def _node():
    path = Path(__file__).resolve().parents[1] / "Upper.py"
    spec = importlib.util.spec_from_file_location("Upper", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Upper()


def test_identity():
    assert _node().STEP_ID == "Upper"


def test_behavior():
    output = _node().process_input(
        "", {"Echo": StepRunOutput(card={}, derived={"value": "echo"})}, {},
    )
    assert output.derived == {"value": "ECHO"}
'''
        result = builder.submit_candidate(
            workflow_id,
            opened["session_id"],
            task_id=task["task_id"],
            kind="structure",
            target="workflow",
            graph=graph,
            node_artifacts={"Upper": {"code": upper_code, "test": upper_test}},
            evaluator=EchoEvaluator(),
        )
        assert result["accepted"] is True, result
        assert result["promoted"] is True, result
        assert result["gate"]["decision"] == "promote"
        assert store.latest_workflow()["version"] == 2
        nodes = {node["step_id"]: node for node in builder.list_nodes(workflow_id)}
        assert set(nodes) == {"Echo", "Upper"}
        assert nodes["Echo"]["version"] == 1 and nodes["Upper"]["version"] == 1
        assert 'STEP_ID = "Upper"' in builder.read_artifact(workflow_id, "source", node="Upper")["content"]
        described = builder.describe_workflow(workflow_id)
        assert [node["step_id"] for node in described["nodes"]] == ["Echo", "Upper"]
        assert builder.verify_workflow(workflow_id)["ok"] is True
    finally:
        builder.close()


def test_improvement_session_replays_candidate_and_promotes_only_when_better(tmp_path: Path) -> None:
    builder = WorkflowBuilder(storage_dir=tmp_path / "workflows", settings=BuildSettings(max_attempts=3))
    try:
        workflow_id = _build(builder)
        store = builder.store(workflow_id)
        baseline_trace = _write_trace(store, workflow_id, "run-1", 1, "echo")
        suite = builder.create_eval_suite(
            workflow_id,
            "echo-suite",
            criteria=[{
                "id": "exact",
                "statement": "Final output must be uppercase ECHO.",
                "blocking": True,
                "weight": 1.0,
            }],
            cases=[{
                "case_id": "case1",
                "source_run_id": "run-1",
                "split": "search",
                "inputs": {"Echo": ""},
            }],
            description="Echo improvement suite",
        )
        assert suite["epoch"]["suite_version"] == 1

        opened = builder.begin_improvement(
            workflow_id,
            "Make echo uppercase",
            suite_id="echo-suite",
            run_id="run-1",
            trace=baseline_trace,
            target="Echo",
            expected="ECHO",
            budget={"max_candidates": 3},
        )
        session_id = opened["session_id"]
        assert opened["status"] == "proposing_candidates"
        assert opened["baseline_eval"] is None
        task = opened["open_task"]
        assert task["stage"] == "candidate" and task["context"]["candidate"]["kind"] == "node"
        assert task["context"]["candidate"]["target"] == "Echo"
        assert opened["diagnosis"] is None

        new_code = CODE.replace('value = "echo"', 'value = "ECHO"')
        new_test = TEST.replace('"echo"', '"ECHO"')
        accepted = builder.submit_candidate(
            workflow_id,
            session_id,
            task_id=task["task_id"],
            artifacts={"code": new_code, "test": new_test},
            evaluator=EchoEvaluator(),
        )
        assert accepted["accepted"] is True, accepted
        assert accepted["promoted"] is True
        assert accepted["gate"]["decision"] == "promote"
        assert accepted["evaluation"]["overall_score"] == 1.0
        assert accepted["promoted_version"] == 2
        assert store.latest_workflow()["version"] == 2
        assert builder.list_nodes(workflow_id)[0]["version"] == 2
        promoted_source = builder.read_artifact(workflow_id, "source", node="Echo")
        assert promoted_source["version"] == 2 and 'value = "ECHO"' in promoted_source["content"]
        assert accepted["state"]["baseline_version"] == 2
        assert accepted["state"]["baseline_eval"]["overall_score"] == 1.0
        assert accepted["next_task"] is not None

        # Candidate overlay and audit artifacts are integrity-checked with the rest of the workflow.
        assert builder.verify_workflow(workflow_id)["ok"] is True
        candidates = store.list_candidates()
        assert any(item["status"] == "promoted" for item in candidates)
        candidate_id = next(item["candidate_id"] for item in candidates if item["status"] == "promoted")
        assert store.load_candidate_gate(candidate_id)["decision"] == "promote"
        assert store.load_candidate_evaluation(candidate_id)["overall_score"] == 1.0

        # A worse candidate is retained but never changes the active snapshot.
        next_task = accepted["next_task"]
        rejected = builder.submit_candidate(
            workflow_id,
            session_id,
            task_id=next_task["task_id"],
            artifacts={"code": CODE, "test": TEST},
            evaluator=EchoEvaluator(),
        )
        assert rejected["accepted"] is True
        assert rejected["promoted"] is False
        assert rejected["gate"]["decision"] == "rejected"
        assert rejected["gate"]["reason"] in {"blocking_regression", "no_improvement"}
        assert store.latest_workflow()["version"] == 2
        assert builder.list_nodes(workflow_id)[0]["version"] == 2
        assert builder.verify_workflow(workflow_id)["ok"] is True

        # Hard-gate failures are rejected with findings and consume the remaining budget.
        third_task = rejected["next_task"]
        hard_failed = builder.submit_candidate(
            workflow_id,
            session_id,
            task_id=third_task["task_id"],
            artifacts={"code": CODE.replace('value = "echo"', 'value = = "echo"'), "test": TEST},
            evaluator=EchoEvaluator(),
        )
        assert hard_failed["accepted"] is False and hard_failed["promoted"] is False
        assert hard_failed["findings"]
        assert hard_failed["gate"]["reason"] == "hard_gate_failed"
        assert hard_failed["state"]["status"] == "stopped"
        assert hard_failed["state"]["stop_reason"] == "budget_exhausted"
        assert store.latest_workflow()["version"] == 2

        stopped = builder.stop_improvement(workflow_id, session_id, "done")
        assert stopped["status"] == "stopped"
        assert stopped["next_action"]["kind"] == "stopped"
    finally:
        builder.close()


def test_candidate_evaluation_can_be_delegated_to_agent_contract(tmp_path: Path) -> None:
    builder = WorkflowBuilder(storage_dir=tmp_path / "workflows", settings=BuildSettings(max_attempts=3))
    try:
        workflow_id = _build(builder)
        store = builder.store(workflow_id)
        baseline_trace = _write_trace(store, workflow_id, "run-1", 1, "echo")
        builder.create_eval_suite(
            workflow_id,
            "agent-suite",
            criteria=[{"id": "exact", "statement": "Final value must be ECHO.", "blocking": True}],
            cases=[{"case_id": "case1", "source_run_id": "run-1", "split": "gate"}],
        )
        opened = builder.begin_improvement(
            workflow_id,
            "Make echo uppercase",
            suite_id="agent-suite",
            run_id="run-1",
            trace=baseline_trace,
            target="Echo",
            expected="ECHO",
            budget={"max_candidates": 1},
        )
        task = opened["open_task"]
        submitted = builder.submit_candidate(
            workflow_id,
            opened["session_id"],
            task_id=task["task_id"],
            artifacts={
                "code": CODE.replace('value = "echo"', 'value = "ECHO"'),
                "test": TEST.replace('"echo"', '"ECHO"'),
            },
        )
        assert submitted["accepted"] is True and submitted["status"] == "awaiting_evaluation"
        contract = submitted["contract"]
        assert contract["stage"] == "evaluation"
        assert contract["context"]["true_result"] == "ECHO"
        assert contract["context"]["current_result"] and contract["context"]["baseline_result"]
        evaluation_id = submitted["evaluation_id"]
        assert store.load_pending_evaluation(evaluation_id)["session_id"] == opened["session_id"]
        waiting = builder.get_improvement_state(workflow_id, opened["session_id"])
        assert waiting["status"] == "evaluating_candidates"
        assert waiting["next_action"] == {"kind": "submit_evaluation", "evaluation_id": evaluation_id}

        completed = builder.submit_evaluation(workflow_id, evaluation_id, {
            "results": [{"criterion_id": "exact", "score": 1.0, "pass": True, "evidence": "ECHO"}],
            "baseline_results": [{"criterion_id": "exact", "score": 0.0, "pass": False, "evidence": "echo"}],
        })
        assert completed["promoted"] is True and completed["promoted_version"] == 2
        assert completed["gate"]["decision"] == "promote"
        assert store.latest_workflow()["version"] == 2
        assert completed["state"]["status"] == "stopped"
        assert completed["state"]["stop_reason"] == "budget_exhausted"
        assert not (store.directory / "evals" / "requests" / f"{evaluation_id}.json").exists()
    finally:
        builder.close()


def test_begin_evaluation_returns_contract_or_report_and_submit_completes_it(tmp_path: Path) -> None:
    builder = WorkflowBuilder(storage_dir=tmp_path / "workflows", settings=BuildSettings(max_attempts=3))
    try:
        workflow_id = _build(builder)
        store = builder.store(workflow_id)
        _write_trace(store, workflow_id, "run-1", 1, "echo")
        feedback = builder.record_feedback(workflow_id, "The output should be uppercase ECHO.")
        builder.create_eval_suite(
            workflow_id,
            "eval-suite",
            criteria=[{
                "id": "exact",
                "statement": "Final value must be ECHO.",
                "blocking": True,
            }],
            cases=[{"case_id": "case1", "source_run_id": "run-1"}],
        )
        pending = builder.begin_evaluation(
            workflow_id,
            feedback_id=feedback["feedback_id"],
            suite_id="eval-suite",
            run_id="run-1",
            expected="ECHO",
        )
        assert pending["status"] == "awaiting_evaluation"
        contract = pending["contract"]
        assert contract["stage"] == "evaluation"
        assert contract["context"]["feedback"] == "The output should be uppercase ECHO."
        assert contract["context"]["true_result"] == "ECHO"
        assert contract["context"]["current_result"]["Echo"]["derived"]["value"] == "echo"
        assert [criterion["id"] for criterion in contract["context"]["criteria"]] == ["exact"]

        report = builder.submit_evaluation(workflow_id, pending["evaluation_id"], {
            "results": [{"criterion_id": "exact", "score": 0.0, "pass": False, "evidence": "echo"}],
        })
        assert report["overall_score"] == 0.0 and report["blocking_passed"] is False
        assert report["eval_id"] == pending["evaluation_id"]
        assert report["report_path"].startswith("evals/reports/")
        assert store.load_evaluation(pending["evaluation_id"])["evaluator"] == "agent"

        direct = builder.begin_evaluation(
            workflow_id,
            suite_id="eval-suite",
            run_id="run-1",
            expected="ECHO",
            evaluator=EchoEvaluator(),
        )
        assert direct["overall_score"] == 0.0 and direct["evaluator"] == "test-echo"
    finally:
        builder.close()


def test_begin_improvement_consumes_attribution_diagnosis(tmp_path: Path) -> None:
    builder = WorkflowBuilder(storage_dir=tmp_path / "workflows", settings=BuildSettings(max_attempts=3))
    try:
        workflow_id = _build(builder)
        store = builder.store(workflow_id)
        baseline_trace = _write_trace(store, workflow_id, "run-1", 1, "echo")
        builder.create_eval_suite(
            workflow_id,
            "diag-suite",
            criteria=[{"id": "exact", "statement": "value must be ECHO", "blocking": True}],
            cases=[{"case_id": "case1", "source_run_id": "run-1"}],
        )
        store.save_diagnostic({
            "diagnosis_id": "diag-1",
            "status": "ATTRIBUTED",
            "workflow_id": workflow_id,
            "run_id": "run-1",
            "workflow_version": 1,
            "target_id": "target-1",
            "findings": [{
                "scope": "node",
                "target_node": "Echo",
                "execution_node_id": "run-1:Echo:1:1",
                "fault_type": "NODE_FAULT",
                "reason": "wrong value",
                "confidence": 0.9,
            }],
            "unresolved_requirements": [],
            "search_budget_used": 1,
            "attribution_depth": 0,
            "stop_reason": "",
            "strategies": {},
            "trace_ref": "runs/run-1/trace.jsonl",
        })
        opened = builder.begin_improvement(
            workflow_id,
            "Fix echo output",
            suite_id="diag-suite",
            run_id="run-1",
            trace=baseline_trace,
            diagnosis_id="diag-1",
            budget={"max_candidates": 1},
        )
        assert opened["diagnosis"]["diagnosis_id"] == "diag-1"
        assert opened["targets"] == [{"kind": "node", "target": "Echo"}]
        assert opened["open_task"]["context"]["candidate"] == {"kind": "node", "target": "Echo"}
    finally:
        builder.close()
