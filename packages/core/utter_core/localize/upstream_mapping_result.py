# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""UpstreamMappingResult: producer tasks mapped from expected input requirements."""

from __future__ import annotations

from dataclasses import dataclass, field

from utter_core.localize.attribution_task import AttributionTask
from utter_core.localize.record import Record


@dataclass
class UpstreamMappingResult(Record):
    tasks: list[AttributionTask] = field(default_factory=list)
    unmapped_fields: list[str] = field(default_factory=list)


__all__ = ["UpstreamMappingResult"]
