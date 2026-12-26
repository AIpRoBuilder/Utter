# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""Finding: one attributed node, edge or structure diagnosis result."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from utter_core.localize.record import Record


@dataclass
class Finding(Record):
    scope: str = "node"
    target_node: str = ""
    execution_node_id: str = ""
    fault_type: str = ""
    reason: str = ""
    actual_output_summary: Any = None
    expected_output: Any = None
    confidence: float = 0.0
    evidence: list[Any] = field(default_factory=list)
    requirement_ids: list[str] = field(default_factory=list)
    target_edge: dict[str, Any] | None = None
    reverse_path: list[str] = field(default_factory=list)
    alternative_hypotheses: list[dict[str, Any]] = field(default_factory=list)


__all__ = ["Finding"]
