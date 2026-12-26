# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""CandidateRunner: isolated seeded replay of a candidate subgraph."""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from utter_core.engine_support import trace_protocol_version
from utter_core.evaluate.eval_suite import EvalSuite
from utter_core.localize.reverse_graph import ReverseGraph
from utter_core.observe.trace import RunTrace, TraceRecorder

if TYPE_CHECKING:
    from utter_core.builder.store import WorkflowStore


class CandidateRunner:
    def __init__(self, store: "WorkflowStore", candidate: Mapping[str, Any], *, suite: EvalSuite) -> None:
        self.store = store
        self.candidate = dict(candidate)
        self.candidate_id = str(candidate["candidate_id"])
        self.candidate_dir = store.candidate_dir(self.candidate_id)
        self.suite = suite

    @staticmethod
    def _load_node_class(path: Path, name: str, module_name: str) -> type[Any]:
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load candidate node source: {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        finally:
            sys.modules.pop(module_name, None)
        node_class = getattr(module, name, None)
        if not isinstance(node_class, type):
            raise ValueError(f"candidate source {path} does not define class {name}")
        return node_class

    def _records(self, baseline_version: int) -> dict[str, Mapping[str, Any]]:
        if baseline_version:
            snapshot = self.store.workflow_snapshot(baseline_version)
            if snapshot is not None:
                return {
                    str(name): record
                    for name, record in (snapshot.get("nodes") or {}).items()
                    if isinstance(record, Mapping)
                }
        return {
            name: record
            for name in self.store.enabled_nodes()
            for record in [self.store.latest_node(name)]
            if record is not None
        }

    def _graphs(self, baseline_version: int) -> tuple[dict[str, Any], dict[str, Any]]:
        active = None
        if baseline_version:
            snapshot = self.store.workflow_snapshot(baseline_version)
            if snapshot is not None:
                graph_path, _ = self.store.workflow_paths(snapshot)
                if graph_path.is_file():
                    active = json.loads(graph_path.read_text(encoding="utf-8"))
        if active is None:
            active = self.store.read_graph() or {"nodes": []}
        candidate_graph = self.store.candidate_graph(self.candidate_id) or active
        return candidate_graph, active

    @staticmethod
    def _config(reverse: ReverseGraph) -> dict[str, Any]:
        return {
            "nodes": [
                {"name": name, "depends": list(reverse.parent_map[name]), "loop": 1}
                for name in reverse.topological()
            ],
            "pool_size": 1,
        }

    @staticmethod
    def _case_inputs(
        parent_map: Mapping[str, list[str]],
        source_trace: RunTrace | None,
        case_inputs: Any,
    ) -> dict[str, Any]:
        inputs: dict[str, Any] = {}
        if source_trace is not None:
            for name, node in source_trace.nodes.items():
                if name in parent_map:
                    inputs[name] = source_trace.restore(node.get("input"))
        if isinstance(case_inputs, Mapping):
            inputs.update({str(step): value for step, value in case_inputs.items() if str(step) in parent_map})
        elif case_inputs is not None:
            heads = [name for name, deps in parent_map.items() if not deps]
            if len(heads) == 1:
                inputs[heads[0]] = case_inputs
        return inputs

    @staticmethod
    def _run_error(case_id: str, result: Any, phase: str = "") -> dict[str, Any]:
        return {
            "case_id": case_id, "phase": phase, "status": result.status,
            "step_id": result.failed_step or (result.awaiting or {}).get("id", ""), "error": result.error,
        }

    def replay(self) -> dict[str, Any]:
        from ag_ui_workflow import WorkflowEngine

        from utter_core.builder.verify import diff_graphs
        from utter_core.tools.workflow_engine import build_workflow_pool

        if trace_protocol_version() < 1:
            raise RuntimeError("candidate evaluation requires ag_ui_workflow TRACE_PROTOCOL_VERSION >= 1")
        store = self.store
        baseline_version = int(self.candidate.get("baseline_version") or 0)
        candidate_graph, active_graph = self._graphs(baseline_version)
        records = self._records(baseline_version)
        plan_digest = str(self.candidate.get("plan_digest") or "")

        def build_engine(node_classes, graph_config, run_root: Path, label: str):
            pool, steps_meta = build_workflow_pool(node_classes, graph_config)
            recorder = TraceRecorder(
                run_root,
                workflow_id=store.workflow_id,
                workflow_version=baseline_version,
                plan_digest=plan_digest,
            )
            engine = WorkflowEngine(
                graph_config_id=f"utter-{label}-{self.candidate_id}",
                steps_meta=steps_meta,
                pool=pool,
                trace_sink=recorder,
            )
            return engine, pool

        candidate_artifacts = self.candidate.get("artifacts") or {}
        changed = set(candidate_artifacts)
        if candidate_graph != active_graph:
            diff = diff_graphs(active_graph, candidate_graph)
            changed |= set(diff.get("added") or []) | set(diff.get("modified") or []) | set(diff.get("removed") or [])
        reverse = ReverseGraph(candidate_graph)
        enabled = set(reverse.parent_map)
        changed &= enabled

        sources: dict[str, Path] = {}
        for name in enabled:
            files = store.candidate_node_files(self.candidate_id, name) if name in candidate_artifacts else {}
            code = files.get("code")
            if code is not None and code.is_file():
                sources[name] = code
                continue
            record = records.get(name)
            source = store.artifacts_of(record).get("source") if record is not None else None
            if source is None or not source.is_file():
                raise FileNotFoundError(f"no published source available for unchanged node {name}")
            sources[name] = source
        candidate_classes = {
            name: self._load_node_class(source, name, f"utter_candidate_{self.candidate_id[:12]}_{name}")
            for name, source in sources.items()
        }
        candidate_root = self.candidate_dir / "runs"
        candidate_engine, candidate_pool = build_engine(
            candidate_classes, self._config(reverse), candidate_root, "candidate",
        )

        baseline_reverse = ReverseGraph(active_graph)
        baseline_names = list(baseline_reverse.parent_map)
        baseline_root = self.candidate_dir / "baseline_runs"
        baseline_state: dict[str, Any] = {"engine": None, "pool": None}

        def baseline_engine():
            if baseline_state["engine"] is None:
                classes: dict[str, type[Any]] = {}
                for name in baseline_names:
                    record = records.get(name)
                    source = store.artifacts_of(record).get("source") if record is not None else None
                    if source is None or not source.is_file():
                        raise FileNotFoundError(f"no published source available for baseline node {name}")
                    classes[name] = self._load_node_class(
                        source, name, f"utter_baseline_{self.candidate_id[:12]}_{name}",
                    )
                engine, pool = build_engine(
                    classes, self._config(baseline_reverse), baseline_root, "baseline",
                )
                baseline_state.update({"engine": engine, "pool": pool})
            return baseline_state["engine"]

        def run_baseline(case: Any, source_trace: RunTrace | None) -> tuple[RunTrace | None, dict[str, Any] | None]:
            engine = baseline_engine()
            run_id = f"baseline-{case.case_id}".replace(".", "_")
            inputs = self._case_inputs(baseline_reverse.parent_map, source_trace, case.inputs)
            result = engine.run(run_id, inputs)
            if result.status != "completed":
                if result.status == "awaiting_input":
                    engine.close(run_id)
                return None, self._run_error(case.case_id, result, "baseline")
            return RunTrace.load(baseline_root, run_id), None

        run_scope = changed | set(reverse.descendants(sorted(changed))) or enabled
        traces: dict[str, RunTrace] = {}
        baseline: dict[str, Any] = {}
        replay_runs: list[dict[str, Any]] = []
        runtime_errors: list[dict[str, Any]] = []
        try:
            for case in self.suite.cases:
                source_trace = None
                if case.source_run_id and (store.directory / "runs" / case.source_run_id / "trace.jsonl").is_file():
                    source_trace = RunTrace.load(store.directory, case.source_run_id)
                if source_trace is None and case.inputs is None:
                    continue
                seed_trace = source_trace
                if seed_trace is None or seed_trace.workflow_version != baseline_version:
                    seed_trace, error = run_baseline(case, source_trace)
                    if error is not None:
                        runtime_errors.append(error)
                        continue
                if seed_trace is None:
                    continue
                baseline[case.case_id] = seed_trace.final_outputs()
                seeded: dict[str, dict[str, Any]] = {}
                for name, node in seed_trace.nodes.items():
                    if name not in enabled:
                        continue
                    output = node.get("output")
                    if name not in run_scope and isinstance(output, Mapping):
                        seeded[name] = {
                            "card": dict(output.get("card") or {}), "derived": dict(output.get("derived") or {}),
                        }
                run_inputs = self._case_inputs(reverse.parent_map, seed_trace, case.inputs)
                run_inputs = {step_id: value for step_id, value in run_inputs.items() if step_id not in seeded}
                case_run_id = f"{self.candidate_id[:12]}-{case.case_id}".replace(".", "_")
                result = candidate_engine.run(case_run_id, run_inputs, seeded_outputs=seeded or None)
                if result.status != "completed":
                    runtime_errors.append(self._run_error(case.case_id, result))
                    if result.status == "awaiting_input":
                        candidate_engine.close(case_run_id)
                    continue
                traces[case.case_id] = RunTrace.load(candidate_root, case_run_id)
                replay_runs.append({
                    "case_id": case.case_id,
                    "source_run_id": case.source_run_id,
                    "run_id": case_run_id,
                    "trace_ref": f"candidates/{self.candidate_id}/runs/{case_run_id}/trace.jsonl",
                    "seeded_steps": sorted(seeded),
                })
        finally:
            candidate_engine.close()
            candidate_pool.close()
            if baseline_state["engine"] is not None:
                baseline_state["engine"].close()
            if baseline_state["pool"] is not None:
                baseline_state["pool"].close()
        return {
            "traces": traces,
            "baseline": baseline,
            "replay_runs": replay_runs,
            "runtime_errors": runtime_errors,
            "changed_nodes": sorted(changed),
        }


__all__ = ["CandidateRunner"]
