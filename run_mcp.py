#!/usr/bin/env python3
"""Direct stdio MCP launcher (zero-dependency, safe for Antigravity mcp_config.json)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agy_mesh.mcp_server import run_mcp_stdio

if __name__ == "__main__":
    run_mcp_stdio()
