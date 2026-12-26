# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""VersionGate: hard checks, epoch-scoped comparison and atomic promotion."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from utter_core.builder.store import WorkflowStore

_EPSILON = 1e-9


@dataclass
class VersionGate:
    """The only path from a candidate overlay to an active workflow version."""

    min_gain: float = 0.0
    name: str = "utter-version-gate-1"

    @staticmethod
    def hard_report(candidate: Mapping[str, Any]) -> dict[str, Any]:
        checks = dict(candidate.get("hard_checks") or {})
        findings = list(candidate.get("findings") or [])
        test = candidate.get("test")
        test_ok = bool(test.get("ok")) if isinstance(test, Mapping) else bool(checks.get("test", True))
        report = {
            "contract_ok": bool(checks.get("contract", True)) and not findings,
            "test_ok": test_ok,
            "runtime_ok": bool(checks.get("runtime", True)),
            "graph_ok": bool(checks.get("graph", True)),
        }
        report["ok"] = all(report.values())
        return report

    def compare(
        self,
        candidate: Mapping[str, Any],
        baseline: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        if baseline is None:
            return {"better": False, "reason": "baseline_evaluation_missing", "delta": 0.0}
        if candidate.get("epoch") != baseline.get("epoch"):
            return {"better": False, "reason": "epoch_mismatch", "delta": 0.0}
        for criterion_id, base in (baseline.get("criterion_scores") or {}).items():
            if not isinstance(base, Mapping) or not base.get("blocking"):
                continue
            cand = (candidate.get("criterion_scores") or {}).get(criterion_id)
            if not isinstance(cand, Mapping):
                return {
                    "better": False,
                    "reason": "blocking_regression",
                    "criterion_id": criterion_id,
                    "delta": 0.0,
                }
            if (
                float(cand.get("score") or 0.0) + _EPSILON < float(base.get("score") or 0.0)
                or (base.get("pass") and not cand.get("pass"))
            ):
                return {
                    "better": False,
                    "reason": "blocking_regression",
                    "criterion_id": criterion_id,
                    "delta": 0.0,
                }
        if candidate.get("blocking_passed") is False:
            return {"better": False, "reason": "blocking_failed", "delta": 0.0}
        delta = float(candidate.get("overall_score") or 0.0) - float(baseline.get("overall_score") or 0.0)
        if delta <= self.min_gain + _EPSILON:
            return {"better": False, "reason": "no_improvement", "delta": delta}
        return {"better": True, "reason": "better", "delta": delta}

    def evaluate(
        self,
        candidate: Mapping[str, Any],
        candidate_report: Mapping[str, Any] | None,
        baseline_report: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        hard = self.hard_report(candidate)
        if not hard["ok"]:
            return {"gate": self.name, "decision": "rejected", "reason": "hard_gate_failed", "hard": hard}
        if candidate_report is None:
            return {"gate": self.name, "decision": "rejected", "reason": "candidate_not_evaluated", "hard": hard}
        comparison = self.compare(candidate_report, baseline_report)
        return {
            "gate": self.name,
            "decision": "promote" if comparison.get("better") else "rejected",
            "reason": comparison.get("reason"),
            "hard": hard,
            "comparison": comparison,
            "epoch": candidate_report.get("epoch"),
            "candidate_eval_id": candidate_report.get("eval_id"),
            "baseline_eval_id": baseline_report.get("eval_id") if baseline_report else None,
            "overall_score": candidate_report.get("overall_score"),
            "baseline_score": baseline_report.get("overall_score") if baseline_report else None,
        }

    def apply(
        self,
        store: "WorkflowStore",
        candidate_id: str,
        decision: Mapping[str, Any],
    ) -> dict[str, Any]:
        if decision.get("decision") != "promote":
            return {"candidate_id": candidate_id, "promoted": False, "decision": decision.get("decision")}
        return store.promote_candidate(candidate_id, decision)


__all__ = ["VersionGate"]
