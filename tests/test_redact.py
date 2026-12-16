"""Tests for runtime secret registration, scrubbing, and ProviderError redaction."""

from __future__ import annotations

from windfall.core.redact import clear_registered_secrets, redact, register_secret
from windfall.providers.base import ProviderError


def test_redact_common_token_shapes_and_registered_secrets() -> None:
    clear_registered_secrets()
    register_secret("my-custom-secret-value-123")
    raw = (
        "Failed with key sk-proj-abc1234567890XYZ, "
        "AIzaSyD1234567890ABCDEFGHIJK, "
        "sk-ant-api03-1234567890abcdef, "
        "Authorization: Bearer tok_super_secret_987654, "
        "and my-custom-secret-value-123"
    )
    scrubbed = redact(raw)
    assert "sk-proj-" not in scrubbed
    assert "AIzaSyD" not in scrubbed
    assert "sk-ant-" not in scrubbed
    assert "tok_super_secret_987654" not in scrubbed
    assert "my-custom-secret-value-123" not in scrubbed
    assert "[REDACTED]" in scrubbed
    clear_registered_secrets()


def test_provider_error_automatically_redacts_secrets() -> None:
    err = ProviderError("HTTP 401 with key sk-test1234567890abcdef")
    assert "sk-test1234567890abcdef" not in str(err)
    assert "[REDACTED]" in str(err)
