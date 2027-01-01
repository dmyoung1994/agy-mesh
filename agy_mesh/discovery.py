"""Zero-dependency LAN peer auto-discovery & IP sync for agy-mesh.

Combines two complementary mechanisms using only the Python standard library:
1. HMAC-SHA256 signed UDP LAN broadcast beacons (works even if BOTH peers change
   IPs simultaneously and requires zero hardcoded bootstrap IPs).
2. Direct authenticated HTTP POST /announce fallback whenever the local LAN IP
   changes or the daemon starts (works even if a network filters UDP broadcast).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import socket
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

from .config import DEFAULT_PORT, detect_lan_ip, http_json, sanitize_peer_url, update_peer_url

BEACON_VERSION = 1
MAX_CLOCK_SKEW_S = 120.0
DEFAULT_INTERVAL_S = 10.0


def _sign_beacon(token: str, name: str, port: int, ts: int) -> str:
    msg = f"agy-mesh:v{BEACON_VERSION}:{name}:{port}:{ts}".encode("utf-8")
    return hmac.new(token.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def build_beacon(token: str, name: str, port: int, ts: Optional[int] = None) -> bytes:
    now = int(time.time()) if ts is None else int(ts)
    payload = {
        "v": BEACON_VERSION,
        "service": "agy-mesh",
        "name": name,
        "port": int(port),
        "ts": now,
        "sig": _sign_beacon(token, name, int(port), now),
    }
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def verify_beacon(
    raw: bytes,
    token: str,
    now: Optional[float] = None,
    max_skew_s: float = MAX_CLOCK_SKEW_S,
) -> Optional[Tuple[str, int]]:
    if not token or not raw or len(raw) > 2048:
        return None
    try:
        data = json.loads(raw.decode("utf-8", errors="strict"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("service") != "agy-mesh" or data.get("v") != BEACON_VERSION:
        return None
    name = data.get("name")
    port = data.get("port")
    ts = data.get("ts")
    sig = data.get("sig")
    if (
        not isinstance(name, str)
        or not name.strip()
        or not isinstance(port, int)
        or not (1 <= port <= 65535)
        or not isinstance(ts, int)
        or not isinstance(sig, str)
    ):
        return None
    ref_now = time.time() if now is None else now
    if abs(ref_now - float(ts)) > max_skew_s:
        return None
    expected = _sign_beacon(token, name, port, ts)
    if not hmac.compare_digest(sig, expected):
        return None
    return name.strip(), port


def _broadcast_targets(lan_ip: str) -> list:
    targets = ["255.255.255.255"]
    parts = lan_ip.split(".")
    if len(parts) == 4 and all(p.isdigit() for p in parts):
        sub24 = f"{parts[0]}.{parts[1]}.{parts[2]}.255"
        if sub24 not in targets:
            targets.append(sub24)
    return targets


class PeerDiscovery:
    """Background UDP beacon listener + periodic broadcaster + HTTP /announce sync."""

    def __init__(
        self,
        cfg: Dict[str, Any],
        *,
        udp_port: Optional[int] = None,
        interval_s: float = DEFAULT_INTERVAL_S,
        persist: bool = True,
        log_fn: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.cfg = cfg
        self.http_port = int(cfg.get("port", DEFAULT_PORT))
        self.udp_port = int(udp_port if udp_port is not None else cfg.get("discovery_port", self.http_port))
        self.interval_s = max(1.0, float(cfg.get("discovery_interval_s", interval_s)))
        self.persist = persist
        self._log = log_fn or (lambda msg: print(f"[{time.strftime('%H:%M:%S')}] [discovery] {msg}", flush=True))

        self._stop = threading.Event()
        self._rx_sock: Optional[socket.socket] = None
        self._rx_thread: Optional[threading.Thread] = None
        self._tx_thread: Optional[threading.Thread] = None
        self._last_lan_ip: Optional[str] = None
        self._beacons_sent = 0
        self._beacons_received = 0
        self._peer_updates = 0
        self._listening = False

    def info(self) -> Dict[str, Any]:
        return {
            "enabled": True,
            "listening": self._listening,
            "udpPort": self.udp_port,
            "intervalS": self.interval_s,
            "lanIp": self._last_lan_ip or detect_lan_ip(),
            "beaconsSent": self._beacons_sent,
            "beaconsReceived": self._beacons_received,
            "peerUpdates": self._peer_updates,
        }

    def start(self) -> None:
        if self._tx_thread and self._tx_thread.is_alive():
            return
        self._stop.clear()
        self._open_rx_socket()
        if self._rx_sock is not None:
            self._rx_thread = threading.Thread(target=self._listen_loop, name="agy-mesh-udp-rx", daemon=True)
            self._rx_thread.start()
        self._tx_thread = threading.Thread(target=self._announce_loop, name="agy-mesh-udp-tx", daemon=True)
        self._tx_thread.start()

    def stop(self) -> None:
        self._stop.set()
        sock = self._rx_sock
        self._rx_sock = None
        self._listening = False
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        for t in (self._rx_thread, self._tx_thread):
            if t and t.is_alive():
                t.join(timeout=1.5)

    def _open_rx_socket(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.settimeout(1.0)
            sock.bind(("", self.udp_port))
            self._rx_sock = sock
            self._listening = True
        except OSError as exc:
            self._log(f"UDP listener bind failed on :{self.udp_port} ({exc}); HTTP /announce still active")
            try:
                sock.close()
            except Exception:
                pass

    def _send_udp_beacon(self, lan_ip: str, unicast_ip: Optional[str] = None) -> None:
        token = self.cfg.get("token", "")
        name = self.cfg.get("name", "")
        if not token or not name:
            return
        pkt = build_beacon(token, name, self.http_port)
        targets = [unicast_ip] if unicast_ip else _broadcast_targets(lan_ip)

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            # Bind to the active LAN interface IP so macOS/Windows don't route
            # 255.255.255.255 out a virtual/VPN/WSL adapter.
            if lan_ip and not lan_ip.startswith("127."):
                try:
                    sock.bind((lan_ip, 0))
                except OSError:
                    pass
            for dst in targets:
                try:
                    sock.sendto(pkt, (dst, self.udp_port))
                    self._beacons_sent += 1
                except OSError:
                    pass
        finally:
            sock.close()

    def _http_announce_peers(self, lan_ip: str) -> None:
        token = self.cfg.get("token", "")
        self_name = self.cfg.get("name", "")
        if not token or not self_name or not lan_ip or lan_ip.startswith("127."):
            return
        my_url = f"http://{lan_ip}:{self.http_port}"
        peers_snapshot = dict(self.cfg.get("peers", {}))
        for peer_name, peer_url in peers_snapshot.items():
            if peer_name == self_name:
                continue
            clean_url = sanitize_peer_url(peer_url)
            if not clean_url:
                continue
            try:
                http_json(
                    clean_url,
                    token,
                    "POST",
                    "/announce",
                    {"name": self_name, "port": self.http_port, "url": my_url},
                    timeout=3.0,
                )
            except Exception:
                # Peer may be asleep or currently have a stale IP (UDP beacon will heal it).
                pass

    def _listen_loop(self) -> None:
        self_name = self.cfg.get("name", "")
        while not self._stop.is_set():
            sock = self._rx_sock
            if sock is None:
                break
            try:
                raw, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break

            sender_ip = addr[0]
            if not sender_ip or sender_ip.startswith("127.") or sender_ip == "0.0.0.0":
                continue

            token = self.cfg.get("token", "")
            verified = verify_beacon(raw, token)
            if not verified:
                continue

            peer_name, peer_port = verified
            if peer_name == self_name:
                continue

            self._beacons_received += 1
            new_url = f"http://{sender_ip}:{peer_port}"
            changed = update_peer_url(self.cfg, peer_name, new_url, persist=self.persist)
            if changed:
                self._peer_updates += 1
                self._log(f"peer '{peer_name}' updated via UDP -> {new_url}")
                # Reply immediately via unicast so the sender learns our IP in <50ms.
                lan_ip = self._last_lan_ip or detect_lan_ip()
                self._send_udp_beacon(lan_ip, unicast_ip=sender_ip)

    def _announce_loop(self) -> None:
        self_name = self.cfg.get("name", "")
        first_run = True
        while not self._stop.is_set():
            lan_ip = detect_lan_ip()
            ip_changed = (lan_ip != self._last_lan_ip)
            bind_host = str(self.cfg.get("host", "0.0.0.0"))
            if lan_ip and not lan_ip.startswith("127.") and not bind_host.startswith("127."):
                self._last_lan_ip = lan_ip
                my_url = f"http://{lan_ip}:{self.http_port}"
                if update_peer_url(self.cfg, self_name, my_url, persist=self.persist):
                    self._log(f"self '{self_name}' LAN IP updated -> {my_url}")
                self._send_udp_beacon(lan_ip)
                if first_run or ip_changed:
                    self._http_announce_peers(lan_ip)
            first_run = False
            self._stop.wait(self.interval_s)
