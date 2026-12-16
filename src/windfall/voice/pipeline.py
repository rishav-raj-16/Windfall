"""Streaming voice pipeline: VAD segmentation -> partial/final STT -> intent gating."""

from __future__ import annotations

import asyncio
import inspect
import time
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator, Awaitable, Callable, Literal

from ..decide.base import Decider, addressed_to_agent_question
from .stt import STTBackend, read_wav_pcm16
from .vad import EnergyVAD

VoiceEventKind = Literal["partial", "intent", "final", "ignored", "error"]
TranscriptCallback = Callable[[str], Awaitable[None] | None]


@dataclass(frozen=True)
class VoiceEvent:
    """Observable event produced by ``VoicePipeline``."""

    kind: VoiceEventKind
    text: str
    timestamp: float
    probability: float | None = None


class VoicePipeline:
    """Runs EnergyVAD + STT + optional Decider addressing checks over audio chunks."""

    def __init__(
        self,
        stt: STTBackend,
        decider: Decider | None = None,
        *,
        sample_rate: int = 16000,
        partial_interval_s: float = 1.0,
        act_threshold: float = 0.7,
        min_words_for_intent: int = 3,
        language: str = "",
        on_intent: TranscriptCallback | None = None,
        on_final: TranscriptCallback | None = None,
    ) -> None:
        self.stt = stt
        self.decider = decider
        self.sample_rate = int(sample_rate)
        self.partial_interval_s = float(partial_interval_s)
        self.act_threshold = float(act_threshold)
        self.min_words_for_intent = int(min_words_for_intent)
        self.language = language
        self.on_intent = on_intent
        self.on_final = on_final
        self.events: list[VoiceEvent] = []

    async def _emit(self, cb: TranscriptCallback | None, text: str) -> None:
        if cb is None:
            return
        res = cb(text)
        if inspect.isawaitable(res):
            await res

    async def _is_addressed(self, text: str) -> float:
        if self.decider is None:
            return 1.0
        try:
            ans = await asyncio.wait_for(
                self.decider.decide([addressed_to_agent_question()], text=text),
                timeout=4.0,
            )
            if ans and ans[0].probability is not None:
                return float(ans[0].probability)
        except Exception:
            pass
        return 1.0

    async def run(self, chunks: AsyncIterator[tuple[bytes, int]]) -> list[VoiceEvent]:
        """Process streaming audio chunks until EOF, returning emitted VoiceEvents."""
        vad = EnergyVAD(sample_rate=self.sample_rate)
        t0 = time.monotonic()
        last_partial_t = 0.0
        fired_intent = False
        latest_rate = self.sample_rate

        async def _handle_end(pcm: bytes, rate: int) -> None:
            nonlocal fired_intent
            try:
                text = (await self.stt.transcribe(pcm, rate, language=self.language)).strip()
            except Exception as exc:
                self.events.append(VoiceEvent("error", str(exc), time.monotonic() - t0))
                fired_intent = False
                return
            if not text:
                fired_intent = False
                return
            prob = await self._is_addressed(text)
            if prob < self.act_threshold:
                self.events.append(VoiceEvent("ignored", text, time.monotonic() - t0, prob))
                fired_intent = False
                return
            self.events.append(VoiceEvent("final", text, time.monotonic() - t0, prob))
            await self._emit(self.on_final, text)
            fired_intent = False

        async for pcm, rate in chunks:
            latest_rate = rate
            if vad.sample_rate != rate:
                vad = EnergyVAD(sample_rate=rate)
            for ev in vad.feed(pcm):
                if ev.kind == "start":
                    last_partial_t = time.monotonic()
                    fired_intent = False
                elif ev.kind == "speech":
                    now = time.monotonic()
                    if not fired_intent and (now - last_partial_t) >= self.partial_interval_s:
                        last_partial_t = now
                        try:
                            partial_txt = (
                                await self.stt.transcribe(ev.pcm, rate, language=self.language)
                            ).strip()
                        except Exception:
                            partial_txt = ""
                        if partial_txt:
                            self.events.append(VoiceEvent("partial", partial_txt, now - t0))
                            if len(partial_txt.split()) >= self.min_words_for_intent:
                                prob = await self._is_addressed(partial_txt)
                                if prob >= self.act_threshold:
                                    fired_intent = True
                                    self.events.append(VoiceEvent("intent", partial_txt, now - t0, prob))
                                    await self._emit(self.on_intent, partial_txt)
                elif ev.kind == "end":
                    await _handle_end(ev.pcm, rate)

        for ev in vad.flush():
            if ev.kind == "end":
                await _handle_end(ev.pcm, latest_rate)
        return list(self.events)

    async def transcribe_wav_file(self, path: Path) -> str:
        """Load a WAV file and transcribe its spoken content."""
        pcm, rate = read_wav_pcm16(path)
        text = (await self.stt.transcribe(pcm, rate, language=self.language)).strip()
        self.events.append(VoiceEvent("final", text, 0.0, 1.0))
        return text
