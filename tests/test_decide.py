"""Tests for HeuristicDecider and StructuredDecider."""

from __future__ import annotations

from windfall.core.config import WindfallConfig
from windfall.decide import (
    HeuristicDecider,
    StructuredDecider,
    get_decider,
    risk_question,
    step_done_question,
)
from windfall.providers.fake import FakeProvider


async def test_heuristic_decider_risk_and_done() -> None:
    dec = HeuristicDecider()
    ans = await dec.decide([risk_question()], text='press #1 target="Delete Account"')
    assert ans[0].score is not None and ans[0].score >= 7.0

    ans_safe = await dec.decide([risk_question()], text='press #2 target="Cancel"')
    assert ans_safe[0].score is not None and ans_safe[0].score <= 2.0


async def test_structured_decider_parses_fenced_json_and_falls_back() -> None:
    fenced = FakeProvider(
        "json",
        turns=[['```json\n{"step_done": {"probability": 0.92, "reason": "done"}}\n```']],
    )
    dec = StructuredDecider(fenced)
    ans = await dec.decide([step_done_question()], text="clicked Save")
    assert ans[0].probability == 0.92

    # Invalid JSON falls back cleanly to HeuristicDecider
    bad = FakeProvider("bad", turns=[["not valid json at all"]])
    dec_bad = StructuredDecider(bad)
    fb = await dec_bad.decide([risk_question()], text="Delete file")
    assert fb[0].backend == "heuristic"
    assert fb[0].score is not None and fb[0].score >= 7.0

    assert isinstance(get_decider("heuristic", WindfallConfig()), HeuristicDecider)
