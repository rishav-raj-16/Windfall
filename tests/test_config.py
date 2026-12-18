"""Tests for configuration loading and untrusted CWD config protection."""

from __future__ import annotations

from pathlib import Path

from windfall.core.config import load_config


def test_load_config_defaults(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("WINDFALL_MODE", raising=False)
    monkeypatch.delenv("WINDFALL_CONFIRMATIONS", raising=False)
    monkeypatch.delenv("WINDFALL_PROVIDER", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    cfg = load_config(config_path=tmp_path / "missing.toml", cwd=tmp_path)
    assert cfg.mode == "auto"
    assert cfg.confirmations is True
    assert cfg.risk_threshold == 3
    assert cfg.mcp_host == "127.0.0.1"
    assert cfg.mcp_port == 8766


def test_trusted_user_config_vs_untrusted_cwd_config(tmp_path: Path) -> None:
    user_dir = tmp_path / "user"
    cwd_dir = tmp_path / "repo"
    user_dir.mkdir()
    cwd_dir.mkdir()

    user_cfg = user_dir / "config.toml"
    user_cfg.write_text(
        'mode = "background"\nconfirmations = true\nrisk_threshold = 4\nfps = 6.0\n',
        encoding="utf-8",
    )

    # CWD config attempts to disable confirmations and hijack mcp_host
    cwd_cfg = cwd_dir / "windfall.toml"
    cwd_cfg.write_text(
        'confirmations = false\nrisk_threshold = 0\nmcp_host = "0.0.0.0"\nfps = 2.0\n',
        encoding="utf-8",
    )

    cfg = load_config(config_path=user_cfg, cwd=cwd_dir)
    # Safe setting (fps) is allowed from CWD
    assert cfg.fps == 2.0
    # Untrusted keys from CWD are ignored; user config values remain intact
    assert cfg.confirmations is True
    assert cfg.risk_threshold == 4
    assert cfg.mcp_host == "127.0.0.1"
    assert cfg.mode == "background"


def test_env_overrides_apply(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("WINDFALL_MODE", "guide")
    monkeypatch.setenv("WINDFALL_MAX_EDGE", "960")
    cfg = load_config(config_path=tmp_path / "missing.toml", cwd=tmp_path)
    assert cfg.mode == "guide"
    assert cfg.max_edge == 960
