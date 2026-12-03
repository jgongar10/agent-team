"""Bounded, atomic persistence and compaction for `.agent-team/workspace-chat.json`."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

MAX_TEAM_MESSAGES = 200
MAX_DIRECT_MESSAGES = 120
MAX_REASONING_ENTRIES = 40
MAX_TOOL_ENTRIES = 60
MAX_ACTIVITY_ENTRIES = 60
MAX_PLAN_STEPS = 20
MAX_MESSAGE_CONTENT_CHARS = 16_000
MAX_MESSAGE_REASONING_CHARS = 6_000
MAX_MESSAGE_TOOLS = 16
MAX_TOOL_OUTPUT_CHARS = 800
MAX_TOOL_PARAM_CHARS = 600
MAX_CONTEXT_BRIEF_CHARS = 8_000


def _clip_str(val: Any, limit: int) -> str:
    text = str(val or "")
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def compact_tool_entry(entry: Any) -> dict[str, Any]:
    """Return a size-bounded copy of a recorded tool invocation."""
    if not isinstance(entry, dict):
        return {}
    out = dict(entry)
    if "output" in out and isinstance(out["output"], str):
        out["output"] = _clip_str(out["output"], MAX_TOOL_OUTPUT_CHARS)
    if "error" in out and isinstance(out["error"], str):
        out["error"] = _clip_str(out["error"], MAX_TOOL_OUTPUT_CHARS)
    params = out.get("parameters")
    if isinstance(params, dict):
        compact_params: dict[str, Any] = {}
        for k, v in list(params.items())[:20]:
            if isinstance(v, str) and len(v) > MAX_TOOL_PARAM_CHARS:
                compact_params[k] = _clip_str(v, MAX_TOOL_PARAM_CHARS)
            else:
                compact_params[k] = v
        out["parameters"] = compact_params
    return out


def compact_message(msg: Any) -> dict[str, Any]:
    """Return a size-bounded copy of a team or direct chat message."""
    if not isinstance(msg, dict):
        return {}
    out = dict(msg)
    if "content" in out:
        out["content"] = _clip_str(out["content"], MAX_MESSAGE_CONTENT_CHARS)
    if "reasoning" in out and out["reasoning"]:
        out["reasoning"] = _clip_str(out["reasoning"], MAX_MESSAGE_REASONING_CHARS)
    tools = out.get("tools")
    if isinstance(tools, list):
        out["tools"] = [compact_tool_entry(t) for t in tools[-MAX_MESSAGE_TOOLS:]]
    return out


def compact_reasoning_entry(entry: Any) -> dict[str, Any]:
    if not isinstance(entry, dict):
        return {}
    out = dict(entry)
    if "text" in out:
        out["text"] = _clip_str(out["text"], MAX_MESSAGE_REASONING_CHARS)
    return out


def save_workspace_chat(
    path: Path,
    *,
    active_run_id: str,
    team_messages: list[dict[str, Any]],
    agents: dict[str, Any],
) -> None:
    """Atomically write compacted workspace chat state to `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "active_run_id": active_run_id,
        "team_messages": [compact_message(m) for m in team_messages[-MAX_TEAM_MESSAGES:]],
        "agents": {
            aid: {
                "session_id": ag.session_id,
                "direct_messages": [
                    compact_message(m) for m in ag.direct_messages[-MAX_DIRECT_MESSAGES:]
                ],
                "reasoning_log": [
                    compact_reasoning_entry(r) for r in ag.reasoning_log[-MAX_REASONING_ENTRIES:]
                ],
                "tool_log": [compact_tool_entry(t) for t in ag.tool_log[-MAX_TOOL_ENTRIES:]],
                "activity_log": [
                    compact_tool_entry(a) for a in getattr(ag, "activity_log", [])[-MAX_ACTIVITY_ENTRIES:]
                ],
                "plan_steps": list(getattr(ag, "plan_steps", [])[:MAX_PLAN_STEPS]),
                "file_stats": dict(getattr(ag, "file_stats", {}) or {}),
                "attempts": list(getattr(ag, "attempts", [])[-20:]),
                "duration_seconds": float(getattr(ag, "duration_seconds", 0.0) or 0.0),
                "started_at": str(getattr(ag, "started_at", "") or ""),
                "finished_at": str(getattr(ag, "finished_at", "") or ""),
                "usage": ag.usage,
                "context_brief": _clip_str(ag.context_brief, MAX_CONTEXT_BRIEF_CHARS),
                "scope_files": list(ag.scope_files[:80]),
            }
            for aid, ag in agents.items()
        },
    }
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_workspace_chat(path: Path) -> dict[str, Any] | None:
    """Read persisted workspace chat JSON, returning None if absent or corrupt."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, OSError):
        return None
