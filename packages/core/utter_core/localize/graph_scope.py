# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""GraphScope: the subgraph currently examined by backward attribution."""

from __future__ import annotations

from dataclasses import dataclass, field

from utter_core.localize.record import Record


@dataclass
class GraphScope(Record):
    graph_id: str = ""
    node_ids: list[str] = field(default_factory=list)
    output_execution_nodes: list[str] = field(default_factory=list)


__all__ = ["GraphScope"]
