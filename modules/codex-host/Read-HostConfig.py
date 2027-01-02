"""Bounded MCP inventory. Never interpolate file contents or exceptions into output."""
import json
import sys
import tomllib
from pathlib import Path

PUBLIC_NAMES = ("codegraph", "serena", "amap-maps", "exa", "magpie")
MAX_BYTES = 8 * 1024 * 1024


def project(path):
    name = path.name.lower()
    codex = name == "config.toml" or name.endswith(".config.toml")
    if not codex and name not in {".claude.json", "settings.json", "mcp_config.json", "library.json"}:
        raise ValueError
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError
    text = raw.decode("utf-8-sig")
    data = tomllib.loads(text) if codex else json.loads(text)
    if not isinstance(data, dict):
        raise ValueError
    if name == "library.json":
        rows = data["mcp"]
        if not isinstance(rows, list):
            raise ValueError
        servers = {row["name"]: row for row in rows}
        if len(servers) != len(rows):
            raise ValueError
    else:
        servers = data.get("mcp_servers" if codex else "mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError
    selected = []
    for public in PUBLIC_NAMES:
        if public not in servers:
            continue
        row = servers[public]
        if not isinstance(row, dict):
            raise ValueError
        kind = row.get("transport", row.get("type"))
        if kind not in ("stdio", "http", "sse"):
            kind = "stdio" if row.get("command") else "http" if row.get("url") else "unknown"
        selected.append({"name": public, "transport": kind,
                         "enabled": row.get("enabled", True) is True and row.get("disabled", False) is False})
    return {"ok": True, "servers": selected, "other_count": len(servers) - len(selected)}


def main(args):
    try:
        if len(args) != 2 or args[0] != "--path":
            raise ValueError
        result = project(Path(args[1]).expanduser())
    except (OSError, ValueError, TypeError, KeyError, RecursionError, RuntimeError, OverflowError):
        result = {"ok": False, "reason": "invalid-config-or-request"}
    print(json.dumps(result, separators=(",", ":")))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

