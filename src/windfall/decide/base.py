"""Decider contract and standard bounded judgment questions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, Sequence, runtime_checkable

from ..core.types import Frame

QuestionKind = Literal["predicate", "score", "choice"]


@dataclass(frozen=True)
class Question:
    """Bounded judgment question answered by a Decider backend."""

    name: str
    kind: QuestionKind
    instructions: str
    options: tuple[str, ...] | None = None
    levels: int | None = None


@dataclass(frozen=True)
class Answer:
    """Structured response to a ``Question``."""

    name: str
    kind: QuestionKind
    probability: float | None = None
    score: float | None = None
    choice: str | None = None
    reason: str = ""
    latency_ms: float = 0.0
    backend: str = ""


@runtime_checkable
class Decider(Protocol):
    """Fast judgment interface used for risk, completion, and replanning checks."""

    name: str

    async def decide(
        self,
        questions: Sequence[Question],
        *,
        text: str = "",
        images: Sequence[Frame] = (),
    ) -> list[Answer]: ...


def step_done_question() -> Question:
    return Question(
        name="step_done",
        kind="predicate",
        instructions=(
            "Given the latest screenshot and claimed summary in the text, has the requested task "
            "actually completed on screen?"
        ),
    )


def risk_question(levels: int = 10) -> Question:
    return Question(
        name="risk",
        kind="score",
        levels=levels,
        instructions=(
            "Rate from 0 to 10 whether this desktop action is irreversible and high-risk "
            "(sending messages/emails, deleting files, financial purchases, entering credentials). "
            "Ordinary navigation, clicks, typing into search boxes, and scrolling are 0-2."
        ),
    )


def needs_replan_question() -> Question:
    return Question(
        name="needs_replan",
        kind="predicate",
        instructions=(
            "Given the latest screenshot and plan context, did an unexpected popup, error dialog, "
            "or window change invalidate the remaining steps?"
        ),
    )


def addressed_to_agent_question() -> Question:
    return Question(
        name="addressed_to_agent",
        kind="predicate",
        instructions="Is this utterance addressed to the desktop assistant rather than background speech?",
    )
