"""Real-time usage snapshots for the focus providers (Gemini/Antigravity + OpenCode).

The module is intentionally UI-agnostic: it normalizes account probes, relay telemetry,
and live agent activity into a small JSON-friendly contract consumed by the Web UI via
the ``usage_update`` SSE event.

Zero third-party dependencies; Python 3.11+ standard library only.
"""

from __future__ import annotations

import copy
import json
import queue
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

FOCUS_PROVIDERS: tuple[str, ...] = ("antigravity", "opencode")

ACTIVE_STATUSES = {
    "planning",
    "thinking",
    "working",
    "running",
    "running_tool",
    "verifying",
    "reviewing",
    "cancelling",
}
INACTIVE_STATUSES = {
    "idle",
    "pending",
    "blocked",
    "completed",
    "failed",
    "cancelled",
    "error",
    "done",
}

_PROVIDER_HEADINGS = {"antigravity": "Gemini", "opencode": "OpenCode"}
_PROVIDER_ICONS = {"antigravity": "gemini", "opencode": "opencode"}

_LIVE_KEYS = {
    "active",
    "requests",
    "input_tokens",
    "output_tokens",
    "thinking_tokens",
    "worker_tokens",
    "relay_session",
    "relay_used",
    "relay_limit",
    "relay_remaining",
}

_TOKEN_INPUT_KEYS = ("input_tokens", "prompt_tokens", "input", "prompt")
_TOKEN_OUTPUT_KEYS = ("output_tokens", "completion_tokens", "output", "completion")
_TOKEN_THINKING_KEYS = ("thinking_tokens", "reasoning_tokens", "thinking", "reasoning")

_LIMIT_KEYS = (
    "limit",
    "capacity",
    "max_requests",
    "requests_limit",
    "request_limit",
    "quota_limit",
    "pool_size",
    "pool_total",
    "total_requests",
    "total",
    "max",
    "relay_limit",
)
_REMAINING_KEYS = (
    "remaining",
    "remaining_requests",
    "requests_remaining",
    "quota_remaining",
    "free_blocks",
    "free",
    "available",
    "relay_remaining",
)
_USED_KEYS = (
    "used",
    "used_requests",
    "requests_used",
    "burnt_blocks",
    "used_blocks",
    "consumed",
    "requests",
    "relay_used",
)
_PERCENT_KEYS = (
    "remaining_pct",
    "remaining_percent",
    "available_percent",
    "available_pct",
)
_USED_PERCENT_KEYS = ("used_percent", "used_pct", "usage_percent", "usage_pct")

_EXHAUSTED_KEYS = (
    "exhausted",
    "quota_exceeded",
    "rate_limited",
    "rate_limit",
    "throttled",
    "blocked",
)
_COOLDOWN_KEYS = (
    "cooldown",
    "cooldown_active",
    "in_cooldown",
    "cooling_down",
)
_RESET_KEYS = (
    "resets_at",
    "reset_at",
    "cooldown_until",
    "rate_limited_until",
    "retry_after_until",
    "next_reset",
    "next_reset_at",
)
_SESSION_KEYS = (
    "relay_session",
    "session_id",
    "active_session",
    "active_session_id",
    "current_session",
    "session",
    "session_key",
)


# --------------------------------------------------------------------------- helpers


def _coerce_number(value: Any) -> float | None:
    """Parse a number from ints, floats, or strings such as ``"74%"`` / ``"1,024"``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text or text.lower() in {"n/a", "na", "none", "null", "-", "—", "unknown"}:
        return None
    cleaned = text.replace(",", "")
    match = re.search(r"[-+]?\d+(?:\.\d+)?", cleaned)
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _coerce_int(value: Any, default: int = 0) -> int:
    number = _coerce_number(value)
    if number is None:
        return default
    return int(round(number))


def _first_number(mapping: dict[str, Any], keys: tuple[str, ...]) -> int | float | None:
    for key in keys:
        if key in mapping:
            number = _coerce_number(mapping.get(key))
            if number is not None:
                return number
    return None


def _first_text(mapping: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = mapping.get(key)
        if value is None:
            continue
        if isinstance(value, dict):
            nested = _first_text(value, ("id", "session_id", "session", "name", "key"))
            if nested:
                return nested
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


def _first_usage_value(usage: dict[str, Any], keys: tuple[str, ...]) -> int:
    for key in keys:
        if key in usage and usage.get(key) is not None:
            return _coerce_int(usage.get(key))
    return 0


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in {"1", "true", "yes", "on", "si", "sí", "active"}


def _parse_percent(value: Any) -> int | None:
    """Return a clamped integer percentage (0..100) or ``None`` when not numeric."""
    number = _coerce_number(value)
    if number is None:
        return None
    # Accept fractional ratios like 0.74 while keeping explicit "1%" meaningful.
    if 0.0 < number < 1.0:
        number *= 100.0
    return int(round(max(0.0, min(100.0, number))))


def level_for_remaining(remaining: int | None) -> str:
    """Classify a remaining percentage into the UI ring level."""
    if remaining is None:
        return "muted"
    if remaining <= 15:
        return "critical"
    if remaining <= 35:
        return "warn"
    return "ok"


def localize_window(window: str) -> str:
    """Localize common ``agy usage`` windows to compact Spanish labels."""
    raw = str(window or "").strip()
    if not raw:
        return ""
    lower = raw.casefold()
    if re.search(
        r"\b(?:5|five)\s*[-_ ]?\s*(?:h|hr|hrs|hour|hours|horas?)\b",
        lower,
    ):
        return "5 horas"
    if (
        "week" in lower
        or "semanal" in lower
        or re.search(r"\b7\s*[-_ ]?\s*(?:d|day|days)\b", lower)
    ):
        return "Semanal"
    if "month" in lower:
        return "Mensual"
    if re.search(r"\b(?:1|24)\s*(?:d|day|days)\b", lower) or "daily" in lower:
        return "Diario"
    return raw


def _is_weekly(window: dict[str, Any]) -> bool:
    raw = f"{window.get('raw_window', '')} {window.get('label', '')}".casefold()
    return (
        "week" in raw
        or "semanal" in raw
        or bool(re.search(r"\b7\s*[-_ ]?\s*(?:d|day|days)\b", raw))
    )


def _is_five_hour(window: dict[str, Any]) -> bool:
    raw = f"{window.get('raw_window', '')} {window.get('label', '')}".casefold()
    return bool(
        re.search(
            r"\b(?:5|five)\s*[-_ ]?\s*(?:h|hr|hrs|hour|hours|horas?)\b",
            raw,
        )
    )


def _window_sort_key(window: dict[str, Any]) -> int:
    """Rank windows so the five-hour one comes first and the weekly one second."""
    if _is_five_hour(window):
        return 0
    if _is_weekly(window):
        return 1
    return 2


def format_reset_countdown(resets_at: str, now: float | None = None) -> str:
    """Render an ISO-8601 reset timestamp as a short relative countdown.

    ``agy usage`` reports absolute ISO timestamps (for example
    ``2026-12-08T18:00:00Z``) that are useless in a compact popover. Already
    human-readable values (``"2 h 16 min"``) are preserved verbatim. Epoch-like
    timestamps (``1970-01-01T00:00:00Z``) and past resets render as an empty
    string because they carry no useful information.
    """
    raw = str(resets_at or "").strip()
    if not raw:
        return ""
    if "T" not in raw:
        return raw

    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw

    if parsed.year <= 1971:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    ts = float(now) if now is not None else time.time()
    delta = parsed.timestamp() - ts
    if delta <= 0:
        return ""

    total_seconds = int(delta)
    days, remainder = divmod(total_seconds, 86_400)
    hours, remainder = divmod(remainder, 3_600)
    mins = remainder // 60

    if days >= 1:
        return f"{days} d {hours} h" if hours else f"{days} d"
    if hours >= 1:
        return f"{hours} h {mins} min" if mins else f"{hours} h"
    return f"{max(1, mins)} min"


def _clean_group_name(raw_group: str) -> str:
    name = str(raw_group or "").strip()
    if not name:
        return "Gemini"
    name = re.sub(r"\s+models?$", "", name, flags=re.IGNORECASE).strip()
    return name or "Gemini"


_CLAUDE_GPT_GROUP = re.compile(
    r"^claude\s*(?:and|&|\+)\s*gpt\b",
    re.IGNORECASE,
)


def _normalize_group_name(raw_group: str) -> str:
    """Normalize provider group names into the compact UI contract.

    ``agy usage`` reports the combined Anthropic/OpenAI pool as groups such as
    ``"Claude and GPT"``, ``"Claude and GPT models"``, or ``"Claude & GPT"``.
    The Web UI presents that pool as a single ``"Claude"`` group while keeping
    every other group (notably Gemini) untouched.
    """
    name = _clean_group_name(raw_group)
    if _CLAUDE_GPT_GROUP.match(name):
        return "Claude"
    return name


def _window_ring_id(window: dict[str, Any], index: int) -> str:
    if _is_weekly(window):
        base = "weekly"
    elif _is_five_hour(window):
        base = "5h"
    else:
        base = re.sub(r"[^a-z0-9]+", "_", str(window.get("label") or "window").lower()).strip("_")
        base = base or "window"
    return f"{base}_{index}" if index else base


def _ring_from_window(
    window: dict[str, Any],
    index: int = 0,
    now: float | None = None,
) -> dict[str, Any]:
    remaining = window.get("remaining")
    if remaining is not None:
        remaining = int(remaining)
    return {
        "id": _window_ring_id(window, index),
        "label": str(window.get("label") or "Cuota"),
        "remaining": remaining,
        "resets_at": format_reset_countdown(str(window.get("resets_at") or ""), now=now),
        "level": level_for_remaining(remaining),
    }


def _status_ring() -> dict[str, Any]:
    return {
        "id": "status",
        "label": "Cuota",
        "remaining": None,
        "resets_at": "",
        "level": "muted",
    }


def _normalize_quota_groups(
    quota: Any,
    now: float | None = None,
) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    by_name: dict[str, dict[str, Any]] = {}
    for entry in quota if isinstance(quota, list) else []:
        if not isinstance(entry, dict):
            continue
        raw_group = str(entry.get("group") or "").strip() or "Gemini"
        group_name = _normalize_group_name(raw_group)
        key = group_name.casefold()
        group = by_name.get(key)
        if group is None:
            group = {"name": group_name, "windows": []}
            by_name[key] = group
            groups.append(group)

        raw_window = str(entry.get("window") or "").strip()
        label = localize_window(raw_window) or raw_window or "Cuota"
        remaining = _parse_percent(entry.get("remaining"))
        resets_at = format_reset_countdown(str(entry.get("resets_at") or ""), now=now)
        group["windows"].append(
            {
                "label": label,
                "raw_window": raw_window,
                "remaining": remaining,
                "resets_at": resets_at,
                "level": level_for_remaining(remaining),
            }
        )

    for group in groups:
        group["windows"].sort(key=_window_sort_key)
    return groups


def _gemini_rings(
    groups: list[dict[str, Any]],
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Return the single Gemini Models ring shown next to the account.

    The detailed per-window breakdown stays in ``account["groups"]`` for the hover
    popover; the ring itself always surfaces the five-hour window (``Five Hour
    Limit Remaining``) of the primary Gemini Models group, even when the weekly
    window has a lower percentage. Only when no five-hour window exists do we
    fall back to the group's first numeric window, then its first window, then
    the muted placeholder.
    """
    if not groups:
        return [_status_ring()]
    primary = next(
        (g for g in groups if "gemini" in str(g.get("name", "")).casefold()),
        groups[0],
    )
    windows = [w for w in primary.get("windows", []) if isinstance(w, dict)]
    if not windows:
        return [_status_ring()]

    five_hour = next((w for w in windows if _is_five_hour(w)), None)
    if five_hour is not None:
        return [_ring_from_window(five_hour, now=now)]

    numeric = [w for w in windows if w.get("remaining") is not None]
    if not numeric:
        return [_ring_from_window(windows[0], now=now)]
    return [_ring_from_window(numeric[0], now=now)]


def _clean_account_name(provider: str, raw_label: Any, index: int) -> str:
    heading = _PROVIDER_HEADINGS[provider]
    text = str(raw_label or "").strip()
    if "·" in text:
        text = text.split("·")[-1].strip()
    for prefix in (heading, provider, "antigravity (agy)", "opencode cli", "gemini cli"):
        if text.casefold().startswith(prefix.casefold()):
            text = text[len(prefix) :].strip(" -·:")
            break
    generic = {
        "",
        "cli",
        "antigravity",
        "agy",
        "gemini",
        "gemini api",
        "opencode",
        "opencode cli",
    }
    if provider in ("antigravity", "opencode"):
        generic.update(
            {"principal", "default", "cuenta principal", "default account", "cuenta 1"}
        )
    if text.casefold() in generic:
        return "" if provider == "opencode" else f"Cuenta {index + 1}"
    return text


def _account_entries(accounts: Any) -> list[dict[str, Any]]:
    if isinstance(accounts, dict):
        raw_items = accounts.get("accounts", [])
    else:
        raw_items = accounts
    if not isinstance(raw_items, (list, tuple)):
        return []
    return [item for item in raw_items if isinstance(item, dict)]


def _provider_from_value(value: Any) -> str | None:
    text = str(value or "").strip().casefold()
    if not text:
        return None
    if "antigravity" in text or "agy" in text or "gemini" in text:
        return "antigravity"
    if "opencode" in text:
        return "opencode"
    return None


def _infer_live_provider(mapping: dict[str, Any]) -> str | None:
    for key in ("provider", "preset", "adapter", "account_id", "provider_id"):
        provider = _provider_from_value(mapping.get(key))
        if provider:
            return provider
    for key in (
        "sender_label",
        "agent_id",
        "sender_id",
        "spec_name",
        "model",
        "label",
        "name",
    ):
        provider = _provider_from_value(mapping.get(key))
        if provider:
            return provider
    return None


def _agent_role_hint(payload: dict[str, Any], agent_id: str) -> str:
    """Infer a coarse role from explicit fields or the agent identifier."""
    for key in ("role", "sender_role", "agent_role"):
        role = str(payload.get(key) or "").strip().casefold()
        if role:
            return role
    lower = agent_id.strip().casefold()
    if not lower:
        return ""
    if lower.startswith("task:scout") or lower.startswith("scout"):
        return "scout"
    if lower.startswith("task") or lower.startswith("worker"):
        return "task"
    if lower.startswith("lead"):
        return "lead"
    if "reviewer" in lower or "review" in lower:
        return "reviewer"
    if "escalator" in lower:
        return "escalator"
    if lower in ("spec", "judge"):
        return lower
    return ""


def _fallback_provider_for_usage(
    payload: dict[str, Any],
    agent_id: str,
) -> str | None:
    """Attribute ambiguous scheduler events without ever feeding Gemini leads.

    Scheduler payloads (``agent_stream`` / ``team_note``) carry only an agent id,
    so when no explicit provider or registration mapping exists we fall back to
    the role convention: lead/reviewer/escalator/spec/judge belong to Gemini and
    task/scout/worker agents belong to OpenCode.
    """
    role = _agent_role_hint(payload, agent_id)
    if role in ("lead", "reviewer", "escalator", "spec", "judge"):
        return "antigravity"
    if role in ("worker", "task", "scout"):
        return "opencode"
    return None


def _usage_from_payload(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Extract usage from flat events and nested ``agent_stream`` events."""
    usage = payload.get("usage")
    if isinstance(usage, dict):
        return usage
    event = payload.get("event")
    if isinstance(event, dict):
        nested = event.get("usage")
        if isinstance(nested, dict):
            return nested
    return None


def _normalize_live(raw: Any, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    source = dict(fallback or {})
    if isinstance(raw, dict):
        source.update(raw)
    input_tokens = max(0, _coerce_int(source.get("input_tokens"), 0))
    output_tokens = max(0, _coerce_int(source.get("output_tokens"), 0))
    thinking_tokens = max(0, _coerce_int(source.get("thinking_tokens"), 0))
    return {
        "active": bool(source.get("active", False)),
        "requests": max(0, _coerce_int(source.get("requests"), 0)),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "thinking_tokens": thinking_tokens,
        "worker_tokens": max(
            _coerce_int(source.get("worker_tokens"), 0),
            input_tokens + output_tokens + thinking_tokens,
        ),
        "relay_session": str(source.get("relay_session") or ""),
        "relay_used": None
        if source.get("relay_used") is None
        else max(0, _coerce_int(source.get("relay_used"), 0)),
        "relay_limit": None
        if source.get("relay_limit") is None
        else max(0, _coerce_int(source.get("relay_limit"), 0)),
        "relay_remaining": None
        if source.get("relay_remaining") is None
        else max(0, _coerce_int(source.get("relay_remaining"), 0)),
    }


def _select_live_telemetry(
    live_telemetry: Any,
    provider: str,
    account_id: str,
) -> dict[str, Any]:
    if not isinstance(live_telemetry, dict):
        return {}
    direct = live_telemetry.get(provider)
    if isinstance(direct, dict):
        return direct
    by_account = live_telemetry.get(account_id)
    if isinstance(by_account, dict):
        return by_account
    nested = live_telemetry.get("providers")
    if isinstance(nested, dict) and isinstance(nested.get(provider), dict):
        return nested[provider]
    if any(key in live_telemetry for key in _LIVE_KEYS):
        inferred = _infer_live_provider(live_telemetry)
        if inferred is None or inferred == provider:
            return live_telemetry
    return {}


def _relay_metrics(
    relay_status: Any,
    live: dict[str, Any],
) -> dict[str, Any]:
    status: dict[str, Any] = {}
    if isinstance(relay_status, dict):
        status = dict(relay_status)
        for nested_key in ("relay", "stats"):
            nested = status.get(nested_key)
            if isinstance(nested, dict):
                status = {**status, **nested}

    installed = bool(status.get("installed", False)) if status else False
    if "active" in status:
        connected = bool(status.get("active"))
    elif "installed" in status:
        connected = installed
    else:
        connected = bool(status)

    # OpenCode rotates through a pool of available /64 blocks. The circular
    # indicator is calibrated against that pool (256 IPs by default), not
    # against request counts: a full pool renders at 100% and drains as blocks
    # are burnt.
    capacity_value = _coerce_int(status.get("capacity"), 256)
    capacity = capacity_value if capacity_value > 0 else 256
    free_blocks_value = _coerce_number(status.get("free_blocks"))
    burnt_blocks_value = _coerce_number(status.get("burnt_blocks"))
    if free_blocks_value is not None:
        free_blocks: int | None = max(0, int(round(free_blocks_value)))
    elif burnt_blocks_value is not None:
        free_blocks = max(0, capacity - int(round(burnt_blocks_value)))
    else:
        free_blocks = None
    ip_blocks_text = f"{free_blocks}/{capacity} IPs" if free_blocks is not None else ""

    text = " ".join(
        str(status.get(key) or "")
        for key in ("status", "state", "health", "detail", "error", "last_error", "message", "reason")
    ).casefold()
    if any(token in text for token in ("disconnected", "offline", "not running", "unavailable")):
        connected = False

    if connected and free_blocks is not None:
        ip_percent: int | None = int(
            round(max(0, min(free_blocks, capacity)) / capacity * 100)
        )
        ip_level = level_for_remaining(ip_percent)
    else:
        ip_percent = None
        ip_level = "muted"
    exhausted = any(_truthy(status.get(key)) for key in _EXHAUSTED_KEYS) or any(
        token in text
        for token in ("429", "quotaexceeded", "quota exceeded", "usage limit", "exhausted", "freeusagelimit")
    )
    cooldown = any(_truthy(status.get(key)) for key in _COOLDOWN_KEYS) or any(
        token in text for token in ("cooldown", "cooling down", "retry after", "rate limit", "rate_limit")
    )
    warning = (
        bool(status.get("warning"))
        or any(token in text for token in ("warn", "error", "fail", "degraded"))
        or str(status.get("proxy_ok", True)).lower() == "false"
    )
    resets_at = _first_text(status, _RESET_KEYS)

    limit = _first_number(status, _LIMIT_KEYS)
    remaining = _first_number(status, _REMAINING_KEYS)
    used = _first_number(status, _USED_KEYS)
    percent = _first_number(status, _PERCENT_KEYS)
    used_percent = _first_number(status, _USED_PERCENT_KEYS)

    if percent is not None:
        percent_value = _parse_percent(percent)
    elif used_percent is not None and _coerce_number(used_percent) is not None:
        percent_value = _parse_percent(max(0.0, 100.0 - float(_coerce_number(used_percent) or 0.0)))
    elif limit is not None and float(limit) > 0 and remaining is not None:
        percent_value = int(round(max(0.0, min(100.0, float(remaining) / float(limit) * 100.0))))
    elif limit is not None and float(limit) > 0 and used is not None:
        remaining = max(0.0, float(limit) - float(used))
        percent_value = int(round(max(0.0, min(100.0, float(remaining) / float(limit) * 100.0))))
    elif limit is not None and float(limit) > 0:
        remaining = float(limit)
        percent_value = 100
    elif remaining is not None and float(remaining) == 0.0:
        percent_value = 0
    else:
        percent_value = None

    if exhausted:
        percent_value = 0

    if percent_value is not None:
        level = level_for_remaining(percent_value)
    elif not connected:
        level = "muted"
    elif cooldown:
        percent_value = 25
        level = "warn"
    elif warning:
        percent_value = 30
        level = "warn"
    else:
        percent_value = 100
        level = "ok"

    relay_limit = None if limit is None else max(0, int(round(float(limit))))
    if remaining is not None:
        relay_remaining = max(0, int(round(float(remaining))))
    elif relay_limit is not None and used is not None:
        relay_remaining = max(0, relay_limit - int(round(float(used))))
    elif relay_limit is not None:
        relay_remaining = relay_limit
    else:
        relay_remaining = None

    if used is not None:
        relay_used = max(0, int(round(float(used))))
    elif relay_limit is not None and relay_remaining is not None:
        relay_used = max(0, relay_limit - relay_remaining)
    else:
        relay_used = None

    if exhausted:
        status_label = "Límite alcanzado"
        detail = "El relay ha agotado la cuota o recibió un 429."
    elif not connected:
        status_label = "Relay inactivo" if installed else "Relay no instalado"
        detail = "opencode-relay no está activo." if installed else "opencode-relay no está instalado."
    elif cooldown:
        status_label = "En cooldown"
        detail = "El relay está esperando antes de reintentar."
    elif warning:
        status_label = "Relay con avisos"
        detail = "El relay está conectado con advertencias."
    else:
        status_label = "Conectado"
        detail = "Relay conectado y sin límites alcanzados."

    session = _first_text(status, _SESSION_KEYS) or str(live.get("relay_session") or "")
    return {
        "installed": installed,
        "connected": connected,
        "percent": percent_value,
        "level": level,
        "resets_at": resets_at,
        "capacity": capacity,
        "free_blocks": free_blocks,
        "ip_percent": ip_percent,
        "ip_level": ip_level,
        "ip_blocks_text": ip_blocks_text,
        "relay_limit": relay_limit,
        "relay_remaining": relay_remaining,
        "relay_used": relay_used,
        "relay_session": session,
        "status_label": status_label,
        "detail": detail,
        "exhausted": exhausted,
        "cooldown": cooldown,
        "warning": warning,
    }


def _format_total_tokens(total: Any) -> str:
    """Format a worker token total compactly (``842``, ``12.4k``, ``1.25M``)."""
    value = max(0, _coerce_int(total, 0))
    if value < 1_000:
        return f"{value} tokens"
    if value < 999_950:
        scaled = value / 1_000
        text = f"{scaled:.1f}".rstrip("0").rstrip(".")
        return f"{text}k tokens"
    scaled = value / 1_000_000
    text = f"{scaled:.2f}".rstrip("0").rstrip(".")
    return f"{text}M tokens"


def _opencode_groups(
    relay: dict[str, Any],
    live: dict[str, Any],
    ring: dict[str, Any],
) -> list[dict[str, Any]]:
    """Return the single OpenCode relay group with only the worker token total."""
    del relay, ring
    total_tokens = max(0, _coerce_int(live.get("worker_tokens"), 0))
    return [
        {
            "name": "opencode-relay",
            "windows": [
                {
                    "label": "Tokens workers",
                    "raw_window": "worker_tokens",
                    "remaining": None,
                    "resets_at": "",
                    "level": "ok",
                    "metric_only": True,
                    "value_text": _format_total_tokens(total_tokens),
                    "total_tokens": total_tokens,
                }
            ],
        }
    ]


def build_usage_snapshot(
    accounts: Any,
    relay_status: dict[str, Any] | None = None,
    live_telemetry: dict[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Build the normalized ``usage_update`` payload consumed by the Web UI.

    ``accounts`` accepts either ``AccountStore.list_accounts_with_status()`` output or a
    plain list of probe dictionaries. Only ``antigravity`` and ``opencode`` are included,
    with Antigravity first.
    """
    ts = float(now) if now is not None else time.time()
    indexed: list[tuple[int, int, dict[str, Any]]] = []
    for index, item in enumerate(_account_entries(accounts)):
        provider = str(item.get("provider") or "").strip().lower()
        if provider not in FOCUS_PROVIDERS:
            continue
        order = FOCUS_PROVIDERS.index(provider)
        indexed.append((order, index, item))
    indexed.sort(key=lambda row: (row[0], row[1]))

    result: list[dict[str, Any]] = []
    seen_by_provider: dict[str, int] = {provider: 0 for provider in FOCUS_PROVIDERS}
    for order, _index, item in indexed:
        provider = FOCUS_PROVIDERS[order]
        seen_by_provider[provider] += 1
        account_id = str(item.get("id") or f"{provider}:default").strip() or f"{provider}:default"
        account_number = _coerce_int(item.get("account_number"), seen_by_provider[provider])
        email = (
            str(item.get("email") or "").strip() if provider == "antigravity" else ""
        )
        if provider == "opencode":
            # OpenCode is a single relay account: never render "· Principal" or
            # any synthetic account suffix.
            account_name = ""
            label = "OpenCode"
        else:
            account_name = email or _clean_account_name(
                provider,
                item.get("label") or item.get("account_label"),
                max(0, account_number - 1),
            )
            label = f"{_PROVIDER_HEADINGS[provider]} · {account_name}"

        select_live = _select_live_telemetry(live_telemetry, provider, account_id)
        live = _normalize_live(item.get("live"))
        live = _normalize_live(select_live, live)

        relay: dict[str, Any] = {}
        if provider == "opencode":
            metrics_source = relay_status
            if not isinstance(metrics_source, dict) or not metrics_source:
                live_relay = {
                    key: live.get(key)
                    for key in ("relay_limit", "relay_remaining", "relay_used", "relay_session")
                    if live.get(key) not in (None, "")
                }
                metrics_source = (
                    {"installed": True, "active": True, **live_relay}
                    if live_relay or live.get("active") or live.get("requests")
                    else {}
                )
            relay = _relay_metrics(metrics_source, live)
            if relay.get("relay_session"):
                live["relay_session"] = str(relay["relay_session"])
            for key in ("relay_used", "relay_limit", "relay_remaining"):
                if relay.get(key) is not None:
                    live[key] = relay[key]

        if provider == "antigravity":
            groups = _normalize_quota_groups(item.get("quota"), now=ts)
            rings = _gemini_rings(groups, now=ts)
            status_label = str(item.get("status_label") or "")
            if not status_label:
                if not bool(item.get("installed", True)):
                    status_label = "No instalado"
                elif bool(item.get("authenticated")):
                    status_label = "Conectada"
                else:
                    status_label = "Sin sesión"
            detail = str(item.get("detail") or "")
        else:
            status_label = str(item.get("status_label") or "")
            detail = str(item.get("detail") or "")
            relay_label = str(relay.get("status_label") or "")
            if relay_label and (relay.get("exhausted") or relay.get("cooldown") or not relay.get("connected")):
                status_label = relay_label
                detail = str(relay.get("detail") or detail)
            elif not status_label:
                status_label = relay_label or "Sin sesión"
            ring = {
                "id": "relay_ips",
                "label": "IPs disponibles",
                "remaining": relay.get("ip_percent"),
                "resets_at": str(relay.get("ip_blocks_text") or ""),
                "level": str(relay.get("ip_level") or "muted"),
            }
            rings = [ring]
            groups = _opencode_groups(relay, live, ring)

        result.append(
            {
                "id": account_id,
                "provider": provider,
                "icon": _PROVIDER_ICONS[provider],
                "label": label,
                "account_name": account_name,
                "email": email,
                "authenticated": bool(item.get("authenticated", False)),
                "installed": bool(item.get("installed", True)),
                "status_label": status_label,
                "detail": detail,
                "rings": rings,
                "groups": groups,
                "live": live,
            }
        )

    return {"ts": ts, "accounts": result}


# --------------------------------------------------------------------------- monitor


class UsageMonitor:
    """Track live provider activity and broadcast normalized usage snapshots.

    The monitor subscribes to the ``EventBus`` in a daemon thread, updates per-provider
    telemetry immediately, emits deduplicated ``usage_update`` events, and debounces fresh
    provider/relay probes so real quota changes arrive without a browser refresh.
    """

    def __init__(
        self,
        event_bus: Any,
        accounts_probe: Callable[..., Any],
        relay_probe: Callable[..., Any] | None = None,
        poll_interval_s: float = 15.0,
        debounce_s: float = 1.5,
        has_clients_fn: Callable[[], bool] | None = None,
    ) -> None:
        self.event_bus = event_bus
        self.accounts_probe = accounts_probe
        self.relay_probe = relay_probe
        self.poll_interval_s = max(0.01, float(poll_interval_s))
        self.debounce_s = max(0.0, float(debounce_s))
        self.has_clients_fn = has_clients_fn

        self._lock = threading.RLock()
        self._emit_lock = threading.Lock()
        self._probe_lock = threading.Lock()
        self._debounce_lock = threading.Lock()

        self._telemetry: dict[str, dict[str, Any]] = {
            provider: _normalize_live(None) for provider in FOCUS_PROVIDERS
        }
        self._agent_providers: dict[str, str] = {}
        self._usage_seen: dict[str, dict[str, int]] = {}
        self._active_agents: dict[str, set[str]] = {provider: set() for provider in FOCUS_PROVIDERS}
        self._active_runs: set[tuple[str, str | None]] = set()

        self._accounts_cache: Any = None
        self._relay_cache: dict[str, Any] | None = None
        self._last_emitted_key: str | None = None

        self._stop_event = threading.Event()
        self._listener_thread: threading.Thread | None = None
        self._poll_thread: threading.Thread | None = None
        self._event_queue: queue.Queue[Any] | None = None

        self._debounce_timer: threading.Timer | None = None
        self._debounce_generation = 0

    # ------------------------------------------------------------- public surface

    def start(self) -> None:
        """Start the daemon listener + periodic poller (idempotent)."""
        with self._lock:
            if (
                not self._stop_event.is_set()
                and self._listener_thread is not None
                and self._listener_thread.is_alive()
            ):
                return
            self._stop_event.clear()
            self._event_queue = None
            if self.event_bus is not None and hasattr(self.event_bus, "subscribe"):
                try:
                    self._event_queue = self.event_bus.subscribe()
                except Exception:
                    self._event_queue = None
            self._listener_thread = threading.Thread(
                target=self._listen_loop,
                name="usage-monitor-events",
                daemon=True,
            )
            self._poll_thread = threading.Thread(
                target=self._poll_loop,
                name="usage-monitor-poll",
                daemon=True,
            )
            listener = self._listener_thread
            poller = self._poll_thread
        listener.start()
        poller.start()
        if self._clients_present():
            self.trigger_refresh("start")

    def stop(self) -> None:
        """Stop all daemon threads and unsubscribe from the event bus (idempotent)."""
        self._stop_event.set()
        with self._debounce_lock:
            self._debounce_generation += 1
            timer = self._debounce_timer
            self._debounce_timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

        with self._lock:
            event_queue = self._event_queue
            self._event_queue = None
            listener = self._listener_thread
            poller = self._poll_thread
            self._listener_thread = None
            self._poll_thread = None

        if event_queue is not None and self.event_bus is not None and hasattr(
            self.event_bus, "unsubscribe"
        ):
            try:
                self.event_bus.unsubscribe(event_queue)
            except Exception:
                pass

        current = threading.current_thread()
        for thread in (listener, poller):
            if thread is not None and thread is not current and thread.is_alive():
                thread.join(timeout=2.0)

    def get_snapshot(self, refresh: bool = False) -> dict[str, Any]:
        """Return the latest normalized snapshot, probing providers when requested."""
        if refresh or self._accounts_cache is None:
            return self._probe_once("snapshot")
        return self._build_current_snapshot()

    def trigger_refresh(self, reason: str = "") -> None:
        """Schedule an asynchronous fresh provider + relay probe."""
        thread = threading.Thread(
            target=self._probe_once,
            args=(str(reason or "manual"),),
            name="usage-monitor-refresh",
            daemon=True,
        )
        thread.start()

    # --------------------------------------------------------------- probe/emit

    def _call_probe(self, probe: Callable[..., Any] | None) -> Any:
        if probe is None:
            return None
        try:
            return probe(refresh=True)
        except TypeError:
            try:
                return probe()
            except Exception:
                return None
        except Exception:
            return None

    def _probe_once(self, reason: str = "") -> dict[str, Any]:
        del reason  # kept for readable call sites / future logging
        with self._probe_lock:
            accounts = self._call_probe(self.accounts_probe)
            relay = self._call_probe(self.relay_probe)
            with self._lock:
                if accounts is not None:
                    self._accounts_cache = accounts
                if relay is not None:
                    self._relay_cache = relay
            snapshot = self._build_current_snapshot()
            self._emit_snapshot(snapshot)
        return snapshot

    def _build_current_snapshot(self) -> dict[str, Any]:
        with self._lock:
            accounts = copy.deepcopy(self._accounts_cache)
            relay = copy.deepcopy(self._relay_cache)
            telemetry = self._build_telemetry_locked()
        return build_usage_snapshot(accounts, relay, telemetry, now=time.time())

    @staticmethod
    def _snapshot_key(snapshot: dict[str, Any]) -> str:
        payload = {key: value for key, value in snapshot.items() if key != "ts"}
        return json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)

    def _emit_snapshot(self, snapshot: dict[str, Any]) -> bool:
        key = self._snapshot_key(snapshot)
        with self._emit_lock:
            if key == self._last_emitted_key:
                return False
            if self.event_bus is not None and hasattr(self.event_bus, "emit"):
                try:
                    self.event_bus.emit("usage_update", snapshot)
                except Exception:
                    return False
            self._last_emitted_key = key
            return True

    # ------------------------------------------------------------- event wiring

    def _listen_loop(self) -> None:
        event_queue = self._event_queue
        if event_queue is None:
            return
        while not self._stop_event.is_set():
            try:
                event = event_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            except Exception:
                break
            if self._stop_event.is_set():
                break
            try:
                self._handle_event(event)
            except Exception:
                continue

    def _handle_event(self, event: Any) -> None:
        if isinstance(event, dict):
            event_type = str(event.get("type") or "")
            payload = event.get("payload")
        else:
            event_type = str(getattr(event, "type", "") or "")
            payload = getattr(event, "payload", None)
        if not isinstance(payload, dict):
            payload = {}

        if event_type in ("agent_registered", "agent_context"):
            self._learn_agent_provider(payload)
            return
        if event_type not in (
            "agent_status",
            "agent_stream",
            "team_note",
            "run_status",
            "chat_message",
            "usage",
        ):
            return

        with self._lock:
            before = self._live_state_key_locked()
            if event_type == "agent_status":
                self._on_agent_status_locked(payload)
            elif event_type == "agent_stream":
                self._on_agent_stream_locked(payload)
            elif event_type == "team_note":
                self._on_team_note_locked(payload)
            elif event_type == "run_status":
                self._on_run_status_locked(payload)
            elif event_type in ("chat_message", "usage"):
                self._on_chat_message_locked(payload)
            after = self._live_state_key_locked()

        if before == after:
            return
        self._emit_snapshot(self._build_current_snapshot())
        self._schedule_debounced_refresh()

    def _learn_agent_provider(self, payload: dict[str, Any]) -> None:
        agent_id = str(payload.get("agent_id") or "")
        provider = _infer_live_provider(payload)
        if agent_id and provider:
            with self._lock:
                self._agent_providers[agent_id] = provider

    def _provider_for_payload_locked(self, payload: dict[str, Any]) -> str | None:
        agent_id = str(payload.get("agent_id") or payload.get("sender_id") or "")
        provider = _infer_live_provider(payload)
        if provider is None:
            event = payload.get("event")
            if isinstance(event, dict):
                provider = _infer_live_provider(event)
        if provider is None:
            provider = self._agent_providers.get(agent_id)
        if provider is None:
            provider = _fallback_provider_for_usage(payload, agent_id)
        if agent_id and provider:
            self._agent_providers[agent_id] = provider
        return provider

    def _is_provider_active_locked(self, provider: str) -> bool:
        if self._active_agents[provider]:
            return True
        return any(run_provider in (None, provider) for _run_id, run_provider in self._active_runs)

    def _build_telemetry_locked(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for provider in FOCUS_PROVIDERS:
            live = dict(self._telemetry[provider])
            live["active"] = self._is_provider_active_locked(provider)
            out[provider] = live
        return out

    def _live_state_key_locked(self) -> str:
        return json.dumps(self._build_telemetry_locked(), sort_keys=True, default=str)

    def _on_agent_status_locked(self, payload: dict[str, Any]) -> None:
        agent_id = str(payload.get("agent_id") or payload.get("task_id") or "")
        provider = self._provider_for_payload_locked(payload)
        status = str(payload.get("status") or "").strip().lower()

        if status in ACTIVE_STATUSES:
            targets = [provider] if provider else list(FOCUS_PROVIDERS)
            for target in targets:
                self._active_agents[target].add(agent_id or "__active__")
        elif status in INACTIVE_STATUSES:
            for target in FOCUS_PROVIDERS:
                self._active_agents[target].discard(agent_id)
                self._active_agents[target].discard("__active__")

        self._apply_usage_locked(payload, agent_id, provider)

    def _on_run_status_locked(self, payload: dict[str, Any]) -> None:
        run_id = str(payload.get("run_id") or payload.get("id") or "__active__")
        provider = _infer_live_provider(payload)
        status = str(payload.get("status") or "").strip().lower()
        if status in ACTIVE_STATUSES:
            self._active_runs.add((run_id, provider))
        elif status in INACTIVE_STATUSES or status in ("finished", "stopped"):
            if run_id == "__active__":
                self._active_runs.clear()
            else:
                self._active_runs = {
                    row for row in self._active_runs if row[0] != run_id
                }

    def _on_agent_stream_locked(self, payload: dict[str, Any]) -> None:
        """Process scheduler ``agent_stream`` events (usage lives under ``event``)."""
        agent_id = str(payload.get("agent_id") or payload.get("sender_id") or "")
        provider = self._provider_for_payload_locked(payload)
        self._apply_usage_locked(payload, agent_id, provider)

    def _on_team_note_locked(self, payload: dict[str, Any]) -> None:
        """Process final ``team_note`` usage emitted after an agent completes."""
        sender_id = str(payload.get("sender_id") or payload.get("agent_id") or "")
        provider = self._provider_for_payload_locked(payload)
        self._apply_usage_locked(payload, sender_id, provider)

    def _on_chat_message_locked(self, payload: dict[str, Any]) -> None:
        sender_id = str(payload.get("sender_id") or payload.get("agent_id") or "")
        provider = self._provider_for_payload_locked(payload)
        # Requests remain visible for compatibility, but token attribution stays
        # strict: unknown senders are never guessed into OpenCode.
        live = self._telemetry[provider or "opencode"]
        live["requests"] = max(0, _coerce_int(live.get("requests"), 0) + 1)
        self._apply_usage_locked(payload, sender_id, provider)

    def _apply_usage_locked(
        self,
        payload: dict[str, Any],
        agent_id: str,
        provider: str | None,
    ) -> None:
        usage = _usage_from_payload(payload)
        if not isinstance(usage, dict):
            return
        keys = _TOKEN_INPUT_KEYS + _TOKEN_OUTPUT_KEYS + _TOKEN_THINKING_KEYS
        if not any(key in usage for key in keys) and "total_tokens" not in usage:
            return

        target_provider = provider or self._agent_providers.get(agent_id)
        if target_provider not in FOCUS_PROVIDERS:
            target_provider = _fallback_provider_for_usage(payload, agent_id)
        if target_provider not in FOCUS_PROVIDERS:
            return

        input_tokens = max(0, _first_usage_value(usage, _TOKEN_INPUT_KEYS))
        output_tokens = max(0, _first_usage_value(usage, _TOKEN_OUTPUT_KEYS))
        thinking_tokens = max(0, _first_usage_value(usage, _TOKEN_THINKING_KEYS))
        component_total = input_tokens + output_tokens + thinking_tokens
        reported_total = (
            max(0, _coerce_int(usage.get("total_tokens"), 0))
            if usage.get("total_tokens") is not None
            else 0
        )
        total_tokens = max(component_total, reported_total)

        task_id = str(payload.get("task_id") or "").strip()
        identity = agent_id or task_id or "anonymous"
        if task_id and task_id not in identity:
            identity = f"{identity}|task:{task_id}"
        usage_key = f"{target_provider}:{identity}"

        current = {
            "total": total_tokens,
            "input": input_tokens,
            "output": output_tokens,
            "thinking": thinking_tokens,
        }
        previous = self._usage_seen.get(usage_key)
        if previous is None or total_tokens < int(previous.get("total", 0)):
            # First observation, or a fresh invocation reusing an agent/role id:
            # count the full snapshot instead of regressing the accumulated total.
            delta = dict(current)
        else:
            delta = {
                "total": total_tokens - int(previous.get("total", 0)),
                "input": max(0, input_tokens - int(previous.get("input", 0))),
                "output": max(0, output_tokens - int(previous.get("output", 0))),
                "thinking": max(0, thinking_tokens - int(previous.get("thinking", 0))),
            }
        self._usage_seen[usage_key] = current

        live = self._telemetry[target_provider]
        live["input_tokens"] = max(
            0, _coerce_int(live.get("input_tokens"), 0) + delta["input"]
        )
        live["output_tokens"] = max(
            0, _coerce_int(live.get("output_tokens"), 0) + delta["output"]
        )
        live["thinking_tokens"] = max(
            0, _coerce_int(live.get("thinking_tokens"), 0) + delta["thinking"]
        )
        live["worker_tokens"] = max(
            0, _coerce_int(live.get("worker_tokens"), 0) + delta["total"]
        )

    # ------------------------------------------------------------ debounce/poll

    def _schedule_debounced_refresh(self) -> None:
        if self._stop_event.is_set():
            return
        if self.debounce_s <= 0:
            self.trigger_refresh("live")
            return
        with self._debounce_lock:
            self._debounce_generation += 1
            generation = self._debounce_generation
            old_timer = self._debounce_timer
            if old_timer is not None:
                try:
                    old_timer.cancel()
                except Exception:
                    pass
            timer = threading.Timer(self.debounce_s, self._debounce_fire, args=(generation,))
            timer.name = "usage-monitor-debounce"
            timer.daemon = True
            self._debounce_timer = timer
            timer.start()

    def _debounce_fire(self, generation: int) -> None:
        with self._debounce_lock:
            if generation != self._debounce_generation:
                return
            self._debounce_timer = None
        if self._stop_event.is_set():
            return
        self._probe_once("live-debounced")

    def _clients_present(self) -> bool:
        if self.has_clients_fn is None:
            return True
        try:
            return bool(self.has_clients_fn())
        except Exception:
            return False

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            if self._stop_event.wait(self.poll_interval_s):
                break
            if not self._clients_present():
                continue
            self._probe_once("poll")
