# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""Evaluator abstraction: agent-driven evaluation contract and report aggregation."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from utter_core.evaluate.evaluation_request import EvaluationRequest
from utter_core.evaluate.evaluation_result import EvaluationResult


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Evaluator:
    """Base evaluator; subclasses may return a submission or defer to an agent contract."""

    name = "agent"

    def evaluate(self, request: EvaluationRequest) -> Mapping[str, Any] | None:
        """Return a submission (``{results, baseline_results}``) or ``None`` to ask the host agent."""
        return None

    def contract(self, request: EvaluationRequest) -> dict[str, Any]:
        from utter_core.builder.contracts import contract_text

        return {
            "evaluation_id": request.evaluation_id,
            "stage": "evaluation",
            "contract": {
                "version": "evaluation-1",
                "instructions": contract_text("evaluation"),
                "schema": {
                    "results": [{
                        "criterion_id": "str",
                        "score": "float between 0 and 1",
                        "pass": "bool",
                        "evidence": "any",
                    }],
                    "baseline_results": "same shape as results when baseline_result is present",
                },
            },
            "context": {
                "feedback": request.feedback,
                "criteria": [criterion.to_dict() for criterion in request.criteria],
                "true_result": request.expected,
                "current_result": request.current,
                "baseline_result": request.baseline,
                "run_id": request.run_id,
                "workflow_id": request.workflow_id,
                "workflow_version": request.workflow_version,
                "candidate_id": request.candidate_id,
                "epoch": request.epoch,
            },
            "submit": {"slots": [
                {"name": "results", "required": True},
                {"name": "baseline_results", "required": request.baseline is not None},
            ]},
        }

    def collect(self, request: EvaluationRequest, submission: Mapping[str, Any] | None) -> dict[str, Any]:
        submission = submission or {}
        candidate = self._report(request, request.evaluation_id, submission.get("results"))
        baseline_items = submission.get("baseline_results")
        baseline = (
            self._report(request, f"{request.evaluation_id}-baseline", baseline_items)
            if baseline_items is not None else None
        )
        return {"candidate": candidate, "baseline": baseline}

    def _report(self, request: EvaluationRequest, eval_id: str, items: Any) -> dict[str, Any]:
        results = EvaluationResult.collect(eval_id, items or [], evaluator=self.name)
        criteria = {criterion.id: criterion for criterion in request.criteria}
        criterion_scores: dict[str, dict[str, Any]] = {}
        counts: dict[str, int] = {}
        for result in results:
            entry = criterion_scores.setdefault(result.criterion_id, {
                "score": 0.0,
                "pass": True,
                "blocking": criteria[result.criterion_id].blocking if result.criterion_id in criteria else False,
                "evaluable": True,
            })
            counts[result.criterion_id] = counts.get(result.criterion_id, 0) + 1
            entry["score"] += (result.score - entry["score"]) / counts[result.criterion_id]
            entry["pass"] = entry["pass"] and result.passed

        def weight(criterion_id: str) -> float:
            return criteria[criterion_id].weight if criterion_id in criteria else 1.0

        total_weight = sum(weight(result.criterion_id) for result in results)
        overall = (
            sum(result.score * weight(result.criterion_id) for result in results) / total_weight
            if total_weight else 0.0
        )
        blocking_ids = [criterion.id for criterion in request.criteria if criterion.blocking]
        blocking_passed = bool(results) and (
            all(criterion_scores.get(cid, {}).get("pass") for cid in blocking_ids)
            if blocking_ids else all(result.passed for result in results)
        )
        return {
            "schema_version": 1,
            "eval_id": eval_id,
            "evaluator": self.name,
            "workflow_id": request.workflow_id,
            "workflow_version": request.workflow_version,
            "run_id": request.run_id,
            "candidate_id": request.candidate_id,
            "feedback": request.feedback,
            "suite_id": request.epoch.get("suite_id"),
            "suite_version": request.epoch.get("suite_version"),
            "epoch": dict(request.epoch),
            "results": [result.to_dict() for result in results],
            "criterion_scores": criterion_scores,
            "overall_score": overall,
            "blocking_passed": blocking_passed,
            "evaluable": bool(results),
            "created_at": _now(),
        }


__all__ = ["Evaluator"]
