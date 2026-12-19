"""Typed configuration loader with HTTPS checks and untrusted CWD guards."""

from __future__ import annotations

import ipaddress
import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .redact import register_secret
from .secrets import get_secret
from .types import VALID_MODES, Mode

UNTRUSTED_CWD_KEYS: frozenset[str] = frozenset(
    {
        "confirmations",
        "risk_threshold",
        "base_urls",
        "allow_lan_http",
        "provider",
        "decider",
        "stt",
        "data_dir",
        "runs_dir",
        "mcp_host",
        "mcp_port",
    }
)

LOCAL_HTTP_VENDORS: frozenset[str] = frozenset(
    {"ollama", "lmstudio", "vllm", "openai-compatible", "whisper-local"}
)

DEFAULT_KEY_ENVS: dict[str, tuple[str, ...]] = {
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "nvidia": ("NVIDIA_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY"),
    "openrouter": ("OPENROUTER_API_KEY",),
    "openai-compatible": ("OPENAI_COMPATIBLE_API_KEY",),
}

DEFAULT_BASE_URLS: dict[str, str] = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "nvidia": "https://integrate.api.nvidia.com/v1",
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "ollama": "http://127.0.0.1:11434/v1",
    "lmstudio": "http://127.0.0.1:1234/v1",
    "vllm": "http://127.0.0.1:8000/v1",
    "openai-compatible": "http://127.0.0.1:8000/v1",
}


def split_spec(spec: str) -> tuple[str, str]:
    """Split 'vendor:model' into (normalized_vendor, rest)."""
    vendor, sep, rest = spec.strip().partition(":")
    return vendor.strip().lower(), rest.strip() if sep else ""


def is_loopback_host(host: str | None) -> bool:
    """Return True only for localhost or loopback IP literals."""
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_private_lan_host(host: str | None) -> bool:
    """Return True for loopback or RFC1918/ULA private LAN IP literals."""
    if is_loopback_host(host):
        return True
    if not host:
        return False
    try:
        addr = ipaddress.ip_address(host)
        return addr.is_private and not addr.is_multicast and not addr.is_unspecified
    except ValueError:
        return False


def check_base_url(vendor: str, url: str, *, allow_lan_http: bool = False) -> str:
    """Validate provider base URLs against embedded credentials and cleartext leaks."""
    cleaned = url.strip().rstrip("/")
    try:
        parts = urlsplit(cleaned)
        host = parts.hostname
        _ = parts.port
    except ValueError as exc:
        raise ValueError(f"Base URL for {vendor!r} is malformed") from exc

    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError(f"Base URL for {vendor!r} must not embed credentials")
    if parts.scheme not in {"http", "https"} or not host:
        raise ValueError(f"Base URL for {vendor!r} must start with http:// or https://")

    allow_cleartext = os.environ.get("WINDFALL_ALLOW_CLEARTEXT_URL") == "1"
    lan_ok = allow_lan_http and vendor.strip().lower() in LOCAL_HTTP_VENDORS and is_private_lan_host(host)
    if parts.scheme == "http" and not is_loopback_host(host) and not allow_cleartext and not lan_ok:
        raise ValueError(
            f"Base URL for {vendor!r} uses cleartext http:// to non-loopback host {host!r}; "
            "use https://, enable Private LAN HTTP in Settings for local servers, "
            "or set WINDFALL_ALLOW_CLEARTEXT_URL=1"
        )
    return cleaned


def default_data_dir() -> Path:
    """Return %LOCALAPPDATA%\\Windfall on Windows or ~/.local/share/windfall elsewhere."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "Windfall"
    return Path.home() / ".local" / "share" / "windfall"


@dataclass
class WindfallConfig:
    """Runtime configuration for Windfall."""

    mode: Mode = "auto"
    fps: float = 4.0
    max_edge: int = 1280
    jpeg_quality: int = 75
    confirmations: bool = True
    risk_threshold: int = 3
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8766
    data_dir: Path = field(default_factory=default_data_dir)
    runs_dir: Path | None = None
    provider: str = ""
    decider: str = "heuristic"
    stt: str = "faster-whisper:base"
    auto_run_voice: bool = True
    continuous_voice: bool = False
    voice_reply: bool = True
    auto_dock_on_run: bool = True
    always_on_top: bool = True
    pause_on_user_input: bool = False
    smooth_cursor: bool = True
    allow_lan_http: bool = False
    max_turns: int = 10
    max_seconds: float = 300.0
    base_urls: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.mode not in VALID_MODES:
            raise ValueError(f"Unsupported mode {self.mode!r}; expected one of {sorted(VALID_MODES)}")
        self.fps = max(0.2, min(30.0, float(self.fps)))
        self.max_edge = max(320, min(4096, int(self.max_edge)))
        self.jpeg_quality = max(20, min(95, int(self.jpeg_quality)))
        self.risk_threshold = max(0, min(10, int(self.risk_threshold)))
        self.mcp_port = max(1, min(65535, int(self.mcp_port)))
        self.max_turns = max(1, min(50, int(self.max_turns)))
        self.max_seconds = max(5.0, min(3600.0, float(self.max_seconds)))
        if not isinstance(self.data_dir, Path):
            self.data_dir = Path(self.data_dir)
        if self.runs_dir is None:
            self.runs_dir = self.data_dir / "runs"
        elif not isinstance(self.runs_dir, Path):
            self.runs_dir = Path(self.runs_dir)

    def api_key(self, vendor: str) -> str | None:
        """Look up an API key from env vars, falling back to Windows Credential Manager."""
        norm = vendor.strip().lower()
        for env_name in DEFAULT_KEY_ENVS.get(norm, ()):
            val = os.environ.get(env_name)
            if val and val.strip():
                cleaned = val.strip()
                register_secret(cleaned)
                return cleaned
        try:
            stored = get_secret(norm)
        except OSError:
            stored = None
        if stored:
            register_secret(stored)
            return stored
        return None

    def base_url(self, vendor: str) -> str:
        """Return validated base URL for ``vendor``."""
        norm = vendor.strip().lower()
        raw = self.base_urls.get(norm) or DEFAULT_BASE_URLS.get(norm, "")
        if not raw:
            raise ValueError(f"No base URL configured for vendor {vendor!r}")
        return check_base_url(norm, raw, allow_lan_http=self.allow_lan_http)

    def detected_key_envs(self) -> dict[str, str | None]:
        """Return vendor -> active env var name (never values) for diagnostics."""
        found: dict[str, str | None] = {}
        for vendor, env_names in DEFAULT_KEY_ENVS.items():
            active = None
            for env_name in env_names:
                val = os.environ.get(env_name)
                if val and val.strip():
                    active = env_name
                    break
            found[vendor] = active
        return found

    def is_provider_configured(self) -> bool:
        """Return True only if a real (non-fake) AI provider and required key are configured."""
        spec = self.provider.strip()
        if not spec:
            return False
        vendor, model = split_spec(spec)
        if not vendor or not model or vendor == "fake":
            return False
        if vendor in {"gemini", "google", "nvidia", "openai", "anthropic", "claude", "openrouter"}:
            canon = {"google": "gemini", "claude": "anthropic"}.get(vendor, vendor)
            return self.api_key(canon) is not None
        return vendor in LOCAL_HTTP_VENDORS

    def detected_key_sources(self) -> dict[str, str | None]:
        """Return vendor -> 'env:<VAR>', 'credential-manager', or None (never values)."""
        sources: dict[str, str | None] = {}
        env_map = self.detected_key_envs()
        for vendor, env_name in env_map.items():
            if env_name:
                sources[vendor] = f"env:{env_name}"
                continue
            try:
                has_cred = get_secret(vendor) is not None
            except OSError:
                has_cred = False
            sources[vendor] = "credential-manager" if has_cred else None
        return sources


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    text = path.read_bytes().removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    data = tomllib.loads(text)
    if not isinstance(data, dict):
        return {}
    return data


def _apply_dict(values: dict[str, Any], data: dict[str, Any], *, untrusted: bool) -> None:
    valid_names = {f.name for f in fields(WindfallConfig)}
    for key, val in data.items():
        if key not in valid_names:
            continue
        if untrusted and key in UNTRUSTED_CWD_KEYS:
            continue
        values[key] = Path(val) if key in {"data_dir", "runs_dir"} and val is not None else val


def _apply_env(values: dict[str, Any]) -> None:
    env_map: dict[str, tuple[str, Any]] = {
        "WINDFALL_MODE": ("mode", str),
        "WINDFALL_FPS": ("fps", float),
        "WINDFALL_MAX_EDGE": ("max_edge", int),
        "WINDFALL_JPEG_QUALITY": ("jpeg_quality", int),
        "WINDFALL_CONFIRMATIONS": (
            "confirmations",
            lambda s: s.strip().lower() in {"1", "true", "yes", "on"},
        ),
        "WINDFALL_RISK_THRESHOLD": ("risk_threshold", int),
        "WINDFALL_MCP_HOST": ("mcp_host", str),
        "WINDFALL_MCP_PORT": ("mcp_port", int),
        "WINDFALL_DATA_DIR": ("data_dir", Path),
        "WINDFALL_RUNS_DIR": ("runs_dir", Path),
        "WINDFALL_PROVIDER": ("provider", str),
        "WINDFALL_DECIDER": ("decider", str),
        "WINDFALL_STT": ("stt", str),
        "WINDFALL_MAX_TURNS": ("max_turns", int),
        "WINDFALL_MAX_SECONDS": ("max_seconds", float),
    }
    for env_key, (field_name, caster) in env_map.items():
        raw = os.environ.get(env_key)
        if raw is not None and raw.strip() != "":
            values[field_name] = caster(raw.strip())


def load_config(config_path: Path | None = None, cwd: Path | None = None) -> WindfallConfig:
    """Load config from user config -> filtered CWD windfall.toml -> WINDFALL_* env vars."""
    values: dict[str, Any] = {}

    user_cfg_path = config_path if config_path is not None else default_data_dir() / "config.toml"
    _apply_dict(values, _read_toml(user_cfg_path), untrusted=False)

    work_dir = cwd if cwd is not None else Path.cwd()
    cwd_cfg_path = work_dir / "windfall.toml"
    if cwd_cfg_path.resolve() != user_cfg_path.resolve():
        _apply_dict(values, _read_toml(cwd_cfg_path), untrusted=True)

    _apply_env(values)
    # Purge any legacy prototype 'fake:*' provider persisted in old user config files
    if isinstance(values.get("provider"), str) and values["provider"].strip().lower().startswith("fake:"):
        if os.environ.get("WINDFALL_PROVIDER", "").strip().lower().startswith("fake:"):
            pass
        else:
            values["provider"] = ""
    # Migrate retired gemini-2.5-flash default to gemini-flash-lite-latest
    if values.get("provider") == "gemini:gemini-2.5-flash":
        if os.environ.get("WINDFALL_PROVIDER") != "gemini:gemini-2.5-flash":
            values["provider"] = "gemini:gemini-flash-lite-latest"
    cfg = WindfallConfig(**values)
    if not cfg.provider.strip():
        auto_defaults = (
            ("gemini", "gemini:gemini-flash-lite-latest"),
            ("nvidia", "nvidia:meta/llama-3.2-90b-vision-instruct"),
            ("openai", "openai:gpt-4.1-mini"),
            ("anthropic", "anthropic:claude-sonnet-4-20250514"),
            ("openrouter", "openrouter:google/gemini-2.5-flash"),
        )
        for vendor, default_spec in auto_defaults:
            if cfg.api_key(vendor):
                cfg.provider = default_spec
                break
    return cfg


def _toml_quote(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def save_config(config: WindfallConfig, config_path: Path | None = None) -> Path:
    """Atomically write non-secret user preferences to ``config.toml``."""
    target = config_path if config_path is not None else config.data_dir / "config.toml"
    target.parent.mkdir(parents=True, exist_ok=True)

    lines = [
        "# Windfall user configuration (API keys are stored separately in Windows Credential Manager)",
        f"mode = {_toml_quote(config.mode)}",
        f"provider = {_toml_quote(config.provider)}",
        f"decider = {_toml_quote(config.decider)}",
        f"stt = {_toml_quote(config.stt)}",
        f"confirmations = {'true' if config.confirmations else 'false'}",
        f"risk_threshold = {int(config.risk_threshold)}",
        f"auto_run_voice = {'true' if config.auto_run_voice else 'false'}",
        f"continuous_voice = {'true' if config.continuous_voice else 'false'}",
        f"voice_reply = {'true' if config.voice_reply else 'false'}",
        f"auto_dock_on_run = {'true' if config.auto_dock_on_run else 'false'}",
        f"always_on_top = {'true' if config.always_on_top else 'false'}",
        f"pause_on_user_input = {'true' if config.pause_on_user_input else 'false'}",
        f"smooth_cursor = {'true' if config.smooth_cursor else 'false'}",
        f"allow_lan_http = {'true' if config.allow_lan_http else 'false'}",
        f"fps = {float(config.fps)}",
        f"max_edge = {int(config.max_edge)}",
        f"jpeg_quality = {int(config.jpeg_quality)}",
        f"max_turns = {int(config.max_turns)}",
        f"max_seconds = {float(config.max_seconds)}",
        f"mcp_host = {_toml_quote(config.mcp_host)}",
        f"mcp_port = {int(config.mcp_port)}",
    ]

    clean_urls = {
        k.strip().lower(): v.strip()
        for k, v in config.base_urls.items()
        if k.strip() and v.strip()
    }
    if clean_urls:
        lines.append("")
        lines.append("[base_urls]")
        for vendor, url in sorted(clean_urls.items()):
            lines.append(f"{_toml_quote(vendor)} = {_toml_quote(url)}")

    payload = "\n".join(lines) + "\n"
    tmp_path = target.with_suffix(".toml.tmp")
    tmp_path.write_text(payload, encoding="utf-8")
    os.replace(tmp_path, target)
    return target
