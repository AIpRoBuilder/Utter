# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""Criterion: one evaluation standard for a workflow target."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from utter_core.localize.record import Record


@dataclass
class Criterion(Record):
    id: str
    target: str = "workflow_final"
    statement: str = ""
    weight: float = 1.0
    blocking: bool = False
    requirement_ids: list[str] = field(default_factory=list)

    @classmethod
    def from_list(cls, items: Any) -> list["Criterion"]:
        return [item if isinstance(item, cls) else cls.from_dict(item) for item in (items or [])]


__all__ = ["Criterion"]
