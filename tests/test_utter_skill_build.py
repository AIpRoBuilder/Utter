# SPDX-FileCopyrightText: 2026 FlowX contributors
# SPDX-License-Identifier: Apache-2.0
# FlowX-Origin: urn:uuid:ea62b8c8-902a-4eb4-a42e-e5412ed08466
# Upstream: https://github.com/AIpRoBuilder/FlowX
# Added 2026-11-05: offline coverage for the SDK-backed workflow skill scripts.
# Modified 2026-11-06: cover node-pause answer help.
# Modified 2026-11-11: cover named workflow allocation and existing IDs.
# Modified 2026-11-22: cover the JSON-lines contract protocol.
# Modified 2026-11-23: cover begin_evolve, verify_workflow, read_artifact, and rejecting Utter-owned file paths.
# Modified 2026-12-07: sort imports for Ruff.
# Modified 2026-12-16: rebrand to Utter for the Utter distribution.
# Modified 2026-12-27: cover run traces, feedback attribution, evaluation, and gated candidate ops.
from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
from unittest.mock import Mock, create_autospec

import pytest
from utter_sdk import UtterClient

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "utter-workflows" / "scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build = load("build")
inspect_workflow = load("inspect_workflow")

REQUIREMENT = """## Background
Echo.

## Goals
Echo.

## Scope
One node.

## Functional Details
| node id | meta_node_kind | ext_data.type | purpose | depends |
| --- | --- | --- | --- | --- |
| Echo | WorkflowStepNode | none | Echo | - |
"""


def run(client, *commands):
    output = io.StringIO()
    lines = [command if isinstance(command, str) else json.dumps(command) for command in commands]
    assert build.serve(client, iter(lines), output) == 0
    return [json.loads(line) for line in output.getvalue().splitlines()]


def test_help_describes_the_contract_protocol(capsys):
    with pytest.raises(SystemExit) as exc:
        build.make_parser().parse_args(["--help"])

    assert exc.value.code == 0
    output = capsys.readouterr().out
    for text in ("begin_build", "submit_task", "next_tasks", '{"file": "path"}', "findings", "repair task"):
        assert text in output


def test_commands_dispatch_to_the_client():
    client = Mock()
    client.create_workflow.return_value = "wf1"
    client.get_tasks.return_value = [{"task_id": "t"}]
    client.begin_build.return_value = {"status": "running", "next_tasks": []}

    responses = run(
        client,
        {"op": "create_workflow", "name": "wf1", "brief": "b"},
        {"op": "begin_build", "workflow_id": "wf1", "intent": "do it", "target": "workflow", "stages": None},
        {"op": "get_tasks", "workflow_id": "wf1", "compact": True},
        {"op": "abort_build", "workflow_id": "wf1", "reason": "stop"},
        {"op": "stop"},
        {"op": "get_tasks", "workflow_id": "never"},
    )

    assert responses[0] == {"ok": True, "op": "create_workflow", "workflow_id": "wf1"}
    assert responses[1]["status"] == "running"
    client.create_workflow.assert_called_once_with("wf1", "b")
    client.begin_build.assert_called_once_with("wf1", "do it", target="workflow")
    assert responses[2]["tasks"] == [{"task_id": "t"}]
    client.get_tasks.assert_called_once_with("wf1", compact=True)
    client.abort_build.assert_called_once_with(workflow_id="wf1", reason="stop")
    assert len(responses) == 4  # nothing runs after stop


@pytest.mark.parametrize("line, fragment", [
    ("not json", "Expecting value"),
    ("[1]", "expected a JSON object"),
    ('{"op": "nope"}', "unknown op"),
    ('{"op": "get_build_state"}', "workflow_id"),
])
def test_bad_commands_get_an_error_line_and_do_not_end_the_session(line, fragment):
    responses = run(create_autospec(UtterClient, instance=True), line, {"op": "list_workflows"})

    assert responses[0]["ok"] is False and fragment in responses[0]["error"]
    assert responses[1]["ok"] is True


def test_describe_workflow_dispatches_to_the_client():
    client = Mock()
    client.describe_workflow.return_value = {"workflow_id": "wf1", "nodes": []}

    responses = run(client, {"op": "describe_workflow", "workflow_id": "wf1"}, {"op": "stop"})

    assert responses == [{"ok": True, "op": "describe_workflow", "workflow_id": "wf1", "nodes": []}]
    client.describe_workflow.assert_called_once_with(workflow_id="wf1")


def test_feedback_evolution_ops_dispatch_to_the_client(tmp_path):
    client = Mock()
    code = tmp_path / "Echo.py"
    code.write_text("class Echo:\n    pass\n", encoding="utf-8")
    graph = tmp_path / "candidate_graph.json"
    graph.write_text('{"nodes": []}', encoding="utf-8")

    responses = run(
        client,
        {"op": "get_run_trace", "workflow_id": "wf", "run_id": None},
        {"op": "record_feedback", "workflow_id": "wf", "text": "output wrong", "source": None, "feedback_id": None},
        {"op": "begin_attribution", "workflow_id": "wf", "feedback_id": "f1", "run_id": None, "target": None, "budget": None},
        {"op": "submit_attribution", "workflow_id": "wf", "session_id": "a1", "submission": {"status": "NODE_FAULT"}, "strategies": None},
        {"op": "get_attribution_state", "workflow_id": "wf", "session_id": "a1"},
        {"op": "stop_attribution", "workflow_id": "wf", "session_id": "a1", "reason": None},
        {"op": "create_eval_suite", "workflow_id": "wf", "suite_id": None, "version": 2, "criteria": None,
         "cases": None, "description": "echo suite", "aggregation_policy": None},
        {"op": "begin_evaluation", "workflow_id": "wf", "suite_id": "s1", "feedback_id": None, "suite_version": None,
         "run_id": None, "expected": None, "trace": None},
        {"op": "submit_evaluation", "workflow_id": "wf", "evaluation_id": "e1", "submission": {"results": []}},
        {"op": "begin_improvement", "workflow_id": "wf", "intent": "fix echo", "suite_id": "s1", "diagnosis_id": "d1",
         "run_id": None, "min_gain": None},
        {"op": "get_improvement_state", "workflow_id": "wf", "session_id": "i1"},
        {"op": "submit_candidate", "workflow_id": "wf", "session_id": "i1", "task_id": "t1", "kind": None,
         "target": None, "evaluator": None,
         "artifacts": {"code": {"file": str(code)}},
         "node_artifacts": {"Echo": {"test": {"file": str(code)}}},
         "graph": {"file": str(graph)}},
        {"op": "stop_improvement", "workflow_id": "wf", "session_id": "i1", "reason": "done"},
        {"op": "stop"},
    )

    assert all(response["ok"] for response in responses)
    client.get_run_trace.assert_called_once_with(workflow_id="wf")
    client.record_feedback.assert_called_once_with(workflow_id="wf", text="output wrong")
    client.begin_attribution.assert_called_once_with("wf", "f1")
    client.submit_attribution.assert_called_once_with("wf", "a1", {"status": "NODE_FAULT"})
    client.get_attribution_state.assert_called_once_with(workflow_id="wf", session_id="a1")
    client.stop_attribution.assert_called_once_with(workflow_id="wf", session_id="a1")
    client.create_eval_suite.assert_called_once_with("wf", None, version=2, description="echo suite")
    client.begin_evaluation.assert_called_once_with("wf", suite_id="s1")
    client.submit_evaluation.assert_called_once_with(workflow_id="wf", evaluation_id="e1", submission={"results": []})
    client.begin_improvement.assert_called_once_with("wf", "fix echo", suite_id="s1", diagnosis_id="d1")
    client.get_improvement_state.assert_called_once_with(workflow_id="wf", session_id="i1")
    candidate_call = client.submit_candidate.call_args
    assert candidate_call.args == ("wf", "i1")
    assert candidate_call.kwargs["artifacts"]["code"] == "class Echo:\n    pass\n"
    assert candidate_call.kwargs["node_artifacts"] == {"Echo": {"test": "class Echo:\n    pass\n"}}
    assert candidate_call.kwargs["graph"] == '{"nodes": []}'
    assert candidate_call.kwargs["task_id"] == "t1"
    client.stop_improvement.assert_called_once_with(workflow_id="wf", session_id="i1", reason="done")


def test_candidate_files_inside_utter_workflow_storage_are_rejected(tmp_path):
    client = Mock()
    builder = Mock()
    builder.storage_dir = tmp_path / "ws" / "workflows"
    client.builder = builder
    inside = builder.storage_dir / "demo" / "candidates" / "x.py"
    inside.parent.mkdir(parents=True)
    inside.write_text("x = 1\n", encoding="utf-8")

    responses = run(
        client,
        {"op": "submit_candidate", "workflow_id": "wf", "session_id": "i1",
         "artifacts": {"code": {"file": str(inside)}}},
        {"op": "stop"},
    )

    assert responses[0]["ok"] is False and "Utter-owned workflow storage" in responses[0]["error"]
    client.submit_candidate.assert_not_called()


def test_file_artifacts_are_read_as_text(tmp_path):
    code = tmp_path / "Echo.py"
    code.write_text("print('é')\n", encoding="utf-8")

    assert build.resolve_artifacts({"code": {"file": str(code)}, "markdown": "inline"}) == {
        "code": "print('é')\n", "markdown": "inline",
    }
    with pytest.raises(ValueError, match="missing"):
        build.resolve_artifacts({"code": {"file": str(tmp_path / "absent.py")}})
    with pytest.raises(ValueError, match="mapping"):
        build.resolve_artifacts("code")


def test_a_real_client_round_trip(tmp_path):
    import utter_sdk

    requirement = tmp_path / "requirement.md"
    requirement.write_text(REQUIREMENT, encoding="utf-8")
    with utter_sdk.UtterClient(workspace=tmp_path / "ws") as client:
        responses = run(
            client,
            {"op": "create_workflow", "name": "echo"},
            {"op": "begin_build", "workflow_id": "echo", "intent": "Echo"},
            {"op": "submit_task", "workflow_id": "echo", "task_id": "requirement:requirement:r1:a1",
             "artifacts": {"requirement": {"file": str(requirement)}}},
            {"op": "get_build_state", "workflow_id": "echo"},
        )

    assert responses[1]["next_tasks"][0]["task_id"] == "requirement:requirement:r1:a1"
    assert responses[2]["accepted"] is True and responses[2]["next_tasks"][0]["stage"] == "graph"
    assert responses[3]["next_action"]["kind"] == "submit_task"


def test_main_keeps_sdk_output_off_json_stdout(monkeypatch, capsys):
    class Client:
        workspace = Path("/tmp/ws")

        def __init__(self, *, workspace):
            print("constructor output")

        def create_workflow(self, name, brief):
            print("SDK output")
            return name

        def close(self):
            print("close output")

    monkeypatch.setattr(build, "UtterClient", Client)
    monkeypatch.setattr(build.sys, "stdin", io.StringIO('{"op": "create_workflow", "name": "wf"}\n{"op": "stop"}\n'))

    assert build.main([]) == 0
    captured = capsys.readouterr()
    lines = [json.loads(line) for line in captured.out.splitlines()]
    assert lines[0] == {"event": "ready", "workspace": str(Client.workspace)}
    assert lines[1] == {"ok": True, "op": "create_workflow", "workflow_id": "wf"}
    assert "SDK output" in captured.err and "close output" in captured.err


def test_inspection_dispatch_and_close(monkeypatch, capsys):
    client = Mock()
    client.__enter__ = Mock(return_value=client)
    client.__exit__ = Mock(return_value=False)
    client.list_nodes.return_value = [{"step_id": "s1"}]
    client.describe_workflow.return_value = {"workflow_id": "wf1", "nodes": []}
    client.verify_workflow.return_value = {"ok": True, "workflow_id": "wf1", "modified": [], "remedy": ""}
    client.read_artifact.return_value = {"workflow_id": "wf1", "slot": "graph", "content": "{}", "read_only": True}
    client.get_run_trace.return_value = {"run_id": "r1", "steps": []}
    monkeypatch.setattr(inspect_workflow, "UtterClient", lambda **kwargs: client)

    assert inspect_workflow.main(["--workspace", "/tmp/work", "nodes", "--workflow-id", "wf1"]) == 0
    assert inspect_workflow.main(["--workspace", "/tmp/work", "describe", "--workflow-id", "wf1"]) == 0
    assert inspect_workflow.main(["--workspace", "/tmp/work", "verify", "--workflow-id", "wf1"]) == 0
    assert inspect_workflow.main([
        "--workspace", "/tmp/work", "read", "--workflow-id", "wf1", "--slot", "graph",
    ]) == 0
    assert inspect_workflow.main(["--workspace", "/tmp/work", "trace", "--workflow-id", "wf1"]) == 0
    assert inspect_workflow.main([
        "--workspace", "/tmp/work", "trace", "--workflow-id", "wf1", "--run-id", "r2",
    ]) == 0

    client.list_nodes.assert_called_once_with("wf1")
    client.describe_workflow.assert_called_once_with("wf1")
    client.verify_workflow.assert_called_once_with("wf1")
    client.read_artifact.assert_called_once_with("wf1", "graph", node=None, version=None)
    assert client.get_run_trace.call_args_list == [((("wf1", "latest")), {}), (("wf1", "r2"), {})]
    assert client.__exit__.call_count == 6


def test_resolve_artifacts_rejects_paths_inside_utter_workflow_tree(tmp_path):
    ws = tmp_path / "ws"
    wf_root = ws / "workflows"
    inside = wf_root / "demo" / "plan" / "workflow.json"
    inside.parent.mkdir(parents=True)
    inside.write_text('{"nodes": []}', encoding="utf-8")

    with pytest.raises(ValueError, match="Utter-owned workflow storage"):
        build.resolve_artifacts({"graph": {"file": str(inside)}}, forbidden_root=wf_root)

    outside = tmp_path / "draft_workflow.json"
    outside.write_text('{"nodes": []}', encoding="utf-8")
    assert build.resolve_artifacts({"graph": {"file": str(outside)}}, forbidden_root=wf_root) == {
        "graph": '{"nodes": []}',
    }


def test_build_script_blocks_workspace_file_submission_and_reports_integrity_errors(tmp_path):
    import utter_sdk

    with utter_sdk.UtterClient(workspace=tmp_path / "ws") as client:
        responses = run(
            client,
            {"op": "create_workflow", "name": "echo"},
            {"op": "begin_build", "workflow_id": "echo", "intent": "Echo"},
        )
        task_id = responses[1]["next_tasks"][0]["task_id"]
        # Try submitting a file located inside <WS>/workflows/.
        inside_file = client.builder.storage_dir / "echo" / "plan" / "brief.md"
        inside_file.parent.mkdir(parents=True, exist_ok=True)
        # Do not tamper with brief.md yet; test path rejection using an existing file inside workflows/.
        agent_json = client.builder.storage_dir / "echo" / "agent.json"
        blocked = run(
            client,
            {"op": "submit_task", "workflow_id": "echo", "task_id": task_id,
             "artifacts": {"requirement": {"file": str(agent_json)}}},
        )[0]
        assert blocked["ok"] is False and "Utter-owned workflow storage" in blocked["error"]

        # Submit from an external temp file, then tamper with plan/requirement_analysis.md and verify error reporting.
        req_file = tmp_path / "req.md"
        req_file.write_text(REQUIREMENT, encoding="utf-8")
        accepted = run(
            client,
            {"op": "submit_task", "workflow_id": "echo", "task_id": task_id,
             "artifacts": {"requirement": {"file": str(req_file)}}},
            {"op": "read_artifact", "workflow_id": "echo", "slot": "requirement"},
            {"op": "verify_workflow", "workflow_id": "echo"},
        )
        assert accepted[0]["accepted"] is True
        assert accepted[1]["ok"] is True and accepted[1]["read_only"] is True
        assert accepted[2]["ok"] is True and accepted[2]["modified"] == []

        client.builder.record("echo").requirement_path.write_text("# tampered\n", encoding="utf-8")
        tampered = run(client, {"op": "abort_build", "workflow_id": "echo"}, {"op": "begin_build", "workflow_id": "echo"})[1]
        assert tampered["ok"] is False and tampered["error_code"] == "workflow_files_modified_outside_utter"
        assert tampered["modified"]
