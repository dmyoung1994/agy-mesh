"""Read-only inspector for Antigravity Desktop App conversations (~/.gemini/antigravity)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Dict, List, Optional


def antigravity_brain_dir() -> Path:
    return Path.home() / ".gemini" / "antigravity" / "brain"


def _strip_user_tags(text: str) -> str:
    if "<USER_REQUEST>" in text and "</USER_REQUEST>" in text:
        start = text.index("<USER_REQUEST>") + len("<USER_REQUEST>")
        end = text.index("</USER_REQUEST>", start)
        return text[start:end].strip()
    return text.strip()


def _parse_transcript_messages(transcript_path: Path) -> List[Dict[str, Any]]:
    messages: List[Dict[str, Any]] = []
    try:
        with transcript_path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except Exception:
                    continue
                mtype = item.get("type")
                if mtype == "USER_INPUT":
                    txt = _strip_user_tags(str(item.get("content", "")))
                    if txt:
                        messages.append(
                            {
                                "role": "user",
                                "text": txt,
                                "timestamp": item.get("created_at"),
                                "step": item.get("step_index"),
                            }
                        )
                elif mtype == "PLANNER_RESPONSE":
                    txt = str(item.get("content", "") or "").strip()
                    if txt:
                        messages.append(
                            {
                                "role": "assistant",
                                "text": txt,
                                "timestamp": item.get("created_at"),
                                "step": item.get("step_index"),
                                "status": item.get("status"),
                            }
                        )
                    elif item.get("status") == "ERROR" and item.get("error"):
                        messages.append(
                            {
                                "role": "error",
                                "text": str(item.get("error")),
                                "timestamp": item.get("created_at"),
                                "step": item.get("step_index"),
                            }
                        )
    except Exception:
        pass
    return messages


def list_app_sessions(limit: int = 20) -> List[Dict[str, Any]]:
    brain = antigravity_brain_dir()
    if not brain.exists():
        return []

    candidates: List[tuple[float, str, Path]] = []
    for child in brain.iterdir():
        if not child.is_dir():
            continue
        tpath = child / ".system_generated" / "logs" / "transcript.jsonl"
        if tpath.exists():
            try:
                mtime = tpath.stat().st_mtime
                candidates.append((mtime, child.name, tpath))
            except Exception:
                continue

    candidates.sort(key=lambda x: x[0], reverse=True)
    out: List[Dict[str, Any]] = []
    for mtime, cid, tpath in candidates[:limit]:
        msgs = _parse_transcript_messages(tpath)
        first_user = next((m["text"] for m in msgs if m["role"] == "user"), "")
        last_asst = next((m["text"] for m in reversed(msgs) if m["role"] == "assistant"), "")
        out.append(
            {
                "sessionId": cid,
                "source": "app",
                "title": (first_user[:100] + ("…" if len(first_user) > 100 else "")) or cid,
                "updatedAt": dt.datetime.fromtimestamp(mtime, tz=dt.timezone.utc).isoformat(),
                "messageCount": len(msgs),
                "lastReplyPreview": last_asst[:240],
            }
        )
    return out


def read_app_session(session_id: str, tail: int = 10) -> Optional[Dict[str, Any]]:
    tpath = antigravity_brain_dir() / session_id / ".system_generated" / "logs" / "transcript.jsonl"
    if not tpath.exists():
        return None
    msgs = _parse_transcript_messages(tpath)
    mtime = tpath.stat().st_mtime
    return {
        "sessionId": session_id,
        "source": "app",
        "status": "readonly_transcript",
        "updatedAt": dt.datetime.fromtimestamp(mtime, tz=dt.timezone.utc).isoformat(),
        "totalMessages": len(msgs),
        "messages": msgs[-max(1, tail) :],
    }
