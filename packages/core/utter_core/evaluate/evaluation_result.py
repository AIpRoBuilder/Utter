# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""EvaluationResult: one criterion score produced by an evaluator."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from utter_core.localize.record import Record


@dataclass
class EvaluationResult(Record):
    eval_id: str
    criterion_id: str
    score: float = 0.0
    passed: bool = False
    evidence: Any = None
    evaluator: str = "agent"

    @classmethod
    def collect(cls, eval_id: str, items: Any, *, evaluator: str = "agent") -> list["EvaluationResult"]:
        if isinstance(items, Mapping):
            items = items.get("results") or []
        return [
            cls(
                eval_id=eval_id,
                criterion_id=str(item.get("criterion_id") or ""),
                score=float(item.get("score", 0.0)),
                passed=bool(item.get("pass", item.get("passed", False))),
                evidence=item.get("evidence"),
                evaluator=str(item.get("evaluator") or evaluator),
            )
            for item in (items or [])
            if isinstance(item, Mapping)
        ]


__all__ = ["EvaluationResult"]
