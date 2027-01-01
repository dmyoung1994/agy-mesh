"""Authenticated LAN HTTP + ACP + Streamable HTTP MCP peer daemon for agy-mesh."""

from __future__ import annotations

import hmac
import io
import json
import os
import platform
import socket
import subprocess
import tarfile
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from . import __version__
from .acp_manager import ACPManager
from .app_sessions import list_app_sessions, read_app_session
from .config import detect_lan_ip, load_config, sanitize_peer_url, update_peer_url
from .discovery import PeerDiscovery
from .mcp_tools import handle_mcp_jsonrpc


class MeshServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        cfg: Dict[str, Any],
        *,
        enable_discovery: bool = False,
        persist_config: bool = True,
    ) -> None:
        self.cfg = cfg
        self.persist_config = persist_config
        self.started_at = time.time()
        self.acp = ACPManager(
            agy_bin=cfg.get("agy_bin", "agy"),
            acp_flags=cfg.get("acp_flags", ["--dangerously-skip-permissions"]),
        )
        self.discovery: Optional[PeerDiscovery] = (
            PeerDiscovery(cfg, persist=persist_config) if enable_discovery else None
        )
        host = cfg.get("host", "0.0.0.0")
        port = int(cfg.get("port", 7433))
        super().__init__((host, port), MeshRequestHandler)


class MeshRequestHandler(BaseHTTPRequestHandler):
    server: MeshServer

    def log_message(self, fmt: str, *args: Any) -> None:  # pragma: no cover
        ts = time.strftime("%H:%M:%S")
        print(f"[{ts}] {self.address_string()} {fmt % args}", flush=True)

    def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _check_auth(self) -> bool:
        expected = self.server.cfg.get("token", "")
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            self._send_json(401, {"error": "Missing Bearer token"})
            return False
        got = auth[len("Bearer ") :].strip()
        if not expected or not hmac.compare_digest(got, expected):
            self._send_json(403, {"error": "Invalid Bearer token"})
            return False
        return True

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/ping":
            self._send_json(200, {"ok": True, "service": "agy-mesh", "version": __version__})
            return

        if not self._check_auth():
            return

        try:
            if path == "/health":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "service": "agy-mesh",
                        "version": __version__,
                        "name": self.server.cfg.get("name"),
                        "hostname": socket.gethostname(),
                        "os": platform.system(),
                        "osVersion": platform.version(),
                        "arch": platform.machine(),
                        "python": platform.python_version(),
                        "uptimeS": round(time.time() - self.server.started_at, 1),
                        "lanIp": detect_lan_ip(),
                        "allowExec": bool(self.server.cfg.get("allow_exec", True)),
                        "discovery": self.server.discovery.info() if self.server.discovery else {"enabled": False},
                        "acp": self.server.acp.info(),
                        "peers": sorted(self.server.cfg.get("peers", {}).keys()),
                    },
                )
                return

            if path == "/bundle.tar.gz":
                repo_root = Path(__file__).resolve().parent.parent
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                    for rel in ("README.md", "LICENSE", "pyproject.toml", "run_mcp.py", "agy_mesh", "skills", "tests"):
                        p = repo_root / rel
                        if p.exists():
                            tf.add(
                                p,
                                arcname=rel,
                                filter=lambda ti: None if ("__pycache__" in ti.name or ti.name.endswith(".pyc")) else ti,
                            )
                data = buf.getvalue()
                self.send_response(200)
                self.send_header("Content-Type", "application/gzip")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            if path == "/sessions":
                src = (qs.get("source") or ["all"])[0]
                sessions = []
                if src in ("all", "acp"):
                    sessions.extend(self.server.acp.list_sessions())
                if src in ("all", "app"):
                    sessions.extend(list_app_sessions(limit=20))
                sessions.sort(key=lambda x: str(x.get("updatedAt", "")), reverse=True)
                self._send_json(
                    200,
                    {
                        "peer": self.server.cfg.get("name"),
                        "source": src,
                        "sessions": sessions,
                    },
                )
                return

            if path.startswith("/sessions/"):
                sid = path[len("/sessions/") :]
                src = (qs.get("source") or ["auto"])[0]
                tail = int((qs.get("tail") or ["10"])[0])
                res = None
                if src in ("auto", "acp"):
                    res = self.server.acp.read_session(sid, tail=tail)
                if res is None and src in ("auto", "app"):
                    res = read_app_session(sid, tail=tail)
                if res is None:
                    self._send_json(404, {"error": f"Session '{sid}' not found"})
                    return
                self._send_json(200, res)
                return

            self._send_json(404, {"error": f"Unknown route: {path}"})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        if not self._check_auth():
            return

        try:
            body = self._read_json_body()

            # Peer IP announce (auto-IP sync fallback when UDP broadcast isn't available)
            if path == "/announce":
                peer_name = str(body.get("name", "")).strip()
                if not peer_name:
                    self._send_json(400, {"error": "Missing 'name' field"})
                    return
                peer_port = int(body.get("port", self.server.cfg.get("port", 7433)))
                client_ip = self.client_address[0]
                if client_ip and not client_ip.startswith("127.") and client_ip != "::1":
                    new_url = f"http://{client_ip}:{peer_port}"
                elif body.get("url"):
                    new_url = sanitize_peer_url(str(body["url"]))
                else:
                    new_url = f"http://{client_ip}:{peer_port}"
                changed = False
                if peer_name != self.server.cfg.get("name"):
                    changed = update_peer_url(
                        self.server.cfg,
                        peer_name,
                        new_url,
                        persist=self.server.persist_config,
                    )
                    if changed:
                        self.log_message("peer '%s' updated via /announce -> %s", peer_name, new_url)
                self_name = self.server.cfg.get("name", "")
                self_url = f"http://{detect_lan_ip()}:{int(self.server.cfg.get('port', 7433))}"
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "peer": peer_name,
                        "url": new_url,
                        "updated": changed,
                        "self": {"name": self_name, "url": self_url},
                    },
                )
                return

            # Streamable HTTP MCP endpoint
            if path == "/mcp":
                resp = handle_mcp_jsonrpc(body, cfg=self.server.cfg)
                if resp is None:
                    self.send_response(202)
                    self.end_headers()
                else:
                    self._send_json(200, resp)
                return

            # Start new ACP session
            if path == "/sessions":
                res = self.server.acp.create_session(
                    cwd=body.get("cwd"),
                    prompt=body.get("prompt"),
                    model=body.get("model"),
                    wait=bool(body.get("wait", True)),
                    timeout_s=float(body.get("timeout_s", 180.0)),
                )
                self._send_json(200, res)
                return

            # Send follow-up message or cancel an ACP session
            if path.startswith("/sessions/"):
                rest = path[len("/sessions/") :]
                parts = rest.split("/")
                if len(parts) == 2 and parts[1] == "messages":
                    sid = parts[0]
                    msg = body.get("message")
                    if not msg:
                        self._send_json(400, {"error": "Missing 'message' field"})
                        return
                    res = self.server.acp.send_message(
                        sid,
                        str(msg),
                        wait=bool(body.get("wait", True)),
                        timeout_s=float(body.get("timeout_s", 180.0)),
                        cwd=body.get("cwd"),
                    )
                    self._send_json(200, res)
                    return

                if len(parts) == 2 and parts[1] == "cancel":
                    sid = parts[0]
                    res = self.server.acp.cancel_session(sid)
                    self._send_json(200, res)
                    return

            if path == "/exec":
                if not self.server.cfg.get("allow_exec", True):
                    self._send_json(403, {"error": "Direct /exec disabled on this peer"})
                    return
                cmd = body.get("command")
                if not cmd:
                    self._send_json(400, {"error": "Missing 'command' field"})
                    return
                cwd = body.get("cwd")
                if cwd:
                    cwd = str(Path(cwd).expanduser())
                timeout_s = max(1.0, min(120.0, float(body.get("timeout_s", 30.0))))
                t0 = time.perf_counter()
                proc = subprocess.run(
                    str(cmd),
                    shell=True,
                    cwd=cwd if (cwd and os.path.isdir(cwd)) else None,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_s,
                )
                self._send_json(
                    200,
                    {
                        "peer": self.server.cfg.get("name"),
                        "exitCode": proc.returncode,
                        "elapsedMs": round((time.perf_counter() - t0) * 1000.0, 1),
                        "stdout": proc.stdout[-16000:],
                        "stderr": proc.stderr[-8000:],
                    },
                )
                return

            self._send_json(404, {"error": f"Unknown route: {path}"})
        except KeyError as exc:
            self._send_json(404, {"error": str(exc)})
        except subprocess.TimeoutExpired:
            self._send_json(408, {"error": "Command timed out"})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})


def run_daemon(cfg: Optional[Dict[str, Any]] = None) -> None:
    cfg = cfg or load_config()
    auto_disc = bool(cfg.get("auto_discovery", True))
    srv = MeshServer(cfg, enable_discovery=auto_disc, persist_config=True)
    host = cfg.get("host", "0.0.0.0")
    port = int(cfg.get("port", 7433))
    if srv.discovery is not None:
        srv.discovery.start()
    print(
        f"agy-mesh daemon v{__version__} ({cfg.get('name')}) listening on http://{host}:{port}"
        + (f" (auto-discovery UDP :{srv.discovery.udp_port})" if srv.discovery else ""),
        flush=True,
    )
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if srv.discovery is not None:
            srv.discovery.stop()
        srv.acp.close()
        srv.server_close()
