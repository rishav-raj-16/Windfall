# Connecting Windfall via MCP

Windfall exposes 9 tools over the **Model Context Protocol (MCP)** so AI coding assistants (Antigravity, Claude Code, Cursor) can inspect Windows UI Automation trees, capture screens, and run gated desktop actions.

---

## Option A: Stdio Transport (Recommended)

Use the Python executable inside your Windfall `.venv` so all dependencies and UIA bindings are available:

### Antigravity / Cursor (`mcp.json`)

```json
{
  "mcpServers": {
    "windfall": {
      "command": "C:\\Users\\rajri\\My Stuff\\Windfall\\.venv\\Scripts\\python.exe",
      "args": ["-m", "windfall.cli", "mcp", "--mode", "dry-run"]
    }
  }
}
```

*(Change `--mode dry-run` to `--mode background` once you are ready for Windfall to act on `#N` UIA controls.)*

### Claude Code

```powershell
claude mcp add windfall -- "C:\Users\rajri\My Stuff\Windfall\.venv\Scripts\python.exe" -m windfall.cli mcp
```

---

## Option B: Authenticated Loopback Streamable HTTP

Windfall requires a `WINDFALL_MCP_TOKEN` of at least **32 printable ASCII characters** (no spaces) before serving HTTP:

```powershell
$bytes = New-Object byte[] 32
[System.Security.Cryptography.RandomNumberGenerator]::Fill($bytes)
$env:WINDFALL_MCP_TOKEN = [BitConverter]::ToString($bytes).Replace("-", "").ToLower()

.\.venv\Scripts\python.exe -m windfall.cli mcp --http --host 127.0.0.1 --port 8766
```

Clients must send `Authorization: Bearer <WINDFALL_MCP_TOKEN>` on every request to `http://127.0.0.1:8766/mcp`.
