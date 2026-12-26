# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""GraphStructureContract: root and leaf topology of the workflow graph."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from utter_core.observe.edge_contract import EdgeContract
from utter_core.observe.node_contract import NodeContract


@dataclass
class GraphStructureContract:
    roots: list[str] = field(default_factory=list)
    leaves: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_nodes(
        cls,
        nodes: Mapping[str, NodeContract],
        edges: Sequence[EdgeContract],
    ) -> "GraphStructureContract":
        parents = {edge.parent for edge in edges}
        return cls(
            roots=[name for name, contract in nodes.items() if not contract.dependencies],
            leaves=[name for name in nodes if name not in parents],
        )


__all__ = ["GraphStructureContract"]
