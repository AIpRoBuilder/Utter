# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""TargetRequirement: one stable requirement extracted from user feedback."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from utter_core.localize.record import Record


@dataclass
class TargetRequirement(Record):
    requirement_id: str
    description: str
    severity: str = "medium"
    confidence: float = 0.8
    validator: str = "human_or_llm_judgment"
    original_text: str = ""

    @classmethod
    def from_list(cls, items: Any) -> list["TargetRequirement"]:
        if isinstance(items, Mapping):
            items = items.get("global_constraints") or []
        return [
            item if isinstance(item, cls) else cls.from_dict(item)
            for item in (items or []) if isinstance(item, (Mapping, cls))
        ]


__all__ = ["TargetRequirement"]
