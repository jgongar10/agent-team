"""Bounded, atomic persistence for `.agent-team/workspace-chat.json`.

The Web UI keeps the live chat in memory; this module owns the JSON snapshot
written after every message.  Message dictionaries are preserved as-is except
for their ``attachments`` list, which is always present and always contains
only dictionaries.  That keeps legacy snapshots (written before attachments
existed) loadable while ensuring new messages survive a reload intact.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

MAX_TEAM_MESSAGES = 300
MAX_DIRECT_MESSAGES = 200
MAX_REASONING_ENTRIES = 80
MAX_TOOL_ENTRIES = 100
MAX_MESSAGE_CONTENT_CHARS = 16_000
MAX_MESSAGE_REASONING_CHARS = 6_000
MAX_MESSAGE_TOOLS = 16
MAX_TOOL_OUTPUT_CHARS = 800
MAX_TOOL_PARAM_CHARS = 600
MAX_CONTEXT_BRIEF_CHARS = 12_000
MAX_MESSAGE_ATTACHMENTS = 10


def _clip_str(value: Any, limit: int) -> str:
    text = str(value or "")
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


def compact_message(message: Any) -> dict[str, Any]:
    """Return a size-bounded copy of a chat message that keeps attachments."""
    if not isinstance(message, dict):
        return {}
    out = dict(message)
    if "content" in out:
        out["content"] = _clip_str(out["content"], MAX_MESSAGE_CONTENT_CHARS)
    if out.get("reasoning"):
        out["reasoning"] = _clip_str(out["reasoning"], MAX_MESSAGE_REASONING_CHARS)
    tools = out.get("tools")
    if isinstance(tools, list):
        out["tools"] = [compact_tool_entry(tool) for tool in tools[-MAX_MESSAGE_TOOLS:]]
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


def _normalize_message(message: Any) -> Any:
    """Ensure one persisted message has an ``attachments`` list."""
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


def _agent_payload(agent: Any) -> dict[str, Any]:
    direct_messages = _as_list(_agent_value(agent, "direct_messages", []))
    reasoning_log = _as_list(_agent_value(agent, "reasoning_log", []))
    tool_log = _as_list(_agent_value(agent, "tool_log", []))
    scope_files = _as_list(_agent_value(agent, "scope_files", []))
    usage = _agent_value(agent, "usage", {})
    return {
        "session_id": _agent_value(agent, "session_id", ""),
        "direct_messages": [
            _normalize_message(message)
            for message in direct_messages[-MAX_DIRECT_MESSAGES:]
        ],
        "reasoning_log": [
            compact_reasoning_entry(entry)
            for entry in reasoning_log[-MAX_REASONING_ENTRIES:]
        ],
        "tool_log": [
            compact_tool_entry(entry)
            for entry in tool_log[-MAX_TOOL_ENTRIES:]
        ],
        "usage": dict(usage) if isinstance(usage, dict) else {},
        "context_brief": _clip_str(
            _agent_value(agent, "context_brief", ""), MAX_CONTEXT_BRIEF_CHARS
        ),
        "scope_files": scope_files,
    }


def save_workspace_chat(
    path: Path,
    *,
    active_run_id: str,
    team_messages: list[dict[str, Any]],
    agents: dict[str, Any],
) -> None:
    """Atomically write workspace chat state, preserving message attachments."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "active_run_id": active_run_id,
        "team_messages": [
            _normalize_message(message)
            for message in list(team_messages)[-MAX_TEAM_MESSAGES:]
        ],
        "agents": {
            agent_id: _agent_payload(agent) for agent_id, agent in agents.items()
        },
    }
    tmp = path.with_name(
        f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    tmp.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _normalize_loaded_message(message: Any) -> Any:
    """Add or sanitize attachments while leaving legacy message fields intact."""
    if not isinstance(message, dict):
        return message
    out = dict(message)
    out["attachments"] = _copy_attachments(out.get("attachments"))
    return out


def load_workspace_chat(path: Path) -> dict[str, Any] | None:
    """Read persisted workspace chat JSON, returning ``None`` if absent or corrupt."""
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
        data["team_messages"] = [
            _normalize_loaded_message(message) for message in team_messages
        ]

    agents = data.get("agents")
    if isinstance(agents, dict):
        for saved in agents.values():
            if not isinstance(saved, dict):
                continue
            direct_messages = saved.get("direct_messages")
            if isinstance(direct_messages, list):
                saved["direct_messages"] = [
                    _normalize_loaded_message(message)
                    for message in direct_messages
                ]
    return data
