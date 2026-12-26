# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""AttributionOrchestrator: recursive backward attribution with budget and agent suspend/resume."""

from __future__ import annotations

import time
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from utter_core.localize.attribution_budget import AttributionBudget
from utter_core.localize.attribution_task import AttributionTask
from utter_core.localize.data_lineage import DataLineage
from utter_core.localize.diagnosis import Diagnosis
from utter_core.localize.expected_input_result import ExpectedInputResult
from utter_core.localize.finding import Finding
from utter_core.localize.graph_scope import GraphScope
from utter_core.localize.local_target import LocalTarget
from utter_core.localize.localization_result import LocalizationResult
from utter_core.localize.node_attribution_result import NodeAttributionResult
from utter_core.localize.reverse_graph import ReverseGraph
from utter_core.localize.strategies import AttributionStrategies, STAGE_STRATEGY
from utter_core.localize.target_requirement import TargetRequirement
from utter_core.localize.target_set import TargetSet
from utter_core.localize.upstream_mapping_result import UpstreamMappingResult
from utter_core.observe.graph_contracts import GraphContracts
from utter_core.observe.trace import RunTrace

if TYPE_CHECKING:
    from utter_core.builder.store import WorkflowStore


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _finding_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        item.get("scope"), item.get("target_node"), item.get("execution_node_id"),
        item.get("fault_type"), tuple(item.get("requirement_ids") or []),
    )


class AttributionOrchestrator:
    def __init__(
        self,
        store: "WorkflowStore",
        state: dict[str, Any],
        *,
        strategies: AttributionStrategies | None = None,
        contracts: GraphContracts | None = None,
        trace: RunTrace | None = None,
        lineage: DataLineage | None = None,
        reverse: ReverseGraph | None = None,
    ) -> None:
        self.store = store
        self.state = dict(state)
        self.strategies = strategies or AttributionStrategies()
        if trace is not None:
            self.trace = trace
        elif isinstance(self.state.get("trace_snapshot"), Mapping):
            self.trace = RunTrace.from_dict(self.state["trace_snapshot"])
        else:
            self.trace = RunTrace.load(store.directory, str(self.state.get("run_id") or ""))
        self.contracts = contracts or GraphContracts.build(
            store, workflow_version=self.trace.workflow_version or None,
        )
        self.lineage = lineage or DataLineage(self.contracts, self.trace)
        self.reverse = reverse or ReverseGraph(self.contracts.as_graph())

    @property
    def session_id(self) -> str:
        return str(self.state.get("session_id") or "")

    @property
    def budget(self) -> AttributionBudget:
        return AttributionBudget.from_dict(self.state.get("budget"))

    @classmethod
    def start(
        cls,
        store: "WorkflowStore",
        *,
        feedback_id: str = "",
        target: Any = None,
        targets: Any = None,
        requirements: Any = None,
        expected: Any = None,
        run_id: str = "latest",
        trace: RunTrace | Mapping[str, Any] | None = None,
        budget: Mapping[str, Any] | AttributionBudget | None = None,
        strategies: AttributionStrategies | None = None,
    ) -> "AttributionOrchestrator":
        strategies = strategies or AttributionStrategies()
        inline_trace = trace is not None
        if isinstance(trace, RunTrace):
            run_trace = trace
        elif isinstance(trace, Mapping):
            run_trace = RunTrace.from_dict(trace)
        else:
            run_trace = RunTrace.load(store.directory, store.latest_run_id() if run_id == "latest" else run_id)
        feedback = store.load_feedback(feedback_id) if feedback_id else None
        budget_value = budget if isinstance(budget, AttributionBudget) else AttributionBudget.from_dict(budget)
        state: dict[str, Any] = {
            "session_id": uuid.uuid4().hex, "workflow_id": store.workflow_id,
            "run_id": run_trace.run_id, "trace_ref": run_trace.trace_path,
            "feedback_id": feedback_id, "feedback_text": feedback.text if feedback is not None else "",
            "target_id": "", "status": "running", "stage": "feedback_targets",
            "awaiting": None, "pending_contract": None, "target_set": None,
            "localization": None, "localization_applied": False, "pending": [], "current": None,
            "findings": [], "unresolved": [], "visited": {}, "targets_by_node": {},
            "search_tasks": 0, "llm_calls": 0, "depth": 0, "budget": budget_value.to_dict(),
            "strategies": strategies.versions(), "stop_reason": "", "diagnosis": None,
            "started_at": time.time(), "created_at": _now(), "updated_at": _now(),
        }
        if inline_trace:
            state["trace_snapshot"] = run_trace.to_dict()
        target_set = feedback.target_set if feedback is not None else None
        if target_set is None:
            target_set = cls._initial_targets(feedback_id, target, targets, requirements, expected)
        if target_set is not None:
            state.update(target_set=target_set.to_dict(), target_id=target_set.target_id, stage="localization")
        elif feedback is None:
            raise ValueError("begin_attribution requires feedback_id, target or targets")
        orchestrator = cls(store, state, strategies=strategies, trace=run_trace)
        orchestrator._save()
        return orchestrator

    @classmethod
    def load(
        cls,
        store: "WorkflowStore",
        session_id: str,
        *,
        strategies: AttributionStrategies | None = None,
    ) -> "AttributionOrchestrator":
        return cls(store, store.load_attribution_session(session_id), strategies=strategies)

    @staticmethod
    def _initial_targets(
        feedback_id: str,
        target: Any,
        targets: Any,
        requirements: Any,
        expected: Any,
    ) -> TargetSet | None:
        target_id = f"target-{feedback_id or uuid.uuid4().hex[:8]}"
        if targets is not None:
            items = [item if isinstance(item, LocalTarget) else LocalTarget.from_dict(item) for item in targets]
            return TargetSet(target_id=target_id, feedback_id=feedback_id, localizable_requirements=items)
        if target is None:
            if requirements is None:
                return None
            values = requirements if isinstance(requirements, list) else [requirements]
            items = [
                LocalTarget(target_id=str(index + 1), description=str(item), confidence=0.8)
                for index, item in enumerate(values)
            ]
            return TargetSet(target_id=target_id, feedback_id=feedback_id, localizable_requirements=items)
        if isinstance(target, LocalTarget):
            local_target = target
        elif isinstance(target, Mapping):
            local_target = LocalTarget.from_dict(target)
        else:
            local_target = LocalTarget(target_id=f"target-{target}", description=str(target), expected_output=expected)
        constraints: list[TargetRequirement] = []
        if isinstance(requirements, list):
            requirement_ids = []
            for index, item in enumerate(requirements, 1):
                if isinstance(item, Mapping):
                    requirement = TargetRequirement.from_dict({"requirement_id": f"R{index}", **item})
                    constraints.append(requirement)
                    requirement_ids.append(requirement.requirement_id)
                else:
                    requirement_ids.append(str(item))
            if requirement_ids and not local_target.requirement_ids:
                local_target.requirement_ids = requirement_ids
        return TargetSet(
            target_id=f"target-{feedback_id}" if feedback_id else local_target.target_id,
            feedback_id=feedback_id, global_constraints=constraints, localizable_requirements=[local_target],
        )

    def _save(self) -> None:
        self.state["updated_at"] = _now()
        self.store.save_attribution_session(self.session_id, self.state)

    def state_view(self) -> dict[str, Any]:
        state = dict(self.state)
        if state.get("awaiting"):
            state["next_action"] = {
                "kind": "submit_attribution", "stage": state["awaiting"], "session_id": self.session_id,
            }
        elif state.get("status") in {"completed", "stopped"}:
            state["next_action"] = {
                "kind": "diagnosis_ready", "diagnosis_id": (state.get("diagnosis") or {}).get("diagnosis_id"),
            }
        else:
            state["next_action"] = {"kind": "stop_attribution", "session_id": self.session_id}
        return state

    def response(self) -> dict[str, Any]:
        if self.state.get("status") == "awaiting_agent":
            return {
                "status": "awaiting_agent", "session_id": self.session_id,
                "stage": self.state.get("awaiting"), "contract": self.state.get("pending_contract"),
            }
        return {
            "status": self.state.get("status"), "session_id": self.session_id,
            "diagnosis": self.state.get("diagnosis"), "stop_reason": self.state.get("stop_reason", ""),
        }

    def advance(self) -> dict[str, Any]:
        while self.state.get("status") not in {"completed", "stopped"} and not self.state.get("awaiting"):
            stop = self._budget_stop()
            if stop:
                return self._finish(stop)
            stage = str(self.state.get("stage") or "done")
            if stage == "done":
                return self._finish("completed")
            handler = getattr(self, f"_step_{stage}", None)
            if handler is None:
                return self._finish("unknown_stage")
            handler()
            if self.state.get("awaiting") or self.state.get("status") in {"completed", "stopped"}:
                self._save()
                return self.response()
        return self.response()

    def submit(self, submission: Mapping[str, Any]) -> dict[str, Any]:
        stage = str(self.state.get("awaiting") or "")
        if stage not in STAGE_STRATEGY:
            raise ValueError("attribution session is not awaiting a submission")
        result = self.strategies.for_stage(stage).from_submission(self._context_for(stage), submission)
        if stage == "feedback_targets":
            self._store_target_set(result, persist=True)
        elif stage == "global_localization":
            self.state.update(localization=result.to_dict(), localization_applied=False)
        elif stage == "subgraph_search":
            self._apply_subgraph_tasks(result if isinstance(result, list) else [result])
        elif stage == "node_attribution":
            current = self.state.setdefault("current", {}) or {}
            node_result = (
                result if isinstance(result, NodeAttributionResult) else NodeAttributionResult.from_dict(result)
            )
            current["node_result"] = node_result.to_dict()
            self._apply_node_result(node_result, current)
        elif stage == "backward_inference":
            current = self.state.setdefault("current", {}) or {}
            expected = result if isinstance(result, ExpectedInputResult) else ExpectedInputResult.from_dict(result)
            current.update(expected_input=expected.to_dict(), phase="upstream_mapping")
        elif stage == "upstream_mapping":
            current = self.state.setdefault("current", {}) or {}
            mapping = result if isinstance(result, UpstreamMappingResult) else UpstreamMappingResult.from_dict(result)
            self._apply_mapping_result(mapping, current)
        self.state.update(awaiting=None, pending_contract=None, status="running")
        self._save()
        return self.advance()

    def stop(self, reason: str = "") -> dict[str, Any]:
        if self.state.get("status") in {"completed", "stopped"}:
            return self.response()
        return self._finish(reason or "user_stopped", force_status="stopped")

    def _budget_stop(self) -> str:
        budget = self.budget
        elapsed = time.time() - float(self.state.get("started_at") or time.time())
        if elapsed > budget.max_wall_time or int(self.state.get("llm_calls") or 0) > budget.max_llm_calls:
            return "budget_exhausted"
        return ""

    def _await(self, stage: str, contract: Mapping[str, Any]) -> None:
        if int(self.state.get("llm_calls") or 0) >= self.budget.max_llm_calls:
            self._finish("budget_exhausted")
            return
        self.state.update(
            llm_calls=int(self.state.get("llm_calls") or 0) + 1, awaiting=stage,
            pending_contract=dict(contract), status="awaiting_agent",
        )

    def _finish(self, reason: str, *, force_status: str = "") -> dict[str, Any]:
        stop_reason = str(self.state.get("stop_reason") or "") if reason in {"completed", ""} else reason
        findings = [Finding.from_dict(item) for item in (self.state.get("findings") or [])]
        unresolved = list(dict.fromkeys(str(item) for item in (self.state.get("unresolved") or [])))
        if findings:
            if unresolved or stop_reason:
                status = "PARTIAL"
            else:
                status = "UNCERTAIN" if all(item.fault_type == "UNCERTAIN" for item in findings) else "ATTRIBUTED"
        else:
            status = "NO_FAULT" if reason == "completed" and not unresolved and not stop_reason else "UNRESOLVED"
        target_set = self.state.get("target_set") or {}
        diagnosis = Diagnosis(
            diagnosis_id=uuid.uuid4().hex, status=status,
            workflow_id=str(self.state.get("workflow_id") or ""), run_id=str(self.state.get("run_id") or ""),
            workflow_version=self.trace.workflow_version,
            target_id=str(target_set.get("target_id") or self.state.get("target_id") or ""),
            findings=findings, unresolved_requirements=unresolved,
            search_budget_used=int(self.state.get("search_tasks") or 0),
            attribution_depth=int(self.state.get("depth") or 0), stop_reason=stop_reason,
            strategies=dict(self.state.get("strategies") or {}), trace_ref=self.trace.trace_path,
        )
        self.store.save_diagnostic(diagnosis.to_dict())
        self.state.update(
            diagnosis=diagnosis.to_dict(), stop_reason=stop_reason,
            status=force_status or "completed", awaiting=None, pending_contract=None,
        )
        self._save()
        return self.response()

    def _store_target_set(self, target_set: TargetSet, *, persist: bool = False) -> None:
        self.state.update(target_set=target_set.to_dict(), target_id=target_set.target_id)
        if persist and self.state.get("feedback_id"):
            feedback = self.store.load_feedback(self.state["feedback_id"])
            feedback.target_set = target_set
            self.store.save_feedback(feedback)

    def _step_feedback_targets(self) -> None:
        if self.state.get("target_set") is None:
            ctx = self._feedback_context()
            result = self.strategies.feedback_to_target.build_targets(ctx)
            if result is None:
                return self._await("feedback_targets", self.strategies.feedback_to_target.contract(ctx))
            self._store_target_set(result, persist=True)
        self.state["stage"] = "localization"

    def _base_context(self) -> dict[str, Any]:
        return {
            "workflow_id": self.state.get("workflow_id"), "run_id": self.state.get("run_id"),
            "workflow": self.contracts.workflow_meta(), "trace": self.trace,
            "contracts": self.contracts, "lineage": self.lineage,
        }

    def _step_localization(self) -> None:
        if self.state.get("localization") is None:
            ctx = {**self._base_context(), "target_set": TargetSet.from_dict(self.state["target_set"])}
            result = self.strategies.global_localization.locate(ctx)
            if result is None:
                return self._await("global_localization", self.strategies.global_localization.contract(ctx))
            self.state["localization"] = result.to_dict()
        if not self.state.get("localization_applied"):
            self._enqueue_localization()
            self.state["localization_applied"] = True
        if self.state.get("stage") == "localization":
            self.state["stage"] = "attribute"

    def _enqueue_localization(self) -> None:
        localization = LocalizationResult.from_dict(self.state["localization"])
        target_set = TargetSet.from_dict(self.state["target_set"])
        for item in localization.unmapped_requirements:
            self._add_unresolved(f"UNMAPPED_REQUIREMENT:{item}")
        targets = target_set.targets() or [
            LocalTarget(target_id=f"target-{target_set.target_id}", description="workflow final output"),
        ]
        by_req: dict[str, list[dict[str, Any]]] = {}
        for score in localization.candidate_scores:
            for requirement_id in score.get("requirement_ids") or [""]:
                by_req.setdefault(str(requirement_id), []).append(score)
        for target in targets:
            requirement_ids = target.requirement_ids or [target.target_id]
            candidates = [score for requirement_id in requirement_ids for score in by_req.get(str(requirement_id), [])]
            if not candidates:
                candidates = [score for score in localization.candidate_scores if not score.get("requirement_ids")]
            if not candidates:
                candidates = [
                    {"execution_node_id": execution_id, "score": 1.0}
                    for execution_id in localization.candidate_output_instances
                ]
            unique: dict[str, float] = {}
            for candidate in candidates:
                execution_id = str(candidate.get("execution_node_id") or "")
                if execution_id and execution_id not in unique:
                    unique[execution_id] = float(candidate.get("score", 0.0))
            if not unique:
                self._add_unresolved(f"UNMAPPED_REQUIREMENT:{requirement_ids[0]}")
                continue
            node_ids = list(dict.fromkeys(
                node_id for execution_id in unique if (node_id := self.trace.step_id_of(execution_id))
            ))
            self._push_tasks([AttributionTask(
                graph_scope=GraphScope(
                    graph_id=str(self.state.get("workflow_id") or ""),
                    node_ids=node_ids, output_execution_nodes=list(unique),
                ),
                local_target=target, priority=max(unique.values()),
                rationale=f"localized candidate output execution(s) {list(unique)}",
                path=list(node_ids),
            )])
        if not self.state["pending"]:
            self.state["stop_reason"] = self.state.get("stop_reason") or "unmapped_requirement"
            self.state["stage"] = "done"

    def _step_attribute(self) -> None:
        if self.state.get("current") is None:
            if not self._next_task():
                self.state["stage"] = "done"
            return
        current = self.state["current"]
        phase = str(current.get("phase") or "node_attribution")
        if phase == "subgraph_search":
            ctx = self._task_context(current, include_scope=True)
            result = self.strategies.subgraph_search.decompose(ctx)
            if result is None:
                return self._await("subgraph_search", self.strategies.subgraph_search.contract(ctx))
            self._apply_subgraph_tasks(result)
            return
        if phase == "node_attribution":
            if current.get("node_result") is not None:
                return self._apply_node_result(NodeAttributionResult.from_dict(current["node_result"]), current)
            ctx = self._task_context(current)
            result = self.strategies.node_attribution.attribute(ctx)
            if result is None:
                return self._await("node_attribution", self.strategies.node_attribution.contract(ctx))
            return self._apply_node_result(result, current)
        if phase == "backward_inference":
            ctx = self._task_context(current)
            expected = self.strategies.backward_inference.infer(ctx)
            if expected is None:
                return self._await("backward_inference", self.strategies.backward_inference.contract(ctx))
            current.update(expected_input=expected.to_dict(), phase="upstream_mapping")
            return
        if phase == "upstream_mapping":
            ctx = self._task_context(current)
            result = self.strategies.upstream_mapping.map_expected_input(ctx)
            if result is None:
                return self._await("upstream_mapping", self.strategies.upstream_mapping.contract(ctx))
            mapping = result if isinstance(result, UpstreamMappingResult) else UpstreamMappingResult.from_dict(result)
            return self._apply_mapping_result(mapping, current)
        self.state["current"] = None

    def _next_task(self) -> bool:
        budget = self.budget
        while self.state["pending"]:
            task = AttributionTask.from_dict(self.state["pending"].pop(0))
            target_key = self._target_key(task)
            primary = task.output_execution_nodes[0] if task.output_execution_nodes else ""
            if task.depth > budget.max_depth:
                self._add_unresolved(f"MAX_DEPTH:{target_key}")
                self.state["stop_reason"] = "max_depth_exceeded"
                continue
            if int(self.state.get("search_tasks") or 0) >= budget.max_search_tasks:
                self.state["stop_reason"] = "budget_exhausted"
                return False
            pair = f"{primary}|{target_key}"
            if pair in self.state["visited"]:
                continue
            self.state["visited"][pair] = 1
            node_key = f"node:{primary}"
            count = int(self.state["visited"].get(node_key, 0)) + 1
            self.state["visited"][node_key] = count
            if count > budget.max_revisits:
                self.state["stop_reason"] = "cycle_detected"
                self._add_unresolved(f"MAX_REVISITS:{target_key}")
                continue
            self.state["search_tasks"] = int(self.state.get("search_tasks") or 0) + 1
            self.state["depth"] = max(int(self.state.get("depth") or 0), task.depth)
            self.state["current"] = {
                "task": task.to_dict(),
                "phase": "subgraph_search" if len(task.output_execution_nodes) > 1 else "node_attribution",
                "task_id": f"attr-{self.state['search_tasks']}-{task.local_target.target_id or primary}",
            }
            return True
        return False

    @staticmethod
    def _target_key(task: AttributionTask) -> str:
        target = task.local_target
        return (
            "|".join(target.requirement_ids) or target.target_id or target.description
            or task.output_execution_nodes[0]
        )

    @staticmethod
    def _task_identity(task: AttributionTask) -> tuple[str, str]:
        primary = task.output_execution_nodes[0] if task.output_execution_nodes else ""
        return primary, "|".join(task.local_target.requirement_ids) or task.local_target.target_id

    def _apply_subgraph_tasks(self, tasks: list[Any]) -> None:
        parsed = [task if isinstance(task, AttributionTask) else AttributionTask.from_dict(task) for task in tasks]
        if not parsed:
            self._add_unresolved("SUBGRAPH_SEARCH_RETURNED_NO_TASKS")
            self.state["stop_reason"] = "no_subgraph_task"
        self._push_tasks(parsed)
        self.state["current"] = None

    def _push_tasks(self, tasks: list[AttributionTask]) -> None:
        for task in tasks:
            key = self._task_identity(task)
            pending_keys = {self._task_identity(AttributionTask.from_dict(item)) for item in self.state["pending"]}
            if not self._accept_task(task) or key in pending_keys:
                continue
            self.state["pending"].append(task.to_dict())
        self.state["pending"].sort(key=lambda item: -float(item.get("priority") or 0.0))

    def _accept_task(self, task: AttributionTask) -> bool:
        outputs = task.output_execution_nodes
        if len(outputs) != 1:
            return True
        execution_id = outputs[0]
        targets = self.state["targets_by_node"].setdefault(execution_id, [])
        for item in targets:
            other = LocalTarget.from_dict(item)
            if not other.conflicts_with(task.local_target):
                continue
            self._add_finding(Finding(
                scope="structure", target_node=self.trace.step_id_of(execution_id),
                execution_node_id=execution_id, fault_type="TARGET_CONFLICT",
                reason=f"conflicting targets for {execution_id}", confidence=0.8,
                evidence=[other.to_dict(), task.local_target.to_dict()],
                requirement_ids=sorted(set(other.requirement_ids) | set(task.local_target.requirement_ids)),
            ))
            self.state["stop_reason"] = "target_conflict"
            return False
        targets.append(task.local_target.to_dict())
        return True

    def _apply_node_result(self, result: NodeAttributionResult, current: dict[str, Any]) -> None:
        if result.status == "UPSTREAM_FAULT":
            current.update(node_result=result.to_dict(), phase="backward_inference")
            return
        task = current.get("task") or {}
        exec_ids = (
            task.get("output_execution_nodes")
            or (task.get("graph_scope") or {}).get("output_execution_nodes") or []
        )
        execution_id = result.execution_node_id or (exec_ids[0] if exec_ids else "")
        node_id = result.node_id or (self.trace.step_id_of(execution_id) if execution_id else "")
        target = LocalTarget.from_dict(task.get("local_target") or {})
        execution = self.trace.execution_node(execution_id) if execution_id else None
        uncertain = result.status == "UNCERTAIN" or (
            result.status != "SATISFIED" and result.confidence < self.budget.min_confidence
        )
        if uncertain or result.status in {"NODE_FAULT", "INTERFACE_FAULT"}:
            alternatives = list(result.alternative_hypotheses) or (
                [{"status": result.status, "fault_type": result.fault_type, "confidence": result.confidence}]
                if uncertain else []
            )
            self._add_finding(Finding(
                scope="edge" if result.status == "INTERFACE_FAULT" else "node",
                target_node=node_id, execution_node_id=execution_id,
                fault_type="UNCERTAIN" if uncertain else (result.fault_type or result.status),
                reason=result.reason,
                actual_output_summary=execution.get("output") if isinstance(execution, Mapping) else None,
                expected_output=target.expected_output, confidence=result.confidence,
                evidence=list(result.evidence), requirement_ids=list(target.requirement_ids),
                target_edge=result.target_edge, reverse_path=list(task.get("path") or [node_id]),
                alternative_hypotheses=alternatives,
            ))
        self.state["current"] = None

    def _apply_mapping_result(self, result: UpstreamMappingResult, current: dict[str, Any]) -> None:
        self._push_tasks(result.tasks)
        for item in result.unmapped_fields:
            self._add_unresolved(f"UNMAPPED_INPUT_REQUIREMENT:{item}")
        self.state["current"] = None

    def _task_context(self, current: dict[str, Any], *, include_scope: bool = False) -> dict[str, Any]:
        task = AttributionTask.from_dict(current.get("task") or {})
        execution_id = task.output_execution_nodes[0] if task.output_execution_nodes else ""
        node_id = self.trace.step_id_of(execution_id) if execution_id else ""
        node_contract = self.contracts.node(node_id)
        node = node_contract.to_dict() if node_contract is not None else {}
        if node_contract is not None and node_contract.source_path:
            source_file = Path(node_contract.source_path)
            if source_file.is_file():
                node["source"] = source_file.read_text(encoding="utf-8")
        execution = self.trace.execution_node(execution_id) if execution_id else None
        execution = execution or (self.trace.node(node_id) if node_id else None)
        dependencies = (execution or {}).get("dependencies") if isinstance(execution, Mapping) else None
        dependencies = dependencies if isinstance(dependencies, Mapping) else {}
        incoming_edges = []
        if node_contract is not None:
            for parent in node_contract.dependencies:
                edge = self.contracts.edge(parent, node_id)
                if edge is not None:
                    incoming_edges.append({**edge.to_dict(), "actual_dependency": dependencies.get(parent)})
        ctx: dict[str, Any] = {
            **self._base_context(),
            "task_id": current.get("task_id") or f"node_attribution:{node_id}",
            "node_id": node_id, "execution_node_id": execution_id, "node": node,
            "execution": execution, "target": task.local_target.to_dict(),
            "actual_input": execution.get("input") if isinstance(execution, Mapping) else None,
            "actual_output": execution.get("output") if isinstance(execution, Mapping) else None,
            "incoming_edges": incoming_edges, "findings": self.state.get("findings", []),
            "depth": task.depth, "reverse": self.reverse, "path": list(task.path),
            "node_result": current.get("node_result"), "expected_input": current.get("expected_input"),
        }
        if include_scope:
            ctx["scope"] = task.graph_scope
        return ctx

    def _feedback_context(self) -> dict[str, Any]:
        feedback = self.store.load_feedback(str(self.state.get("feedback_id") or ""))
        return {
            **self._base_context(), "target_id": f"target-{feedback.feedback_id}",
            "task_id": f"feedback_targets:{feedback.feedback_id}", "feedback": feedback,
        }

    def _context_for(self, stage: str) -> dict[str, Any]:
        if stage == "feedback_targets":
            return self._feedback_context()
        if stage == "global_localization":
            return {**self._base_context(), "target_set": TargetSet.from_dict(self.state["target_set"])}
        return self._task_context(self.state.get("current") or {}, include_scope=stage == "subgraph_search")

    def _add_finding(self, finding: Finding) -> None:
        record = finding.to_dict()
        key = _finding_key(record)
        for existing in self.state["findings"]:
            if _finding_key(existing) == key:
                existing["confidence"] = max(float(existing.get("confidence") or 0.0), finding.confidence)
                existing["evidence"] = list(existing.get("evidence") or []) + list(finding.evidence)
                return
        self.state["findings"].append(record)

    def _add_unresolved(self, text: str) -> None:
        if text and text not in self.state["unresolved"]:
            self.state["unresolved"].append(text)


__all__ = ["AttributionOrchestrator"]
