# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""EvaluationRequest: the context handed to an Evaluator or an evaluation contract."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from utter_core.evaluate.criterion import Criterion
from utter_core.localize.record import Record


@dataclass
class EvaluationRequest(Record):
    evaluation_id: str
    workflow_id: str
    workflow_version: int = 0
    run_id: str = ""
    feedback: str = ""
    criteria: list[Criterion] = field(default_factory=list)
    current: Any = None
    expected: Any = None
    baseline: Any = None
    epoch: dict[str, Any] = field(default_factory=dict)
    candidate_id: str | None = None


__all__ = ["EvaluationRequest"]
