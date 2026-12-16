"""Tests for Windows Credential Manager secrets and WindfallConfig fallback."""

from __future__ import annotations

import sys

import pytest

from windfall.core.config import WindfallConfig
from windfall.core.redact import clear_registered_secrets, redact
from windfall.core.secrets import (
    credential_target,
    decode_secret_blob,
    delete_secret,
    encode_secret_blob,
    get_secret,
    set_secret,
)


def test_secret_blob_and_target_naming() -> None:
    assert credential_target("Gemini") == "Windfall/gemini"
    raw = "AIzaSyTestSecretKey1234567890"
    blob = encode_secret_blob(raw)
    assert decode_secret_blob(blob) == raw


def test_config_falls_back_to_credential_manager(monkeypatch) -> None:
    clear_registered_secrets()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr(
        "windfall.core.config.get_secret",
        lambda vendor: "stored-credman-secret-999" if vendor == "gemini" else None,
    )
    cfg = WindfallConfig()
    assert cfg.api_key("gemini") == "stored-credman-secret-999"
    assert "[REDACTED]" in redact("leak: stored-credman-secret-999")
    assert cfg.detected_key_sources()["gemini"] == "credential-manager"
    clear_registered_secrets()


def test_live_windows_credential_manager_roundtrip() -> None:
    if sys.platform != "win32":
        pytest.skip("Windows-only Credential Manager test")
    vendor = "windfall-selftest-ephemeral"
    secret = "wf-selftest-token-1234567890"
    try:
        set_secret(vendor, secret)
    except OSError as exc:
        pytest.skip(f"Credential Manager unavailable in current sandbox: {exc}")
    try:
        assert get_secret(vendor) == secret
    finally:
        assert delete_secret(vendor) is True
        assert get_secret(vendor) is None
