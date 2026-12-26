# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""GraphContracts: node/edge/structure contracts and workflow metadata."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from utter_core.observe.edge_contract import EdgeContract
from utter_core.observe.node_contract import NodeContract
from utter_core.observe.structure_contract import GraphStructureContract

if TYPE_CHECKING:
    from utter_core.builder.store import WorkflowStore


@dataclass
class GraphContracts:
    workflow_id: str
    workflow_version: int
    nodes: dict[str, NodeContract] = field(default_factory=dict)
    edges: list[EdgeContract] = field(default_factory=list)
    structure: GraphStructureContract = field(default_factory=GraphStructureContract)

    @classmethod
    def build(
        cls,
        store: "WorkflowStore",
        *,
        workflow_version: int | None = None,
        graph: Mapping[str, Any] | None = None,
    ) -> "GraphContracts":
        raw_graph, version, records = cls._resolve(store, workflow_version, graph)
        raw_nodes = {
            str(node["name"]): dict(node)
            for node in raw_graph.get("nodes", [])
            if isinstance(node, Mapping) and node.get("name") and node.get("enable", True) is not False
        }
        nodes: dict[str, NodeContract] = {}
        for name, raw in raw_nodes.items():
            record = records.get(name)
            source_path = store.artifacts_of(record).get("source") if record is not None else None
            nodes[name] = NodeContract.from_node(name, raw, record, source_path)
        edges: list[EdgeContract] = []
        for child in nodes.values():
            for parent_name in child.dependencies:
                parent = nodes.get(parent_name)
                if parent is not None:
                    edges.append(EdgeContract.between(parent, child))
        return cls(
            workflow_id=store.workflow_id,
            workflow_version=version,
            nodes=nodes,
            edges=edges,
            structure=GraphStructureContract.from_nodes(nodes, edges),
        )

    @staticmethod
    def _resolve(
        store: "WorkflowStore",
        workflow_version: int | None,
        graph: Mapping[str, Any] | None,
    ) -> tuple[Mapping[str, Any], int, dict[str, Mapping[str, Any]]]:
        if graph is not None:
            return graph, int(workflow_version or 0), {}
        if workflow_version is not None:
            snapshot = store.workflow_snapshot(int(workflow_version))
            if snapshot is not None:
                graph_path, _ = store.workflow_paths(snapshot)
                if graph_path.is_file():
                    return (
                        json.loads(graph_path.read_text(encoding="utf-8")),
                        int(snapshot["version"]),
                        dict(snapshot.get("nodes") or {}),
                    )
        current = store.read_graph()
        if current is None:
            raise FileNotFoundError(f"workflow {store.workflow_id} has no workflow.json")
        snapshot = store.latest_workflow()
        version = int(snapshot["version"]) if snapshot else 0
        records = {
            name: record
            for name in store.enabled_nodes()
            for record in [store.latest_node(name)]
            if record is not None
        }
        return current, version, records

    def node(self, name: str) -> NodeContract | None:
        return self.nodes.get(name)

    def edge(self, parent: str, child: str) -> EdgeContract | None:
        return next((edge for edge in self.edges if edge.parent == parent and edge.child == child), None)

    def as_graph(self) -> dict[str, Any]:
        return {"nodes": [
            {"name": name, "depends": list(contract.dependencies)} for name, contract in self.nodes.items()
        ]}

    def workflow_meta(self) -> dict[str, Any]:
        nodes = []
        for contract in self.nodes.values():
            node = contract.to_dict()
            node["input_schema"] = {
                "fields": dict(contract.inputs_format), "input_required": contract.input_required,
            }
            node["output_schema"] = {
                "derived": list(contract.derived_keys), "card": list(contract.card_keys),
            }
            nodes.append(node)
        return {
            "workflow_id": self.workflow_id, "workflow_version": self.workflow_version,
            "nodes": nodes, "edges": [edge.to_dict() for edge in self.edges],
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "workflow_version": self.workflow_version,
            "nodes": {name: contract.to_dict() for name, contract in self.nodes.items()},
            "edges": [edge.to_dict() for edge in self.edges],
            "structure": self.structure.to_dict(),
        }


__all__ = ["GraphContracts"]
