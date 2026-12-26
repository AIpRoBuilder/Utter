# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""EvalSuite: versioned criteria and cases evaluated inside one frozen epoch."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from utter_core.evaluate.criterion import Criterion
from utter_core.evaluate.eval_case import EvalCase
from utter_core.localize.record import Record

EVALUATOR_VERSION = "agent-1"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class EvalSuite(Record):
    suite_id: str
    workflow_id: str
    version: int = 1
    criteria: list[Criterion] = field(default_factory=list)
    cases: list[EvalCase] = field(default_factory=list)
    description: str = ""
    aggregation_policy: dict[str, Any] = field(default_factory=lambda: {"min_gain": 0.0})
    created_at: str = field(default_factory=_now)

    def epoch(self, evaluator: str = EVALUATOR_VERSION) -> dict[str, Any]:
        return {
            "suite_id": self.suite_id,
            "suite_version": self.version,
            "evaluator": evaluator,
            "aggregation_policy": dict(self.aggregation_policy),
        }

    def to_dict(self) -> dict[str, Any]:
        return {"schema_version": 1, **super().to_dict()}


__all__ = ["EVALUATOR_VERSION", "EvalSuite"]
