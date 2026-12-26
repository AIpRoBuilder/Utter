# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""NodeContract: static input/output/state contract of one workflow node."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from utter_core.tools.file_tools import compile_node_file_and_get_derived_keys

_NODE_KINDS = ("WorkflowStepNode", "WorkflowFileNode")


@dataclass
class NodeContract:
    step_id: str
    node_id: str | None = None
    version: int = 0
    contract_version: str = ""
    kind: str = "WorkflowStepNode"
    dependencies: list[str] = field(default_factory=list)
    inputs_format: dict[str, str] = field(default_factory=dict)
    input_required: bool = False
    derived_keys: list[str] = field(default_factory=list)
    card_keys: list[str] = field(default_factory=list)
    state_reads: list[str] = field(default_factory=list)
    state_writes: list[str] = field(default_factory=list)
    dependency_reads: dict[str, list[str]] = field(default_factory=dict)
    action: dict[str, Any] | None = None
    title: str = ""
    prompt: str = ""
    source_digest: str = ""
    source_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_node(
        cls,
        name: str,
        raw: Mapping[str, Any],
        record: Mapping[str, Any] | None = None,
        source_path: Path | None = None,
    ) -> "NodeContract":
        source = cls._source_info(source_path) if source_path is not None else {}
        raw_inputs = raw.get("inputs_format")
        inputs_format = (
            {str(key): str(value) for key, value in raw_inputs.items()}
            if isinstance(raw_inputs, Mapping) else {}
        )
        depends = raw.get("depends")
        dependencies = [str(dep) for dep in depends] if isinstance(depends, list) else []
        kind = str(source.get("kind") or raw.get("meta_node_kind") or "WorkflowStepNode")
        input_required = source.get("input_required")
        if input_required is None:
            input_required = kind == "WorkflowFileNode" or bool(inputs_format)
        record = record or {}
        return cls(
            step_id=name,
            node_id=record.get("node_id"),
            version=int(record.get("version") or 0),
            contract_version=str(record.get("contract_version") or ""),
            kind=kind,
            dependencies=dependencies,
            inputs_format=inputs_format,
            input_required=bool(input_required),
            derived_keys=list(source.get("derived_keys") or []),
            card_keys=list(source.get("card_keys") or []),
            state_reads=list(source.get("state_reads") or []),
            state_writes=list(source.get("state_writes") or []),
            dependency_reads={str(key): list(value) for key, value in (source.get("dependency_reads") or {}).items()},
            action=source.get("action"),
            title=str(source.get("title") or ""),
            prompt=str(source.get("prompt") or ""),
            source_digest=str(record.get("source_digest") or (record.get("digests") or {}).get("source") or ""),
            source_path=str(source_path) if source_path is not None else "",
        )

    @classmethod
    def _source_info(cls, source_path: Path) -> dict[str, Any]:
        if not source_path.is_file():
            return {}
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        node_class = cls._find_node_class(tree, source_path.stem)
        if node_class is None:
            return {}
        reads, writes, _deleted = cls._session_access(node_class)
        bases = {cls._base_name(base) for base in node_class.bases}
        kind = next((base for base in _NODE_KINDS if base in bases), "")
        action = cls._constant(node_class, "ACTION")
        dependencies = cls._constant(node_class, "DEPENDENCIES")
        input_required = cls._constant(node_class, "INPUT_REQUIRED")
        return {
            "derived_keys": compile_node_file_and_get_derived_keys(str(source_path)),
            "card_keys": cls._card_keys(node_class),
            "state_reads": reads,
            "state_writes": writes,
            "dependency_reads": cls._dependency_reads(node_class),
            "title": str(cls._constant(node_class, "TITLE") or ""),
            "prompt": str(cls._constant(node_class, "PROMPT") or ""),
            "input_required": input_required if isinstance(input_required, bool) else None,
            "kind": kind,
            "dependencies": list(dependencies) if isinstance(dependencies, list) else [],
            "action": action if isinstance(action, dict) else None,
        }

    @staticmethod
    def _literal(node: ast.AST | None) -> Any:
        if node is None:
            return None
        try:
            return ast.literal_eval(node)
        except (ValueError, SyntaxError):
            return None

    @classmethod
    def _constant(cls, node_class: ast.ClassDef, name: str) -> Any:
        for stmt in node_class.body:
            if isinstance(stmt, ast.Assign):
                if any(isinstance(target, ast.Name) and target.id == name for target in stmt.targets):
                    return cls._literal(stmt.value)
            elif isinstance(stmt, ast.AnnAssign):
                if isinstance(stmt.target, ast.Name) and stmt.target.id == name:
                    return cls._literal(stmt.value)
        return None

    @staticmethod
    def _base_name(expr: ast.AST) -> str | None:
        if isinstance(expr, ast.Name):
            return expr.id
        if isinstance(expr, ast.Attribute):
            return expr.attr
        return None

    @classmethod
    def _find_node_class(cls, tree: ast.Module, name: str) -> ast.ClassDef | None:
        classes = [stmt for stmt in tree.body if isinstance(stmt, ast.ClassDef)]
        for node_class in classes:
            if node_class.name == name:
                return node_class
        for node_class in classes:
            bases = {cls._base_name(base) for base in node_class.bases}
            if bases & set(_NODE_KINDS):
                return node_class
        return classes[0] if classes else None

    @staticmethod
    def _session_access(node_class: ast.ClassDef) -> tuple[list[str], list[str], list[str]]:
        reads: set[str] = set()
        writes: set[str] = set()
        deleted: set[str] = set()
        for node in ast.walk(node_class):
            if (
                isinstance(node, ast.Subscript)
                and isinstance(node.value, ast.Name)
                and node.value.id == "session_state"
            ):
                key = node.slice
                if not (isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value.strip()):
                    continue
                if isinstance(node.ctx, ast.Store):
                    writes.add(key.value)
                elif isinstance(node.ctx, ast.Del):
                    deleted.add(key.value)
                else:
                    reads.add(key.value)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                owner = node.func.value
                if not (isinstance(owner, ast.Name) and owner.id == "session_state"):
                    continue
                if node.func.attr in {"get", "pop", "setdefault"} and node.args:
                    first = node.args[0]
                    if isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value.strip():
                        reads.add(first.value)
                        if node.func.attr == "setdefault":
                            writes.add(first.value)
                        elif node.func.attr == "pop":
                            deleted.add(first.value)
                elif node.func.attr == "update":
                    if node.args and isinstance(node.args[0], ast.Dict):
                        for key_node in node.args[0].keys:
                            if isinstance(key_node, ast.Constant) and isinstance(key_node.value, str):
                                writes.add(key_node.value)
                    writes.update(keyword.arg for keyword in node.keywords if keyword.arg)
        return sorted(reads), sorted(writes), sorted(deleted)

    @staticmethod
    def _dependency_parent(expr: ast.AST | None) -> str | None:
        if isinstance(expr, ast.Subscript):
            if isinstance(expr.value, ast.Name) and expr.value.id == "dependency_results":
                key = expr.slice
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    return key.value
        elif isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute):
            if (
                expr.func.attr == "get"
                and isinstance(expr.func.value, ast.Name)
                and expr.func.value.id == "dependency_results"
                and expr.args
                and isinstance(expr.args[0], ast.Constant)
                and isinstance(expr.args[0].value, str)
            ):
                return expr.args[0].value
        return None

    @classmethod
    def _dependency_reads(cls, node_class: ast.ClassDef) -> dict[str, list[str]]:
        aliases: dict[str, str] = {}
        for node in ast.walk(node_class):
            if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                continue
            parent = cls._dependency_parent(node.value)
            if parent is None:
                continue
            targets = [node.target] if isinstance(node, ast.AnnAssign) else list(node.targets)
            for target in targets:
                if isinstance(target, ast.Name):
                    aliases[target.id] = parent

        def parent_of(expr: ast.AST) -> str | None:
            direct = cls._dependency_parent(expr)
            if direct is not None:
                return direct
            return aliases.get(expr.id) if isinstance(expr, ast.Name) else None

        reads: dict[str, set[str]] = {}
        for node in ast.walk(node_class):
            if isinstance(node, ast.Subscript):
                owner = node.value
                if isinstance(owner, ast.Attribute) and owner.attr == "derived":
                    parent = parent_of(owner.value)
                    key = node.slice
                    if parent and isinstance(key, ast.Constant) and isinstance(key.value, str):
                        reads.setdefault(parent, set()).add(key.value)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                owner = node.func.value
                if node.func.attr == "get" and isinstance(owner, ast.Attribute) and owner.attr == "derived":
                    parent = parent_of(owner.value)
                    if parent and node.args:
                        first = node.args[0]
                        if isinstance(first, ast.Constant) and isinstance(first.value, str):
                            reads.setdefault(parent, set()).add(first.value)
        return {parent: sorted(keys) for parent, keys in sorted(reads.items())}

    @staticmethod
    def _card_keys(node_class: ast.ClassDef) -> list[str]:
        bindings: dict[str, set[str]] = {}
        keys: set[str] = set()

        def dict_keys(expr: ast.AST | None) -> set[str]:
            if isinstance(expr, ast.Dict):
                return {key.value for key in expr.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)}
            if isinstance(expr, ast.Name):
                return set(bindings.get(expr.id, set()))
            return set()

        for node in ast.walk(node_class):
            if isinstance(node, ast.Assign):
                found = dict_keys(node.value)
                for target in node.targets:
                    if isinstance(target, ast.Name) and found:
                        bindings[target.id] = found
                if isinstance(node.value, ast.Dict):
                    keys.update(found)
            elif isinstance(node, ast.Return) and isinstance(node.value, ast.Call):
                call = node.value
                is_output = (
                    (isinstance(call.func, ast.Name) and call.func.id == "StepRunOutput")
                    or (isinstance(call.func, ast.Attribute) and call.func.attr == "StepRunOutput")
                )
                if is_output:
                    for keyword in call.keywords:
                        if keyword.arg == "card":
                            keys.update(dict_keys(keyword.value))
        return sorted(keys)


__all__ = ["NodeContract"]
