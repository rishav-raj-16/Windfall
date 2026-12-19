"""OpenAI-compatible providers for OpenRouter, Ollama, LM Studio, and vLLM."""

from __future__ import annotations

import httpx

from .openai_api import OpenAIProvider

LOCAL_OPENAI_VENDORS: frozenset[str] = frozenset({"ollama", "lmstudio", "vllm", "openai-compatible"})


class OpenAICompatProvider(OpenAIProvider):
    """Chat Completions adapter for OpenRouter and local OpenAI-compatible servers."""

    def __init__(
        self,
        vendor: str,
        model: str,
        *,
        api_key: str | None = None,
        base_url: str,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 90.0,
    ) -> None:
        norm = vendor.strip().lower()
        require_key = norm in {"openrouter", "nvidia"}
        extra_headers = {"X-Title": "Windfall"} if norm == "openrouter" else None
        extra_body = (
            {"chat_template_kwargs": {"enable_thinking": False}}
            if norm in LOCAL_OPENAI_VENDORS and "qwen3" in model.lower()
            else None
        )
        super().__init__(
            model,
            api_key=api_key,
            base_url=base_url,
            vendor_name=norm,
            require_api_key=require_key,
            extra_headers=extra_headers,
            extra_body=extra_body,
            transport=transport,
            timeout_s=timeout_s,
        )
