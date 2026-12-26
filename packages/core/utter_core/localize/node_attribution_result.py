# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""NodeAttributionResult: verdict of attributing one node execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from utter_core.localize.record import Record

ATTRIBUTION_STATUSES = frozenset({
    "NODE_FAULT", "UPSTREAM_FAULT", "INTERFACE_FAULT", "SATISFIED", "UNCERTAIN",
})


@dataclass
class NodeAttributionResult(Record):
    status: str
    node_id: str = ""
    execution_node_id: str = ""
    fault_type: str = ""
    reason: str = ""
    evidence: list[Any] = field(default_factory=list)
    missing_requirements: list[str] = field(default_factory=list)
    expected_input_hint: dict[str, Any] | None = None
    target_edge: dict[str, Any] | None = None
    confidence: float = 0.0
    alternative_hypotheses: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data):
        result = super().from_dict(data)
        if result.status not in ATTRIBUTION_STATUSES:
            raise ValueError(f"status must be one of {sorted(ATTRIBUTION_STATUSES)}")
        return result


__all__ = ["ATTRIBUTION_STATUSES", "NodeAttributionResult"]
