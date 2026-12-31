"""Stdio MCP server entrypoint for agy-mesh (works with Antigravity App & CLI)."""

from __future__ import annotations

import json
import sys

from .config import load_config
from .mcp_tools import handle_mcp_jsonrpc


def run_mcp_stdio() -> None:
    cfg = load_config()
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        resp = handle_mcp_jsonrpc(msg, cfg=cfg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    run_mcp_stdio()
