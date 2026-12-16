"""Offline scripted provider for zero-key demos and deterministic tests."""

from __future__ import annotations

import asyncio
from typing import AsyncIterator, Sequence

from ..core.types import Frame
from .base import Message, StreamTiming

_DEMO_TURNS: list[list[str]] = [
    [
        'say "Running Windfall offline demo..."\n',
        "move 640 360\n",
        "wait 50\n",
        'done "Offline dry-run demo completed"\n',
    ]
]

_TOUR_TURNS: list[list[str]] = [
    [
        'say "Welcome to Windfall — live Windows AI overlay active"\n',
        'point 640 320 "Vision & UIA Target Reticle"\n',
        "wait 650\n",
        'point 640 695 "Taskbar & App Launch Zone"\n',
        "wait 650\n",
        'say "Press Esc once to clear highlights, or Esc twice to halt instantly"\n',
        "wait 500\n",
        'done "Interactive visual product tour completed"\n',
    ]
]


class FakeProvider:
    """Scripted provider yielding deterministic lines without network access."""

    supports_images = True
    is_scripted = True

    def __init__(
        self,
        model: str = "demo",
        *,
        turns: Sequence[Sequence[str]] | None = None,
        chunk_delay_s: float | None = None,
    ) -> None:
        self.model = model
        self.name = f"fake:{model}"
        default_turns = _TOUR_TURNS if model == "tour" else _DEMO_TURNS
        self._turns = (
            [list(t) for t in turns] if turns is not None else [list(t) for t in default_turns]
        )
        self._turn_idx = 0
        default_delay = 0.18 if (model == "tour" and turns is None) else 0.0
        self._chunk_delay_s = float(default_delay if chunk_delay_s is None else chunk_delay_s)
        self.timing = StreamTiming()
        self.recorded_messages: list[list[Message]] = []

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        images: Sequence[Frame] = (),
        max_tokens: int = 600,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        self.recorded_messages.append(list(messages))
        self.timing.mark_headers()

        idx = min(self._turn_idx, len(self._turns) - 1) if self._turns else 0
        chunks = self._turns[idx] if self._turns else ['done "No scripted turns"\n']
        self._turn_idx += 1

        for chunk in chunks:
            if self._chunk_delay_s > 0:
                await asyncio.sleep(self._chunk_delay_s)
            self.timing.mark_token()
            yield chunk
        self.timing.mark_done()
