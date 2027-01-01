"""Configuration & authenticated HTTP client helpers for agy-mesh."""

from __future__ import annotations

import json
import os
import platform
import secrets
import shutil
import socket
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_PORT = 7433
DEFAULT_CONFIG_PATH = Path.home() / ".agy-mesh" / "config.json"
_CONFIG_LOCK = threading.Lock()


def sanitize_peer_url(url: str) -> str:
    """Normalize a peer base URL, stripping whitespace and stray trailing slashes/backslashes."""
    clean = str(url).strip().rstrip("/\\")
    if clean and "://" not in clean:
        clean = "http://" + clean
    return clean


def config_path() -> Path:
    env = os.environ.get("AGY_MESH_CONFIG")
    return Path(env).expanduser() if env else DEFAULT_CONFIG_PATH


def detect_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


def default_agy_bin() -> str:
    for candidate in ("agy", "agy.exe"):
        found = shutil.which(candidate)
        if found:
            return found
    home = Path.home()
    for p in (
        home / ".local" / "bin" / "agy.exe",
        home / ".local" / "bin" / "agy",
        Path("/usr/local/bin/agy"),
        Path("/opt/homebrew/bin/agy"),
    ):
        if p.exists():
            return str(p)
    return "agy"


def default_machine_name() -> str:
    sys_name = platform.system().lower()
    if sys_name == "darwin":
        return "mac"
    if sys_name == "windows":
        return "windows"
    return socket.gethostname().split(".")[0].lower()


def load_config() -> Dict[str, Any]:
    path = config_path()
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
    else:
        name = default_machine_name()
        ip = detect_lan_ip()
        data = {
            "name": name,
            "host": "0.0.0.0",
            "port": DEFAULT_PORT,
            "token": secrets.token_hex(32),
            "agy_bin": default_agy_bin(),
            "acp_flags": ["--dangerously-skip-permissions"],
            "allow_exec": True,
            "peers": {
                name: f"http://{ip}:{DEFAULT_PORT}",
            },
        }
    if os.environ.get("AGY_MESH_TOKEN"):
        data["token"] = os.environ["AGY_MESH_TOKEN"]
    data.setdefault("host", "0.0.0.0")
    data.setdefault("port", DEFAULT_PORT)
    data.setdefault("agy_bin", default_agy_bin())
    data.setdefault("acp_flags", ["--dangerously-skip-permissions"])
    data.setdefault("allow_exec", True)
    data.setdefault("auto_discovery", True)
    raw_peers = data.get("peers") or {}
    data["peers"] = {k.strip(): sanitize_peer_url(v) for k, v in raw_peers.items() if str(v).strip()}
    return data


def save_config(cfg: Dict[str, Any]) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(cfg, indent=2) + "\n"
    with _CONFIG_LOCK:
        fd, tmp_name = tempfile.mkstemp(prefix=".config.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass
    return path


def update_peer_url(cfg: Dict[str, Any], name: str, url: str, *, persist: bool = True) -> bool:
    """Thread-safely update a peer's URL in cfg (and persist to config.json if changed)."""
    clean_name = name.strip()
    clean_url = sanitize_peer_url(url)
    if not clean_name or not clean_url:
        return False
    with _CONFIG_LOCK:
        peers = cfg.setdefault("peers", {})
        if peers.get(clean_name) == clean_url:
            return False
        peers[clean_name] = clean_url
    if persist:
        save_config(cfg)
    return True


def resolve_peer_url(cfg: Dict[str, Any], peer: Optional[str]) -> str:
    peers: Dict[str, str] = cfg.get("peers", {})
    local_name = cfg.get("name", default_machine_name())
    local_url = f"http://127.0.0.1:{cfg.get('port', DEFAULT_PORT)}"
    if not peer or peer in ("local", "self", local_name):
        return local_url
    if peer.startswith("http://") or peer.startswith("https://"):
        return sanitize_peer_url(peer)
    if peer in peers:
        return sanitize_peer_url(peers[peer])
    # Case-insensitive fallback
    lower_map = {k.lower(): v for k, v in peers.items()}
    if peer.lower() in lower_map:
        return sanitize_peer_url(lower_map[peer.lower()])
    raise KeyError(
        f"Unknown peer '{peer}'. Configured peers: {', '.join(sorted(peers.keys())) or '(none)'}"
    )


def http_json(
    base_url: str,
    token: str,
    method: str,
    path: str,
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = 180.0,
) -> Dict[str, Any]:
    url = base_url.rstrip("/") + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(body)
        except Exception:
            detail = {"error": body or str(exc)}
        raise RuntimeError(f"HTTP {exc.code} from {url}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Cannot reach {url}: {exc.reason}") from exc
