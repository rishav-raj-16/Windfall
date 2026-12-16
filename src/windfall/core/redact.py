"""API key registration and automatic secret redaction for logs and errors."""

from __future__ import annotations

import re
import threading
from typing import Sequence

_LOCK = threading.Lock()
_REGISTERED_SECRETS: set[str] = set()

_TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-ant-[A-Za-z0-9_-]{12,}"),
    re.compile(r"sk-or-v1-[A-Za-z0-9]{16,}"),
    re.compile(r"sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{16,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{12,}", re.I),
)


def register_secret(secret: str | None) -> None:
    """Register a runtime secret value so ``redact`` always scrubs it."""
    if not secret:
        return
    cleaned = secret.strip()
    if len(cleaned) < 8:
        return
    with _LOCK:
        _REGISTERED_SECRETS.add(cleaned)


def clear_registered_secrets() -> None:
    """Clear registered secrets (intended for unit tests)."""
    with _LOCK:
        _REGISTERED_SECRETS.clear()


def redact(text: str, extra_secrets: Sequence[str] = ()) -> str:
    """Replace registered secrets and common API token formats with [REDACTED]."""
    if not text:
        return text

    out = text
    with _LOCK:
        secrets = sorted(_REGISTERED_SECRETS | {s.strip() for s in extra_secrets if s}, key=len, reverse=True)

    for secret in secrets:
        if len(secret) >= 8 and secret in out:
            out = out.replace(secret, "[REDACTED]")

    for idx, pattern in enumerate(_TOKEN_PATTERNS):
        if idx == len(_TOKEN_PATTERNS) - 1:
            out = pattern.sub(r"\1[REDACTED]", out)
        else:
            out = pattern.sub("[REDACTED]", out)
    return out
