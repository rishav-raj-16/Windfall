"""Base provider contract, SSE stream parser, timing marks, and redacted errors."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import AsyncIterator, Literal, Protocol, Sequence, runtime_checkable

import httpx

from ..core.redact import redact
from ..core.types import Frame


@dataclass(frozen=True)
class Message:
    """Single conversation message sent to a planner or decider provider."""

    role: Literal["system", "user", "assistant"]
    content: str


class ProviderError(RuntimeError):
    """HTTP or streaming error whose message is automatically scrubbed of secrets."""

    def __init__(self, *args: object) -> None:
        cleaned = tuple(redact(a) if isinstance(a, str) else a for a in args)
        super().__init__(*cleaned)


@dataclass
class StreamTiming:
    """Monotonic timestamps splitting network transport from token generation."""

    request_start: float = field(default_factory=time.monotonic)
    headers_at: float | None = None
    first_token_at: float | None = None
    done_at: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None

    def mark_headers(self) -> None:
        if self.headers_at is None:
            self.headers_at = time.monotonic()

    def mark_token(self) -> None:
        if self.first_token_at is None:
            self.first_token_at = time.monotonic()

    def mark_done(self) -> None:
        self.done_at = time.monotonic()

    @property
    def transport_ms(self) -> float:
        if self.headers_at is None:
            return 0.0
        return round(max(0.0, (self.headers_at - self.request_start) * 1000.0), 2)

    @property
    def infer_ms(self) -> float:
        end = self.done_at or time.monotonic()
        start = self.headers_at or self.request_start
        return round(max(0.0, (end - start) * 1000.0), 2)


@runtime_checkable
class Provider(Protocol):
    """Streaming text provider interface (zero vendor SDKs)."""

    name: str
    supports_images: bool
    is_scripted: bool
    timing: StreamTiming

    def stream(
        self,
        messages: Sequence[Message],
        *,
        images: Sequence[Frame] = (),
        max_tokens: int = 600,
    ) -> AsyncIterator[str]: ...


async def iter_sse_data(response: httpx.Response) -> AsyncIterator[str]:
    """Yield decoded ``data:`` payloads from an open ``httpx`` SSE streaming response."""
    data_lines: list[str] = []
    async for raw_line in response.aiter_lines():
        line = raw_line.rstrip("\r")
        if line == "":
            if data_lines:
                payload = "\n".join(data_lines).strip()
                data_lines.clear()
                if payload == "[DONE]":
                    return
                yield payload
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())

    if data_lines:
        payload = "\n".join(data_lines).strip()
        if payload and payload != "[DONE]":
            yield payload
