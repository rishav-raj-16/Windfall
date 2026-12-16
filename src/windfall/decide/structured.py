"""Structured JSON decider delegating bounded judgments to any Provider."""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any, Sequence

from ..core.types import Frame
from ..providers.base import Message, Provider
from .base import Answer, Question
from .heuristic import HeuristicDecider

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I | re.M)


def _extract_json(raw: str) -> dict[str, Any]:
    cleaned = _FENCE_RE.sub("", raw.strip()).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        cleaned = cleaned[start : end + 1]
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Decider JSON root must be an object")
    return parsed


class StructuredDecider:
    """Runs bounded JSON judgments on a streaming Provider with heuristic fallback."""

    def __init__(
        self,
        provider: Provider,
        *,
        timeout_s: float = 5.0,
        fallback: HeuristicDecider | None = None,
    ) -> None:
        self.provider = provider
        self.name = f"structured:{provider.name}"
        self.timeout_s = float(timeout_s)
        self._fallback = fallback or HeuristicDecider()

    def _build_messages(self, questions: Sequence[Question], text: str) -> list[Message]:
        spec_lines = []
        for q in questions:
            if q.kind == "predicate":
                schema = '{"probability": 0.0..1.0, "reason": "..."}'
            elif q.kind == "score":
                levels = q.levels or 10
                schema = f'{{"score": 0..{levels}, "reason": "..."}}'
            else:
                schema = f'{{"choice": one of {list(q.options or ())}, "reason": "..."}}'
            spec_lines.append(f'- "{q.name}" ({q.kind}): {q.instructions} Output schema: {schema}')

        sys_msg = (
            "You are a fast binary/numeric classifier for a Windows desktop agent. "
            "Reply with ONE valid JSON object keyed by each question name. No extra prose."
        )
        user_msg = (
            "Questions:\n"
            + "\n".join(spec_lines)
            + ("\n\nContext:\n" + text if text.strip() else "")
        )
        return [Message("system", sys_msg), Message("user", user_msg)]

    async def decide(
        self,
        questions: Sequence[Question],
        *,
        text: str = "",
        images: Sequence[Frame] = (),
    ) -> list[Answer]:
        t0 = time.perf_counter()
        messages = self._build_messages(questions, text)

        async def _collect() -> str:
            chunks: list[str] = []
            async for delta in self.provider.stream(messages, images=images, max_tokens=220):
                chunks.append(delta)
            return "".join(chunks)

        try:
            raw = await asyncio.wait_for(_collect(), timeout=self.timeout_s)
            data = _extract_json(raw)
        except Exception:
            return await self._fallback.decide(questions, text=text, images=images)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        fallback_map: dict[str, Answer] | None = None
        out: list[Answer] = []

        for q in questions:
            item = data.get(q.name)
            if not isinstance(item, dict):
                if fallback_map is None:
                    fb = await self._fallback.decide(questions, text=text, images=images)
                    fallback_map = {a.name: a for a in fb}
                out.append(fallback_map[q.name])
                continue

            reason = str(item.get("reason") or "")[:200]
            if q.kind == "predicate":
                prob = max(0.0, min(1.0, float(item.get("probability", 0.5))))
                out.append(
                    Answer(
                        name=q.name,
                        kind=q.kind,
                        probability=prob,
                        reason=reason,
                        latency_ms=elapsed_ms,
                        backend=self.name,
                    )
                )
            elif q.kind == "score":
                top = float(q.levels or 10)
                score = max(0.0, min(top, float(item.get("score", 0.0))))
                out.append(
                    Answer(
                        name=q.name,
                        kind=q.kind,
                        score=score,
                        reason=reason,
                        latency_ms=elapsed_ms,
                        backend=self.name,
                    )
                )
            else:
                choice = str(item.get("choice") or (q.options[0] if q.options else ""))
                out.append(
                    Answer(
                        name=q.name,
                        kind=q.kind,
                        choice=choice,
                        reason=reason,
                        latency_ms=elapsed_ms,
                        backend=self.name,
                    )
                )
        return out
