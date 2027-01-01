import json
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agy_mesh.config import http_json, sanitize_peer_url
from agy_mesh.daemon import MeshServer
from agy_mesh.discovery import PeerDiscovery, build_beacon, verify_beacon
from agy_mesh.mcp_tools import handle_mcp_jsonrpc


def test_url_sanitizer_and_beacon_crypto():
    assert sanitize_peer_url("http://192.168.68.77:7433\\") == "http://192.168.68.77:7433"
    assert sanitize_peer_url("  http://192.168.68.77:7433///  ") == "http://192.168.68.77:7433"
    assert sanitize_peer_url("192.168.68.77:7433\\") == "http://192.168.68.77:7433"

    tok = "super-secret-token"
    pkt = build_beacon(tok, "mac", 7433, ts=1_700_000_000)
    assert verify_beacon(pkt, tok, now=1_700_000_010) == ("mac", 7433)
    assert verify_beacon(pkt, "wrong-token", now=1_700_000_010) is None
    assert verify_beacon(pkt, tok, now=1_700_000_500) is None  # expired clock skew
    assert verify_beacon(pkt.replace(b"mac", b"win"), tok, now=1_700_000_010) is None  # tampered


def test_daemon_auth_and_mcp_protocol():
    cfg = {
        "name": "test-node",
        "host": "127.0.0.1",
        "port": 17433,
        "token": "test-secret-token-123",
        "agy_bin": "agy",
        "acp_flags": ["--dangerously-skip-permissions"],
        "allow_exec": True,
        "peers": {"test-node": "http://127.0.0.1:17433"},
    }
    srv = MeshServer(cfg, enable_discovery=False, persist_config=False)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = "http://127.0.0.1:17433"
        # 1. Health check with valid token
        h = http_json(base, cfg["token"], "GET", "/health")
        assert h["ok"] is True
        assert h["name"] == "test-node"
        assert "lanIp" in h

        # 2. Invalid token rejected
        try:
            http_json(base, "wrong-token", "GET", "/health")
            assert False, "Expected 403 for invalid token"
        except RuntimeError as exc:
            assert "403" in str(exc)

        # 3. Direct /exec works
        ex = http_json(base, cfg["token"], "POST", "/exec", {"command": "echo mesh_ok"})
        assert ex["exitCode"] == 0
        assert "mesh_ok" in ex["stdout"]

        # 3b. POST /announce updates remote peer IP dynamically
        ann = http_json(
            base,
            cfg["token"],
            "POST",
            "/announce",
            {"name": "windows", "port": 7433, "url": "http://192.168.68.62:7433\\"},
        )
        assert ann["ok"] is True
        assert ann["updated"] is True
        assert ann["url"] == "http://192.168.68.62:7433"
        assert cfg["peers"]["windows"] == "http://192.168.68.62:7433"
        # Repeat announce is idempotent
        ann2 = http_json(
            base,
            cfg["token"],
            "POST",
            "/announce",
            {"name": "windows", "port": 7433, "url": "http://192.168.68.62:7433"},
        )
        assert ann2["updated"] is False

        # 3c. PeerDiscovery starts and stops cleanly on an ephemeral UDP port
        disc_cfg = dict(cfg, host="0.0.0.0", peers={"test-node": "http://127.0.0.1:17433"})
        disc = PeerDiscovery(disc_cfg, udp_port=17434, interval_s=60.0, persist=False)
        disc.start()
        time.sleep(0.15)
        dinfo = disc.info()
        assert dinfo["enabled"] is True
        assert dinfo["listening"] is True
        assert dinfo["beaconsSent"] >= 1
        disc.stop()

        # 4. MCP initialize + tools/list + tools/call (mesh_list_peers)
        r_init = handle_mcp_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, cfg=cfg)
        assert r_init["result"]["serverInfo"]["name"] == "agy-mesh"

        r_tools = handle_mcp_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, cfg=cfg)
        names = {tool["name"] for tool in r_tools["result"]["tools"]}
        assert {"mesh_list_peers", "mesh_start_session", "mesh_send_message", "mesh_read_session"} <= names

        r_call = handle_mcp_jsonrpc(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "mesh_list_peers", "arguments": {}}},
            cfg=cfg,
        )
        assert r_call["result"]["isError"] is False
        parsed = json.loads(r_call["result"]["content"][0]["text"])
        assert any(p["peer"] == "test-node" and p["online"] is True for p in parsed["peers"])

        # 5. Streamable HTTP /mcp endpoint
        r_http_mcp = http_json(base, cfg["token"], "POST", "/mcp", {"jsonrpc": "2.0", "id": 9, "method": "tools/list"})
        assert len(r_http_mcp["result"]["tools"]) == 7

        # 6. Code Mode Python SDK (`Mesh`) + parallel fanout_exec
        from agy_mesh import Mesh
        m = Mesh(cfg=cfg)
        assert any(p["peer"] == "test-node" and p["online"] is True for p in m.peers()["peers"])
        fan = m.fanout_exec(["test-node"], "echo codemode_ok")
        assert fan["test-node"]["exitCode"] == 0
        assert "codemode_ok" in fan["test-node"]["stdout"]

        print("ALL_MESH_UNIT_TESTS_PASSED")
    finally:
        srv.shutdown()
        srv.acp.close()
        srv.server_close()


if __name__ == "__main__":
    test_url_sanitizer_and_beacon_crypto()
    test_daemon_auth_and_mcp_protocol()
