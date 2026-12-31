"""Persistent ACP (Agent Client Protocol) JSON-RPC session manager wrapping `agy acp`."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional


def _now_iso() -> str:
    return dt.datetime.now(tz=dt.timezone.utc).isoformat()


class ACPSessionState:
    """Tracks live & historical turns for one ACP session."""

    def __init__(self, session_id: str, cwd: str, title: str = "") -> None:
        self.session_id = session_id
        self.cwd = cwd
        self.title = title or session_id
        self.created_at = _now_iso()
        self.updated_at = self.created_at
        self.status = "idle"  # idle | running | error
        self.messages: List[Dict[str, Any]] = []
        self.active_text_chunks: List[str] = []
        self.active_tool_events: List[Dict[str, Any]] = []
        self.last_usage: Optional[Dict[str, Any]] = None
        self.last_error: Optional[str] = None
        self.done_event = threading.Event()
        self.done_event.set()
        self.lock = threading.Lock()

    def to_summary(self) -> Dict[str, Any]:
        with self.lock:
            last_asst = next(
                (m["text"] for m in reversed(self.messages) if m["role"] == "assistant"),
                "".join(self.active_text_chunks),
            )
            return {
                "sessionId": self.session_id,
                "source": "acp",
                "cwd": self.cwd,
                "title": self.title,
                "status": self.status,
                "updatedAt": self.updated_at,
                "messageCount": len(self.messages),
                "lastReplyPreview": (last_asst or "")[:240],
            }

    def to_detail(self, tail: int = 10) -> Dict[str, Any]:
        with self.lock:
            return {
                "sessionId": self.session_id,
                "source": "acp",
                "cwd": self.cwd,
                "title": self.title,
                "status": self.status,
                "updatedAt": self.updated_at,
                "totalMessages": len(self.messages),
                "messages": self.messages[-max(1, tail) :],
                "streamingText": "".join(self.active_text_chunks) if self.status == "running" else "",
                "recentToolEvents": self.active_tool_events[-12:],
                "lastUsage": self.last_usage,
                "lastError": self.last_error,
            }


class ACPManager:
    """
    Maintains a persistent `agy acp` stdio JSON-RPC server process and exposes
    thread-safe multi-turn session creation, prompting (sync or async), listing,
    reading, and cancellation.
    """

    def __init__(self, agy_bin: str = "agy", acp_flags: Optional[List[str]] = None) -> None:
        self.agy_bin = agy_bin
        self.acp_flags = list(acp_flags) if acp_flags is not None else ["--dangerously-skip-permissions"]
        self._proc: Optional[subprocess.Popen[str]] = None
        self._proc_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._req_id = 0
        self._pending: Dict[int, tuple[threading.Event, Dict[str, Any]]] = {}
        self._pending_lock = threading.Lock()
        self._sessions: Dict[str, ACPSessionState] = {}
        self._sessions_lock = threading.Lock()
        self._initialized = False
        self._agent_info: Dict[str, Any] = {}
        self._stderr_tail: List[str] = []

    def ensure_started(self) -> None:
        with self._proc_lock:
            if self._proc is not None and self._proc.poll() is None and self._initialized:
                return
            self._stop_unlocked()
            cmd = [self.agy_bin, "acp", *self.acp_flags]
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
            threading.Thread(target=self._stdout_loop, args=(self._proc,), daemon=True).start()
            threading.Thread(target=self._stderr_loop, args=(self._proc,), daemon=True).start()
            resp = self._rpc_call_unlocked(
                "initialize",
                {"protocolVersion": 1, "clientCapabilities": {}},
                timeout=30.0,
            )
            if "error" in resp:
                raise RuntimeError(f"ACP initialize failed: {resp['error']}")
            self._agent_info = resp.get("result", {}).get("agentInfo", {})
            self._initialized = True

    def _stop_unlocked(self) -> None:
        self._initialized = False
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

    def close(self) -> None:
        with self._proc_lock:
            self._stop_unlocked()

    def _stderr_loop(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            txt = line.strip()
            if txt:
                self._stderr_tail.append(txt)
                if len(self._stderr_tail) > 40:
                    self._stderr_tail = self._stderr_tail[-40:]

    def _stdout_loop(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue

            # Response to one of our outgoing JSON-RPC requests
            if "id" in msg and "method" not in msg:
                rid = msg["id"]
                with self._pending_lock:
                    entry = self._pending.pop(rid, None)
                if entry is not None:
                    ev, box = entry
                    box["response"] = msg
                    ev.set()
                continue

            # Server-to-client JSON-RPC request (e.g. session/request_permission)
            if "id" in msg and "method" in msg:
                self._handle_server_request(msg)
                continue

            # Notification (e.g. session/update)
            if msg.get("method") == "session/update":
                self._handle_session_update(msg.get("params", {}))

        # Process exited: wake all pending callers
        with self._pending_lock:
            for rid, (ev, box) in list(self._pending.items()):
                box["response"] = {"error": {"code": -32000, "message": "ACP process exited unexpectedly"}}
                ev.set()
            self._pending.clear()

    def _handle_server_request(self, msg: Dict[str, Any]) -> None:
        rid = msg["id"]
        method = msg.get("method", "")
        params = msg.get("params", {})
        if method == "session/request_permission":
            options = params.get("options", [])
            chosen = None
            for opt in options:
                if opt.get("kind") in ("allow_always", "allow_once"):
                    chosen = opt.get("optionId")
                    break
            if chosen is None and options:
                chosen = options[0].get("optionId")
            reply = {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"outcome": {"outcome": "selected", "optionId": chosen}},
            }
        else:
            reply = {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32601, "message": f"Unsupported client method: {method}"},
            }
        self._write_raw(reply)

    def _handle_session_update(self, params: Dict[str, Any]) -> None:
        sid = params.get("sessionId")
        upd = params.get("update", {})
        if not sid or not isinstance(upd, dict):
            return
        with self._sessions_lock:
            st = self._sessions.get(sid)
        if st is None:
            return
        utype = upd.get("sessionUpdate", "")
        with st.lock:
            st.updated_at = _now_iso()
            if utype == "agent_message_chunk":
                content = upd.get("content", {})
                if isinstance(content, dict) and content.get("type") == "text":
                    st.active_text_chunks.append(content.get("text", ""))
            elif utype in ("tool_call", "tool_call_update"):
                st.active_tool_events.append(
                    {
                        "type": utype,
                        "title": upd.get("title") or upd.get("toolCallId"),
                        "status": upd.get("status"),
                        "timestamp": st.updated_at,
                    }
                )
                if len(st.active_tool_events) > 50:
                    st.active_tool_events = st.active_tool_events[-50:]
            elif utype == "usage_update":
                st.last_usage = upd

    def _write_raw(self, payload: Dict[str, Any]) -> None:
        with self._write_lock:
            if self._proc is None or self._proc.stdin is None:
                raise RuntimeError("ACP process is not running")
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()

    def _rpc_call_unlocked(
        self, method: str, params: Dict[str, Any], timeout: float = 120.0
    ) -> Dict[str, Any]:
        with self._pending_lock:
            self._req_id += 1
            rid = self._req_id
            ev = threading.Event()
            box: Dict[str, Any] = {}
            self._pending[rid] = (ev, box)
        self._write_raw({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        if not ev.wait(timeout=timeout):
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise TimeoutError(f"ACP RPC '{method}' timed out after {timeout:.1f}s")
        return box.get("response", {})

    def rpc_call(self, method: str, params: Dict[str, Any], timeout: float = 120.0) -> Dict[str, Any]:
        self.ensure_started()
        return self._rpc_call_unlocked(method, params, timeout=timeout)

    def info(self) -> Dict[str, Any]:
        with self._sessions_lock:
            running = sum(1 for s in self._sessions.values() if s.status == "running")
            total = len(self._sessions)
        return {
            "initialized": self._initialized,
            "agentInfo": self._agent_info,
            "loadedSessions": total,
            "runningSessions": running,
            "stderrTail": self._stderr_tail[-5:],
        }

    def list_sessions(self) -> List[Dict[str, Any]]:
        merged: Dict[str, Dict[str, Any]] = {}
        try:
            resp = self.rpc_call("session/list", {}, timeout=15.0)
            for item in resp.get("result", {}).get("sessions", []):
                sid = item.get("sessionId")
                if not sid:
                    continue
                merged[sid] = {
                    "sessionId": sid,
                    "source": "acp",
                    "cwd": item.get("cwd", ""),
                    "title": item.get("title", sid),
                    "status": "idle",
                    "updatedAt": item.get("updatedAt", ""),
                }
        except Exception:
            pass

        with self._sessions_lock:
            for sid, st in self._sessions.items():
                summary = st.to_summary()
                if sid in merged:
                    merged[sid].update(summary)
                else:
                    merged[sid] = summary

        out = list(merged.values())
        out.sort(key=lambda x: str(x.get("updatedAt", "")), reverse=True)
        return out

    def create_session(
        self,
        cwd: Optional[str] = None,
        prompt: Optional[str] = None,
        model: Optional[str] = None,
        wait: bool = True,
        timeout_s: float = 180.0,
    ) -> Dict[str, Any]:
        work_dir = str(Path(cwd).expanduser().resolve()) if cwd else str(Path.home())
        if not os.path.isdir(work_dir):
            work_dir = str(Path.home())
        resp = self.rpc_call("session/new", {"cwd": work_dir, "mcpServers": []}, timeout=30.0)
        if "error" in resp:
            raise RuntimeError(f"session/new failed: {resp['error']}")
        res = resp.get("result", {})
        sid = res["sessionId"]

        if model:
            try:
                self.rpc_call("session/set_model", {"sessionId": sid, "modelId": model}, timeout=15.0)
            except Exception:
                pass

        st = ACPSessionState(sid, work_dir, title=(prompt[:80] if prompt else sid))
        with self._sessions_lock:
            self._sessions[sid] = st

        if prompt:
            return self.send_message(sid, prompt, wait=wait, timeout_s=timeout_s)
        return {
            "sessionId": sid,
            "cwd": work_dir,
            "status": "idle",
            "availableModels": [
                m.get("modelId") for m in res.get("models", {}).get("availableModels", [])
            ],
        }

    def _ensure_session_loaded(self, session_id: str, cwd: Optional[str] = None) -> ACPSessionState:
        with self._sessions_lock:
            st = self._sessions.get(session_id)
        if st is not None:
            return st

        work_dir = cwd or str(Path.home())
        # Try ACP session/resume then session/load so persistent sessions survive daemon restarts
        loaded = False
        for method in ("session/resume", "session/load"):
            try:
                resp = self.rpc_call(
                    method,
                    {"sessionId": session_id, "cwd": work_dir, "mcpServers": []},
                    timeout=20.0,
                )
                if "error" not in resp:
                    loaded = True
                    break
            except Exception:
                continue
        if not loaded:
            raise KeyError(f"ACP session '{session_id}' not found or could not be resumed")
        st = ACPSessionState(session_id, work_dir)
        with self._sessions_lock:
            self._sessions[session_id] = st
        return st

    def send_message(
        self,
        session_id: str,
        message: str,
        wait: bool = True,
        timeout_s: float = 180.0,
        cwd: Optional[str] = None,
    ) -> Dict[str, Any]:
        st = self._ensure_session_loaded(session_id, cwd=cwd)
        with st.lock:
            if st.status == "running":
                raise RuntimeError(
                    f"Session '{session_id}' is currently running a turn. Poll read_session or cancel first."
                )
            st.status = "running"
            st.last_error = None
            st.active_text_chunks = []
            st.active_tool_events = []
            st.updated_at = _now_iso()
            st.messages.append({"role": "user", "text": message, "timestamp": st.updated_at})
            if st.title == st.session_id:
                st.title = message[:80]
            st.done_event.clear()

        def _worker() -> None:
            try:
                resp = self.rpc_call(
                    "session/prompt",
                    {
                        "sessionId": session_id,
                        "prompt": [{"type": "text", "text": message}],
                    },
                    timeout=max(timeout_s, 600.0),
                )
                with st.lock:
                    reply_text = "".join(st.active_text_chunks).strip()
                    st.updated_at = _now_iso()
                    if "error" in resp:
                        st.status = "error"
                        st.last_error = str(resp["error"])
                    else:
                        res = resp.get("result", {})
                        if res.get("usage"):
                            st.last_usage = res["usage"]
                        st.messages.append(
                            {
                                "role": "assistant",
                                "text": reply_text,
                                "timestamp": st.updated_at,
                                "stopReason": res.get("stopReason"),
                            }
                        )
                        st.status = "idle"
            except Exception as exc:
                with st.lock:
                    st.status = "error"
                    st.last_error = str(exc)
                    st.updated_at = _now_iso()
            finally:
                st.done_event.set()

        t = threading.Thread(target=_worker, daemon=True)
        t.start()

        if not wait:
            return {
                "sessionId": session_id,
                "status": "running",
                "accepted": True,
                "message": "Turn started asynchronously; call mesh_read_session to check progress.",
            }

        finished = st.done_event.wait(timeout=timeout_s)
        detail = st.to_detail(tail=6)
        if not finished:
            detail["timedOutWaiting"] = True
            detail["note"] = (
                f"Turn is still running on remote host after {timeout_s}s; call mesh_read_session to poll."
            )
            return detail

        last_reply = next(
            (m["text"] for m in reversed(detail["messages"]) if m["role"] == "assistant"),
            "",
        )
        return {
            "sessionId": session_id,
            "status": detail["status"],
            "reply": last_reply,
            "recentToolEvents": detail["recentToolEvents"],
            "usage": detail["lastUsage"],
            "error": detail["lastError"],
        }

    def read_session(self, session_id: str, tail: int = 10) -> Optional[Dict[str, Any]]:
        with self._sessions_lock:
            st = self._sessions.get(session_id)
        if st is not None:
            return st.to_detail(tail=tail)
        # Check if it exists in persistent ACP list
        for s in self.list_sessions():
            if s.get("sessionId") == session_id:
                return {
                    **s,
                    "messages": [],
                    "note": "Session exists in ACP history; send a message to resume it.",
                }
        return None

    def cancel_session(self, session_id: str) -> Dict[str, Any]:
        self.ensure_started()
        # ACP session/cancel is a notification
        self._write_raw(
            {
                "jsonrpc": "2.0",
                "method": "session/cancel",
                "params": {"sessionId": session_id},
            }
        )
        return {"sessionId": session_id, "cancelled": True}
