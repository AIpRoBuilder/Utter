# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""ExpectedInputResult: backward-inferred input requirement for one node."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from utter_core.localize.record import Record


@dataclass
class ExpectedInputResult(Record):
    expected_input: Any = None
    required_fields: list[Any] = field(default_factory=list)
    input_delta: list[Any] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    confidence: float = 0.0


__all__ = ["ExpectedInputResult"]
