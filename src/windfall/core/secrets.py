"""Native Windows Credential Manager vault via Win32 advapi32 (ctypes)."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import Sequence

from .redact import register_secret

CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168

KNOWN_VENDORS: tuple[str, ...] = (
    "gemini",
    "nvidia",
    "openai",
    "anthropic",
    "openrouter",
    "openai-compatible",
)


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


_PCREDENTIALW = ctypes.POINTER(_CREDENTIALW)


def credential_target(vendor: str) -> str:
    """Return the Windows Credential Manager target name for a provider vendor."""
    cleaned = vendor.strip().lower()
    if not cleaned:
        raise ValueError("Vendor name cannot be empty")
    return f"Windfall/{cleaned}"


def encode_secret_blob(secret: str) -> bytes:
    """Encode an API key string into UTF-16LE bytes for CredWriteW."""
    return secret.encode("utf-16-le")


def decode_secret_blob(blob: bytes) -> str:
    """Decode UTF-16LE Credential Manager blob bytes back to string."""
    return blob.decode("utf-16-le", errors="replace")


def _advapi32():
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.CredWriteW.argtypes = [_PCREDENTIALW, wintypes.DWORD]
    advapi.CredWriteW.restype = wintypes.BOOL
    advapi.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_PCREDENTIALW),
    ]
    advapi.CredReadW.restype = wintypes.BOOL
    advapi.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi.CredDeleteW.restype = wintypes.BOOL
    advapi.CredFree.argtypes = [ctypes.c_void_p]
    advapi.CredFree.restype = None
    return advapi


def set_secret(vendor: str, secret: str) -> None:
    """Store an API key securely in Windows Credential Manager."""
    cleaned = secret.strip()
    if not cleaned:
        raise ValueError("Secret value cannot be empty")
    register_secret(cleaned)

    if sys.platform != "win32":
        raise RuntimeError("Windows Credential Manager is only available on Windows")

    advapi = _advapi32()
    target = credential_target(vendor)
    blob = encode_secret_blob(cleaned)
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)

    cred = _CREDENTIALW()
    cred.Flags = 0
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = target
    cred.Comment = "Windfall API key"
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    cred.AttributeCount = 0
    cred.Attributes = None
    cred.TargetAlias = None
    cred.UserName = vendor.strip().lower()

    if not advapi.CredWriteW(ctypes.byref(cred), 0):
        err = ctypes.get_last_error()
        raise OSError(err, f"CredWriteW failed for {target!r} (Windows error {err})")


def get_secret(vendor: str) -> str | None:
    """Retrieve an API key from Windows Credential Manager, or None if absent."""
    if sys.platform != "win32":
        return None
    advapi = _advapi32()
    target = credential_target(vendor)
    p_cred = _PCREDENTIALW()
    if not advapi.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(p_cred)):
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return None
        raise OSError(err, f"CredReadW failed for {target!r} (Windows error {err})")

    try:
        cred = p_cred.contents
        if not cred.CredentialBlob or cred.CredentialBlobSize <= 0:
            return None
        raw = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
        secret = decode_secret_blob(raw).strip()
        if secret:
            register_secret(secret)
            return secret
        return None
    finally:
        advapi.CredFree(p_cred)


def delete_secret(vendor: str) -> bool:
    """Delete a stored API key from Windows Credential Manager."""
    if sys.platform != "win32":
        return False
    advapi = _advapi32()
    target = credential_target(vendor)
    if not advapi.CredDeleteW(target, CRED_TYPE_GENERIC, 0):
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return False
        raise OSError(err, f"CredDeleteW failed for {target!r} (Windows error {err})")
    return True


def list_stored_vendors(vendors: Sequence[str] | None = None) -> list[str]:
    """Return vendor names present in Windows Credential Manager (never secret values)."""
    if sys.platform != "win32":
        return []
    candidates = vendors if vendors is not None else KNOWN_VENDORS
    present: list[str] = []
    for vendor in candidates:
        try:
            if get_secret(vendor) is not None:
                present.append(vendor)
        except OSError:
            continue
    return present
