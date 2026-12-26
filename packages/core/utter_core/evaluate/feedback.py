# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""FeedbackRecord: raw user feedback plus its optional target set."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from utter_core.localize.record import Record
from utter_core.localize.target_set import TargetSet


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class FeedbackRecord(Record):
    feedback_id: str
    workflow_id: str
    text: str
    source: str = "user_feedback"
    target_set: TargetSet | None = None
    created_at: str = field(default_factory=_now)


__all__ = ["FeedbackRecord"]
