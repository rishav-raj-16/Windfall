"""Model Context Protocol server exposing Windfall observation and gated actions."""

from .server import WindfallRuntime, build_mcp_server

__all__ = ["WindfallRuntime", "build_mcp_server"]
