# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""AttributionBudget: resource bounds for one backward attribution session."""

from __future__ import annotations

from dataclasses import dataclass

from utter_core.localize.record import Record


@dataclass
class AttributionBudget(Record):
    max_depth: int = 12
    max_search_tasks: int = 24
    max_llm_calls: int = 40
    max_wall_time: float = 300.0
    min_confidence: float = 0.65
    max_revisits: int = 2


__all__ = ["AttributionBudget"]
