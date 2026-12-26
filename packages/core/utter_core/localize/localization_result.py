# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""LocalizationResult: candidate output executions for backward attribution."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from utter_core.localize.record import Record


@dataclass
class LocalizationResult(Record):
    target_id: str = ""
    candidate_output_instances: list[str] = field(default_factory=list)
    requirement_ids: list[str] = field(default_factory=list)
    candidate_scores: list[dict[str, Any]] = field(default_factory=list)
    unmapped_requirements: list[str] = field(default_factory=list)

    @classmethod
    def contract(cls, target_set: Any, workflow_meta: Mapping[str, Any], trace: Any) -> dict[str, Any]:
        from utter_core.builder.contracts import contract_text

        trace_context = {} if trace is None else {
            "run_id": trace.run_id, "workflow_version": trace.workflow_version,
            "trace_ref": trace.trace_path, "nodes": list(trace.nodes.values()), "edges": list(trace.edges),
        }
        return {
            "task_id": f"global_localization:{target_set.target_id}",
            "stage": "global_localization",
            "target_id": target_set.target_id,
            "contract": {
                "version": "global-localization-1",
                "instructions": contract_text("global_localization"),
                "schema": {
                    "candidate_output_instances": ["execution_node_id"],
                    "requirement_ids": ["str"],
                    "candidate_scores": [{
                        "execution_node_id": "str", "requirement_ids": ["str"], "score": "float", "reason": "str",
                    }],
                    "unmapped_requirements": ["str"],
                },
            },
            "context": {
                "target_set": target_set.to_dict(), "workflow": dict(workflow_meta),
                "execution_trace": trace_context,
            },
            "submit": {"slots": [
                {"name": "candidate_output_instances", "required": True},
                {"name": "candidate_scores", "required": False},
                {"name": "unmapped_requirements", "required": False},
            ]},
        }

    @classmethod
    def from_submission(cls, target_id: str, submission: Mapping[str, Any]) -> "LocalizationResult":
        scores = [dict(item) for item in (submission.get("candidate_scores") or []) if isinstance(item, Mapping)]
        instances = submission.get("candidate_output_instances")
        if instances is None:
            instances = [score.get("execution_node_id") for score in scores if score.get("execution_node_id")]
        requirements = submission.get("requirement_ids")
        if requirements is None:
            requirements = sorted({str(req) for score in scores for req in (score.get("requirement_ids") or [])})
        return cls(
            target_id=target_id,
            candidate_output_instances=[str(item) for item in (instances or []) if item],
            requirement_ids=[str(item) for item in (requirements or [])],
            candidate_scores=scores,
            unmapped_requirements=[str(item) for item in (submission.get("unmapped_requirements") or [])],
        )


__all__ = ["LocalizationResult"]
