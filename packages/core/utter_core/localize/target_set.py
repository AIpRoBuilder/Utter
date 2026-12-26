# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""TargetSet: machine-checkable goals derived from one user feedback record."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from utter_core.localize.local_target import LocalTarget
from utter_core.localize.record import Record
from utter_core.localize.target_requirement import TargetRequirement


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class TargetSet(Record):
    target_id: str
    feedback_id: str = ""
    global_constraints: list[TargetRequirement] = field(default_factory=list)
    output_contract: dict[str, Any] = field(default_factory=dict)
    localizable_requirements: list[LocalTarget] = field(default_factory=list)
    uncertainties: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=_now)

    def targets(self) -> list[LocalTarget]:
        if self.localizable_requirements:
            return list(self.localizable_requirements)
        return [
            LocalTarget(
                target_id=requirement.requirement_id or "target",
                requirement_ids=[requirement.requirement_id] if requirement.requirement_id else [],
                description=requirement.description, confidence=requirement.confidence,
            )
            for requirement in self.global_constraints
        ]

    @classmethod
    def contract(cls, feedback: Any, workflow_meta: Mapping[str, Any], trace: Any = None) -> dict[str, Any]:
        from utter_core.builder.contracts import contract_text

        trace_context = {} if trace is None else {
            "run_id": trace.run_id, "workflow_version": trace.workflow_version,
            "trace_ref": trace.trace_path, "final_output": trace.final_outputs(),
            "nodes": list(trace.nodes.values()),
        }
        return {
            "task_id": f"feedback_targets:{feedback.feedback_id}",
            "stage": "feedback_targets", "feedback_id": feedback.feedback_id,
            "workflow_id": feedback.workflow_id,
            "contract": {
                "version": "feedback-targets-1",
                "instructions": contract_text("feedback_targets"),
                "schema": {
                    "global_constraints": [{
                        "requirement_id": "str", "description": "str", "severity": "str",
                        "confidence": "float", "validator": "str", "original_text": "str",
                    }],
                    "output_contract": "object",
                    "localizable_requirements": [{
                        "target_id": "str", "requirement_ids": ["str"], "description": "str",
                        "expected_output": "any", "output_constraints": ["any"],
                        "required_capabilities": ["str"], "confidence": "float", "assumptions": ["str"],
                    }],
                    "uncertainties": ["str"],
                },
            },
            "context": {
                "feedback": feedback.to_dict(), "workflow": dict(workflow_meta),
                "execution_trace": trace_context,
            },
            "submit": {"slots": [
                {"name": "global_constraints", "required": True},
                {"name": "output_contract", "required": False},
                {"name": "localizable_requirements", "required": False},
                {"name": "uncertainties", "required": False},
            ]},
        }

    @classmethod
    def from_submission(cls, target_id: str, feedback_id: str, submission: Mapping[str, Any]) -> "TargetSet":
        constraints = TargetRequirement.from_list(submission.get("global_constraints"))
        for index, requirement in enumerate(constraints, 1):
            requirement.requirement_id = requirement.requirement_id or f"R{index}"
        localizable = [
            item if isinstance(item, LocalTarget) else LocalTarget.from_dict(item)
            for item in (submission.get("localizable_requirements") or [])
            if isinstance(item, (Mapping, LocalTarget))
        ]
        for index, local_target in enumerate(localizable, 1):
            local_target.target_id = local_target.target_id or (
                local_target.requirement_ids[0] if local_target.requirement_ids else f"T{index}"
            )
        if not localizable and constraints:
            localizable = [
                LocalTarget(
                    target_id=requirement.requirement_id, requirement_ids=[requirement.requirement_id],
                    description=requirement.description, confidence=requirement.confidence,
                )
                for requirement in constraints
            ]
        return cls(
            target_id=target_id, feedback_id=feedback_id, global_constraints=constraints,
            output_contract=dict(submission.get("output_contract") or {}),
            localizable_requirements=localizable,
            uncertainties=[str(item) for item in (submission.get("uncertainties") or [])],
        )


__all__ = ["TargetSet"]
