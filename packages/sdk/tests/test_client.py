# SPDX-FileCopyrightText: 2026 FlowX contributors
# SPDX-License-Identifier: Apache-2.0
# FlowX-Origin: urn:uuid:ea62b8c8-902a-4eb4-a42e-e5412ed08466
# Upstream: https://github.com/AIpRoBuilder/FlowX
# Modified 2026-11-22: cover the contract protocol; the SDK no longer calls an LLM.
# Modified 2026-11-23: cover begin_evolve, verify_workflow, and read_artifact.
# Modified 2026-12-07: sort imports for Ruff.
# Modified 2026-12-16: rebrand to Utter for the Utter distribution.
from pathlib import Path

import pytest
import utter_sdk
from utter_core.builder import WorkflowBuilder
from utter_core.service import ServiceManager

REQUIREMENT = """## Background
Echo text.

## Goals
Echo.

## Scope
One node.

## Functional Details
| node id | meta_node_kind | ext_data.type | purpose | depends |
| --- | --- | --- | --- | --- |
| Echo | WorkflowStepNode | none | Echo | - |
"""

GRAPH = {"nodes": [{
    "name": "Echo", "type": "Echo", "meta_node_kind": "WorkflowStepNode", "desc": "Echo",
    "ext_data": {"type": "none", "desc": "local"}, "depends": [],
}]}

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


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.delenv("UTTER_DEFAULT_WORKSPACE", raising=False)
    with utter_sdk.UtterClient(workspace=tmp_path) as instance:
        yield instance


def solve(task):
    return {
        "requirement": {"requirement": REQUIREMENT},
        "graph": {"graph": GRAPH},
        "node": {"code": CODE, "test": TEST},
    }[task["stage"]]


def test_the_two_entities_are_created_lazily_once_in_the_workspace(client, tmp_path):
    assert client._agent is None

    assert isinstance(client.builder, WorkflowBuilder)
    assert isinstance(client.services, ServiceManager)
    assert client.builder is client.agent.builder
    assert client.builder.storage_dir == tmp_path.resolve() / "workflows"


def test_workspace_falls_back_to_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("UTTER_DEFAULT_WORKSPACE", str(tmp_path / "env"))

    assert utter_sdk.UtterClient().workspace == (tmp_path / "env").resolve()


def test_create_workflow_forwards_optional_name_and_brief(client, tmp_path):
    assert client.create_workflow("demo", brief="Echo text") == "demo"
    assert (Path(client.workspace) / "workflows" / "demo" / "plan" / "brief.md").read_text() == "Echo text"
    assert client.create_workflow()
    with pytest.raises(ValueError):
        client.create_workflow("../escape")


def test_build_answers_every_task_with_the_solver(client):
    workflow_id = client.create_workflow()
    seen = []

    def recording(task):
        seen.append((task["stage"], task["step_id"]))
        return solve(task)

    state = client.build(workflow_id, "Echo text", recording)

    assert state["status"] == "completed"
    assert seen == [("requirement", "requirement"), ("graph", "graph"), ("node", "Echo")]
    assert client.list_nodes(workflow_id) == [{"step_id": "Echo", "node_id": client.list_nodes(workflow_id)[0]["node_id"], "version": 1}]
    assert client.workflows()[workflow_id]["workflow_version"] == 1
    assert client.artifacts(workflow_id)["nodes"]["Echo"]["version"] == 1
    assert client.build_recovery_state(workflow_id) == {"status": "clear", "workflow_id": workflow_id}
    assert client.get_build_events(workflow_id)["events"][-1]["type"] == "build_finished"

    described = client.describe_workflow(workflow_id)
    assert described["description"] == "Echo text"
    assert described["nodes"][0]["step_id"] == "Echo"
    assert described["nodes"][0]["description"] == "Echo"
    assert described["nodes"][0]["input_mode"] == "automatic"
    assert described["nodes"][0]["version"] == 1


def test_manual_protocol_round_trip_and_abort(client):
    workflow_id = client.create_workflow()
    opened = client.begin_build(workflow_id, "Echo text")

    assert opened["status"] == "running" and opened["next_tasks"][0]["stage"] == "requirement"
    assert client.build_recovery_state(workflow_id)["status"] == "input_required"
    response = client.submit_task(workflow_id, opened["next_tasks"][0]["task_id"], {"requirement": "# bad"})
    assert response["accepted"] is False and response["findings"]
    assert client.get_tasks(workflow_id, compact=True)[0]["attempt"] == 2

    assert client.abort_build(workflow_id, "stop")["status"] == "aborted"
    assert client.reopen_stage(workflow_id, "requirement", reason="again")["status"] == "running"


def test_build_gives_up_after_max_turns(client):
    workflow_id = client.create_workflow()

    with pytest.raises(RuntimeError, match="did not finish"):
        client.build(workflow_id, "Echo text", lambda task: {}, max_turns=2)


def test_services_are_idle_until_started_and_close_is_idempotent(client):
    client.stop_all_services()  # nothing created yet
    workflow_id = client.create_workflow()

    assert client.service_status(workflow_id)["running"] is False
    with pytest.raises(FileNotFoundError):
        client.run_service(workflow_id)
    client.close()
    client.close()


def test_evolve_verify_and_read_artifact(client):
    workflow_id = client.create_workflow("echo-evolve")
    assert client.build(workflow_id, "Echo text", solve)["status"] == "completed"
    assert client.verify_workflow(workflow_id)["ok"] is True

    art = client.read_artifact(workflow_id, "source", node="Echo")
    assert art["read_only"] is True and 'STEP_ID = "Echo"' in art["content"]

    opened = client.begin_evolve(workflow_id, "echo louder", scope="node", node="Echo")
    assert opened["mode"] == "edit_node" and opened["baseline_version"] == 1
    task = opened["next_tasks"][0]
    assert task["context"]["baseline"]["version"] == 1
    updated_code = CODE.replace('value = "echo"', 'value = "ECHO"')
    updated_test = TEST.replace('"echo"', '"ECHO"')
    done = client.submit_task(workflow_id, task["task_id"], {"code": updated_code, "test": updated_test})
    assert done["accepted"] is True and done["state"]["status"] == "completed"
    assert client.list_nodes(workflow_id)[0]["version"] == 2
    assert client.verify_workflow(workflow_id)["ok"] is True


def test_attribution_eval_suite_and_evaluation_round_trip(client):
    workflow_id = client.create_workflow()
    assert client.build(workflow_id, "Echo text", solve)["status"] == "completed"

    feedback = client.record_feedback(workflow_id, "The output should be uppercase ECHO.")
    assert feedback["feedback_id"] and feedback["target_set"] is None

    trace = {
        "run_id": "run-1",
        "trace_id": "run-1",
        "workflow_id": workflow_id,
        "workflow_version": 1,
        "nodes": [{
            "step_id": "Echo",
            "status": "completed",
            "run_id": "run-1",
            "attempt": 1,
            "loop_iteration": 1,
            "input": "",
            "dependencies": {},
            "output": {"card": {}, "derived": {"value": "echo"}, "digest": "d"},
            "state": {},
        }],
        "edges": [],
    }
    started = client.begin_attribution(workflow_id, feedback["feedback_id"], trace=trace)
    assert started["status"] == "awaiting_agent" and started["stage"] == "feedback_targets"
    assert started["contract"]["context"]["workflow"]["nodes"][0]["step_id"] == "Echo"

    after_targets = client.submit_attribution(workflow_id, started["session_id"], {
        "global_constraints": [{
            "requirement_id": "R1", "description": "Output must be uppercase ECHO.",
            "severity": "high", "confidence": 0.9,
        }],
        "localizable_requirements": [{
            "target_id": "T1", "requirement_ids": ["R1"], "description": "Echo output",
            "required_capabilities": ["echo"],
        }],
    })
    assert after_targets["status"] == "awaiting_agent" and after_targets["stage"] == "node_attribution"
    assert after_targets["contract"]["context"]["node"]["step_id"] == "Echo"
    state = client.get_attribution_state(workflow_id, started["session_id"])
    assert state["next_action"]["kind"] == "submit_attribution"

    finished = client.submit_attribution(workflow_id, started["session_id"], {
        "status": "NODE_FAULT", "fault_type": "WRONG_CASE", "reason": "lowercase output",
        "confidence": 0.9, "evidence": ["trace:Echo"],
    })
    assert finished["status"] == "completed"
    assert finished["diagnosis"]["status"] == "ATTRIBUTED"
    assert finished["diagnosis"]["findings"][0]["target_node"] == "Echo"

    stopped = client.begin_attribution(workflow_id, target="Echo", trace=trace)
    assert stopped["stage"] == "node_attribution"
    assert client.stop_attribution(workflow_id, stopped["session_id"], "done")["diagnosis"]["stop_reason"] == "done"

    criteria = [{
        "id": "exact",
        "statement": "Final output must be uppercase ECHO.",
        "blocking": True,
    }]
    suite = client.create_eval_suite(
        workflow_id,
        "echo-suite",
        criteria=criteria,
        cases=[{"case_id": "case1", "source_run_id": "run-1"}],
    )
    assert suite["suite"]["suite_id"] == "echo-suite"
    assert suite["epoch"]["suite_version"] == 1
    assert suite["path"].startswith("evals/suites/echo-suite/")

    pending = client.begin_evaluation(
        workflow_id,
        feedback_id=feedback["feedback_id"],
        suite_id="echo-suite",
        trace=trace,
        expected="ECHO",
    )
    assert pending["status"] == "awaiting_evaluation"
    assert pending["contract"]["context"]["current_result"]["Echo"]["derived"]["value"] == "echo"
    assert pending["contract"]["context"]["true_result"] == "ECHO"
    report = client.submit_evaluation(
        workflow_id,
        pending["evaluation_id"],
        {"results": [{"criterion_id": "exact", "score": 0.0, "pass": False, "evidence": "echo"}]},
    )
    assert report["overall_score"] == 0.0 and report["blocking_passed"] is False
    assert report["eval_id"] == pending["evaluation_id"]
