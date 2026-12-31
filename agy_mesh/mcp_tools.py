"""MCP tool definitions & shared dispatcher (used by both stdio MCP and HTTP /mcp)."""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from .config import http_json, load_config, resolve_peer_url

MCP_PROTOCOL_VERSION = "2024-11-05"

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "mesh_list_peers",
        "description": (
            "List all configured Antigravity mesh peers (e.g. windows, mac) and check "
            "live health, OS, latency, and active ACP session counts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "mesh_list_sessions",
        "description": (
            "List active and recent Antigravity sessions on a peer machine (both live ACP "
            "sessions and Antigravity Desktop App conversations)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "peer": {
                    "type": "string",
                    "description": "Peer name (e.g. 'mac', 'windows', 'local') or base URL.",
                    "default": "local",
                },
                "source": {
                    "type": "string",
                    "enum": ["all", "acp", "app"],
                    "default": "all",
                    "description": "Filter by session source: 'acp', 'app', or 'all'.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "mesh_start_session",
        "description": (
            "Start a brand-new persistent Antigravity ACP session on a target peer machine "
            "and optionally send an initial prompt. Returns sessionId and the agent's reply "
            "(or returns immediately when wait=false for long-running tasks)."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["peer", "prompt"],
            "properties": {
                "peer": {
                    "type": "string",
                    "description": "Target machine name (e.g. 'mac', 'windows') or URL.",
                },
                "prompt": {
                    "type": "string",
                    "description": "Initial prompt to send to the new remote Antigravity session.",
                },
                "cwd": {
                    "type": "string",
                    "description": "Optional working directory on the target machine.",
                },
                "model": {
                    "type": "string",
                    "description": "Optional ACP modelId (e.g. 'gemini-4-neon-high').",
                },
                "wait": {
                    "type": "boolean",
                    "default": True,
                    "description": "If true, waits for the turn to finish; if false, starts async and returns sessionId immediately.",
                },
                "timeout_s": {
                    "type": "number",
                    "default": 180,
                    "description": "Max seconds to wait when wait=true.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "mesh_send_message",
        "description": (
            "Send a follow-up message to an existing Antigravity ACP session on any peer "
            "machine, keeping full multi-turn conversation state."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["peer", "session_id", "message"],
            "properties": {
                "peer": {"type": "string", "description": "Target peer name (e.g. 'mac')."},
                "session_id": {"type": "string", "description": "ACP sessionId to message."},
                "message": {"type": "string", "description": "Message text to send."},
                "wait": {"type": "boolean", "default": True},
                "timeout_s": {"type": "number", "default": 180},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "mesh_read_session",
        "description": (
            "Read live progress, streaming partial reply, tool events, and recent messages "
            "from an ACP session or an Antigravity Desktop App conversation on any peer."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["peer", "session_id"],
            "properties": {
                "peer": {"type": "string", "description": "Target peer name (e.g. 'mac')."},
                "session_id": {"type": "string", "description": "Session or conversation ID."},
                "source": {
                    "type": "string",
                    "enum": ["auto", "acp", "app"],
                    "default": "auto",
                },
                "tail": {
                    "type": "integer",
                    "default": 10,
                    "description": "Number of recent messages to return.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "mesh_cancel_session",
        "description": "Cancel an in-flight turn in an ACP session on a peer machine.",
        "inputSchema": {
            "type": "object",
            "required": ["peer", "session_id"],
            "properties": {
                "peer": {"type": "string"},
                "session_id": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "mesh_exec",
        "description": (
            "Run a quick non-interactive shell command directly on a peer machine "
            "(useful for fast status checks without spinning up a full LLM turn)."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["peer", "command"],
            "properties": {
                "peer": {"type": "string", "description": "Target peer name (e.g. 'mac')."},
                "command": {"type": "string", "description": "Shell command to execute."},
                "cwd": {"type": "string", "description": "Optional working directory."},
                "timeout_s": {"type": "number", "default": 30},
            },
            "additionalProperties": False,
        },
    },
]


def execute_tool(name: str, args: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = cfg or load_config()
    token = cfg["token"]

    if name == "mesh_list_peers":
        peers = dict(cfg.get("peers", {}))
        local_name = cfg.get("name", "local")
        peers.setdefault(local_name, f"http://127.0.0.1:{cfg.get('port', 7433)}")
        results = []
        for pname, purl in sorted(peers.items()):
            t0 = time.perf_counter()
            try:
                h = http_json(purl, token, "GET", "/health", timeout=4.0)
                results.append(
                    {
                        "peer": pname,
                        "url": purl,
                        "online": True,
                        "latencyMs": round((time.perf_counter() - t0) * 1000.0, 1),
                        "health": h,
                    }
                )
            except Exception as exc:
                results.append(
                    {
                        "peer": pname,
                        "url": purl,
                        "online": False,
                        "error": str(exc),
                    }
                )
        return {"self": local_name, "peers": results}

    if name == "mesh_list_sessions":
        url = resolve_peer_url(cfg, args.get("peer", "local"))
        src = args.get("source", "all")
        return http_json(url, token, "GET", f"/sessions?source={src}", timeout=20.0)

    if name == "mesh_start_session":
        url = resolve_peer_url(cfg, args["peer"])
        wait = bool(args.get("wait", True))
        timeout_s = float(args.get("timeout_s", 180.0))
        payload = {
            "prompt": args["prompt"],
            "cwd": args.get("cwd"),
            "model": args.get("model"),
            "wait": wait,
            "timeout_s": timeout_s,
        }
        return http_json(
            url,
            token,
            "POST",
            "/sessions",
            payload=payload,
            timeout=(timeout_s + 20.0 if wait else 30.0),
        )

    if name == "mesh_send_message":
        url = resolve_peer_url(cfg, args["peer"])
        sid = args["session_id"]
        wait = bool(args.get("wait", True))
        timeout_s = float(args.get("timeout_s", 180.0))
        payload = {
            "message": args["message"],
            "wait": wait,
            "timeout_s": timeout_s,
        }
        return http_json(
            url,
            token,
            "POST",
            f"/sessions/{sid}/messages",
            payload=payload,
            timeout=(timeout_s + 20.0 if wait else 30.0),
        )

    if name == "mesh_read_session":
        url = resolve_peer_url(cfg, args["peer"])
        sid = args["session_id"]
        src = args.get("source", "auto")
        tail = int(args.get("tail", 10))
        return http_json(url, token, "GET", f"/sessions/{sid}?source={src}&tail={tail}", timeout=20.0)

    if name == "mesh_cancel_session":
        url = resolve_peer_url(cfg, args["peer"])
        sid = args["session_id"]
        return http_json(url, token, "POST", f"/sessions/{sid}/cancel", payload={}, timeout=15.0)

    if name == "mesh_exec":
        url = resolve_peer_url(cfg, args["peer"])
        timeout_s = float(args.get("timeout_s", 30.0))
        payload = {
            "command": args["command"],
            "cwd": args.get("cwd"),
            "timeout_s": timeout_s,
        }
        return http_json(url, token, "POST", "/exec", payload=payload, timeout=timeout_s + 10.0)

    raise ValueError(f"Unknown MCP tool: {name}")


def handle_mcp_jsonrpc(msg: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Process one MCP JSON-RPC 2.0 request and return a response (or None for notifications)."""
    method = msg.get("method", "")
    rid = msg.get("id")
    params = msg.get("params") or {}

    if method == "notifications/initialized" or (rid is None and method.startswith("notifications/")):
        return None

    if method == "initialize":
        proto = params.get("protocolVersion") or MCP_PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "agy-mesh", "version": "0.1.0"},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tname = params.get("name", "")
        targs = params.get("arguments") or {}
        try:
            out = execute_tool(tname, targs, cfg=cfg)
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(out, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": f"Error calling {tname}: {exc}"}],
                    "isError": True,
                },
            }

    if rid is None:
        return None

    return {
        "jsonrpc": "2.0",
        "id": rid,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }
