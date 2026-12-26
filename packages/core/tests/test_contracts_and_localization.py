# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""Static contracts, data lineage and backward attribution tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from builder_fixtures import CHAIN, Agent, good, graph_of, plan_script
from utter_core.builder import BuildSettings, WorkflowBuilder
from utter_core.builder.store import WorkflowRecord, WorkflowStore
from utter_core.localize import (
    AttributionStrategies,
    AttributionTask,
    GraphScope,
    LocalTarget,
    NodeAttributionResult,
    UpstreamMappingResult,
)
from utter_core.localize.orchestrator import AttributionOrchestrator
from utter_core.localize.strategies import NodeAttribution, UpstreamMapping
from utter_core.observe.graph_contracts import GraphContracts
from utter_core.observe.trace import RunTrace
from utter_core.tools.artifact_tools import text_digest


@pytest.fixture
def builder(tmp_path: Path):
    instance = WorkflowBuilder(storage_dir=tmp_path / "workflows", settings=BuildSettings(max_attempts=3))
    yield instance
    instance.close()


def _build_chain(builder: WorkflowBuilder) -> str:
    workflow_id = builder.create_workflow(brief="Greet and shout")["workflow_id"]
    script = {**plan_script(CHAIN), "node:Greeter": [good("Greeter")], "node:Shouter": [good("Shouter", ["Greeter"])]}
    builder.begin_build(workflow_id, "Greet and shout")
    Agent(builder, workflow_id, script).run()
    assert builder.get_build_state(workflow_id)["status"] == "completed"
    return workflow_id


BRANCH_REQUIREMENT = """# Requirement analysis

## Background
Branch output.

## Goals
Produce branch output.

## Scope
Three nodes.

## Functional Details

| node id | meta_node_kind | ext_data.type | purpose | depends |
| --- | --- | --- | --- | --- |
| Root | WorkflowStepNode | none | Root | - |
| Left | WorkflowStepNode | none | Left | Root |
| Right | WorkflowStepNode | none | Right | Root |
"""


def _build_branch(builder: WorkflowBuilder) -> str:
    workflow_id = builder.create_workflow(brief="Branch output")["workflow_id"]
    graph = graph_of(("Root", []), ("Left", ["Root"]), ("Right", ["Root"]))
    script = {
        "requirement:requirement": [{"requirement": BRANCH_REQUIREMENT}],
        "graph:graph": [{"graph": graph}],
        "node:Root": [good("Root")],
        "node:Left": [good("Left", ["Root"])],
        "node:Right": [good("Right", ["Root"])],
    }
    builder.begin_build(workflow_id, "Branch output")
    Agent(builder, workflow_id, script).run()
    assert builder.get_build_state(workflow_id)["status"] == "completed"
    return workflow_id


def _output(value: str) -> dict:
    return {"card": {"label": "out", "value": value}, "derived": {"value": value}, "digest": f"d-{value}"}


def _write_run(
    store: WorkflowStore,
    workflow_id: str,
    run_id: str,
    events: list[dict],
    *,
    version: int = 1,
) -> None:
    run_dir = store.directory / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    normalized = []
    for event in events:
        normalized.append({
            "protocol_version": 1,
            "status": "completed",
            "workflow_id": workflow_id,
            "run_id": run_id,
            "request_id": run_id,
            "workflow_version": version,
            "attempt": 1,
            "loop_iteration": 1,
            "input": "",
            "dependencies": {},
            "error": None,
            "state": {},
            **event,
        })
    (run_dir / "trace.jsonl").write_text(
        "\n".join(json.dumps(event) for event in normalized) + "\n", encoding="utf-8",
    )
    (run_dir / "trace.json").write_text(json.dumps({
        "schema_version": 1,
        "run_id": run_id,
        "workflow_id": workflow_id,
        "workflow_version": version,
        "node_metadata": {},
    }), encoding="utf-8")
    (store.directory / "runs" / "latest.json").write_text(json.dumps({"run_id": run_id}), encoding="utf-8")


def _chain_events(
    *, greeter_value: str = "hello", shouter_value: str = "wrong", greeter_keys: list[str] | None = None,
) -> list[dict]:
    greeter_derived = (
        {"value": greeter_value} if greeter_keys is None else {key: greeter_value for key in greeter_keys}
    )
    greeter_output = {"card": {}, "derived": greeter_derived, "digest": "g"}
    shouter_output = {"card": {}, "derived": {"value": shouter_value}, "digest": "s"}
    return [
        {"step_id": "Greeter", "dependencies": {}, "output": greeter_output},
        {"step_id": "Shouter", "dependencies": {"Greeter": greeter_output}, "output": shouter_output},
    ]


def _manual_interface_store(tmp_path: Path) -> WorkflowStore:
    root = tmp_path / "manual"
    record = WorkflowRecord("manual", root, main_entrypoint_id="main")
    record.save()
    store = WorkflowStore(record)
    graph = graph_of(("Parent", []), ("Child", ["Parent"]))
    store.write_requirement("# Manual requirement\n")
    store.write_graph(graph)
    source_dir = tmp_path / "manual_sources"
    source_dir.mkdir()
    parent = source_dir / "Parent.py"
    parent.write_text(
        "from __future__ import annotations\n"
        "from ag_ui_workflow.nodes import WorkflowStepNode\n"
        "from ag_ui_workflow.workflow_types import StepRunOutput\n\n"
        "class Parent(WorkflowStepNode):\n"
        "    STEP_ID = 'Parent'\n"
        "    DEPENDENCIES = []\n"
        "    INPUT_REQUIRED = False\n"
        "    def process_input(self, user_input, dependency_results, session_state):\n"
        "        return StepRunOutput(card={}, derived={'value': 'x'})\n",
        encoding="utf-8",
    )
    child = source_dir / "Child.py"
    child.write_text(
        "from __future__ import annotations\n"
        "from ag_ui_workflow.nodes import WorkflowStepNode\n"
        "from ag_ui_workflow.workflow_types import StepRunOutput\n\n"
        "class Child(WorkflowStepNode):\n"
        "    STEP_ID = 'Child'\n"
        "    DEPENDENCIES = ['Parent']\n"
        "    INPUT_REQUIRED = False\n"
        "    def process_input(self, user_input, dependency_results, session_state):\n"
        "        value = dependency_results['Parent'].derived['value']\n"
        "        return StepRunOutput(card={}, derived={'value': value})\n",
        encoding="utf-8",
    )
    for name, path in (("Parent", parent), ("Child", child)):
        raw_node = next(node for node in graph["nodes"] if node["name"] == name)
        store.publish_node(
            name,
            f"fingerprint-{name}",
            {"source": path},
            extra={"scheme": "utter-agent-1", "source_digest": text_digest(path.read_text()), "spec": raw_node},
        )
    store.publish_workflow(["Parent", "Child"], graph, "# Manual requirement\n", ["Parent", "Child"])
    store.write_graph(graph)
    return store


def test_contracts_and_lineage_index_executions(builder: WorkflowBuilder) -> None:
    workflow_id = _build_chain(builder)
    store = builder.store(workflow_id)
    _write_run(store, workflow_id, "run-lineage", [
        {"step_id": "Greeter", "output": _output("hello")},
        {"step_id": "Greeter", "loop_iteration": 2, "output": _output("hello-2")},
        {"step_id": "Shouter", "dependencies": {"Greeter": _output("hello-2")}, "output": _output("hello-2")},
    ])
    contracts = GraphContracts.build(store)
    assert contracts.nodes["Greeter"].derived_keys == ["value"]
    edge = contracts.edge("Greeter", "Shouter")
    assert edge is not None and edge.required_keys == ["value"]
    trace = RunTrace.load(store.directory, "run-lineage")
    assert len(trace.executions_of("Greeter")) == 2
    assert trace.execution_id_for("Greeter") == "run-lineage:Greeter:2:1"
    assert trace.step_id_of("run-lineage:Greeter:1:1") == "Greeter"
    lineage = AttributionOrchestrator(store, {
        "session_id": "s", "run_id": "run-lineage", "workflow_id": workflow_id,
    }, trace=trace).lineage
    fields = lineage.fields_of("Greeter")
    assert "value" in fields
    assert any(item["node_id"] == "Greeter" for item in lineage.producers_of("value"))
    assert builder.verify_workflow(workflow_id)["ok"] is True


def test_attribution_agent_node_fault_round_trip(builder: WorkflowBuilder) -> None:
    workflow_id = _build_chain(builder)
    store = builder.store(workflow_id)
    _write_run(store, workflow_id, "run-1", _chain_events())
    started = builder.begin_attribution(workflow_id, run_id="run-1", target="Shouter")
    assert started["status"] == "awaiting_agent" and started["stage"] == "node_attribution"
    contract = started["contract"]
    assert contract["context"]["node"]["step_id"] == "Shouter"
    assert contract["context"]["actual_output"]["derived"]["value"] == "wrong"
    assert contract["context"]["target"]["target_id"] == "target-Shouter"

    finished = builder.submit_attribution(workflow_id, started["session_id"], {
        "status": "NODE_FAULT", "fault_type": "WRONG_VALUE", "reason": "value is wrong",
        "confidence": 0.9, "evidence": ["trace:Shouter"],
    })
    assert finished["status"] == "completed"
    diagnosis = finished["diagnosis"]
    assert diagnosis["status"] == "ATTRIBUTED"
    assert diagnosis["findings"][0]["target_node"] == "Shouter"
    assert diagnosis["findings"][0]["execution_node_id"] == "run-1:Shouter:1:1"
    assert diagnosis["search_budget_used"] == 1
    saved = store.load_diagnostic(diagnosis["diagnosis_id"])
    assert saved["findings"][0]["target_node"] == "Shouter"
    state = builder.get_attribution_state(workflow_id, started["session_id"])
    assert state["next_action"]["kind"] == "diagnosis_ready"


def test_feedback_targets_contract_round_trip(builder: WorkflowBuilder) -> None:
    workflow_id = _build_chain(builder)
    store = builder.store(workflow_id)
    _write_run(store, workflow_id, "run-fb", _chain_events())
    feedback = builder.record_feedback(workflow_id, "Shouter should return the shouted greeting")
    started = builder.begin_attribution(workflow_id, feedback["feedback_id"], run_id="run-fb")
    assert started["status"] == "awaiting_agent" and started["stage"] == "feedback_targets"
    contract = started["contract"]
    assert {node["step_id"] for node in contract["context"]["workflow"]["nodes"]} == {"Greeter", "Shouter"}
    assert contract["context"]["execution_trace"]["final_output"]["Shouter"]["derived"]["value"] == "wrong"

    after_targets = builder.submit_attribution(workflow_id, started["session_id"], {
        "global_constraints": [{
            "requirement_id": "R1", "description": "Shouter output must match the greeting",
            "severity": "high", "confidence": 0.9,
        }],
        "localizable_requirements": [{
            "target_id": "T1", "requirement_ids": ["R1"], "description": "Shouter output",
            "required_capabilities": ["shout"],
        }],
        "uncertainties": [],
    })
    assert after_targets["status"] == "awaiting_agent"
    assert after_targets["stage"] == "node_attribution"
    assert after_targets["contract"]["context"]["node"]["step_id"] == "Shouter"
    assert store.load_feedback(feedback["feedback_id"]).target_set is not None
    assert store.load_feedback(feedback["feedback_id"]).target_set.target_id == "target-" + feedback["feedback_id"]

    # A second attribution on the same feedback reuses the stored target set.
    again = builder.begin_attribution(workflow_id, feedback["feedback_id"], run_id="run-fb")
    assert again["stage"] == "node_attribution"
    builder.stop_attribution(workflow_id, again["session_id"], "done")

    finished = builder.submit_attribution(workflow_id, started["session_id"], {
        "status": "SATISFIED", "reason": "looks fine", "confidence": 0.9,
    })
    assert finished["status"] == "completed"
    assert finished["diagnosis"]["status"] == "NO_FAULT"
    assert finished["diagnosis"]["findings"] == []


def test_upstream_fault_propagates_backward_to_producer(builder: WorkflowBuilder) -> None:
    workflow_id = _build_chain(builder)
    store = builder.store(workflow_id)
    _write_run(store, workflow_id, "run-up", _chain_events(greeter_keys=[]))
    result = builder.begin_attribution(workflow_id, run_id="run-up", target="Shouter")
    assert result["status"] == "completed"
    diagnosis = result["diagnosis"]
    assert diagnosis["status"] == "ATTRIBUTED"
    finding = diagnosis["findings"][0]
    assert finding["target_node"] == "Greeter"
    assert finding["fault_type"] == "MISSING_OUTPUT_FIELD"
    assert finding["reverse_path"] == ["Greeter", "Shouter"]
    assert diagnosis["search_budget_used"] == 2
    assert diagnosis["attribution_depth"] == 1


def test_interface_fault_is_localized_on_edge(tmp_path: Path) -> None:
    store = _manual_interface_store(tmp_path)
    trace = {
        "schema_version": 1,
        "protocol_version": 1,
        "run_id": "run-interface",
        "trace_id": "run-interface",
        "workflow_id": "manual",
        "workflow_version": 1,
        "nodes": [
            {
                "step_id": "Parent", "status": "completed", "run_id": "run-interface", "attempt": 1,
                "loop_iteration": 1, "input": "", "dependencies": {},
                "output": {"card": {}, "derived": {"value": "x"}, "digest": "p"}, "state": {},
            },
            {
                "step_id": "Child", "status": "completed", "run_id": "run-interface", "attempt": 1,
                "loop_iteration": 1, "input": "",
                "dependencies": {"Parent": {"card": {}, "derived": {}, "digest": "p"}},
                "output": {"card": {}, "derived": {}, "digest": "c"}, "state": {},
            },
        ],
        "edges": [{"from": "Parent", "to": "Child"}],
    }
    orchestrator = AttributionOrchestrator.start(store, target="Child", trace=trace)
    result = orchestrator.advance()
    assert result["status"] == "completed"
    diagnosis = result["diagnosis"]
    finding = diagnosis["findings"][0]
    assert finding["scope"] == "edge"
    assert finding["fault_type"] == "MISSING_DEPENDENCY_FIELD"
    assert finding["target_edge"]["from"] == "Parent" and finding["target_edge"]["to"] == "Child"
    assert all(item["target_node"] != "Parent" for item in diagnosis["findings"])


def test_uncertain_and_low_confidence_preserve_hypotheses(builder: WorkflowBuilder) -> None:
    workflow_id = _build_chain(builder)
    store = builder.store(workflow_id)
    _write_run(store, workflow_id, "run-u", _chain_events())
    started = builder.begin_attribution(workflow_id, run_id="run-u", target="Shouter")
    result = builder.submit_attribution(workflow_id, started["session_id"], {
        "status": "UNCERTAIN", "fault_type": "AMBIGUOUS", "reason": "cannot distinguish",
        "confidence": 0.9, "alternative_hypotheses": [{"status": "NODE_FAULT"}, {"status": "UPSTREAM_FAULT"}],
    })
    diagnosis = result["diagnosis"]
    assert diagnosis["status"] == "UNCERTAIN"
    assert diagnosis["findings"][0]["fault_type"] == "UNCERTAIN"
    assert len(diagnosis["findings"][0]["alternative_hypotheses"]) == 2

    low = builder.begin_attribution(workflow_id, run_id="run-u", target="Shouter", budget={"min_confidence": 0.65})
    low_result = builder.submit_attribution(workflow_id, low["session_id"], {
        "status": "NODE_FAULT", "fault_type": "WRONG_VALUE", "reason": "unsure", "confidence": 0.2,
    })
    low_diag = low_result["diagnosis"]
    assert low_diag["status"] == "UNCERTAIN"
    assert low_diag["findings"][0]["fault_type"] == "UNCERTAIN"
    assert low_diag["findings"][0]["alternative_hypotheses"][0]["status"] == "NODE_FAULT"


class UpstreamThenRoot(NodeAttribution):
    name = "test.upstream_then_root"

    def attribute(self, ctx):
        node_id = str(ctx.get("node_id") or "")
        execution_id = str(ctx.get("execution_node_id") or "")
        if node_id in {"Left", "Right"}:
            return NodeAttributionResult(
                status="UPSTREAM_FAULT", node_id=node_id, execution_node_id=execution_id,
                fault_type="UPSTREAM_INPUT_DEFICIT", missing_requirements=["value"], confidence=0.9,
            )
        return NodeAttributionResult(
            status="NODE_FAULT", node_id=node_id, execution_node_id=execution_id,
            fault_type="ROOT_FAULT", reason="root failed", confidence=0.9,
        )


def test_multi_output_search_merges_shared_upstream(builder: WorkflowBuilder) -> None:
    workflow_id = _build_branch(builder)
    store = builder.store(workflow_id)
    root_output = _output("hello")
    left_output = _output("left")
    right_output = _output("right")
    _write_run(store, workflow_id, "run-branch", [
        {"step_id": "Root", "output": root_output},
        {"step_id": "Left", "dependencies": {"Root": root_output}, "output": left_output},
        {"step_id": "Right", "dependencies": {"Root": root_output}, "output": right_output},
    ])
    result = builder.begin_attribution(
        workflow_id,
        run_id="run-branch",
        targets=[LocalTarget(target_id="T1", requirement_ids=["R1"], description="branch output")],
        strategies=AttributionStrategies(node_attribution=UpstreamThenRoot()),
    )
    diagnosis = result["diagnosis"]
    assert diagnosis["status"] == "ATTRIBUTED"
    assert diagnosis["search_budget_used"] == 3
    assert diagnosis["attribution_depth"] == 1
    root_findings = [item for item in diagnosis["findings"] if item["target_node"] == "Root"]
    assert len(root_findings) == 1 and root_findings[0]["fault_type"] == "ROOT_FAULT"


class ConflictNodeAttribution(NodeAttribution):
    name = "test.conflict_node_attribution"

    def __init__(self) -> None:
        self.seen: set[str] = set()

    def attribute(self, ctx):
        node_id = str(ctx.get("node_id") or "")
        execution_id = str(ctx.get("execution_node_id") or "")
        if node_id == "Shouter" and node_id not in self.seen:
            self.seen.add(node_id)
            return NodeAttributionResult(
                status="UPSTREAM_FAULT", node_id=node_id, execution_node_id=execution_id,
                missing_requirements=["value"], confidence=0.9,
            )
        return NodeAttributionResult(
            status="SATISFIED", node_id=node_id, execution_node_id=execution_id, confidence=0.9,
        )


class ConflictingMapping(UpstreamMapping):
    name = "test.conflicting_mapping"

    def map_expected_input(self, ctx):
        trace = ctx["trace"]
        execution_id = trace.execution_id_for("Greeter")
        first = LocalTarget(
            target_id="T1:Greeter", requirement_ids=["R1"], description="a", expected_output={"value": "a"},
        )
        second = LocalTarget(
            target_id="T1:Greeter", requirement_ids=["R1"], description="b", expected_output={"value": "b"},
        )
        tasks = [
            AttributionTask(graph_scope=GraphScope(node_ids=["Greeter"], output_execution_nodes=[execution_id]),
                            local_target=target, priority=0.9, depth=int(ctx.get("depth") or 0) + 1)
            for target in (first, second)
        ]
        return UpstreamMappingResult(tasks=tasks)


def test_conflicting_targets_are_marked(builder: WorkflowBuilder) -> None:
    workflow_id = _build_chain(builder)
    store = builder.store(workflow_id)
    _write_run(store, workflow_id, "run-conflict", _chain_events())
    result = builder.begin_attribution(
        workflow_id,
        run_id="run-conflict",
        target="Shouter",
        strategies=AttributionStrategies(
            node_attribution=ConflictNodeAttribution(),
            upstream_mapping=ConflictingMapping(),
        ),
    )
    diagnosis = result["diagnosis"]
    assert diagnosis["status"] == "PARTIAL"
    assert any(item["fault_type"] == "TARGET_CONFLICT" for item in diagnosis["findings"])
    assert diagnosis["stop_reason"] == "target_conflict"


def test_budget_depth_and_execution_instances(builder: WorkflowBuilder) -> None:
    workflow_id = _build_chain(builder)
    store = builder.store(workflow_id)
    _write_run(store, workflow_id, "run-budget", _chain_events(greeter_keys=[]))
    budget = builder.begin_attribution(
        workflow_id, run_id="run-budget", target="Shouter", budget={"max_search_tasks": 1},
    )
    assert budget["diagnosis"]["stop_reason"] == "budget_exhausted"
    assert budget["diagnosis"]["search_budget_used"] == 1

    depth = builder.begin_attribution(workflow_id, run_id="run-budget", target="Shouter", budget={"max_depth": 0})
    assert depth["diagnosis"]["stop_reason"] == "max_depth_exceeded"
    assert any(item.startswith("MAX_DEPTH:") for item in depth["diagnosis"]["unresolved_requirements"])

    _write_run(store, workflow_id, "run-loop", [
        {"step_id": "Greeter", "output": _output("hello")},
        {"step_id": "Greeter", "loop_iteration": 2, "output": _output("hello-2")},
        {"step_id": "Shouter", "dependencies": {"Greeter": _output("hello-2")}, "output": _output("hello-2")},
    ])
    trace = RunTrace.load(store.directory, "run-loop")
    assert len(trace.executions_of("Greeter")) == 2
    assert trace.execution_id_for("Greeter") == "run-loop:Greeter:2:1"


def test_stop_attribution_records_partial_diagnosis(builder: WorkflowBuilder) -> None:
    workflow_id = _build_chain(builder)
    store = builder.store(workflow_id)
    _write_run(store, workflow_id, "run-stop", _chain_events())
    started = builder.begin_attribution(workflow_id, run_id="run-stop", target="Shouter")
    stopped = builder.stop_attribution(workflow_id, started["session_id"], "enough")
    assert stopped["status"] == "stopped"
    assert stopped["diagnosis"]["stop_reason"] == "enough"
    assert store.load_diagnostic(stopped["diagnosis"]["diagnosis_id"])["status"] == "UNRESOLVED"
