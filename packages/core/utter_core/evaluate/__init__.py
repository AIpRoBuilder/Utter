# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""Evaluation layer: criteria, feedback, versioned suites and the evaluator abstraction."""

from utter_core.evaluate.criterion import Criterion
from utter_core.evaluate.eval_case import EvalCase
from utter_core.evaluate.eval_suite import EVALUATOR_VERSION, EvalSuite
from utter_core.evaluate.evaluation_request import EvaluationRequest
from utter_core.evaluate.evaluation_result import EvaluationResult
from utter_core.evaluate.agent_evaluator import AgentEvaluator
from utter_core.evaluate.evaluator import Evaluator
from utter_core.evaluate.feedback import FeedbackRecord

__all__ = [
    "AgentEvaluator",
    "Criterion",
    "EVALUATOR_VERSION",
    "EvalCase",
    "EvalSuite",
    "EvaluationRequest",
    "EvaluationResult",
    "Evaluator",
    "FeedbackRecord",
]
