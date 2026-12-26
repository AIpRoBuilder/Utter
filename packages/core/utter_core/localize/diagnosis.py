# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""Diagnosis: structured output of one backward attribution session."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from utter_core.localize.finding import Finding
from utter_core.localize.record import Record


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Diagnosis(Record):
    diagnosis_id: str
    status: str
    workflow_id: str
    run_id: str
    workflow_version: int = 0
    target_id: str = ""
    findings: list[Finding] = field(default_factory=list)
    unresolved_requirements: list[str] = field(default_factory=list)
    search_budget_used: int = 0
    attribution_depth: int = 0
    stop_reason: str = ""
    strategies: dict[str, str] = field(default_factory=dict)
    evaluation: dict[str, Any] | None = None
    trace_ref: str = ""
    created_at: str = field(default_factory=_now)


__all__ = ["Diagnosis"]
