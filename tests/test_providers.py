"""Tests for streaming httpx provider adapters, HTTPS checks, and FakeProvider."""

from __future__ import annotations

import json

import httpx
import pytest

from windfall.core.config import WindfallConfig, check_base_url
from windfall.core.types import Frame
from windfall.providers import get_provider
from windfall.providers.base import Message


def _sse_stream(events: list[dict]) -> bytes:
    lines = [f"data: {json.dumps(ev)}\n\n" for ev in events]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode("utf-8")


async def test_gemini_provider_streams_sse_with_header_key() -> None:
    seen_headers: dict[str, str] = {}
    seen_url: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update({k.lower(): v for k, v in request.headers.items()})
        seen_url.append(str(request.url))
        body = _sse_stream(
            [
                {"candidates": [{"content": {"parts": [{"text": 'say "hi"'}]}}]},
                {
                    "candidates": [{"content": {"parts": [{"text": "\ndone \"ok\"\n"}]}}],
                    "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 6},
                },
            ]
        )
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    transport = httpx.MockTransport(handler)
    cfg = WindfallConfig()
    # Set key via env monkeypatch is not needed if passed directly, so test factory via env
    import os

    old = os.environ.get("GEMINI_API_KEY")
    os.environ["GEMINI_API_KEY"] = "AIzaSyMockGeminiKey1234567890123"
    try:
        prov = get_provider("gemini:gemini-2.5-flash", cfg, transport=transport)
        chunks: list[str] = []
        async for delta in prov.stream(
            [Message("system", "sys"), Message("user", "go")],
            images=[Frame(jpeg=b"\xff\xd8\xff\xd9", width=10, height=10, timestamp=0.0)],
        ):
            chunks.append(delta)
        assert "".join(chunks) == 'say "hi"\ndone "ok"\n'
        assert seen_headers.get("x-goog-api-key") == "AIzaSyMockGeminiKey1234567890123"
        assert "AIzaSyMock" not in seen_url[0]
        assert prov.timing.input_tokens == 12
        assert prov.timing.output_tokens == 6
    finally:
        if old is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = old


async def test_openai_and_lmstudio_providers_stream_sse(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = _sse_stream(
            [
                {"choices": [{"delta": {"content": "move 10 20\n"}}]},
                {"choices": [{"delta": {"content": 'done "moved"\n'}}]},
            ]
        )
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    transport = httpx.MockTransport(handler)
    cfg = WindfallConfig()

    monkeypatch.setenv("OPENAI_API_KEY", "sk-mockopenai1234567890")
    oa = get_provider("openai:gpt-4.1-mini", cfg, transport=transport)
    out = [c async for c in oa.stream([Message("user", "move")])]
    assert "".join(out) == 'move 10 20\ndone "moved"\n'

    # Local LM Studio works on loopback without an API key
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    lms = get_provider("lmstudio:qwen2.5-vl", cfg, transport=transport)
    out_lms = [c async for c in lms.stream([Message("user", "move")])]
    assert "".join(out_lms) == 'move 10 20\ndone "moved"\n'


async def test_anthropic_provider_streams_text_deltas(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("x-api-key") == "sk-ant-mock1234567890"
        body = _sse_stream(
            [
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "wait 10\n"}},
                {"type": "message_delta", "usage": {"output_tokens": 5}},
            ]
        )
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-mock1234567890")
    prov = get_provider(
        "anthropic:claude-sonnet-4-20250514",
        WindfallConfig(),
        transport=httpx.MockTransport(handler),
    )
    chunks = [c async for c in prov.stream([Message("user", "wait")])]
    assert "".join(chunks) == "wait 10\n"
    assert prov.timing.output_tokens == 5


def test_cleartext_remote_url_rejected(monkeypatch) -> None:
    monkeypatch.delenv("WINDFALL_ALLOW_CLEARTEXT_URL", raising=False)
    with pytest.raises(ValueError, match="cleartext http://"):
        check_base_url("openai", "http://example.com/v1")
    # Loopback is allowed
    assert check_base_url("lmstudio", "http://127.0.0.1:1234/v1") == "http://127.0.0.1:1234/v1"


async def test_fake_demo_provider_yields_script() -> None:
    prov = get_provider("fake:demo", WindfallConfig())
    assert prov.is_scripted is True
    text = "".join([c async for c in prov.stream([Message("user", "hi")])])
    assert 'done "' in text


async def test_local_openai_compat_falls_back_to_text_on_image_400() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(400, json={"error": "Model does not support image input"})
        body = _sse_stream([{"choices": [{"delta": {"content": 'done "ok"\n'}}]}])
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    lms = get_provider("lmstudio:qwen/qwen3.5-9b", WindfallConfig(), transport=httpx.MockTransport(handler))
    out = [
        c
        async for c in lms.stream(
            [Message("user", "hi")],
            images=[Frame(jpeg=b"\xff\xd8\xff\xd9", width=10, height=10, timestamp=0.0)],
        )
    ]
    assert "".join(out) == 'done "ok"\n'
    assert len(calls) == 2
    assert lms.supports_images is False


async def test_gemini_4_filters_thoughts_sends_zero_thinking_and_fails_over(monkeypatch) -> None:
    requested_urls: list[str] = []
    seen_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested_urls.append(url)
        seen_payloads.append(json.loads(request.content.decode("utf-8")))
        if "gemini-4-helium" in url:
            return httpx.Response(503, json={"error": {"code": 503, "message": "High demand"}})
        body = _sse_stream(
            [
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"thought": True, "text": "Internal reasoning do not execute\n"},
                                    {"text": 'open "Calculator"\n'},
                                ]
                            }
                        }
                    ]
                }
            ]
        )
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyMockHeliumKey123456")
    prov = get_provider(
        "gemini:gemini-4-helium",
        WindfallConfig(),
        transport=httpx.MockTransport(handler),
    )
    out = "".join([c async for c in prov.stream([Message("user", "open calc")])])
    assert out == 'open "Calculator"\n'
    assert "Internal reasoning" not in out
    assert seen_payloads[0]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}
    assert any("gemini-4-helium" in u for u in requested_urls)
    assert any("gemini-3-flash-preview" in u for u in requested_urls)
    assert prov.name == "gemini:gemini-4-helium"


def test_gemini_pooled_client_is_isolated_per_event_loop() -> None:
    """Regression: a global pooled client reused sockets from closed task loops,
    causing intermittent 'Event loop is closed' errors on every other command."""
    import asyncio

    from windfall.providers.gemini import _get_shared_gemini_client

    async def grab() -> tuple[int, int]:
        a = _get_shared_gemini_client(10.0)
        b = _get_shared_gemini_client(10.0)
        return id(a), id(b)

    first_a, first_b = asyncio.run(grab())
    second_a, _ = asyncio.run(grab())
    assert first_a == first_b  # reused within one loop (keeps the speed benefit)
    assert first_a != second_a  # never shared across loops
