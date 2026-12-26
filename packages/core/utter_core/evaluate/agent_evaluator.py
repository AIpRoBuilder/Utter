# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""AgentEvaluator: the default contract-driven evaluator."""

from __future__ import annotations

from utter_core.evaluate.evaluator import Evaluator


class AgentEvaluator(Evaluator):
    name = "agent"


__all__ = ["AgentEvaluator"]
