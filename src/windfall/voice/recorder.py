"""Optional live microphone capture using sounddevice."""

from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator


def is_mic_available() -> tuple[bool, str]:
    """Check whether ``sounddevice`` is installed for live microphone capture."""
    try:
        import sounddevice  # noqa: F401

        return True, "sounddevice ready"
    except Exception:
        return False, "optional extra not installed (pip install -e '.[voice]')"


class MicRecorder:
    """Streams PCM16 mono chunks from the default input device into an async iterator."""

    def __init__(self, *, sample_rate: int = 16000, chunk_ms: int = 100) -> None:
        self.sample_rate = int(sample_rate)
        self.chunk_ms = int(chunk_ms)
        self._stream: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[tuple[bytes, int] | None] = asyncio.Queue()

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        try:
            import sounddevice as sd
        except ImportError as exc:
            raise RuntimeError(
                "sounddevice is not installed. Install with: pip install -e '.[voice]'"
            ) from exc

        self._loop = loop
        blocksize = max(160, int(self.sample_rate * self.chunk_ms / 1000))

        def _callback(indata, _frames, _time_info, _status) -> None:
            pcm = bytes(indata)
            loop.call_soon_threadsafe(self._queue.put_nowait, (pcm, self.sample_rate))

        self._stream = sd.RawInputStream(
            samplerate=self.sample_rate,
            channels=1,
            dtype="int16",
            blocksize=blocksize,
            callback=_callback,
        )
        self._stream.start()

    def stop(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            finally:
                self._stream = None
        if self._loop is not None and not self._loop.is_closed():
            try:
                self._loop.call_soon_threadsafe(self._queue.put_nowait, None)
                return
            except RuntimeError:
                pass
        self._queue.put_nowait(None)

    async def chunks(self) -> AsyncIterator[tuple[bytes, int]]:
        while True:
            item = await self._queue.get()
            if item is None:
                break
            yield item
