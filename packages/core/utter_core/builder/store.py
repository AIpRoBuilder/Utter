# SPDX-FileCopyrightText: 2026 FlowX contributors
# SPDX-License-Identifier: Apache-2.0
# FlowX-Origin: urn:uuid:ea62b8c8-902a-4eb4-a42e-e5412ed08466
# Upstream: https://github.com/AIpRoBuilder/FlowX
# Modified 2026-11-23: record per-file digests, verify Utter-owned files, and expose read-only artifact access.
# Modified 2026-12-07: modernize collection imports and the deferred return annotation.
# Modified 2026-12-09: report integrity paths consistently across operating systems.
# Modified 2026-12-16: rebrand to Utter for the Utter distribution.
# Modified 2026-12-17: add asset digests, candidate overlays, diagnostics and atomic candidate promotion.
# Modified 2026-12-18: persist feedback, eval suites, pending requests and evaluation reports.
"""On-disk workflow layout: plan files, versioned node bundles and the manifest.

Layout under ``<workspace>/workflows/<workflow_id>/``::

    plan/{workflow.json, requirement_analysis.md, brief.md}
    nodes/<node_id>/<version>/...        every published node version
    workflows/<version>/...              self-contained workflow snapshots
    manifest.json                        node registry and workflow history
    agent.json                           ids, entrypoint and unresolved errors
    service/service_<main_entrypoint_id> importable package with ``main.py``
    build/                               journal, ledger and staging (ephemeral)
"""

from __future__ import annotations

import json
import re
import shutil
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any

from utter_core.tools.artifact_tools import fingerprint_json, text_digest, write_json_atomic

MANIFEST_SCHEMA = 1
_INTEGRITY_REMEDY = (
    "Do not edit files under <workspace>/workflows/ directly; "
    "use Utter begin_build or begin_evolve to change a workflow."
)
_DIGEST_NODE_KEYS = ("source", "test", "markdown")
_ASSET_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")


_NODE_SLOTS = {"code": "source", "test": "test", "markdown": "markdown"}


def _check_asset_id(value: str, kind: str) -> str:
    text = str(value or "").strip()
    if not _ASSET_ID.match(text):
        raise ValueError(f"{kind} must match {_ASSET_ID.pattern}")
    return text


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class WorkflowFilesModified(RuntimeError):
    """Utter-owned workflow files were created, modified, or deleted outside Utter."""

    def __init__(
        self,
        workflow_id: str,
        modified: list[dict[str, Any]],
        remedy: str = _INTEGRITY_REMEDY,
    ) -> None:
        self.workflow_id = workflow_id
        self.modified = [dict(item) for item in modified]
        self.remedy = remedy
        paths = ", ".join(item["path"] for item in self.modified[:5])
        suffix = f" (+{len(self.modified) - 5} more)" if len(self.modified) > 5 else ""
        super().__init__(
            f"workflow {workflow_id} files were modified outside Utter: {paths}{suffix}. {remedy}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "error": "workflow_files_modified_outside_utter",
            "workflow_id": self.workflow_id,
            "modified": list(self.modified),
            "remedy": self.remedy,
        }


def _file_digest(path: Path) -> str:
    return text_digest(path.read_text(encoding="utf-8"))


def artifact_targets(directory: Path, name: str) -> dict[str, Path]:
    """Where one node's artifacts live inside a version directory."""
    return {
        "source": directory / f"{name}.py",
        "markdown": directory / "node_docs" / f"{name}.md",
        "test": directory / "tests" / f"test_{name}.py",
        "log": directory / "logs" / f"{name}_test.log",
    }


@dataclass
class WorkflowRecord:
    """One workflow's ids, entrypoint state and unresolved errors (``agent.json``).

    Errors are keyed ``graph``, ``main``, ``integrity`` or ``nodes/<step id>`` and cleared when that part
    next succeeds.
    """

    workflow_id: str
    storage_dir: Path
    main_entrypoint_id: str
    main_entrypoint_version: int = 0
    main_workflow_version: int = 0
    main_entrypoint_path: Path | None = None
    fastapi_host: str = "0.0.0.0"
    fastapi_port: int = 8000
    errors: dict[str, str] = field(default_factory=dict)
    plan_digests: dict[str, str] = field(default_factory=dict)
    service_digests: dict[str, str] = field(default_factory=dict)
    asset_digests: dict[str, str] = field(default_factory=dict)
    digests_tracked: bool = True
    process: Any = field(default=None, repr=False)

    @property
    def graph_path(self) -> Path:
        return self.storage_dir / "plan" / "workflow.json"

    @property
    def requirement_path(self) -> Path:
        return self.storage_dir / "plan" / "requirement_analysis.md"

    @property
    def brief_path(self) -> Path:
        return self.storage_dir / "plan" / "brief.md"

    @property
    def service_dir(self) -> Path:
        # An importable package name: the generated main imports its nodes from it.
        return self.storage_dir / "service" / f"service_{self.main_entrypoint_id}"

    @property
    def main_log_path(self) -> Path:
        return self.storage_dir / "logs" / "main_run.log"

    @property
    def base_url(self) -> str:
        """Where a client reaches the running service; bind addresses map to loopback."""
        host = {"0.0.0.0": "127.0.0.1", "::": "::1", "": "127.0.0.1"}.get(self.fastapi_host, self.fastapi_host)
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"http://{host}:{self.fastapi_port}"

    def clear_errors(self, prefix: str) -> None:
        for key in [key for key in self.errors if key == prefix or key.startswith(f"{prefix}/")]:
            del self.errors[key]

    def save(self) -> None:
        write_json_atomic(self.storage_dir / "agent.json", {
            "workflow_id": self.workflow_id,
            "main_entrypoint_id": self.main_entrypoint_id,
            "main_entrypoint_version": self.main_entrypoint_version,
            "main_workflow_version": self.main_workflow_version,
            "main_entrypoint_path": str(self.main_entrypoint_path) if self.main_entrypoint_path else None,
            "fastapi_host": self.fastapi_host,
            "fastapi_port": self.fastapi_port,
            "errors": self.errors,
            "plan_digests": dict(self.plan_digests),
            "service_digests": dict(self.service_digests),
            "asset_digests": dict(self.asset_digests),
        })

    @classmethod
    def load(cls, storage_dir: Path) -> WorkflowRecord:
        data = json.loads((storage_dir / "agent.json").read_text(encoding="utf-8"))
        return cls(
            workflow_id=data["workflow_id"], storage_dir=storage_dir,
            main_entrypoint_id=data["main_entrypoint_id"],
            main_entrypoint_version=data["main_entrypoint_version"],
            main_workflow_version=data["main_workflow_version"],
            main_entrypoint_path=Path(data["main_entrypoint_path"]) if data["main_entrypoint_path"] else None,
            fastapi_host=data.get("fastapi_host", "0.0.0.0"),
            fastapi_port=int(data.get("fastapi_port", 8000)),
            errors=dict(data.get("errors", {})),
            plan_digests=dict(data.get("plan_digests", {})),
            service_digests=dict(data.get("service_digests", {})),
            asset_digests=dict(data.get("asset_digests", {})),
            digests_tracked="plan_digests" in data,
        )


class WorkflowStore:
    """Plan files and the versioned artifact manifest of one workflow."""

    def __init__(self, record: WorkflowRecord) -> None:
        self.record = record
        self.directory = record.storage_dir
        self.manifest_path = self.directory / "manifest.json"
        self._lock = RLock()
        if not self.manifest_path.is_file():
            write_json_atomic(self.manifest_path, {
                "schema_version": MANIFEST_SCHEMA,
                "workflow_id": record.workflow_id,
                "workflow_version": 0,
                "workflows": [],
                "nodes": {},
            })

    @property
    def workflow_id(self) -> str:
        return self.record.workflow_id

    # -- plan ---------------------------------------------------------------------------------
    def _plan_entries(self) -> tuple[tuple[str, Path], ...]:
        return (
            ("requirement", self.record.requirement_path),
            ("graph", self.record.graph_path),
            ("brief", self.record.brief_path),
        )

    def _check_digest(self, path: Path, expected: str | None, *, allow_unexpected: bool = False) -> dict[str, Any] | None:
        relative = path.relative_to(self.directory).as_posix()
        if expected is None:
            if not allow_unexpected and path.is_file():
                return {"path": relative, "status": "unexpected", "expected": None, "actual": _file_digest(path)}
            return None
        if not path.is_file():
            return {"path": relative, "status": "missing", "expected": expected, "actual": None}
        actual = _file_digest(path)
        if actual != expected:
            return {"path": relative, "status": "modified", "expected": expected, "actual": actual}
        return None

    def _verify_plan_file(self, key: str, path: Path) -> None:
        if not self.record.digests_tracked:
            return
        mismatch = self._check_digest(path, self.record.plan_digests.get(key))
        if mismatch is not None:
            raise WorkflowFilesModified(self.workflow_id, [mismatch])

    def read_requirement(self, *, verify: bool = True) -> str:
        path = self.record.requirement_path
        if verify:
            self._verify_plan_file("requirement", path)
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def write_requirement(self, text: str) -> None:
        self._write_text(self.record.requirement_path, text)
        self.record.plan_digests["requirement"] = text_digest(text)
        self.record.digests_tracked = True
        self.record.save()

    def read_graph(self, *, verify: bool = True) -> dict[str, Any] | None:
        path = self.record.graph_path
        if verify:
            self._verify_plan_file("graph", path)
        if not path.is_file():
            return None
        try:
            graph = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return graph if isinstance(graph, dict) else None

    def write_graph(self, graph: Mapping[str, Any]) -> None:
        write_json_atomic(self.record.graph_path, dict(graph))
        self.record.plan_digests["graph"] = _file_digest(self.record.graph_path)
        self.record.digests_tracked = True
        self.record.save()

    def write_brief(self, text: str) -> None:
        self._write_text(self.record.brief_path, text)
        self.record.plan_digests["brief"] = text_digest(text)
        self.record.digests_tracked = True
        self.record.save()

    def read_brief(self, *, verify: bool = True) -> str:
        path = self.record.brief_path
        if verify:
            self._verify_plan_file("brief", path)
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def plan_digest(self, *, graph: Mapping[str, Any] | None = None, requirement: str | None = None) -> str:
        """Digest of the current (or supplied) graph and requirement pair."""
        resolved_graph = self.read_graph() if graph is None else dict(graph)
        resolved_requirement = self.read_requirement() if requirement is None else requirement
        return fingerprint_json({"graph": resolved_graph, "requirement": resolved_requirement})

    @staticmethod
    def _write_text(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            temporary.write_text(text, encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def enabled_nodes(self) -> list[str]:
        graph = self.read_graph() or {}
        nodes = graph.get("nodes")
        if not isinstance(nodes, list):
            return []
        return [
            node["name"] for node in nodes
            if isinstance(node, dict) and node.get("enable", True) and isinstance(node.get("name"), str)
        ]

    # -- manifest -----------------------------------------------------------------------------
    def manifest(self) -> dict[str, Any]:
        with self._lock:
            manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("schema_version") != MANIFEST_SCHEMA:
            raise ValueError("unsupported workflow manifest")
        return manifest

    def _resolve(self, relative: str) -> Path:
        path = (self.directory / relative).resolve()
        if not path.is_relative_to(self.directory.resolve()):
            raise ValueError("artifact path escapes the workflow directory")
        return path

    def artifacts_of(self, record: Mapping[str, Any]) -> dict[str, Path]:
        return {key: self._resolve(value) for key, value in record.get("artifacts", {}).items()}

    def latest_node(self, name: str) -> dict[str, Any] | None:
        registry = self.manifest()["nodes"].get(name)
        return dict(registry["versions"][-1]) if registry and registry["versions"] else None

    def node_version(self, name: str, version: int) -> dict[str, Any] | None:
        registry = self.manifest()["nodes"].get(name)
        if not registry:
            return None
        for entry in registry["versions"]:
            if int(entry.get("version", 0)) == int(version):
                return dict(entry)
        return None

    def version_by_digest(self, name: str, source_digest: str) -> dict[str, Any] | None:
        """Find the published node version matching ``source_digest`` (newest first)."""
        registry = self.manifest()["nodes"].get(name)
        if not registry:
            return None
        for entry in reversed(registry["versions"]):
            recorded = entry.get("source_digest") or entry.get("digests", {}).get("source")
            if recorded == source_digest:
                return dict(entry)
        return None

    def workflow_version(self) -> int:
        return int(self.manifest()["workflow_version"])

    def latest_workflow(self) -> dict[str, Any] | None:
        workflows = self.manifest()["workflows"]
        return dict(workflows[-1]) if workflows else None

    def workflow_snapshot(self, version: int) -> dict[str, Any] | None:
        for entry in self.manifest()["workflows"]:
            if int(entry.get("version", 0)) == int(version):
                return dict(entry)
        return None

    def node_ids(self) -> dict[str, str]:
        workflow = self.latest_workflow()
        if workflow is None:
            return {}
        return {name: node["node_id"] for name, node in workflow["nodes"].items()}

    @staticmethod
    def file_digests(files: Mapping[str, Path]) -> dict[str, str]:
        return {
            key: _file_digest(path)
            for key, path in files.items()
            if key in _DIGEST_NODE_KEYS and path.is_file()
        }

    def node_record(self, name: str, files: Mapping[str, Path], *, node_id: str, version: int,
                    fingerprint: str, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return {
            "node_id": node_id, "node_name": name, "version": version,
            "input_fingerprint": fingerprint,
            "artifacts": {
                key: str(path.relative_to(self.directory)) for key, path in files.items() if path.is_file()
            },
            "digests": self.file_digests(files),
            **dict(extra or {}),
        }

    def publish_node(self, name: str, fingerprint: str, files: Mapping[str, Path],
                     extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Record a new immutable node version from artifact files; returns its record."""
        with self._lock:
            manifest = self.manifest()
            registry = manifest["nodes"].setdefault(
                name, {"node_id": uuid.uuid4().hex, "version": 0, "versions": []},
            )
            version = registry["version"] + 1
            node_dir = self.directory / "nodes" / registry["node_id"] / f"{version:08d}"
            node_dir.mkdir(parents=True, exist_ok=False)
            try:
                targets = artifact_targets(node_dir, name)
                for key, source in files.items():
                    if key in targets and Path(source).is_file():
                        targets[key].parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(source, targets[key])
                record = self.node_record(
                    name, targets, node_id=registry["node_id"], version=version,
                    fingerprint=fingerprint, extra=extra,
                )
                write_json_atomic(node_dir / "version.json", record)
                registry["version"] = version
                registry["versions"].append(record)
                write_json_atomic(self.manifest_path, manifest)
            except BaseException:
                shutil.rmtree(node_dir, ignore_errors=True)
                raise
            return dict(record)

    def workflow_fingerprint(self, graph: Mapping[str, Any], requirement: str, node_versions: Mapping[str, int]) -> str:
        return fingerprint_json({"graph": graph, "requirement": requirement, "nodes": dict(node_versions)})

    def publish_workflow(
        self,
        order: list[str],
        graph: Mapping[str, Any],
        requirement: str,
        changed: list[str],
    ) -> tuple[dict[str, Any], bool]:
        """Append a workflow snapshot pinning each node's latest version.

        Returns ``(record, created)``; an identical snapshot is reused, not duplicated.
        """
        with self._lock:
            manifest = self.manifest()
            latest = {name: manifest["nodes"][name]["versions"][-1] for name in order}
            fingerprint = self.workflow_fingerprint(
                graph, requirement, {name: record["version"] for name, record in latest.items()},
            )
            history = manifest["workflows"]
            if history and history[-1]["input_fingerprint"] == fingerprint:
                return dict(history[-1]), False
            version = manifest["workflow_version"] + 1
            directory = self.directory / "workflows" / f"{version:08d}"
            directory.mkdir(parents=True, exist_ok=False)
            try:
                write_json_atomic(directory / "workflow.json", dict(graph))
                (directory / "requirement_analysis.md").write_text(requirement, encoding="utf-8")
                node_records: dict[str, Any] = {}
                for name, record in latest.items():
                    targets = artifact_targets(directory, name)
                    for key, source in self.artifacts_of(record).items():
                        if key in targets and source.is_file():
                            targets[key].parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(source, targets[key])
                    node_records[name] = self.node_record(
                        name, targets, node_id=record["node_id"], version=record["version"],
                        fingerprint=record["input_fingerprint"],
                    )
                workflow_record = {
                    "workflow_id": self.workflow_id,
                    "version": version,
                    "input_fingerprint": fingerprint,
                    "plan_digest": self.plan_digest(graph=graph, requirement=requirement),
                    "workflow_path": str((directory / "workflow.json").relative_to(self.directory)),
                    "requirement_md_path": str((directory / "requirement_analysis.md").relative_to(self.directory)),
                    "digests": {
                        "workflow": _file_digest(directory / "workflow.json"),
                        "requirement": _file_digest(directory / "requirement_analysis.md"),
                    },
                    "nodes": node_records,
                    "changed_nodes": list(changed),
                }
                write_json_atomic(directory / "version.json", workflow_record)
                manifest["workflow_version"] = version
                history.append(workflow_record)
                write_json_atomic(self.manifest_path, manifest)
            except BaseException:
                shutil.rmtree(directory, ignore_errors=True)
                raise
            return dict(workflow_record), True

    def workflow_paths(self, record: Mapping[str, Any]) -> tuple[Path, Path]:
        return self._resolve(record["workflow_path"]), self._resolve(record["requirement_md_path"])

    # -- integrity & read-only content access -------------------------------------------------
    def record_service_digests(self, package_dir: Path) -> dict[str, str]:
        """Record digests of Utter-rendered service files (never touches ``.env`` or logs)."""
        digests: dict[str, str] = {}
        if package_dir.is_dir():
            for path in sorted(package_dir.iterdir()):
                if path.is_file() and (path.suffix == ".py" or path.name == "workflow.json"):
                    digests[path.name] = _file_digest(path)
        self.record.service_digests = digests
        self.record.save()
        return dict(digests)

    def _node_record_mismatches(self, record: Mapping[str, Any]) -> list[dict[str, Any]]:
        mismatches: list[dict[str, Any]] = []
        artifacts = self.artifacts_of(record)
        digests = record.get("digests")
        expected_map = dict(digests) if isinstance(digests, Mapping) else {}
        if "source" not in expected_map and record.get("source_digest"):
            expected_map["source"] = str(record["source_digest"])
        for key, expected in expected_map.items():
            path = artifacts.get(key)
            if path is None:
                continue
            mismatch = self._check_digest(path, str(expected))
            if mismatch is not None:
                mismatches.append(mismatch)
        return mismatches

    def verify_node_record(self, record: Mapping[str, Any]) -> None:
        mismatches = self._node_record_mismatches(record)
        if mismatches:
            raise WorkflowFilesModified(self.workflow_id, mismatches)

    def verify(self, *, include_service: bool = True) -> dict[str, Any]:
        """Compare Utter-owned workflow files against their recorded SHA-256 digests."""
        modified: list[dict[str, Any]] = []
        if self.record.digests_tracked:
            for key, path in self._plan_entries():
                mismatch = self._check_digest(path, self.record.plan_digests.get(key))
                if mismatch is not None:
                    modified.append(mismatch)
        manifest = self.manifest()
        for registry in manifest.get("nodes", {}).values():
            versions = registry.get("versions") or []
            if versions:
                modified.extend(self._node_record_mismatches(versions[-1]))
        workflows = manifest.get("workflows") or []
        if workflows:
            latest = workflows[-1]
            digests = latest.get("digests")
            if isinstance(digests, Mapping):
                workflow_path, requirement_path = self.workflow_paths(latest)
                for key, path in (("workflow", workflow_path), ("requirement", requirement_path)):
                    if key in digests:
                        mismatch = self._check_digest(path, str(digests[key]))
                        if mismatch is not None:
                            modified.append(mismatch)
            for node_record in (latest.get("nodes") or {}).values():
                modified.extend(self._node_record_mismatches(node_record))
        if include_service and self.record.service_digests and self.record.main_entrypoint_path is not None:
            package_dir = self.record.service_dir
            for filename, expected in sorted(self.record.service_digests.items()):
                mismatch = self._check_digest(package_dir / filename, expected)
                if mismatch is not None:
                    modified.append(mismatch)
            if package_dir.is_dir():
                for path in sorted(package_dir.iterdir()):
                    if path.is_file() and (path.suffix == ".py" or path.name == "workflow.json"):
                        if path.name not in self.record.service_digests:
                            modified.append({
                                "path": path.relative_to(self.directory).as_posix(),
                                "status": "unexpected",
                                "expected": None,
                                "actual": _file_digest(path),
                            })
        for relative, expected in sorted(self.record.asset_digests.items()):
            mismatch = self._check_digest(self._resolve(relative), expected)
            if mismatch is not None:
                modified.append(mismatch)
        return {
            "ok": not modified,
            "workflow_id": self.workflow_id,
            "modified": modified,
            "remedy": "" if not modified else _INTEGRITY_REMEDY,
        }

    # -- run, feedback and evaluation assets ------------------------------------------------
    def latest_run_id(self) -> str:
        path = self.directory / "runs" / "latest.json"
        if not path.is_file():
            raise FileNotFoundError(f"workflow {self.workflow_id} has no runs yet")
        return str(json.loads(path.read_text(encoding="utf-8")).get("run_id") or "")

    def _write_asset(self, relative: str, payload: Mapping[str, Any]) -> str:
        write_json_atomic(self._resolve(relative), dict(payload))
        return self.record_asset(relative)

    def _read_asset(self, relative: str, error: str) -> Any:
        path = self._resolve(relative)
        if not path.is_file():
            raise FileNotFoundError(error)
        return json.loads(path.read_text(encoding="utf-8"))

    def save_feedback(self, record: Any) -> dict[str, Any]:
        relative = f"evals/feedback/{_check_asset_id(record.feedback_id, 'feedback_id')}.json"
        self._write_asset(relative, record.to_dict())
        return {**record.to_dict(), "path": relative}

    def load_feedback(self, feedback_id: str) -> Any:
        from utter_core.evaluate.feedback import FeedbackRecord

        relative = f"evals/feedback/{_check_asset_id(feedback_id, 'feedback_id')}.json"
        return FeedbackRecord.from_dict(self._read_asset(relative, f"feedback {feedback_id!r} not found"))

    def save_eval_suite(self, suite: Any) -> str:
        relative = f"evals/suites/{_check_asset_id(suite.suite_id, 'suite_id')}/{int(suite.version)}.json"
        if self._resolve(relative).exists():
            raise FileExistsError(f"eval suite {suite.suite_id!r} version {suite.version} already exists")
        self._write_asset(relative, suite.to_dict())
        return relative

    def load_eval_suite(self, suite_id: str, version: int | None = None) -> Any:
        from utter_core.evaluate.eval_suite import EvalSuite

        safe = _check_asset_id(suite_id, "suite_id")
        directory = self.directory / "evals" / "suites" / safe
        if version is None:
            versions = [int(path.stem) for path in directory.glob("*.json") if path.stem.isdigit()]
            if not versions:
                raise FileNotFoundError(f"no eval suite {safe!r} found")
            version = max(versions)
        relative = f"evals/suites/{safe}/{int(version)}.json"
        return EvalSuite.from_dict(self._read_asset(relative, f"eval suite {safe!r} version {version} not found"))

    def save_evaluation(self, report: Mapping[str, Any]) -> dict[str, Any]:
        eval_id = _check_asset_id(str(report.get("eval_id") or ""), "eval_id")
        relative = f"evals/reports/{eval_id}.json"
        self._write_asset(relative, report)
        return {**dict(report), "report_path": relative}

    def load_evaluation(self, eval_id: str) -> dict[str, Any]:
        relative = f"evals/reports/{_check_asset_id(eval_id, 'eval_id')}.json"
        return self._read_asset(relative, f"evaluation report {eval_id!r} not found")

    def save_pending_evaluation(
        self,
        request: Any,
        *,
        session_id: str = "",
        candidate_id: str = "",
    ) -> str:
        relative = f"evals/requests/{_check_asset_id(request.evaluation_id, 'evaluation_id')}.json"
        write_json_atomic(self._resolve(relative), {
            **request.to_dict(),
            "session_id": session_id,
            "candidate_id": candidate_id or "",
        })
        return relative

    def load_pending_evaluation(self, evaluation_id: str) -> dict[str, Any]:
        relative = f"evals/requests/{_check_asset_id(evaluation_id, 'evaluation_id')}.json"
        return self._read_asset(relative, f"evaluation request {evaluation_id!r} not found")

    def delete_pending_evaluation(self, evaluation_id: str) -> None:
        relative = f"evals/requests/{_check_asset_id(evaluation_id, 'evaluation_id')}.json"
        self._resolve(relative).unlink(missing_ok=True)

    # -- evaluation / diagnosis / candidate overlays -----------------------------------------
    def record_asset(self, relative: str) -> str:
        path = self._resolve(relative)
        if not path.is_file():
            raise FileNotFoundError(f"asset not found: {relative}")
        digest = _file_digest(path)
        self.record.asset_digests[relative] = digest
        self.record.save()
        return digest

    def save_diagnostic(self, diagnosis: Mapping[str, Any]) -> dict[str, Any]:
        diagnosis_id = _check_asset_id(str(diagnosis.get("diagnosis_id") or uuid.uuid4().hex), "diagnosis_id")
        payload = {**dict(diagnosis), "diagnosis_id": diagnosis_id}
        self._write_asset(f"diagnostics/{diagnosis_id}.json", payload)
        return payload

    def load_diagnostic(self, diagnosis_id: str) -> dict[str, Any]:
        relative = f"diagnostics/{_check_asset_id(diagnosis_id, 'diagnosis_id')}.json"
        return self._read_asset(relative, f"diagnosis {diagnosis_id!r} not found")

    def save_attribution_session(self, session_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        relative = f"attributions/{_check_asset_id(session_id, 'session_id')}.json"
        self._write_asset(relative, payload)
        return dict(payload)

    def load_attribution_session(self, session_id: str) -> dict[str, Any]:
        relative = f"attributions/{_check_asset_id(session_id, 'session_id')}.json"
        return self._read_asset(relative, f"attribution session {session_id!r} not found")

    def candidate_dir(self, candidate_id: str) -> Path:
        return self.directory / "candidates" / _check_asset_id(candidate_id, "candidate_id")

    def create_candidate(
        self,
        *,
        kind: str,
        target: str | None = None,
        graph: Mapping[str, Any] | None = None,
        node_artifacts: Mapping[str, Mapping[str, str]] | None = None,
        baseline_version: int | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Write candidate node files/graph into an isolated overlay; active versions untouched."""
        candidate_id = uuid.uuid4().hex
        base = self.candidate_dir(candidate_id)
        try:
            (base / "files").mkdir(parents=True, exist_ok=False)
            artifacts: dict[str, dict[str, str]] = {}
            for name, slots in (node_artifacts or {}).items():
                if not _ASSET_ID.match(name):
                    raise ValueError(f"invalid node name in candidate: {name!r}")
                written: dict[str, str] = {}
                slot_paths = {
                    "code": f"files/{name}/{name}.py",
                    "test": f"files/{name}/tests/test_{name}.py",
                    "markdown": f"files/{name}/node_docs/{name}.md",
                }
                for slot, text in slots.items():
                    if slot not in slot_paths or not isinstance(text, str):
                        continue
                    relative = slot_paths[slot]
                    target_path = base / relative
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    target_path.write_text(text, encoding="utf-8")
                    written[slot] = relative
                artifacts[name] = written
            graph_rel: str | None = None
            if graph is not None:
                graph_rel = "workflow.json"
                write_json_atomic(base / graph_rel, dict(graph))
            snapshot = self.latest_workflow()
            candidate = {
                "schema_version": 1,
                "candidate_id": candidate_id,
                "workflow_id": self.workflow_id,
                "kind": kind,
                "target": target,
                "baseline_version": int(
                    baseline_version if baseline_version is not None else (snapshot["version"] if snapshot else 0)
                ),
                "status": "created",
                "graph_path": graph_rel,
                "artifacts": artifacts,
                "findings": [],
                "test": None,
                "created_at": _utc_iso(),
                "updated_at": _utc_iso(),
                **dict(extra or {}),
            }
            write_json_atomic(base / "candidate.json", candidate)
            relatives = [
                "candidate.json",
                *[rel for slots in artifacts.values() for rel in slots.values()],
                *([graph_rel] if graph_rel else []),
            ]
            for relative in relatives:
                self.record_asset(f"candidates/{candidate_id}/{relative}")
            return candidate
        except BaseException:
            shutil.rmtree(base, ignore_errors=True)
            raise

    def load_candidate(self, candidate_id: str) -> dict[str, Any]:
        relative = f"candidates/{_check_asset_id(candidate_id, 'candidate_id')}/candidate.json"
        return self._read_asset(relative, f"candidate {candidate_id!r} not found")

    def save_candidate(self, candidate: Mapping[str, Any]) -> dict[str, Any]:
        candidate_id = _check_asset_id(str(candidate.get("candidate_id") or ""), "candidate_id")
        payload = {**dict(candidate), "updated_at": _utc_iso()}
        self._write_asset(f"candidates/{candidate_id}/candidate.json", payload)
        return payload

    def save_candidate_evaluation(self, candidate_id: str, report: Mapping[str, Any]) -> dict[str, Any]:
        relative = f"candidates/{_check_asset_id(candidate_id, 'candidate_id')}/evaluation.json"
        self._write_asset(relative, report)
        return {"path": relative, "eval_id": report.get("eval_id")}

    def save_candidate_gate(self, candidate_id: str, decision: Mapping[str, Any]) -> dict[str, Any]:
        relative = f"candidates/{_check_asset_id(candidate_id, 'candidate_id')}/gate.json"
        self._write_asset(relative, decision)
        return {"path": relative}

    def load_candidate_evaluation(self, candidate_id: str) -> dict[str, Any] | None:
        path = self.candidate_dir(candidate_id) / "evaluation.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def load_candidate_gate(self, candidate_id: str) -> dict[str, Any] | None:
        path = self.candidate_dir(candidate_id) / "gate.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def list_candidates(self) -> list[dict[str, Any]]:
        directory = self.directory / "candidates"
        result: list[dict[str, Any]] = []
        if not directory.is_dir():
            return result
        for path in sorted(directory.glob("*/candidate.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            result.append({
                "candidate_id": data.get("candidate_id"),
                "kind": data.get("kind"),
                "target": data.get("target"),
                "status": data.get("status"),
                "baseline_version": data.get("baseline_version"),
                "path": path.relative_to(self.directory).as_posix(),
            })
        return result

    def candidate_node_files(self, candidate_id: str, name: str) -> dict[str, Path]:
        candidate = self.load_candidate(candidate_id)
        base = self.candidate_dir(candidate_id)
        slots = (candidate.get("artifacts") or {}).get(name) or {}
        return {slot: base / relative for slot, relative in slots.items()}

    def candidate_graph(self, candidate_id: str) -> dict[str, Any] | None:
        candidate = self.load_candidate(candidate_id)
        graph_path = candidate.get("graph_path")
        if not graph_path:
            return None
        path = self.candidate_dir(candidate_id) / str(graph_path)
        if not path.is_file():
            raise FileNotFoundError(f"candidate graph missing: {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None

    def save_improvement_event(self, session_id: str, event: Mapping[str, Any]) -> dict[str, Any]:
        relative = f"improvements/{_check_asset_id(session_id, 'session_id')}.jsonl"
        path = self._resolve(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"ts": _utc_iso(), **dict(event)}
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True, default=str) + "\n")
        self.record_asset(relative)
        return record

    def load_improvement_events(self, session_id: str) -> list[dict[str, Any]]:
        path = self._resolve(f"improvements/{_check_asset_id(session_id, 'session_id')}.jsonl")
        if not path.is_file():
            raise FileNotFoundError(f"improvement session {session_id!r} not found")
        return [
            payload
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and isinstance(payload := json.loads(line), dict)
        ]

    def promote_candidate(
        self,
        candidate_id: str,
        gate_decision: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically publish a gated candidate into active ``nodes/``, ``workflows/`` and plan."""
        from utter_core.builder.contracts import CONTRACT_VERSION
        from utter_core.builder.verify import topological_order

        candidate = self.load_candidate(candidate_id)
        if candidate.get("status") == "promoted":
            return {
                "candidate_id": candidate_id,
                "promoted": True,
                "already_promoted": True,
                "workflow_version": candidate.get("promoted_version"),
                "changed_nodes": candidate.get("promoted_nodes") or [],
                "gate": gate_decision or candidate.get("gate"),
            }
        base = self.candidate_dir(candidate_id)
        snapshot = self.latest_workflow()
        current_version = int(snapshot["version"]) if snapshot else 0
        baseline_version = int(candidate.get("baseline_version") or 0)
        if baseline_version and current_version != baseline_version:
            raise ValueError(
                f"candidate {candidate_id} targets workflow version {baseline_version}, "
                f"but active is {current_version}"
            )
        graph = self.candidate_graph(candidate_id) or (self.read_graph() or {"nodes": []})
        requirement = self.read_requirement()
        original_manifest = self.manifest_path.read_text(encoding="utf-8")
        agent_path = self.directory / "agent.json"
        original_agent = agent_path.read_text(encoding="utf-8") if agent_path.is_file() else ""
        original_graph = (
            self.record.graph_path.read_text(encoding="utf-8")
            if self.record.graph_path.is_file() else None
        )
        with self._lock:
            try:
                artifacts = candidate.get("artifacts") or {}
                changed: list[str] = []
                raw_nodes = {
                    str(node.get("name")): node
                    for node in graph.get("nodes", [])
                    if isinstance(node, Mapping) and node.get("name")
                }
                for name, slots in artifacts.items():
                    files = {
                        _NODE_SLOTS.get(str(slot), str(slot)): base / str(relative)
                        for slot, relative in slots.items()
                    }
                    source = files.get("source")
                    if source is None or not source.is_file():
                        continue
                    raw_node = raw_nodes.get(name, {})
                    parent_digests: dict[str, str] = {}
                    for parent in raw_node.get("depends", []) or []:
                        parent_files = artifacts.get(str(parent)) or {}
                        parent_code = base / parent_files["code"] if "code" in parent_files else None
                        if parent_code is not None and parent_code.is_file():
                            parent_digests[str(parent)] = text_digest(parent_code.read_text(encoding="utf-8"))
                            continue
                        latest_parent = self.latest_node(str(parent))
                        if latest_parent is not None:
                            parent_source = self.artifacts_of(latest_parent).get("source")
                            if parent_source is not None and parent_source.is_file():
                                parent_digests[str(parent)] = text_digest(parent_source.read_text(encoding="utf-8"))
                    fingerprint_inputs = {
                        "scheme": "utter-agent-1",
                        "spec": fingerprint_json(raw_node),
                        "parents": parent_digests,
                    }
                    source_text = source.read_text(encoding="utf-8")
                    self.publish_node(
                        name,
                        fingerprint_json(fingerprint_inputs),
                        files,
                        extra={
                            "scheme": "utter-agent-1",
                            "fingerprint_inputs": fingerprint_inputs,
                            "contract_version": CONTRACT_VERSION,
                            "source_digest": text_digest(source_text),
                            "spec": raw_node,
                            "promoted_from_candidate": candidate_id,
                        },
                    )
                    changed.append(name)
                node_order = topological_order(graph)
                workflow_record, created = self.publish_workflow(node_order, graph, requirement, changed)
                if candidate.get("graph_path"):
                    self.write_graph(graph)
                    self.record.clear_errors("graph")
                    self.record.save()
                decision = dict(gate_decision or candidate.get("gate") or {})
                decision.update({
                    "candidate_id": candidate_id,
                    "decision": "promoted",
                    "promoted": True,
                    "workflow_version": workflow_record["version"],
                    "changed_nodes": changed,
                    "updated_at": _utc_iso(),
                })
                self.save_candidate_gate(candidate_id, decision)
                updated = {
                    **candidate,
                    "status": "promoted",
                    "gate": decision,
                    "promoted_version": workflow_record["version"],
                    "promoted_nodes": changed,
                    "promoted_at": _utc_iso(),
                }
                self.save_candidate(updated)
                promotion = {
                    "candidate_id": candidate_id,
                    "workflow_id": self.workflow_id,
                    "baseline_version": baseline_version,
                    "workflow_version": workflow_record["version"],
                    "created_snapshot": created,
                    "changed_nodes": changed,
                    "gate": decision,
                    "promoted_at": updated["promoted_at"],
                }
                promotion_rel = f"promotions/{candidate_id}.json"
                write_json_atomic(self.directory / promotion_rel, promotion)
                self.record_asset(promotion_rel)
                return {
                    "candidate_id": candidate_id,
                    "promoted": True,
                    "workflow_version": workflow_record["version"],
                    "created_snapshot": created,
                    "changed_nodes": changed,
                    "gate": decision,
                }
            except BaseException:
                self.manifest_path.write_text(original_manifest, encoding="utf-8")
                if original_agent:
                    agent_path.write_text(original_agent, encoding="utf-8")
                    restored = json.loads(original_agent)
                    self.record.plan_digests = dict(restored.get("plan_digests") or {})
                    self.record.service_digests = dict(restored.get("service_digests") or {})
                    self.record.asset_digests = dict(restored.get("asset_digests") or {})
                    self.record.errors = dict(restored.get("errors") or {})
                if original_graph is None:
                    self.record.graph_path.unlink(missing_ok=True)
                else:
                    self.record.graph_path.write_text(original_graph, encoding="utf-8")
                raise

    def read_artifact(
        self,
        slot: str,
        *,
        node: str | None = None,
        version: int | None = None,
    ) -> dict[str, Any]:
        """Return verified read-only text for one Utter-owned artifact."""
        if slot == "requirement":
            if version is not None:
                snapshot = self.workflow_snapshot(version)
                if snapshot is None:
                    raise KeyError(f"unknown workflow version: {version}")
                _, path = self.workflow_paths(snapshot)
                expected = (snapshot.get("digests") or {}).get("requirement")
                mismatch = self._check_digest(path, expected, allow_unexpected=expected is None)
                if mismatch is not None:
                    raise WorkflowFilesModified(self.workflow_id, [mismatch])
                return {"workflow_id": self.workflow_id, "slot": slot, "version": version,
                        "content": path.read_text(encoding="utf-8"), "read_only": True}
            return {"workflow_id": self.workflow_id, "slot": slot, "version": self.workflow_version(),
                    "content": self.read_requirement(), "read_only": True}
        if slot == "graph":
            if version is not None:
                snapshot = self.workflow_snapshot(version)
                if snapshot is None:
                    raise KeyError(f"unknown workflow version: {version}")
                path, _ = self.workflow_paths(snapshot)
                expected = (snapshot.get("digests") or {}).get("workflow")
                mismatch = self._check_digest(path, expected, allow_unexpected=expected is None)
                if mismatch is not None:
                    raise WorkflowFilesModified(self.workflow_id, [mismatch])
                return {"workflow_id": self.workflow_id, "slot": slot, "version": version,
                        "content": path.read_text(encoding="utf-8"), "read_only": True}
            self._verify_plan_file("graph", self.record.graph_path)
            if not self.record.graph_path.is_file():
                raise FileNotFoundError(f"workflow {self.workflow_id} has no workflow.json yet")
            return {"workflow_id": self.workflow_id, "slot": slot, "version": self.workflow_version(),
                    "content": self.record.graph_path.read_text(encoding="utf-8"), "read_only": True}
        if slot == "brief":
            return {"workflow_id": self.workflow_id, "slot": slot,
                    "content": self.read_brief(), "read_only": True}
        if slot in ("source", "test", "markdown", "log"):
            if not node:
                raise ValueError(f"node is required to read slot {slot!r}")
            manifest = self.manifest()
            nodes = manifest.get("nodes", {})
            resolved = node if node in nodes else next(
                (name for name, reg in nodes.items() if reg.get("node_id") == node), None,
            )
            if resolved is None:
                raise KeyError(f"unknown node: {node}")
            record = self.node_version(resolved, version) if version is not None else self.latest_node(resolved)
            if record is None:
                raise KeyError(f"unknown version {version} for node {resolved}")
            self.verify_node_record(record)
            path = self.artifacts_of(record).get(slot)
            if path is None or not path.is_file():
                raise FileNotFoundError(f"node {resolved} v{record['version']} has no {slot} artifact")
            return {
                "workflow_id": self.workflow_id, "slot": slot, "node": resolved,
                "node_id": record["node_id"], "version": record["version"],
                "content": path.read_text(encoding="utf-8"), "read_only": True,
            }
        raise ValueError("slot must be one of: requirement, graph, brief, source, test, markdown, log")


__all__ = ["MANIFEST_SCHEMA", "WorkflowFilesModified", "WorkflowRecord", "WorkflowStore", "artifact_targets"]
