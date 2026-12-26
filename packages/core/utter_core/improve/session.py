# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""ImprovementSession: diagnose, issue candidate tasks, replay/evaluate and gate promotion."""

from __future__ import annotations

import json
import shutil
import uuid
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from utter_core.evaluate.evaluation_request import EvaluationRequest
from utter_core.evaluate.agent_evaluator import AgentEvaluator
from utter_core.evaluate.evaluator import Evaluator
from utter_core.improve.candidate_runner import CandidateRunner
from utter_core.improve.gate import VersionGate
from utter_core.observe.trace import RunTrace

if TYPE_CHECKING:
    from utter_core.builder.store import WorkflowStore


class ImprovementSession:
    """Event-sourced improvement controller for one workflow."""

    def __init__(
        self,
        store: "WorkflowStore",
        session_id: str,
        *,
        evaluator: Evaluator | None = None,
        settings: Any = None,
    ) -> None:
        self.store = store
        self.session_id = session_id
        self.evaluator = evaluator or AgentEvaluator()
        self.settings = settings

    @property
    def events(self) -> list[dict[str, Any]]:
        return self.store.load_improvement_events(self.session_id)

    def emit(self, type: str, **data: Any) -> dict[str, Any]:
        return self.store.save_improvement_event(
            self.session_id, {"session_id": self.session_id, "type": type, **data},
        )

    @property
    def state(self) -> dict[str, Any]:
        return self._reduce(self.events)

    @classmethod
    def state_of(cls, store: "WorkflowStore", session_id: str) -> dict[str, Any]:
        state = cls._reduce(store.load_improvement_events(session_id))
        state["session_id"] = state["session_id"] or session_id
        return state

    @staticmethod
    def _reduce(events: list[dict[str, Any]]) -> dict[str, Any]:
        state: dict[str, Any] = {
            "session_id": "",
            "workflow_id": "",
            "status": "created",
            "intent": "",
            "suite_id": "",
            "suite_version": None,
            "run_id": "",
            "baseline_version": 0,
            "feedback_id": "",
            "feedback_text": "",
            "expected": None,
            "min_gain": 0.0,
            "budget": {},
            "targets": [],
            "diagnosis": None,
            "baseline_eval": None,
            "open_task": None,
            "pending_evaluation": None,
            "candidates": [],
            "stop_reason": "",
            "event_count": 0,
        }
        for event in events:
            kind = event.get("type")
            state["event_count"] += 1
            if kind == "started":
                state["session_id"] = str(event.get("session_id") or "")
                for key in (
                    "workflow_id", "intent", "suite_id", "suite_version", "run_id",
                    "baseline_version", "feedback_id", "feedback_text", "expected",
                    "min_gain", "budget", "targets",
                ):
                    if key in event:
                        state[key] = event[key]
                state["status"] = "diagnosing"
            elif kind == "diagnosis":
                state["diagnosis"] = event.get("diagnosis")
            elif kind == "task_issued":
                state["open_task"] = event.get("task")
                state["pending_evaluation"] = None
                state["status"] = "proposing_candidates"
            elif kind == "candidate_submitted":
                state["open_task"] = None
                state["candidates"].append({
                    "candidate_id": event.get("candidate_id"),
                    "task_id": event.get("task_id"),
                    "kind": event.get("kind"),
                    "target": event.get("target"),
                    "status": event.get("status"),
                    "findings": len(event.get("findings") or []),
                })
                state["status"] = "validating_candidates"
            elif kind == "awaiting_evaluation":
                state["pending_evaluation"] = {
                    "evaluation_id": event.get("evaluation_id"),
                    "candidate_id": event.get("candidate_id"),
                    "contract": event.get("contract"),
                }
                state["status"] = "evaluating_candidates"
            elif kind == "candidate_evaluated":
                for candidate in state["candidates"]:
                    if candidate["candidate_id"] == event.get("candidate_id"):
                        candidate.update({
                            "eval_id": event.get("eval_id"),
                            "overall_score": event.get("overall_score"),
                            "blocking_passed": event.get("blocking_passed"),
                        })
                state["status"] = "gating"
            elif kind == "candidate_gated":
                state["pending_evaluation"] = None
                for candidate in state["candidates"]:
                    if candidate["candidate_id"] == event.get("candidate_id"):
                        candidate.update({
                            "decision": event.get("decision"),
                            "reason": event.get("reason"),
                            "gate": event.get("gate"),
                        })
            elif kind == "baseline_updated":
                state["baseline_eval"] = {
                    key: event.get(key)
                    for key in ("eval_id", "overall_score", "blocking_passed", "workflow_version", "epoch")
                }
                if event.get("workflow_version") is not None:
                    state["baseline_version"] = int(event["workflow_version"])
            elif kind == "stopped":
                state["status"] = "stopped"
                state["stop_reason"] = str(event.get("reason") or "stopped")
        if state["status"] == "stopped":
            state["next_action"] = {"kind": "stopped", "reason": state["stop_reason"]}
        elif state["open_task"]:
            state["next_action"] = {"kind": "submit_candidate", "task_id": state["open_task"]["task_id"]}
        elif state["pending_evaluation"]:
            state["next_action"] = {
                "kind": "submit_evaluation",
                "evaluation_id": state["pending_evaluation"]["evaluation_id"],
            }
        elif state["status"] == "created":
            state["next_action"] = {"kind": "begin_improvement"}
        else:
            state["next_action"] = {"kind": "wait"}
        return state

    @classmethod
    def start(
        cls,
        store: "WorkflowStore",
        *,
        intent: str = "",
        suite_id: str,
        suite_version: int | None = None,
        run_id: str = "latest",
        feedback_id: str = "",
        diagnosis: Mapping[str, Any] | Any | None = None,
        target: str | None = None,
        budget: Mapping[str, Any] | None = None,
        min_gain: float | None = None,
        trace: RunTrace | Mapping[str, Any] | None = None,
        expected: Any = None,
    ) -> "ImprovementSession":
        snapshot = store.latest_workflow()
        if snapshot is None:
            raise ValueError("workflow has no published snapshot; finish a build first")
        suite = store.load_eval_suite(suite_id, suite_version)
        feedback = store.load_feedback(feedback_id) if feedback_id else None
        if trace is None:
            resolved_run = store.latest_run_id() if run_id == "latest" else run_id
            run_trace = RunTrace.load(store.directory, resolved_run)
        else:
            run_trace = trace if isinstance(trace, RunTrace) else RunTrace.from_dict(trace)
        baseline_version = int(snapshot.get("version") or 0)
        effective_budget: dict[str, Any] = {"max_candidates": 10}
        if isinstance(budget, Mapping):
            effective_budget.update(dict(budget))
        effective_min_gain = (
            float(min_gain)
            if min_gain is not None
            else float((suite.aggregation_policy or {}).get("min_gain", 0.0))
        )
        diagnosis_dict = diagnosis.to_dict() if hasattr(diagnosis, "to_dict") else (
            dict(diagnosis) if isinstance(diagnosis, Mapping) else None
        )
        targets: list[dict[str, str]] = []
        for finding in (diagnosis_dict or {}).get("findings") or []:
            if not isinstance(finding, Mapping):
                continue
            if str(finding.get("fault_type") or "") in {"UNCERTAIN", "TARGET_CONFLICT"}:
                continue
            scope = str(finding.get("scope") or "node")
            kind = "interface" if scope == "edge" else "structure" if scope in {"structure", "target"} else "node"
            target_name = "workflow" if kind == "structure" else str(finding.get("target_node") or "")
            item = {"kind": kind, "target": target_name}
            if (kind != "node" or target_name) and item not in targets:
                targets.append(item)
        if target is not None:
            kind = "structure" if target in {"", "workflow"} else "node"
            targets = [{"kind": kind, "target": target}, *[item for item in targets if item["target"] != target]]
        node_ids = store.node_ids()
        if not targets:
            leaves = run_trace.final_nodes()
            fallback = leaves[-1] if leaves else ""
            targets = [{"kind": "structure" if fallback in {"", "workflow"} else "node", "target": fallback}]
        for item in targets:
            if item["target"] in node_ids.values():
                item["target"] = next(name for name, node_id in node_ids.items() if node_id == item["target"])
        kind, target_name = targets[0]["kind"], targets[0]["target"]

        session = cls(store, uuid.uuid4().hex)
        session.emit(
            "started",
            workflow_id=store.workflow_id,
            intent=intent,
            suite_id=suite.suite_id,
            suite_version=suite.version,
            run_id=run_trace.run_id,
            baseline_version=baseline_version,
            feedback_id=feedback_id,
            feedback_text=feedback.text if feedback else "",
            expected=expected,
            min_gain=effective_min_gain,
            budget=effective_budget,
            targets=targets,
        )
        session.emit("diagnosis", diagnosis=diagnosis_dict)
        session._issue_task(kind=kind, target=target_name, attempt=1, suite=suite)
        return session

    @staticmethod
    def _graph_for_version(store: "WorkflowStore", version: int) -> dict[str, Any]:
        if version:
            snapshot = store.workflow_snapshot(version)
            if snapshot is not None:
                path, _ = store.workflow_paths(snapshot)
                if path.is_file():
                    return json.loads(path.read_text(encoding="utf-8"))
        return store.read_graph() or {"nodes": []}

    def _issue_task(self, *, kind: str, target: str, attempt: int, suite: Any = None) -> dict[str, Any]:
        from utter_core.builder.contracts import ContractPacket, candidate_contract, make_task_id, submit_spec

        state = self.state
        if suite is None:
            suite = self.store.load_eval_suite(str(state.get("suite_id") or ""), state.get("suite_version"))
        baseline_version = int(state.get("baseline_version") or 0)
        graph = self._graph_for_version(self.store, baseline_version)
        node_name = target if kind == "node" and target else "workflow"
        revision = max(1, baseline_version)
        current: dict[str, str] = {}
        if kind == "node" and target:
            record = self.store.latest_node(target)
            if record is not None:
                for key, slot in (("source", "code"), ("test", "test"), ("markdown", "markdown")):
                    path = self.store.artifacts_of(record).get(key)
                    if path is not None and path.is_file():
                        current[slot] = path.read_text(encoding="utf-8")
        packet = ContractPacket(
            task_id=make_task_id("candidate", node_name, revision, attempt),
            workflow_id=self.store.workflow_id,
            stage="candidate",
            step_id=node_name,
            revision=revision,
            attempt=attempt,
            max_attempts=int((state.get("budget") or {}).get("max_candidates", 10)),
            reason="diagnosis" if state.get("diagnosis") else "initial",
            contract=candidate_contract(),
            meta={
                "kind": kind,
                "target": target,
                "baseline_version": baseline_version,
                "diagnosis_id": (state.get("diagnosis") or {}).get("diagnosis_id"),
            },
            context={
                "intent": state.get("intent", ""),
                "candidate": {"kind": kind, "target": target},
                "baseline_version": baseline_version,
                "suite_id": suite.suite_id,
                "suite_version": suite.version,
                "feedback": state.get("feedback_text", ""),
                "diagnosis": state.get("diagnosis"),
                "current": current,
                "graph": graph,
                "constraints": [
                    "Do not modify evaluation suites or gate/holdout cases.",
                    "Submit this candidate task.",
                ],
            },
            submit=submit_spec("candidate", node_name, require_tests=False),
        )
        task = packet.to_dict()
        self.emit("task_issued", task=task)
        return task

    def _validate_candidate(
        self, candidate: Mapping[str, Any],
    ) -> tuple[list[Any], dict[str, Any] | None, dict[str, bool]]:
        from utter_core.auditor import GraphJsonAuditor, NodeAuditor
        from utter_core.builder.findings import finding
        from utter_core.builder.gates import BuildSettings
        from utter_core.builder.verify import check_graph, check_node, stage_node

        settings = self.settings or BuildSettings()
        candidate_id = str(candidate["candidate_id"])
        base = self.store.candidate_dir(candidate_id)
        baseline_version = int(candidate.get("baseline_version") or 0)
        candidate_graph = self.store.candidate_graph(candidate_id)
        trial_graph = candidate_graph or self._graph_for_version(self.store, baseline_version)
        scratch = base / "staging"
        shutil.rmtree(scratch, ignore_errors=True)
        scratch.mkdir(parents=True, exist_ok=True)
        graph_findings = (
            check_graph(trial_graph, scratch / "graph", GraphJsonAuditor()) if candidate_graph is not None else []
        )
        raw_nodes = {
            str(node.get("name")): dict(node)
            for node in trial_graph.get("nodes", [])
            if isinstance(node, Mapping) and node.get("name")
        }
        artifacts = candidate.get("artifacts") or {}
        findings: list[Any] = list(graph_findings)
        test_summary: dict[str, Any] | None = None
        slot_targets = {"code": "source", "test": "test", "markdown": "markdown"}
        for name, slots in artifacts.items():
            if name not in raw_nodes:
                findings.append(finding(
                    "candidate.node_not_in_graph",
                    f"Candidate artifact {name!r} is not an enabled node in the candidate graph.",
                ))
                continue
            slots = slots if isinstance(slots, Mapping) else {}
            texts = {
                slot: (base / str(relative)).read_text(encoding="utf-8")
                for slot, relative in slots.items()
                if (base / str(relative)).is_file()
            }
            if not texts.get("code"):
                findings.append(finding(
                    "node.source_missing", f"Candidate for {name} has no `code` artifact.", file=f"{name}.py",
                ))
                continue
            directory = scratch / "nodes" / name
            targets = stage_node(
                self.store, directory, name, trial_graph,
                {key: texts.get(slot) for slot, key in slot_targets.items()},
            )
            for other_name, other_slots in artifacts.items():
                if other_name == name or not isinstance(other_slots, Mapping):
                    continue
                other_code = other_slots.get("code")
                if other_code and (base / str(other_code)).is_file():
                    shutil.copy2(base / str(other_code), directory / f"{other_name}.py")
            node_findings, test = check_node(
                name=name,
                raw_node=raw_nodes[name],
                targets=targets,
                graph_path=directory / "workflow.json",
                auditor=NodeAuditor(),
                require_tests=settings.require_tests,
                timeout=settings.test_timeout,
                python_command=settings.python_command,
                run_subprocess=settings.run_subprocess,
            )
            findings.extend(node_findings)
            if test is not None:
                test_summary = {key: test[key] for key in ("ok", "returncode", "timed_out")}
        snapshot = self.store.workflow_snapshot(baseline_version) if baseline_version else self.store.latest_workflow()
        baseline_records = dict(snapshot.get("nodes") or {}) if snapshot is not None else {}
        for name in raw_nodes:
            if name in artifacts or name in baseline_records or self.store.latest_node(name) is not None:
                continue
            findings.append(finding(
                "candidate.node_source_missing",
                f"Graph node {name!r} has no published source and no candidate artifacts.",
                file=f"{name}.py",
            ))
        test_rules = {"node.test_failed", "node.test_timeout", "node.test_missing"}
        return findings, test_summary, {
            "contract": not any(getattr(item, "rule_id", "") not in test_rules for item in findings),
            "test": not any(getattr(item, "rule_id", "") in test_rules for item in findings),
            "runtime": True,
            "graph": not graph_findings,
        }

    def _evaluation_request(
        self,
        state: Mapping[str, Any],
        suite: Any,
        replay: Mapping[str, Any],
        candidate_id: str,
    ) -> EvaluationRequest:
        return EvaluationRequest(
            evaluation_id=uuid.uuid4().hex,
            workflow_id=self.store.workflow_id,
            workflow_version=int(state.get("baseline_version") or 0),
            run_id=str(state.get("run_id") or ""),
            feedback=str(state.get("feedback_text") or ""),
            criteria=list(suite.criteria),
            current={case_id: trace.final_outputs() for case_id, trace in replay["traces"].items()},
            expected=state.get("expected"),
            baseline=replay["baseline"],
            epoch=suite.epoch(self.evaluator.name),
            candidate_id=candidate_id,
        )

    def submit(
        self,
        *,
        artifacts: Mapping[str, Any] | None = None,
        node_artifacts: Mapping[str, Mapping[str, Any]] | None = None,
        graph: Any = None,
        kind: str | None = None,
        target: str | None = None,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        state = self.state
        if state["status"] == "stopped":
            return {"accepted": False, "error": "improvement_stopped", "state": state}
        task = state.get("open_task") or {}
        if task_id and task and task_id != task.get("task_id"):
            return {
                "accepted": False,
                "error": "stale_task",
                "message": "The candidate task is not open; use get_improvement_state for the current task.",
                "state": state,
            }
        meta = ((task.get("context") or {}).get("candidate") or {}) if isinstance(task, Mapping) else {}
        resolved_kind = kind or meta.get("kind") or "node"
        if resolved_kind not in {"node", "interface", "structure"}:
            resolved_kind = "node"
        resolved_target = target if target is not None else meta.get("target")
        if resolved_target in {"", "workflow"}:
            resolved_target = None if resolved_kind == "node" else "workflow"
        if resolved_kind == "node" and not resolved_target:
            return {"accepted": False, "error": "target_required", "state": state}

        raw = dict(artifacts or {})
        graph_value = graph if graph is not None else raw.pop("graph", None)
        if isinstance(graph_value, str):
            graph_value = json.loads(graph_value)
        parsed_graph = dict(graph_value) if isinstance(graph_value, Mapping) else None
        if graph_value is not None and parsed_graph is None:
            return {"accepted": False, "error": "graph_invalid", "state": state}
        node_map: dict[str, dict[str, str]] = {}
        for name, slots in (node_artifacts or {}).items():
            if isinstance(slots, Mapping):
                node_map[str(name)] = {
                    str(slot): str(value) for slot, value in slots.items()
                    if slot in {"code", "test", "markdown"} and isinstance(value, str)
                }
        direct = {
            str(slot): str(value) for slot, value in raw.items()
            if slot in {"code", "test", "markdown"} and isinstance(value, str)
        }
        if direct:
            if not resolved_target:
                return {"accepted": False, "error": "target_required", "state": state}
            node_map.setdefault(resolved_target, {}).update(direct)
        if not node_map and parsed_graph is None:
            return {"accepted": False, "error": "empty_submission", "state": state}

        candidate = self.store.create_candidate(
            kind=resolved_kind,
            target=resolved_target,
            graph=parsed_graph,
            node_artifacts=node_map,
            baseline_version=int(state.get("baseline_version") or 0),
            extra={
                "session_id": self.session_id,
                "task_id": task.get("task_id") or "",
                "intent": state.get("intent", ""),
                "suite_id": state.get("suite_id"),
                "suite_version": state.get("suite_version"),
                "feedback_id": state.get("feedback_id"),
            },
        )
        candidate_id = candidate["candidate_id"]
        findings, test_summary, hard_checks = self._validate_candidate(candidate)
        finding_dicts = [item.to_dict() for item in findings]
        candidate.update({
            "findings": finding_dicts,
            "test": test_summary,
            "hard_checks": hard_checks,
            "status": "validated" if not findings else "rejected",
        })
        candidate = self.store.save_candidate(candidate)
        self.emit(
            "candidate_submitted",
            candidate_id=candidate_id,
            task_id=task.get("task_id") or "",
            kind=resolved_kind,
            target=resolved_target,
            status=candidate["status"],
            findings=finding_dicts,
        )

        gate = VersionGate(min_gain=float(state.get("min_gain") or 0.0))
        if findings:
            decision = gate.evaluate(candidate, None, None)
            self.store.save_candidate_gate(candidate_id, decision)
            self.emit(
                "candidate_gated", candidate_id=candidate_id, decision=decision.get("decision"),
                reason=decision.get("reason"), gate=decision,
            )
            return self._after_candidate(
                candidate, promoted=False, promoted_version=None, candidate_report=None,
                decision=decision, accepted=False, findings=finding_dicts, test=test_summary,
            )

        suite = self.store.load_eval_suite(str(state.get("suite_id") or ""), state.get("suite_version"))
        replay = CandidateRunner(self.store, candidate, suite=suite).replay()
        candidate["hard_checks"] = {
            **hard_checks,
            "runtime": not any(error.get("status") in {"failed", "error"} for error in replay["runtime_errors"]),
        }
        candidate = self.store.save_candidate(candidate)
        self.store.save_candidate_evaluation(candidate_id, {
            "candidate_id": candidate_id,
            "changed_nodes": replay["changed_nodes"],
            "replay_runs": replay["replay_runs"],
            "runtime_errors": replay["runtime_errors"],
        })
        request = self._evaluation_request(state, suite, replay, candidate_id)
        submission = self.evaluator.evaluate(request)
        if submission is None:
            contract = self.evaluator.contract(request)
            self.store.save_pending_evaluation(request, session_id=self.session_id, candidate_id=candidate_id)
            self.emit("awaiting_evaluation", evaluation_id=request.evaluation_id, candidate_id=candidate_id)
            return {
                "accepted": True,
                "session_id": self.session_id,
                "candidate_id": candidate_id,
                "status": "awaiting_evaluation",
                "evaluation_id": request.evaluation_id,
                "contract": contract,
                "gate": None,
                "state": self.state,
                "next_task": None,
            }
        outcome = self.evaluator.collect(request, submission)
        return self._complete_evaluation(request, outcome, candidate_id, test_summary=test_summary)

    def resume_evaluation(
        self,
        request: EvaluationRequest,
        candidate_id: str,
        submission: Mapping[str, Any],
    ) -> dict[str, Any]:
        outcome = self.evaluator.collect(request, submission)
        return self._complete_evaluation(request, outcome, candidate_id)

    def _complete_evaluation(
        self,
        request: EvaluationRequest,
        outcome: Mapping[str, Any],
        candidate_id: str,
        *,
        test_summary: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.store.delete_pending_evaluation(request.evaluation_id)
        candidate = self.store.load_candidate(candidate_id)
        candidate_report = outcome.get("candidate")
        baseline_report = outcome.get("baseline")
        gate = VersionGate(min_gain=float(self.state.get("min_gain") or 0.0))
        decision = gate.evaluate(candidate, candidate_report, baseline_report)
        self.store.save_candidate_evaluation(candidate_id, candidate_report or {})
        self.emit(
            "candidate_evaluated",
            candidate_id=candidate_id,
            eval_id=(candidate_report or {}).get("eval_id"),
            overall_score=(candidate_report or {}).get("overall_score"),
            blocking_passed=(candidate_report or {}).get("blocking_passed"),
            epoch=(candidate_report or {}).get("epoch"),
        )
        promoted = False
        promoted_version: int | None = None
        if decision.get("decision") == "promote":
            applied = gate.apply(self.store, candidate_id, decision)
            promoted = bool(applied.get("promoted"))
            promoted_version = int(applied.get("workflow_version") or 0) if promoted else None
            if promoted:
                updated = {
                    **(candidate_report or {}),
                    "workflow_version": promoted_version,
                    "source": "active_baseline",
                    "promoted_from_candidate": candidate_id,
                }
                self.store.save_evaluation(updated)
                self.emit(
                    "baseline_updated",
                    eval_id=updated.get("eval_id"),
                    overall_score=updated.get("overall_score"),
                    blocking_passed=updated.get("blocking_passed"),
                    workflow_version=promoted_version,
                    epoch=updated.get("epoch"),
                )
        candidate = self.store.load_candidate(candidate_id)
        candidate.update({"status": "promoted" if promoted else "rejected", "gate": decision})
        candidate = self.store.save_candidate(candidate)
        self.store.save_candidate_gate(candidate_id, decision)
        self.emit(
            "candidate_gated", candidate_id=candidate_id, decision=decision.get("decision"),
            reason=decision.get("reason"), gate=decision,
        )
        evaluation = None
        if candidate_report is not None:
            evaluation = {
                "eval_id": candidate_report.get("eval_id"),
                "overall_score": candidate_report.get("overall_score"),
                "blocking_passed": candidate_report.get("blocking_passed"),
                "criterion_scores": candidate_report.get("criterion_scores"),
                "epoch": candidate_report.get("epoch"),
            }
        return self._after_candidate(
            candidate,
            promoted=promoted,
            promoted_version=promoted_version,
            candidate_report=candidate_report,
            decision=decision,
            accepted=True,
            evaluation=evaluation,
            test=test_summary,
        )

    def _after_candidate(
        self,
        candidate: Mapping[str, Any],
        *,
        promoted: bool,
        promoted_version: int | None,
        candidate_report: Mapping[str, Any] | None,
        decision: Mapping[str, Any],
        accepted: bool,
        findings: list[Any] | None = None,
        test: dict[str, Any] | None = None,
        evaluation: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        state = self.state
        submitted = len(state["candidates"])
        budget = dict(state.get("budget") or {})
        max_candidates = int(budget.get("max_candidates", 10))
        target_score = budget.get("target_score")
        stop_reason = ""
        if (
            promoted
            and target_score is not None
            and candidate_report is not None
            and float(candidate_report.get("overall_score") or 0.0) >= float(target_score)
        ):
            stop_reason = "target_score_reached"
        elif submitted >= max_candidates:
            stop_reason = "budget_exhausted"
        if stop_reason:
            self.emit("stopped", reason=stop_reason)
        else:
            targets = list(state.get("targets") or [])
            next_target = (
                targets[submitted % len(targets)]
                if targets else {"kind": candidate.get("kind"), "target": candidate.get("target")}
            )
            self._issue_task(
                kind=str(next_target.get("kind") or "node"),
                target=str(next_target.get("target") or "workflow"),
                attempt=submitted + 1,
            )
        final_state = self.state
        return {
            "accepted": accepted,
            "session_id": self.session_id,
            "candidate_id": candidate.get("candidate_id"),
            "kind": candidate.get("kind"),
            "target": candidate.get("target"),
            "promoted": promoted,
            "promoted_version": promoted_version,
            "findings": findings or [],
            "test": test,
            "evaluation": evaluation,
            "gate": decision,
            "candidate": candidate,
            "state": final_state,
            "next_task": final_state.get("open_task"),
        }

    def stop(self, reason: str = "") -> dict[str, Any]:
        if self.state["status"] != "stopped":
            self.emit("stopped", reason=reason or "user_stopped")
        return self.state


__all__ = ["ImprovementSession"]
