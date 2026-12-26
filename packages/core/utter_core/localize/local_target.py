# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""LocalTarget: the goal handed to one attribution task."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from utter_core.localize.record import Record


@dataclass
class LocalTarget(Record):
    target_id: str = ""
    requirement_ids: list[str] = field(default_factory=list)
    description: str = ""
    expected_output: Any = None
    output_constraints: list[Any] = field(default_factory=list)
    required_capabilities: list[str] = field(default_factory=list)
    confidence: float = 0.8
    source: str = "user_feedback"
    assumptions: list[str] = field(default_factory=list)

    def conflicts_with(self, other: "LocalTarget") -> bool:
        return (
            self.expected_output is not None
            and other.expected_output is not None
            and self.expected_output != other.expected_output
        )


__all__ = ["LocalTarget"]
