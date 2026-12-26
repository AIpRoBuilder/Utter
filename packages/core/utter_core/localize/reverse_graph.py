# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""ReverseGraph: parent-first graph views for backward attribution."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any


class ReverseGraph:
    def __init__(self, graph: Mapping[str, Any]) -> None:
        nodes = [
            node for node in graph.get("nodes", [])
            if isinstance(node, Mapping) and node.get("name") and node.get("enable", True) is not False
        ]
        names = {str(node["name"]) for node in nodes}
        self.parent_map: dict[str, list[str]] = {
            str(node["name"]): [str(dep) for dep in (node.get("depends") or []) if str(dep) in names]
            for node in nodes
        }
        self.children_map: dict[str, list[str]] = {name: [] for name in self.parent_map}
        for name, parents in self.parent_map.items():
            for parent in parents:
                self.children_map[parent].append(name)

    def topological(self) -> list[str]:
        order: list[str] = []
        placed: set[str] = set()
        while len(order) < len(self.parent_map):
            ready = [
                name for name, deps in self.parent_map.items()
                if name not in placed and all(dep in placed for dep in deps)
            ]
            if not ready:
                raise ValueError("graph contains a cycle")
            order.extend(ready)
            placed.update(ready)
        return order

    def ancestors(self, name: str) -> list[str]:
        seen: set[str] = set()
        stack = list(self.parent_map.get(name, []))
        while stack:
            current = stack.pop()
            if current in seen or current not in self.parent_map:
                continue
            seen.add(current)
            stack.extend(self.parent_map[current])
        return [node for node in self.parent_map if node in seen]

    def descendants(self, roots: str | Sequence[str]) -> list[str]:
        seeds = [roots] if isinstance(roots, str) else list(roots)
        seen: set[str] = set()
        queue: deque[str] = deque(seeds)
        while queue:
            current = queue.popleft()
            for child in self.children_map.get(current, []):
                if child not in seen and child not in seeds:
                    seen.add(child)
                    queue.append(child)
        return [name for name in self.parent_map if name in seen]


__all__ = ["ReverseGraph"]
