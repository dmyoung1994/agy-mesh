"""High-level Python SDK ("Code Mode") for agy-mesh cross-machine orchestration."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, Iterable, List, Optional

from .config import load_config
from .mcp_tools import execute_tool


class Mesh:
    """
    Ergonomic Code Mode client for agy-mesh.

    Example:
        from agy_mesh import Mesh
        m = Mesh()
        print(m.peers())
        res = m.start("mac", "Check disk space and summarize")
        follow = m.send("mac", res["sessionId"], "Any files over 1GB?")
        results = m.fanout(["windows", "mac"], "Report hostname and uptime")
    """

    def __init__(self, cfg: Optional[Dict[str, Any]] = None) -> None:
        self.cfg = cfg or load_config()

    def peers(self) -> Dict[str, Any]:
        return execute_tool("mesh_list_peers", {}, cfg=self.cfg)

    def sessions(self, peer: str = "local", source: str = "all") -> Dict[str, Any]:
        return execute_tool("mesh_list_sessions", {"peer": peer, "source": source}, cfg=self.cfg)

    def start(
        self,
        peer: str,
        prompt: str,
        *,
        cwd: Optional[str] = None,
        model: Optional[str] = None,
        wait: bool = True,
        timeout_s: float = 180.0,
    ) -> Dict[str, Any]:
        return execute_tool(
            "mesh_start_session",
            {
                "peer": peer,
                "prompt": prompt,
                "cwd": cwd,
                "model": model,
                "wait": wait,
                "timeout_s": timeout_s,
            },
            cfg=self.cfg,
        )

    def send(
        self,
        peer: str,
        session_id: str,
        message: str,
        *,
        wait: bool = True,
        timeout_s: float = 180.0,
    ) -> Dict[str, Any]:
        return execute_tool(
            "mesh_send_message",
            {
                "peer": peer,
                "session_id": session_id,
                "message": message,
                "wait": wait,
                "timeout_s": timeout_s,
            },
            cfg=self.cfg,
        )

    def read(
        self,
        peer: str,
        session_id: str,
        *,
        source: str = "auto",
        tail: int = 10,
    ) -> Dict[str, Any]:
        return execute_tool(
            "mesh_read_session",
            {"peer": peer, "session_id": session_id, "source": source, "tail": tail},
            cfg=self.cfg,
        )

    def cancel(self, peer: str, session_id: str) -> Dict[str, Any]:
        return execute_tool("mesh_cancel_session", {"peer": peer, "session_id": session_id}, cfg=self.cfg)

    def exec(
        self,
        peer: str,
        command: str,
        *,
        cwd: Optional[str] = None,
        timeout_s: float = 30.0,
    ) -> Dict[str, Any]:
        return execute_tool(
            "mesh_exec",
            {"peer": peer, "command": command, "cwd": cwd, "timeout_s": timeout_s},
            cfg=self.cfg,
        )

    def fanout(
        self,
        peers: Iterable[str],
        prompt: str,
        *,
        cwd: Optional[str] = None,
        model: Optional[str] = None,
        timeout_s: float = 180.0,
    ) -> Dict[str, Dict[str, Any]]:
        """Start an ACP prompt in parallel across multiple peers and aggregate results."""
        peer_list: List[str] = list(peers)
        results: Dict[str, Dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=max(1, len(peer_list))) as ex:
            futs = {
                ex.submit(self.start, p, prompt, cwd=cwd, model=model, wait=True, timeout_s=timeout_s): p
                for p in peer_list
            }
            for fut in as_completed(futs):
                p = futs[fut]
                try:
                    results[p] = fut.result()
                except Exception as exc:
                    results[p] = {"error": str(exc)}
        return results

    def fanout_exec(
        self,
        peers: Iterable[str],
        command: str,
        *,
        timeout_s: float = 30.0,
    ) -> Dict[str, Dict[str, Any]]:
        """Run a fast shell command in parallel across multiple peers."""
        peer_list: List[str] = list(peers)
        results: Dict[str, Dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=max(1, len(peer_list))) as ex:
            futs = {ex.submit(self.exec, p, command, timeout_s=timeout_s): p for p in peer_list}
            for fut in as_completed(futs):
                p = futs[fut]
                try:
                    results[p] = fut.result()
                except Exception as exc:
                    results[p] = {"error": str(exc)}
        return results
