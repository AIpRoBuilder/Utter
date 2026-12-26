# SPDX-FileCopyrightText: 2026 FlowX contributors
# SPDX-License-Identifier: Apache-2.0
# FlowX-Origin: urn:uuid:ea62b8c8-902a-4eb4-a42e-e5412ed08466
# Upstream: https://github.com/AIpRoBuilder/FlowX
# Modified 2026-10-15: clarify builder-owned artifacts and reusable workflows.
# Modified 2026-10-15: document deferred batch orchestration and partial-update risks.
# Modified 2026-10-16: expose the AgentBuilder engine API (build_*, run_service) through one builder.
# Modified 2026-10-19: add evolve (workflow, one node, or judged) and list_nodes.
# Modified 2026-10-20: expose per-node user-guided repair through build_nodes/build_workflow/evolve.
# Modified 2026-11-01: repair gating is the default; answers can target the generated test.
# Modified 2026-11-03: expose workflow allocation and building an allocated workflow.
# Modified 2026-11-03: expose graph-only builds for allocated workflows.
# Modified 2026-11-11: allow an explicit workflow folder name during allocation.
# Modified 2026-11-22: expose the contract protocol of the two Utter entities (workflow builder and service
#   manager) instead of LLM-driven build methods; read methods keep their names and shapes.
# Modified 2026-11-23: expose begin_evolve, verify_workflow, and read_artifact for safe read-only access and edits.
# Modified 2026-11-26: expose describe_workflow for step descriptions and input formats.
# Modified 2026-12-07: normalize collection type imports for Ruff.
# Modified 2026-12-16: rebrand to Utter for the Utter distribution.
# Modified 2026-12-18: expose feedback-diagnosis and evaluation contract methods.
"""Python SDK: drive the Utter workflow builder as a coding agent, and run what it builds."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path
from threading import RLock
from typing import Any, Literal

from utter_core.agent_builder import AgentBuilder
from utter_core.builder import BuildSettings, WorkflowBuilder
from utter_core.service import ServiceManager


class UtterClient:
    """One workspace's workflow builder and service manager behind a single object.

    Utter writes no code itself. :meth:`begin_build` opens a build and returns *tasks*: contract
    packets that tell a coding agent what to produce (requirement, graph, one node). The agent
    answers each with :meth:`submit_task`; Utter audits and tests the artifacts, publishes
    versions and renders the service entrypoint. :meth:`get_build_state` and
    :meth:`get_build_events` show where the build is. Workflows live under
    ``<workspace>/workflows/<workflow_id>``.
    """

    def __init__(self, *, workspace: str | Path | None = None, settings: BuildSettings | None = None) -> None:
        configured_workspace = workspace or os.environ.get("UTTER_DEFAULT_WORKSPACE")
        self.workspace = Path(configured_workspace or ".utter_workspaces").expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self._settings = settings
        self._agent: AgentBuilder | None = None
        self._lock = RLock()

    def __enter__(self) -> UtterClient:
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()

    @property
    def agent(self) -> AgentBuilder:
        with self._lock:
            if self._agent is None:
                self._agent = AgentBuilder(self.workspace, settings=self._settings)
            return self._agent

    @property
    def builder(self) -> WorkflowBuilder:
        return self.agent.builder

    @property
    def services(self) -> ServiceManager:
        return self.agent.services

    # -- workflows --------------------------------------------------------------------------
    def create_workflow(self, name: str | None = None, brief: str = "") -> str:
        """Allocate an empty workflow, optionally using ``name`` as its folder and ID."""
        return self.builder.create_workflow(name, brief)["workflow_id"]

    def workflows(self) -> dict[str, dict[str, Any]]:
        """Ids, versions and unresolved errors of every workflow in the workspace."""
        return self.builder.catalog()

    def list_nodes(self, workflow_id: str) -> list[dict[str, Any]]:
        """The workflow's nodes as ``{"step_id", "node_id", "version"}``; ``node_id`` is None until built."""
        return self.builder.list_nodes(workflow_id)

    def artifacts(self, workflow_id: str) -> dict[str, Any]:
        """Read-only locations of a workflow's requirement, graph, nodes and main entrypoint."""
        return self.builder.artifacts(workflow_id)

    def describe_workflow(self, workflow_id: str) -> dict[str, Any]:
        """Purpose plus per-step descriptions, input formats, input modes and examples."""
        return self.builder.describe_workflow(workflow_id)

    def verify_workflow(self, workflow_id: str, *, include_service: bool = True) -> dict[str, Any]:
        """Verify Utter-owned workflow files against their recorded SHA-256 digests."""
        return self.builder.verify_workflow(workflow_id, include_service=include_service)

    def read_artifact(
        self, workflow_id: str, slot: str, *, node: str | None = None, version: int | None = None,
    ) -> dict[str, Any]:
        """Return verified read-only text for one Utter-owned artifact."""
        return self.builder.read_artifact(workflow_id, slot, node=node, version=version)

    # -- build & evolve protocol ------------------------------------------------------------
    def begin_build(self, workflow_id: str, intent: str = "", **options: Any) -> dict[str, Any]:
        """Open a build revision: the state plus ``next_tasks``; see :meth:`WorkflowBuilder.begin_build`."""
        return self.builder.begin_build(workflow_id, intent, **options)

    def begin_evolve(
        self,
        workflow_id: str,
        intent: str = "",
        *,
        scope: Literal["graph", "node"],
        node: str | None = None,
        update_requirement: bool = False,
        cascade: str = "revalidate",
        **options: Any,
    ) -> dict[str, Any]:
        """Open an edit revision (``scope='node'`` freezes topology; ``scope='graph'`` stages plan edits)."""
        return self.builder.begin_evolve(
            workflow_id, intent, scope=scope, node=node,
            update_requirement=update_requirement, cascade=cascade, **options,
        )

    def get_build_state(self, workflow_id: str) -> dict[str, Any]:
        return self.builder.get_build_state(workflow_id)

    def get_tasks(self, workflow_id: str, *, compact: bool = False) -> list[dict[str, Any]]:
        return self.builder.get_tasks(workflow_id, compact=compact)

    def submit_task(self, workflow_id: str, task_id: str, artifacts: Mapping[str, Any]) -> dict[str, Any]:
        return self.builder.submit_task(workflow_id, task_id, artifacts)

    def get_build_events(self, workflow_id: str, since: int = 0, limit: int = 200) -> dict[str, Any]:
        return self.builder.get_build_events(workflow_id, since, limit)

    def reopen_stage(self, workflow_id: str, stage: str, step_id: str | None = None, reason: str = "",
                     **options: Any) -> dict[str, Any]:
        return self.builder.reopen_stage(workflow_id, stage, step_id, reason, **options)

    def abort_build(self, workflow_id: str, reason: str = "") -> dict[str, Any]:
        return self.builder.abort_build(workflow_id, reason)

    def build_recovery_state(self, workflow_id: str) -> dict[str, Any]:
        """``input_required`` while open tasks wait for the agent, otherwise ``clear``."""
        return self.builder.build_recovery_state(workflow_id)

    def build(
        self,
        workflow_id: str,
        intent: str,
        solve: Callable[[dict[str, Any]], Mapping[str, Any]],
        *,
        max_turns: int = 200,
        **options: Any,
    ) -> dict[str, Any]:
        """Run a build to its end, answering every task with ``solve(task) -> artifacts``.

        Returns the final build state; check its ``status`` (``completed`` or ``failed``).
        """
        self.begin_build(workflow_id, intent, **options)
        for _ in range(max_turns):
            tasks = self.get_tasks(workflow_id)
            if not tasks:
                return self.get_build_state(workflow_id)
            task = tasks[0]
            self.submit_task(workflow_id, task["task_id"], solve(task))
        raise RuntimeError(f"build of {workflow_id} did not finish within {max_turns} turns")

    # -- services ---------------------------------------------------------------------------
    def run_service(self, workflow_id: str, **options: Any) -> dict[str, Any]:
        """Start (or restart) the workflow's main entrypoint as a service; returns its status."""
        return self.services.run_service(workflow_id, **options)

    def stop_service(self, workflow_id: str) -> dict[str, Any]:
        return self.services.stop_service(workflow_id)

    def stop_all_services(self) -> None:
        """Stop managed services without waiting for anything else."""
        with self._lock:
            agent = self._agent
        if agent is not None:
            agent.services.stop_all()

    def service_status(self, workflow_id: str) -> dict[str, Any]:
        return self.services.status(workflow_id)

    def run_step(
        self, workflow_id: str, step_id: str, input: Any = None, *,
        include_events: bool = True, event_limit: int = 0, **options: Any,
    ) -> dict[str, Any]:
        """Send one step's input; ``status`` is ``completed``, ``input_required`` (may include ``awaiting.action``), or ``failed``."""
        return self.services.run_step(
            workflow_id, step_id, input, include_events=include_events, event_limit=event_limit, **options,
        )

    def reset_session(self, workflow_id: str, session_id: str = "") -> dict[str, Any]:
        return self.services.reset_session(workflow_id, session_id)

    def list_runs(self, workflow_id: str, limit: int = 20) -> list[dict[str, Any]]:
        return self.services.list_runs(workflow_id, limit)

    def get_run(self, workflow_id: str, run_id: str = "latest") -> dict[str, Any]:
        return self.services.get_run(workflow_id, run_id)

    def evidence(self, workflow_id: str, run_id: str = "latest") -> dict[str, Any]:
        """Run journal and service log tail to pass as ``runtime_evidence`` to :meth:`begin_build`."""
        return self.services.evidence(workflow_id, run_id)

    def get_run_trace(self, workflow_id: str, run_id: str = "latest") -> dict[str, Any]:
        """Structured per-step trace of one run (inputs, dependencies, outputs, state access)."""
        return self.builder.get_run_trace(workflow_id, run_id)

    # -- feedback, backward attribution, evaluation and improvement ----------------------------
    def record_feedback(
        self, workflow_id: str, text: str, *, source: str = "user_feedback", feedback_id: str | None = None,
    ) -> dict[str, Any]:
        """Store a free-text feedback record."""
        return self.builder.record_feedback(workflow_id, text, source=source, feedback_id=feedback_id)

    def begin_attribution(
        self,
        workflow_id: str,
        feedback_id: str | None = None,
        *,
        run_id: str = "latest",
        target: Any = None,
        targets: Any = None,
        requirements: Any = None,
        expected: Any = None,
        budget: Mapping[str, Any] | None = None,
        trace: Mapping[str, Any] | None = None,
        strategies: Any = None,
    ) -> dict[str, Any]:
        """Start backward attribution; returns the next agent contract or the final Diagnosis."""
        return self.builder.begin_attribution(
            workflow_id, feedback_id, run_id=run_id, target=target, targets=targets,
            requirements=requirements, expected=expected, budget=budget, trace=trace, strategies=strategies,
        )

    def submit_attribution(
        self,
        workflow_id: str,
        session_id: str,
        submission: Mapping[str, Any],
        *,
        strategies: Any = None,
    ) -> dict[str, Any]:
        """Submit an agent answer for the current attribution contract and continue the search."""
        return self.builder.submit_attribution(workflow_id, session_id, submission, strategies=strategies)

    def get_attribution_state(self, workflow_id: str, session_id: str) -> dict[str, Any]:
        """Reduced attribution-session state, pending contract or Diagnosis."""
        return self.builder.get_attribution_state(workflow_id, session_id)

    def stop_attribution(self, workflow_id: str, session_id: str, reason: str = "") -> dict[str, Any]:
        """Stop an attribution session and record a partial Diagnosis."""
        return self.builder.stop_attribution(workflow_id, session_id, reason)

    def create_eval_suite(
        self,
        workflow_id: str,
        suite_id: str | None = None,
        *,
        version: int = 1,
        criteria: Any = (),
        cases: Any = (),
        description: str = "",
        aggregation_policy: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create an immutable versioned eval suite under ``evals/suites/``."""
        return self.builder.create_eval_suite(
            workflow_id, suite_id, version=version, criteria=criteria, cases=cases,
            description=description, aggregation_policy=aggregation_policy,
        )

    def begin_evaluation(
        self,
        workflow_id: str,
        *,
        feedback_id: str | None = None,
        suite_id: str | None = None,
        suite_version: int | None = None,
        run_id: str = "latest",
        expected: Any = None,
        trace: Mapping[str, Any] | None = None,
        evaluator: Any = None,
    ) -> dict[str, Any]:
        """Ask an evaluator to score a run; returns its contract or its report."""
        return self.builder.begin_evaluation(
            workflow_id, feedback_id=feedback_id, suite_id=suite_id, suite_version=suite_version,
            run_id=run_id, expected=expected, trace=trace, evaluator=evaluator,
        )

    def submit_evaluation(
        self, workflow_id: str, evaluation_id: str, submission: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Submit agent evaluation results for a pending evaluation."""
        return self.builder.submit_evaluation(workflow_id, evaluation_id, submission)

    def begin_improvement(
        self,
        workflow_id: str,
        intent: str = "",
        *,
        suite_id: str,
        suite_version: int | None = None,
        run_id: str = "latest",
        feedback_id: str = "",
        diagnosis_id: str = "",
        diagnosis: Mapping[str, Any] | None = None,
        target: str | None = None,
        budget: Mapping[str, Any] | None = None,
        min_gain: float | None = None,
        trace: Mapping[str, Any] | None = None,
        expected: Any = None,
    ) -> dict[str, Any]:
        """Start an improvement session from a Diagnosis and return its first candidate task."""
        return self.builder.begin_improvement(
            workflow_id, intent, suite_id=suite_id, suite_version=suite_version, run_id=run_id,
            feedback_id=feedback_id, diagnosis_id=diagnosis_id, diagnosis=diagnosis, target=target,
            budget=budget, min_gain=min_gain, trace=trace, expected=expected,
        )

    def get_improvement_state(self, workflow_id: str, session_id: str) -> dict[str, Any]:
        return self.builder.get_improvement_state(workflow_id, session_id)

    def submit_candidate(
        self,
        workflow_id: str,
        session_id: str,
        *,
        artifacts: Mapping[str, Any] | None = None,
        node_artifacts: Mapping[str, Mapping[str, Any]] | None = None,
        graph: Any = None,
        kind: str | None = None,
        target: str | None = None,
        task_id: str | None = None,
        evaluator: Any = None,
    ) -> dict[str, Any]:
        """Validate/evaluate a candidate overlay and promote it only when the gate passes."""
        return self.builder.submit_candidate(
            workflow_id, session_id, artifacts=artifacts, node_artifacts=node_artifacts,
            graph=graph, kind=kind, target=target, task_id=task_id, evaluator=evaluator,
        )

    def stop_improvement(self, workflow_id: str, session_id: str, reason: str = "") -> dict[str, Any]:
        return self.builder.stop_improvement(workflow_id, session_id, reason)

    def close(self) -> None:
        """Stop the services started here and abort open builds; safe to call repeatedly."""
        with self._lock:
            agent, self._agent = self._agent, None
        if agent is not None:
            agent.close()
