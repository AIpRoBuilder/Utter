# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""DataLineage: maps output field keys to the node executions that produce them."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from utter_core.observe.graph_contracts import GraphContracts
    from utter_core.observe.trace import RunTrace


class DataLineage:
    def __init__(self, contracts: "GraphContracts", trace: "RunTrace | None" = None) -> None:
        self.contracts = contracts
        self.trace = trace
        self.node_fields: dict[str, list[str]] = {}
        self.producers: dict[str, list[dict[str, Any]]] = {}
        self._build()

    def _execution_id(self, name: str) -> str:
        return self.trace.execution_id_for(name) if self.trace is not None else name

    def _build(self) -> None:
        for name, contract in self.contracts.nodes.items():
            event = self.trace.latest_execution(name) if self.trace is not None else None
            keys = set(contract.derived_keys) | set(contract.card_keys)
            output = event.get("output") if isinstance(event, Mapping) else None
            if isinstance(output, Mapping):
                for part in ("derived", "card"):
                    if isinstance(output.get(part), Mapping):
                        keys.update(str(key) for key in output[part])
            self.node_fields[name] = sorted(keys)
            for key in keys:
                self.producers.setdefault(key, []).append({
                    "node_id": name, "execution_node_id": self._execution_id(name), "field": key,
                })
        for edge in self.contracts.edges:
            for key in edge.required_keys:
                entries = self.producers.setdefault(key, [])
                if not any(entry["node_id"] == edge.parent for entry in entries):
                    entries.append({
                        "node_id": edge.parent, "execution_node_id": self._execution_id(edge.parent), "field": key,
                    })

    def fields_of(self, node_id: str) -> list[str]:
        return list(self.node_fields.get(node_id, []))

    def producers_of(
        self,
        field: str,
        *,
        allowed_nodes: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        entries = self.producers.get(str(field), [])
        if allowed_nodes is not None:
            entries = [entry for entry in entries if entry.get("node_id") in allowed_nodes]
        return [dict(entry) for entry in entries]

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_fields": {node: list(fields) for node, fields in self.node_fields.items()},
            "producers": {key: [dict(item) for item in entries] for key, entries in self.producers.items()},
        }


__all__ = ["DataLineage"]
