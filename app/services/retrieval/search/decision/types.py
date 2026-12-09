"""Typed questions and answers shared by every decision-judge backend.

The shapes follow the Jev request/response contract (``state`` plus a map of
typed ``questions``), so a hosted Jev judge and a self-hosted logprob judge are
interchangeable behind :class:`DecisionJudge`. Each question is answered
independently against the same state; probabilities come from token scores,
never from generated text.
"""

from __future__ import annotations

import math
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

State = str | dict[str, Any] | list[Any]


class NoulQuestion(BaseModel):
    """Yes/no question; the answer is P(yes)."""

    type: Literal["noul"] = "noul"
    instructions: str
    criteria: dict[str, str] | None = None


class ChoiceQuestion(BaseModel):
    """Pick one option; the answer is a distribution over option keys."""

    type: Literal["choice"] = "choice"
    instructions: str
    criteria: dict[str, str | None] = Field(min_length=1, max_length=255)


class ScoreQuestion(BaseModel):
    """Ordered levels, lowest first; the answer is a distribution over level indexes."""

    type: Literal["score"] = "score"
    instructions: str
    criteria: list[str] = Field(min_length=2, max_length=10)


Question = NoulQuestion | ChoiceQuestion | ScoreQuestion


class NoulAnswer(BaseModel):
    type: Literal["noul"] = "noul"
    noul: float


class ChoiceAnswer(BaseModel):
    type: Literal["choice"] = "choice"
    choice: str
    probabilities: dict[str, float]
    confidence: float


class ScoreAnswer(BaseModel):
    type: Literal["score"] = "score"
    score: float
    probabilities: dict[str, float]
    confidence: float


Answer = NoulAnswer | ChoiceAnswer | ScoreAnswer


class DecisionJudgeError(RuntimeError):
    """The backend could not answer; callers fall back to the regular retrieval path."""


@runtime_checkable
class DecisionJudge(Protocol):
    """Answers many typed questions about one shared state in a single round."""

    model_name: str

    async def decide(self, state: State, questions: dict[str, Question]) -> dict[str, Answer]: ...


def concentration(probabilities: list[float]) -> float:
    """One minus normalised entropy: 1 for a certain answer, 0 for a uniform one."""
    if len(probabilities) < 2:
        return 1.0
    entropy = -sum(p * math.log(p) for p in probabilities if p > 0.0)
    return max(0.0, 1.0 - entropy / math.log(len(probabilities)))
