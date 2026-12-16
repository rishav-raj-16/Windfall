"""Zero-latency offline heuristic decider used as default and fallback."""

from __future__ import annotations

import re
import time
from typing import Sequence

from ..core.types import Frame
from .base import Answer, Question

_HIGH_RISK_RE = re.compile(
    r"\b(?:send|delete|remove|trash|erase|pay|purchase|buy|checkout|transfer|submit|wire|"
    r"password|credential|authorize|shift\+delete|ctrl\+enter|alt\+s)\b",
    re.I,
)
_BACKOUT_RE = re.compile(r"\b(?:cancel|close|back|dismiss|keep)\b", re.I)
_REPLAN_RE = re.compile(r"\b(?:unexpected|error|failed|denied|blocked|modal|dialog)\b", re.I)
_FAILURE_RE = re.compile(r"\b(?:error|failed|denied|blocked|rejected|unable|not found)\b", re.I)


class HeuristicDecider:
    """Offline keyword/pattern decider with zero network calls."""

    name = "heuristic"

    async def decide(
        self,
        questions: Sequence[Question],
        *,
        text: str = "",
        images: Sequence[Frame] = (),
    ) -> list[Answer]:
        t0 = time.perf_counter()
        answers: list[Answer] = []
        low = text.strip().lower()

        for q in questions:
            if q.name == "risk":
                if _HIGH_RISK_RE.search(low) and not _BACKOUT_RE.search(low):
                    score = 8.0
                    reason = "offline heuristic matched high-risk keyword"
                else:
                    score = 1.0
                    reason = "offline heuristic low risk"
                answers.append(
                    Answer(
                        name=q.name,
                        kind=q.kind,
                        score=score,
                        reason=reason,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        backend=self.name,
                    )
                )
            elif q.name == "step_done":
                if _FAILURE_RE.search(low):
                    prob = 0.2
                elif low:
                    prob = 0.85
                else:
                    prob = 0.5
                answers.append(
                    Answer(
                        name=q.name,
                        kind=q.kind,
                        probability=prob,
                        reason="offline heuristic completion check",
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        backend=self.name,
                    )
                )
            elif q.name == "needs_replan":
                prob = 0.8 if _REPLAN_RE.search(low) else 0.1
                answers.append(
                    Answer(
                        name=q.name,
                        kind=q.kind,
                        probability=prob,
                        reason="offline heuristic replan check",
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        backend=self.name,
                    )
                )
            elif q.kind == "choice":
                choice = q.options[0] if q.options else ""
                answers.append(
                    Answer(
                        name=q.name,
                        kind=q.kind,
                        choice=choice,
                        reason="offline heuristic default choice",
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        backend=self.name,
                    )
                )
            else:
                prob = 0.85 if len(low.split()) >= 2 else 0.2
                answers.append(
                    Answer(
                        name=q.name,
                        kind=q.kind,
                        probability=prob,
                        reason="offline heuristic predicate",
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        backend=self.name,
                    )
                )

        return answers
