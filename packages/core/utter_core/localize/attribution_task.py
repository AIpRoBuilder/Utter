# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""AttributionTask: one scoped goal for node/subgraph attribution."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from utter_core.localize.graph_scope import GraphScope
from utter_core.localize.local_target import LocalTarget
from utter_core.localize.record import Record


@dataclass
class AttributionTask(Record):
    graph_scope: GraphScope = field(default_factory=GraphScope)
    local_target: LocalTarget = field(default_factory=LocalTarget)
    priority: float = 0.0
    rationale: str = ""
    depth: int = 0
    path: list[str] = field(default_factory=list)

    @property
    def output_execution_nodes(self) -> list[str]:
        return list(self.graph_scope.output_execution_nodes)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "output_execution_nodes": self.output_execution_nodes}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AttributionTask":
        task = super().from_dict(data)
        outputs = data.get("output_execution_nodes")
        if outputs and not task.graph_scope.output_execution_nodes:
            task.graph_scope.output_execution_nodes = [str(item) for item in outputs]
        return task


__all__ = ["AttributionTask"]
