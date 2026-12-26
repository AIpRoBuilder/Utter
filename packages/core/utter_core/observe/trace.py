# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""Run traces: content-addressed blobs, the TraceRecorder sink and the RunTrace view."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any

from utter_core.tools.artifact_tools import write_json_atomic

SCHEMA_VERSION = 1
DEFAULT_BLOB_THRESHOLD = 64 * 1024
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_id(value: str, fallback: str = "run") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "").strip()).strip("._")[:96]
    return cleaned if _SAFE_ID.match(cleaned) else fallback


class BlobStore:
    """Content-addressed binary storage under ``runs/<run_id>/blobs/``."""

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self.directory = Path(directory)
        self._lock = RLock()

    def put(self, raw: bytes) -> dict[str, Any]:
        digest = hashlib.sha256(raw).hexdigest()
        path = self.directory / digest
        with self._lock:
            if not path.is_file():
                self.directory.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
        return {"sha256": digest, "size": len(raw)}

    def read(self, digest: str) -> bytes:
        return (self.directory / digest).read_bytes()


class TraceRecorder:
    """Thread-safe TraceSink writing ``runs/<run_id>/trace.jsonl`` and blobs."""

    @staticmethod
    def _live_values(event: Any) -> list[Any]:
        values = [getattr(event, "input", None)]
        output = getattr(event, "output", None)
        if output is not None:
            values += [getattr(output, "card", None), getattr(output, "derived", None)]
        for value in (getattr(event, "dependencies", None) or {}).values():
            values += [getattr(value, "card", None), getattr(value, "derived", None)]
        return values

    @staticmethod
    def _store_blobs(
        value: Any,
        blobs: BlobStore,
        *,
        depth: int = 0,
        seen: frozenset[int] = frozenset(),
    ) -> None:
        if isinstance(value, (bytes, bytearray, memoryview)):
            blobs.put(bytes(value))
            return
        if depth >= 32 or value is None or isinstance(value, (str, int, float, bool)):
            return
        marker = id(value)
        if marker in seen:
            return
        seen |= {marker}
        if isinstance(value, Mapping):
            for item in value.values():
                TraceRecorder._store_blobs(item, blobs, depth=depth + 1, seen=seen)
        elif isinstance(value, (list, tuple, set, frozenset)):
            for item in value:
                TraceRecorder._store_blobs(item, blobs, depth=depth + 1, seen=seen)

    @staticmethod
    def _externalize(value: Any, blobs: BlobStore, threshold: int, *, depth: int = 0) -> Any:
        if isinstance(value, str):
            raw = value.encode("utf-8")
            return {"$text": blobs.put(raw)} if len(raw) > threshold else value
        if depth >= 48:
            return value
        if isinstance(value, Mapping):
            return {
                str(key): TraceRecorder._externalize(item, blobs, threshold, depth=depth + 1)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [TraceRecorder._externalize(item, blobs, threshold, depth=depth + 1) for item in value]
        return value

    def __init__(
        self,
        workflow_root: str | os.PathLike[str],
        *,
        workflow_id: str = "",
        workflow_version: int | None = None,
        plan_digest: str = "",
        node_metadata: Mapping[str, Mapping[str, Any]] | None = None,
        blob_threshold: int = DEFAULT_BLOB_THRESHOLD,
    ) -> None:
        self.workflow_root = Path(workflow_root).expanduser().resolve()
        self.runs_dir = self.workflow_root / "runs"
        self.blob_threshold = int(blob_threshold)
        self._lock = RLock()
        meta = self._manifest_meta()
        self.workflow_id = str(workflow_id or meta.get("workflow_id") or "")
        self.workflow_version = int(
            workflow_version if workflow_version is not None else meta.get("workflow_version") or 0
        )
        self.plan_digest = str(plan_digest or meta.get("plan_digest") or "")
        self.node_metadata = {
            str(name): dict(value) for name, value in (node_metadata or meta.get("node_metadata") or {}).items()
        }
        self._written: set[str] = set()

    def _manifest_meta(self) -> dict[str, Any]:
        path = self.workflow_root / "manifest.json"
        if not path.is_file():
            return {}
        manifest = json.loads(path.read_text(encoding="utf-8"))
        result: dict[str, Any] = {
            "workflow_id": manifest.get("workflow_id") or "",
            "workflow_version": manifest.get("workflow_version") or 0,
        }
        workflows = manifest.get("workflows") or []
        if workflows:
            latest = workflows[-1]
            result["workflow_version"] = latest.get("version", result["workflow_version"])
            result["plan_digest"] = latest.get("plan_digest") or ""
            result["node_metadata"] = {
                str(name): {
                    "node_id": record.get("node_id"),
                    "version": record.get("version"),
                    "source_digest": record.get("source_digest") or (record.get("digests") or {}).get("source"),
                    "contract_version": record.get("contract_version"),
                }
                for name, record in (latest.get("nodes") or {}).items()
            }
        return result

    def record_step(self, event: Any) -> None:
        payload = dict(event.to_dict() if callable(getattr(event, "to_dict", None)) else event)
        run_id = str(payload.get("request_id") or payload.get("run_id") or "run")
        run_dir = self.runs_dir / _safe_id(run_id)
        blobs = BlobStore(run_dir / "blobs")
        for value in self._live_values(event):
            self._store_blobs(value, blobs)
        payload = self._externalize(payload, blobs, self.blob_threshold)
        step_id = str(payload.get("step_id") or "")
        payload.update({
            "run_id": run_id,
            "trace_id": str(payload.get("trace_id") or run_id),
            "workflow_id": self.workflow_id or str(payload.get("workflow_id") or ""),
            "workflow_version": self.workflow_version,
            "plan_digest": self.plan_digest,
            "node": dict(self.node_metadata.get(step_id) or {}),
        })
        with self._lock:
            run_dir.mkdir(parents=True, exist_ok=True)
            with (run_dir / "trace.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str) + "\n")
            if _safe_id(run_id) not in self._written:
                self._written.add(_safe_id(run_id))
                write_json_atomic(run_dir / "trace.json", {
                    "schema_version": SCHEMA_VERSION,
                    "run_id": run_id,
                    "trace_id": payload["trace_id"],
                    "workflow_id": payload["workflow_id"],
                    "workflow_version": self.workflow_version,
                    "plan_digest": self.plan_digest,
                    "node_metadata": self.node_metadata,
                    "updated_at": _utc_iso(),
                })


class RunTrace:
    """Normalized view of one recorded run: latest node events, executions, edges and blobs."""

    def __init__(
        self,
        *,
        run_id: str,
        trace_id: str = "",
        workflow_id: str = "",
        workflow_version: int = 0,
        plan_digest: str = "",
        nodes: Mapping[str, dict[str, Any]] | None = None,
        executions: list[dict[str, Any]] | None = None,
        edges: list[dict[str, Any]] | None = None,
        run: dict[str, Any] | None = None,
        root: Path | None = None,
        trace_path: str = "",
        blobs_dir: str = "",
        protocol_version: int = 0,
    ) -> None:
        self.run_id = run_id
        self.trace_id = trace_id or run_id
        self.workflow_id = workflow_id
        self.workflow_version = int(workflow_version)
        self.plan_digest = plan_digest
        self.nodes: dict[str, dict[str, Any]] = dict(nodes or {})
        self.executions = list(executions or [])
        if not self.executions:
            self.executions = [dict(node) for node in self.nodes.values()]
        self.execution_nodes: dict[str, dict[str, Any]] = {}
        for event in self.executions:
            step_id = str(event.get("step_id") or "")
            if step_id:
                self.execution_nodes[self._execution_id(step_id, event, self.run_id)] = event
        self.edges = list(edges or [])
        self.run = dict(run or {})
        self.root = root
        self.trace_path = trace_path
        self.blobs_dir = blobs_dir
        self.protocol_version = int(protocol_version)

    @classmethod
    def load(cls, workflow_root: str | os.PathLike[str], run_id: str) -> "RunTrace":
        root = Path(workflow_root).expanduser().resolve()
        if not _SAFE_ID.match(run_id or ""):
            raise ValueError("run_id must be a plain run identifier")
        run_dir = root / "runs" / run_id
        trace_file = run_dir / "trace.jsonl"
        if not trace_file.is_file():
            raise FileNotFoundError(f"workflow has no trace for run {run_id}")
        events = [
            json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        meta_file = run_dir / "trace.json"
        meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.is_file() else {}
        run_file = run_dir / "run.json"
        run = json.loads(run_file.read_text(encoding="utf-8")) if run_file.is_file() else {}
        executions: list[dict[str, Any]] = []
        latest: dict[str, dict[str, Any]] = {}
        for event in events:
            step_id = str(event.get("step_id") or "")
            if not step_id:
                continue
            node = dict(event)
            executions.append(node)
            latest[step_id] = node
        edges: list[dict[str, Any]] = []
        for step_id, node in latest.items():
            dependencies = node.get("dependencies")
            if not isinstance(dependencies, Mapping):
                continue
            for parent, payload in dependencies.items():
                ref = payload.get("digest") if isinstance(payload, Mapping) else None
                edges.append({"from": str(parent), "to": step_id, "observed_payload_ref": ref})
        first = next(iter(latest.values()), {})
        return cls(
            run_id=run_id,
            trace_id=str(meta.get("trace_id") or run.get("run_id") or run_id),
            workflow_id=str(meta.get("workflow_id") or run.get("workflow_id") or first.get("workflow_id") or ""),
            workflow_version=int(
                meta.get("workflow_version") or run.get("workflow_version") or first.get("workflow_version") or 0
            ),
            plan_digest=str(meta.get("plan_digest") or first.get("plan_digest") or ""),
            nodes=latest,
            executions=executions,
            edges=edges,
            run=run,
            root=root,
            trace_path=trace_file.relative_to(root).as_posix(),
            blobs_dir=(run_dir / "blobs").relative_to(root).as_posix(),
            protocol_version=max((int(node.get("protocol_version") or 0) for node in latest.values()), default=0),
        )

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, root: Path | None = None) -> "RunTrace":
        nodes = {
            str(node["step_id"]): dict(node)
            for node in (data.get("nodes") or [])
            if isinstance(node, Mapping) and node.get("step_id")
        }
        return cls(
            run_id=str(data.get("run_id") or ""),
            trace_id=str(data.get("trace_id") or data.get("run_id") or ""),
            workflow_id=str(data.get("workflow_id") or ""),
            workflow_version=int(data.get("workflow_version") or 0),
            plan_digest=str(data.get("plan_digest") or ""),
            nodes=nodes,
            executions=[dict(item) for item in (data.get("executions") or []) if isinstance(item, Mapping)],
            edges=[dict(item) for item in (data.get("edges") or []) if isinstance(item, Mapping)],
            run=dict(data.get("run") or {}),
            root=root,
            trace_path=str(data.get("trace_path") or ""),
            blobs_dir=str(data.get("blobs_dir") or ""),
            protocol_version=int(data.get("protocol_version") or 0),
        )

    @classmethod
    def summary(cls, workflow_root: str | os.PathLike[str], run_id: str) -> dict[str, Any]:
        root = Path(workflow_root).expanduser().resolve()
        trace_file = root / "runs" / _safe_id(run_id) / "trace.jsonl"
        available = trace_file.is_file()
        count = (
            sum(1 for line in trace_file.read_text(encoding="utf-8").splitlines() if line.strip())
            if available else 0
        )
        return {
            "available": available,
            "path": trace_file.relative_to(root).as_posix(),
            "event_count": count,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "protocol_version": self.protocol_version,
            "run_id": self.run_id,
            "trace_id": self.trace_id,
            "workflow_id": self.workflow_id,
            "workflow_version": self.workflow_version,
            "plan_digest": self.plan_digest,
            "nodes": list(self.nodes.values()),
            "executions": list(self.executions),
            "edges": list(self.edges),
            "run": dict(self.run),
            "run_status": self.run.get("status"),
            "actions": dict(self.run.get("actions") or {}),
            "trace_path": self.trace_path,
            "blobs_dir": self.blobs_dir,
        }

    @staticmethod
    def _execution_id(step_id: str, event: Mapping[str, Any], run_id: str = "") -> str:
        return ":".join((
            str(event.get("run_id") or event.get("request_id") or run_id or "run"),
            str(step_id),
            str(event.get("loop_iteration", 0)),
            str(event.get("attempt", 1)),
        ))

    def executions_of(self, step_id: str) -> list[dict[str, Any]]:
        return [event for event in self.executions if str(event.get("step_id") or "") == step_id]

    def latest_execution(self, step_id: str) -> dict[str, Any] | None:
        events = self.executions_of(step_id)
        return dict(events[-1]) if events else None

    def execution_node(self, execution_id: str) -> dict[str, Any] | None:
        event = self.execution_nodes.get(execution_id)
        return dict(event) if event is not None else None

    def step_id_of(self, execution_id: str) -> str:
        event = self.execution_nodes.get(execution_id)
        if event is not None:
            return str(event.get("step_id") or "")
        if execution_id in self.nodes:
            return execution_id
        parts = str(execution_id).split(":")
        return parts[1] if len(parts) >= 4 else str(execution_id)

    def execution_id_for(self, step_id: str) -> str:
        event = self.latest_execution(step_id)
        if event is None:
            return step_id
        return self._execution_id(step_id, event, self.run_id)

    def node(self, step_id: str) -> dict[str, Any] | None:
        return self.nodes.get(step_id)

    def final_nodes(self) -> list[str]:
        parents = {str(edge.get("from")) for edge in self.edges if isinstance(edge, Mapping) and edge.get("from")}
        leaves = [step_id for step_id in self.nodes if step_id not in parents]
        return leaves or list(self.nodes)

    def final_outputs(self) -> dict[str, Any]:
        return {step_id: self.nodes[step_id].get("output") for step_id in self.final_nodes()}

    @staticmethod
    def _restore(value: Any, blobs: BlobStore, *, depth: int = 0) -> Any:
        if isinstance(value, Mapping):
            if set(value) == {"$bytes"}:
                return blobs.read(str(value["$bytes"]["sha256"]))
            if set(value) == {"$text"}:
                return blobs.read(str(value["$text"]["sha256"])).decode("utf-8")
            if depth >= 48:
                return value
            return {key: RunTrace._restore(item, blobs, depth=depth + 1) for key, item in value.items()}
        if isinstance(value, list):
            return [RunTrace._restore(item, blobs, depth=depth + 1) for item in value]
        return value

    def restore(self, value: Any) -> Any:
        if self.root is None:
            return value
        directory = self.root / self.blobs_dir if self.blobs_dir else self.root
        return self._restore(value, BlobStore(directory))


__all__ = ["BlobStore", "DEFAULT_BLOB_THRESHOLD", "RunTrace", "SCHEMA_VERSION", "TraceRecorder"]
