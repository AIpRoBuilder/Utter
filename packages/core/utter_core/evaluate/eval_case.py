# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""EvalCase: one evaluation case drawn from a recorded run or explicit inputs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from utter_core.localize.record import Record


@dataclass
class EvalCase(Record):
    case_id: str
    source_run_id: str | None = None
    inputs: Any = None
    split: str = "search"
    weight: float = 1.0


__all__ = ["EvalCase"]
