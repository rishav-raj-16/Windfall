"""Decider factory resolving heuristic or structured:<vendor>:<model> specs."""

from __future__ import annotations

import httpx

from ..core.config import WindfallConfig, split_spec
from ..providers import get_provider
from .base import (
    Answer,
    Decider,
    Question,
    addressed_to_agent_question,
    needs_replan_question,
    risk_question,
    step_done_question,
)
from .heuristic import HeuristicDecider
from .structured import StructuredDecider


def get_decider(
    spec: str,
    config: WindfallConfig,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Decider:
    """Resolve a decider spec ('heuristic', 'local', or 'structured:<provider>')."""
    cleaned = spec.strip()
    vendor, rest = split_spec(cleaned)
    if vendor in {"", "heuristic", "local", "none"}:
        return HeuristicDecider()
    if vendor == "structured":
        if not rest:
            return HeuristicDecider()
        provider = get_provider(rest, config, transport=transport)
        return StructuredDecider(provider)
    # Allow passing a provider spec directly (e.g. 'gemini:gemini-2.5-flash')
    provider = get_provider(cleaned, config, transport=transport)
    return StructuredDecider(provider)


__all__ = [
    "Answer",
    "Decider",
    "HeuristicDecider",
    "Question",
    "StructuredDecider",
    "addressed_to_agent_question",
    "get_decider",
    "needs_replan_question",
    "risk_question",
    "step_done_question",
]
