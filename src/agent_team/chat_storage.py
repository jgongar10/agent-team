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
MAX_MESSAGE_ATTACHMENTS = 10


def _clip_str(val: Any, limit: int) -> str:
    text = str(val or "")
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def _copy_attachments(value: Any) -> list[dict[str, Any]]:
    """Return a shallow-copied attachment list, dropping malformed entries."""
    if not isinstance(value, list):
        return []
    copied: list[dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        copied.append(dict(entry))
        if len(copied) >= MAX_MESSAGE_ATTACHMENTS:
            break
    return copied


def compact_attachment(attachment: Any) -> dict[str, Any] | None:
    """Return a copied attachment entry, or ``None`` when malformed."""
    if not isinstance(attachment, dict):
        return None
    return dict(attachment)


def compact_attachments(value: Any) -> list[dict[str, Any]]:
    """Return at most ``MAX_MESSAGE_ATTACHMENTS`` copied attachment entries."""
    return _copy_attachments(value)


def compact_tool_entry(entry: Any) -> dict[str, Any]:
    """Return a size-bounded copy of a recorded tool invocation."""
    if not isinstance(entry, dict):
        return {}
    out = dict(entry)
    if isinstance(out.get("output"), str):
        out["output"] = _clip_str(out["output"], MAX_TOOL_OUTPUT_CHARS)
    if isinstance(out.get("error"), str):
        out["error"] = _clip_str(out["error"], MAX_TOOL_OUTPUT_CHARS)
    params = out.get("parameters")
    if isinstance(params, dict):
        compact_params: dict[str, Any] = {}
        for key, value in list(params.items())[:20]:
            if isinstance(value, str) and len(value) > MAX_TOOL_PARAM_CHARS:
                compact_params[key] = _clip_str(value, MAX_TOOL_PARAM_CHARS)
            else:
                compact_params[key] = value
        out["parameters"] = compact_params
    return out


def compact_message(msg: Any) -> dict[str, Any]:
    """Return a size-bounded copy of a team or direct chat message preserving attachments."""
    if not isinstance(msg, dict):
        return {}
    out = dict(msg)
    if "content" in out:
        out["content"] = _clip_str(out["content"], MAX_MESSAGE_CONTENT_CHARS)
    if out.get("reasoning"):
        out["reasoning"] = _clip_str(out["reasoning"], MAX_MESSAGE_REASONING_CHARS)
    tools = out.get("tools")
    if isinstance(tools, list):
        out["tools"] = [compact_tool_entry(t) for t in tools[-MAX_MESSAGE_TOOLS:]]
    out["attachments"] = _copy_attachments(out.get("attachments"))
    return out


def compact_reasoning_entry(entry: Any) -> dict[str, Any]:
    """Return a size-bounded copy of a reasoning-log entry."""
    if not isinstance(entry, dict):
        return {}
    out = dict(entry)
    if "text" in out:
        out["text"] = _clip_str(out["text"], MAX_MESSAGE_REASONING_CHARS)
    return out


def _normalize_loaded_message(message: Any) -> Any:
    """Add or sanitize attachments while leaving legacy message fields intact."""
    if not isinstance(message, dict):
        return message
    out = dict(message)
    out["attachments"] = _copy_attachments(out.get("attachments"))
    return out


def _agent_value(agent: Any, name: str, default: Any) -> Any:
    if isinstance(agent, dict):
        return agent.get(name, default)
    return getattr(agent, name, default)


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple, set)) else []


def save_workspace_chat(
    path: Path,
    *,
    active_run_id: str,
    team_messages: list[dict[str, Any]],
    agents: dict[str, Any],
) -> None:
    """Atomically write compacted workspace chat state to `path`, preserving attachments."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "active_run_id": active_run_id,
        "team_messages": [compact_message(m) for m in list(team_messages)[-MAX_TEAM_MESSAGES:]],
        "agents": {
            aid: {
                "session_id": _agent_value(ag, "session_id", ""),
                "direct_messages": [
                    compact_message(m)
                    for m in _as_list(_agent_value(ag, "direct_messages", []))[-MAX_DIRECT_MESSAGES:]
                ],
                "reasoning_log": [
                    compact_reasoning_entry(r)
                    for r in _as_list(_agent_value(ag, "reasoning_log", []))[-MAX_REASONING_ENTRIES:]
                ],
                "tool_log": [
                    compact_tool_entry(t)
                    for t in _as_list(_agent_value(ag, "tool_log", []))[-MAX_TOOL_ENTRIES:]
                ],
                "activity_log": [
                    compact_tool_entry(a)
                    for a in _as_list(_agent_value(ag, "activity_log", []))[-MAX_ACTIVITY_ENTRIES:]
                ],
                "plan_steps": _as_list(_agent_value(ag, "plan_steps", []))[:MAX_PLAN_STEPS],
                "file_stats": dict(_agent_value(ag, "file_stats", {}) or {}),
                "attempts": _as_list(_agent_value(ag, "attempts", []))[-20:],
                "duration_seconds": float(_agent_value(ag, "duration_seconds", 0.0) or 0.0),
                "started_at": str(_agent_value(ag, "started_at", "") or ""),
                "finished_at": str(_agent_value(ag, "finished_at", "") or ""),
                "usage": dict(_agent_value(ag, "usage", {}) or {})
                if isinstance(_agent_value(ag, "usage", {}), dict)
                else {},
                "context_brief": _clip_str(
                    _agent_value(ag, "context_brief", ""), MAX_CONTEXT_BRIEF_CHARS
                ),
                "scope_files": _as_list(_agent_value(ag, "scope_files", []))[:80],
            }
            for aid, ag in agents.items()
        },
    }
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_workspace_chat(path: Path) -> dict[str, Any] | None:
    """Read persisted workspace chat JSON, returning None if absent or corrupt."""
    path = Path(path)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict):
        return None

    team_messages = data.get("team_messages")
    if isinstance(team_messages, list):
        data["team_messages"] = [_normalize_loaded_message(m) for m in team_messages]

    agents = data.get("agents")
    if isinstance(agents, dict):
        for saved in agents.values():
            if not isinstance(saved, dict):
                continue
            direct_messages = saved.get("direct_messages")
            if isinstance(direct_messages, list):
                saved["direct_messages"] = [
                    _normalize_loaded_message(m) for m in direct_messages
                ]
    return data
