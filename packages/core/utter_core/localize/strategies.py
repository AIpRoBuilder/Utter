# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""Pluggable backward-attribution strategies with deterministic defaults.

Each strategy returns a result or ``None``; ``None`` asks the host agent to answer
``contract(ctx)`` and later resumes through ``from_submission(ctx, submission)``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from utter_core.localize.attribution_task import AttributionTask
from utter_core.localize.data_lineage import DataLineage
from utter_core.localize.expected_input_result import ExpectedInputResult
from utter_core.localize.graph_scope import GraphScope
from utter_core.localize.local_target import LocalTarget
from utter_core.localize.localization_result import LocalizationResult
from utter_core.localize.node_attribution_result import NodeAttributionResult
from utter_core.localize.target_set import TargetSet
from utter_core.localize.upstream_mapping_result import UpstreamMappingResult
from utter_core.observe.graph_contracts import GraphContracts
from utter_core.observe.trace import RunTrace

STAGE_STRATEGY = {
    "feedback_targets": "feedback_to_target",
    "global_localization": "global_localization",
    "node_attribution": "node_attribution",
    "backward_inference": "backward_inference",
    "subgraph_search": "subgraph_search",
    "upstream_mapping": "upstream_mapping",
}


def _contract(
    ctx: Mapping[str, Any],
    stage: str,
    schema: dict[str, Any],
    context: dict[str, Any],
    *,
    required: tuple[str, ...] = (),
) -> dict[str, Any]:
    from utter_core.builder.contracts import contract_text

    return {
        "task_id": str(ctx.get("task_id") or f"{stage}:{ctx.get('node_id') or ctx.get('run_id') or 'task'}"),
        "stage": stage, "workflow_id": ctx.get("workflow_id", ""),
        "contract": {
            "version": f"{stage.replace('_', '-')}-1", "instructions": contract_text(stage), "schema": schema,
        },
        "context": context,
        "submit": {"slots": [{"name": name, "required": name in required} for name in schema]},
    }


def _target(value: Any) -> LocalTarget:
    return value if isinstance(value, LocalTarget) else LocalTarget.from_dict(value or {})


def _field_name(item: Any) -> str:
    if isinstance(item, Mapping):
        return next((str(item[key]) for key in ("field", "name", "key", "path") if item.get(key)), "")
    return str(item) if item is not None else ""


def _match_score(target: LocalTarget, contract: Any, *, lineage_fields: set[str] | None = None) -> float:
    if contract is None:
        return 0.0
    fields = set(contract.derived_keys) | set(contract.card_keys) | set(lineage_fields or set())
    text = f"{contract.title} {contract.prompt} {contract.kind} {' '.join(sorted(fields))}".lower()
    wanted = list(target.required_capabilities) + [_field_name(item) for item in target.output_constraints]
    if isinstance(target.expected_output, Mapping):
        wanted.extend(str(key) for key in target.expected_output)
    wanted = [item.lower() for item in wanted if item]
    if not wanted:
        return 0.5
    return sum(1 for item in wanted if item in text or item in fields) / len(wanted)


def _parse_task(
    item: Mapping[str, Any],
    *,
    scope: GraphScope | None = None,
    target: LocalTarget | None = None,
    depth: int = 0,
) -> AttributionTask:
    scope_data = item.get("graph_scope") if isinstance(item.get("graph_scope"), Mapping) else {}
    outputs = item.get("output_execution_nodes") or scope_data.get("output_execution_nodes") or []
    node_ids = scope_data.get("node_ids") or item.get("node_ids") or []
    local_target = item.get("local_target")
    parsed_scope = GraphScope(
        graph_id=str(scope_data.get("graph_id") or (scope.graph_id if scope else "")),
        node_ids=[str(node) for node in node_ids],
        output_execution_nodes=[str(node) for node in outputs],
    )
    return AttributionTask(
        graph_scope=parsed_scope,
        local_target=_target(local_target) if isinstance(local_target, Mapping) else (target or LocalTarget()),
        priority=float(item.get("priority", 0.0)),
        rationale=str(item.get("rationale") or ""),
        depth=int(item.get("depth") or depth),
        path=[str(node) for node in (item.get("path") or [])],
    )


class FeedbackToTarget:
    name = "agent.feedback_to_target"

    def build_targets(self, ctx: Mapping[str, Any]) -> TargetSet | None:
        return None

    def contract(self, ctx: Mapping[str, Any]) -> dict[str, Any]:
        return TargetSet.contract(ctx["feedback"], ctx["workflow"], ctx.get("trace"))

    def from_submission(self, ctx: Mapping[str, Any], submission: Mapping[str, Any]) -> TargetSet:
        return TargetSet.from_submission(ctx["target_id"], ctx["feedback"].feedback_id, submission)


class GlobalLocalization:
    name = "default.meta_lineage_localization"

    def locate(self, ctx: Mapping[str, Any]) -> LocalizationResult:
        target_set: TargetSet = ctx["target_set"]
        contracts: GraphContracts = ctx["contracts"]
        trace: RunTrace | None = ctx.get("trace")
        lineage: DataLineage | None = ctx.get("lineage")
        targets = target_set.targets() or [
            LocalTarget(target_id=f"target-{target_set.target_id}", description="workflow final output"),
        ]
        final_nodes = (trace.final_nodes() if trace is not None and trace.nodes else []) or list(
            contracts.structure.leaves
        ) or list(contracts.nodes)
        if not final_nodes:
            return LocalizationResult(
                target_id=target_set.target_id,
                requirement_ids=[req for target in targets for req in target.requirement_ids],
                unmapped_requirements=[
                    req for target in targets for req in (target.requirement_ids or [target.target_id])
                ],
            )
        single = len(final_nodes) == 1
        scores: list[dict[str, Any]] = []
        chosen: list[str] = []
        unmapped: list[str] = []
        for target in targets:
            requirement_ids = list(target.requirement_ids) or [target.target_id]
            candidates = []
            for node_id in final_nodes:
                fields = set(lineage.fields_of(node_id)) if lineage is not None else set()
                score = 1.0 if single else _match_score(target, contracts.node(node_id), lineage_fields=fields)
                if score > 0:
                    execution_id = trace.execution_id_for(node_id) if trace is not None else node_id
                    candidates.append((node_id, execution_id, score))
            if not candidates:
                unmapped.extend(requirement_ids)
                continue
            for node_id, execution_id, score in candidates:
                scores.append({
                    "execution_node_id": execution_id, "node_id": node_id,
                    "requirement_ids": requirement_ids, "score": score,
                    "reason": f"matched target {target.target_id}",
                })
                if execution_id not in chosen:
                    chosen.append(execution_id)
        return LocalizationResult(
            target_id=target_set.target_id, candidate_output_instances=chosen,
            requirement_ids=[req for target in targets for req in target.requirement_ids],
            candidate_scores=scores, unmapped_requirements=unmapped,
        )

    def contract(self, ctx: Mapping[str, Any]) -> dict[str, Any]:
        return LocalizationResult.contract(ctx["target_set"], ctx["workflow"], ctx.get("trace"))

    def from_submission(self, ctx: Mapping[str, Any], submission: Mapping[str, Any]) -> LocalizationResult:
        return LocalizationResult.from_submission(ctx["target_set"].target_id, submission)


class NodeAttribution:
    name = "default.hybrid_node_attribution"

    def attribute(self, ctx: Mapping[str, Any]) -> NodeAttributionResult | None:
        node_id = str(ctx.get("node_id") or "")
        execution_id = str(ctx.get("execution_node_id") or "")
        node = ctx.get("node") or {}
        execution = ctx.get("execution")
        contracts: GraphContracts = ctx["contracts"]

        def verdict(status: str, fault_type: str = "", reason: str = "", confidence: float = 0.0, **extra: Any):
            return NodeAttributionResult(
                status=status, node_id=node_id, execution_node_id=execution_id,
                fault_type=fault_type, reason=reason, confidence=confidence, **extra,
            )

        if not node:
            return verdict("UNCERTAIN", "NODE_NOT_FOUND", f"node {node_id!r} is not in the workflow graph", 0.3)
        if execution is None:
            return verdict("UNCERTAIN", "NO_EXECUTION", f"node {node_id} did not execute in this run", 0.4)
        status = str(execution.get("status") or "")
        if status == "failed":
            error = execution.get("error") or {}
            message = error.get("message") if isinstance(error, Mapping) else str(error)
            return verdict(
                "NODE_FAULT", "RUNTIME_ERROR",
                f"node {node_id} failed at runtime: {message or 'unknown error'}", 0.95,
                evidence=[{"error": error}],
            )
        if status == "seeded":
            return verdict("SATISFIED", "SEEDED", f"node {node_id} used a seeded output", 0.9)
        output = execution.get("output")
        if not isinstance(output, Mapping):
            return verdict("NODE_FAULT", "MISSING_OUTPUT", f"node {node_id} produced no output payload", 0.9)
        dependencies = execution.get("dependencies") if isinstance(execution.get("dependencies"), Mapping) else {}
        for parent in node.get("dependencies") or []:
            edge = contracts.edge(str(parent), node_id)
            if edge is None:
                continue
            payload = dependencies.get(parent)
            derived = payload.get("derived") if isinstance(payload, Mapping) else {}
            derived = derived if isinstance(derived, Mapping) else {}
            missing = [key for key in edge.required_keys if key not in derived]
            if not missing:
                continue
            parent_contract = contracts.node(str(parent))
            declared = parent_contract is not None and all(key in parent_contract.derived_keys for key in missing)
            trace = ctx.get("trace")
            parent_event = trace.latest_execution(str(parent)) if trace is not None else None
            parent_output = parent_event.get("output") if isinstance(parent_event, Mapping) else None
            parent_derived = parent_output.get("derived") if isinstance(parent_output, Mapping) else {}
            parent_derived = parent_derived if isinstance(parent_derived, Mapping) else {}
            produced = all(key in parent_derived for key in missing)
            if produced or not declared:
                reason = (
                    f"{node_id} did not receive {parent}.derived keys {missing} although {parent} produced them"
                    if produced else
                    f"{node_id} consumes {parent}.derived keys {missing} that {parent} does not declare"
                )
                return verdict(
                    "INTERFACE_FAULT", "MISSING_DEPENDENCY_FIELD", reason, 0.9,
                    missing_requirements=list(missing), target_edge=edge.to_dict(),
                    evidence=[{
                        "dependency": str(parent), "observed": sorted(derived), "produced": sorted(parent_derived),
                    }],
                )
            return verdict(
                "UPSTREAM_FAULT", "UPSTREAM_INPUT_DEFICIT",
                f"{node_id} is missing {parent}.derived keys {missing}", 0.9,
                missing_requirements=list(missing),
                expected_input_hint={"parent": str(parent), "fields": list(missing)},
                evidence=[{"dependency": str(parent), "observed": sorted(derived)}],
            )
        derived = output.get("derived") if isinstance(output.get("derived"), Mapping) else {}
        missing_declared = sorted(set(node.get("derived_keys") or []) - set(derived))
        if missing_declared:
            return verdict(
                "NODE_FAULT", "MISSING_OUTPUT_FIELD",
                f"{node_id} declares derived keys {missing_declared} that its observed output lacks", 0.85,
                evidence=[{"expected": missing_declared, "observed": sorted(derived)}],
            )
        return None

    def contract(self, ctx: Mapping[str, Any]) -> dict[str, Any]:
        schema = {
            "status": "node | upstream | interface | satisfied | uncertain", "fault_type": "str",
            "reason": "str", "confidence": "float", "evidence": "list[any]", "missing_requirements": "list[str]",
            "expected_input_hint": "object|null", "target_edge": "object|null", "alternative_hypotheses": "list[object]",
        }
        defaults = {"incoming_edges": [], "findings": [], "depth": 0}
        context = {
            key: ctx.get(key, defaults.get(key))
            for key in (
                "node", "target", "execution", "actual_input", "actual_output",
                "incoming_edges", "findings", "depth",
            )
        }
        return _contract(ctx, "node_attribution", schema, context, required=("status",))

    def from_submission(self, ctx: Mapping[str, Any], submission: Mapping[str, Any]) -> NodeAttributionResult:
        data = {
            **dict(submission),
            "node_id": ctx.get("node_id", ""),
            "execution_node_id": ctx.get("execution_node_id", ""),
        }
        return NodeAttributionResult.from_dict(data)


class BackwardInference:
    name = "default.schema_backward_inference"

    def infer(self, ctx: Mapping[str, Any]) -> ExpectedInputResult | None:
        result = ctx.get("node_result") or {}
        missing = (
            [str(item) for item in (result.get("missing_requirements") or [])]
            if isinstance(result, Mapping) else []
        )
        hint = result.get("expected_input_hint") if isinstance(result, Mapping) else None
        if not missing and isinstance(hint, Mapping):
            missing = [str(item) for item in (hint.get("fields") or hint.get("required_fields") or [])]
        fields = [field for item in missing if (field := _field_name(item))]
        if not fields:
            return None
        return ExpectedInputResult(
            required_fields=[
                {"field": field, "reason": "required by the downstream attribution finding"} for field in fields
            ],
            input_delta=[{"field": field, "status": "missing"} for field in fields],
            confidence=float((result.get("confidence") if isinstance(result, Mapping) else 0.6) or 0.6),
        )

    def contract(self, ctx: Mapping[str, Any]) -> dict[str, Any]:
        schema = {
            "expected_input": "any", "required_fields": "list[object]", "input_delta": "list[object]",
            "assumptions": "list[str]", "confidence": "float",
        }
        context = {
            key: ctx.get(key)
            for key in ("node", "target", "actual_input", "actual_output", "node_result", "execution")
        }
        return _contract(ctx, "backward_inference", schema, context, required=("required_fields",))

    def from_submission(self, ctx: Mapping[str, Any], submission: Mapping[str, Any]) -> ExpectedInputResult:
        return ExpectedInputResult.from_dict(submission)


class SubgraphSearch:
    name = "default.lineage_priority_search"

    def decompose(self, ctx: Mapping[str, Any]) -> list[AttributionTask] | None:
        scope: GraphScope = ctx["scope"]
        target = _target(ctx["target"])
        trace: RunTrace | None = ctx.get("trace")
        outputs = list(scope.output_execution_nodes)
        if len(outputs) <= 1:
            return []
        depth = int(ctx.get("depth") or 0)
        tasks = []
        for execution_id in outputs:
            node_id = trace.step_id_of(execution_id) if trace is not None else execution_id
            tasks.append(AttributionTask(
                graph_scope=GraphScope(
                    graph_id=scope.graph_id, node_ids=[node_id], output_execution_nodes=[execution_id],
                ),
                local_target=target,
                priority=_match_score(target, ctx["contracts"].node(node_id)),
                rationale=f"output execution {execution_id} matches target {target.target_id}",
                depth=depth, path=[node_id],
            ))
        return sorted(tasks, key=lambda item: -item.priority)

    def contract(self, ctx: Mapping[str, Any]) -> dict[str, Any]:
        schema = {"tasks": [{
            "output_execution_nodes": ["str"], "local_target": "object", "priority": "float", "rationale": "str",
        }]}
        target = ctx["target"]
        context = {
            "scope": ctx["scope"].to_dict(),
            "target": target.to_dict() if hasattr(target, "to_dict") else dict(target or {}),
            "depth": ctx.get("depth", 0),
        }
        return _contract(ctx, "subgraph_search", schema, context, required=("tasks",))

    def from_submission(self, ctx: Mapping[str, Any], submission: Mapping[str, Any]) -> list[AttributionTask]:
        depth = int(ctx.get("depth") or 0)
        items = submission.get("tasks")
        if items is None:
            items = [submission]
        return [
            _parse_task(item, scope=ctx["scope"], target=_target(ctx["target"]), depth=depth)
            for item in items if isinstance(item, Mapping)
        ]


class UpstreamMapping:
    name = "default.schema_lineage_mapping"

    def map_expected_input(self, ctx: Mapping[str, Any]) -> UpstreamMappingResult | None:
        node_id = str(ctx.get("node_id") or "")
        target = ctx.get("target") or {}
        expected = ctx.get("expected_input")
        expected_input = ExpectedInputResult.from_dict(expected) if isinstance(expected, Mapping) else expected
        if expected_input is None:
            return None
        fields = [field for item in expected_input.required_fields if (field := _field_name(item))]
        if not fields and isinstance(expected_input.expected_input, Mapping):
            fields = [str(key) for key in expected_input.expected_input]
        if not fields:
            return None
        contracts: GraphContracts = ctx["contracts"]
        lineage: DataLineage = ctx["lineage"]
        reverse = ctx.get("reverse")
        node_contract = contracts.node(node_id)
        direct = set(node_contract.dependencies) if node_contract is not None else set()
        allowed = direct | (set(reverse.ancestors(node_id)) if reverse is not None else set())
        grouped: dict[tuple[str, str], list[str]] = {}
        unmapped: list[str] = []
        for field in fields:
            producers = [
                producer for producer in lineage.producers_of(field, allowed_nodes=allowed)
                if producer.get("node_id") != node_id
            ]
            chosen = [item for item in producers if item.get("node_id") in direct] or producers
            if not chosen:
                unmapped.append(field)
                continue
            for producer in chosen:
                key = (str(producer.get("node_id")), str(producer.get("execution_node_id")))
                grouped.setdefault(key, [])
                if field not in grouped[key]:
                    grouped[key].append(field)
        depth = int(ctx.get("depth") or 0) + 1
        confidence = float(expected_input.confidence or 0.6)
        requirement_ids = [str(item) for item in (target.get("requirement_ids") or [])]
        tasks = []
        for (producer_node, execution_id), producer_fields in grouped.items():
            scope = [producer_node]
            if reverse is not None:
                scope.extend(name for name in reverse.ancestors(producer_node) if name not in scope)
            tasks.append(AttributionTask(
                graph_scope=GraphScope(node_ids=scope, output_execution_nodes=[execution_id]),
                local_target=LocalTarget(
                    target_id=f"{target.get('target_id') or node_id}:{producer_node}",
                    requirement_ids=requirement_ids,
                    description=f"{producer_node} must provide {producer_fields} to {node_id}",
                    output_constraints=[
                        {"field": field, "reason": f"required by {node_id}"} for field in producer_fields
                    ],
                    confidence=confidence, source="propagated",
                    assumptions=list(expected_input.assumptions),
                ),
                priority=confidence,
                rationale=f"expected input {producer_fields} of {node_id} is produced by {producer_node}",
                depth=depth, path=[producer_node, *[str(item) for item in (ctx.get("path") or [])]],
            ))
        return UpstreamMappingResult(tasks=tasks, unmapped_fields=unmapped)

    def contract(self, ctx: Mapping[str, Any]) -> dict[str, Any]:
        schema = {"tasks": [{
            "output_execution_nodes": ["str"], "local_target": "object", "priority": "float", "rationale": "str",
        }], "unmapped_fields": ["str"]}
        lineage = ctx.get("lineage")
        context = {key: ctx.get(key) for key in ("node", "target", "expected_input")}
        context.update(
            lineage=lineage.to_dict() if isinstance(lineage, DataLineage) else {}, depth=ctx.get("depth", 0),
        )
        return _contract(ctx, "upstream_mapping", schema, context, required=("tasks",))

    def from_submission(self, ctx: Mapping[str, Any], submission: Mapping[str, Any]) -> UpstreamMappingResult:
        result = UpstreamMappingResult.from_dict(submission)
        depth = int(ctx.get("depth") or 0) + 1
        for task in result.tasks:
            if not task.depth:
                task.depth = depth
        return result


@dataclass
class AttributionStrategies:
    feedback_to_target: FeedbackToTarget = field(default_factory=FeedbackToTarget)
    global_localization: GlobalLocalization = field(default_factory=GlobalLocalization)
    node_attribution: NodeAttribution = field(default_factory=NodeAttribution)
    backward_inference: BackwardInference = field(default_factory=BackwardInference)
    subgraph_search: SubgraphSearch = field(default_factory=SubgraphSearch)
    upstream_mapping: UpstreamMapping = field(default_factory=UpstreamMapping)

    def versions(self) -> dict[str, str]:
        return {
            name: getattr(getattr(self, name), "name", type(getattr(self, name)).__name__)
            for name in STAGE_STRATEGY.values()
        }

    def for_stage(self, stage: str) -> Any:
        return getattr(self, STAGE_STRATEGY[stage])


__all__ = [
    "AttributionStrategies",
    "BackwardInference",
    "FeedbackToTarget",
    "GlobalLocalization",
    "NodeAttribution",
    "STAGE_STRATEGY",
    "SubgraphSearch",
    "UpstreamMapping",
]
