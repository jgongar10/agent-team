"""Live team chat (#equipo), 1-on-1 agent sessions, mention routing, and workspace state."""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterator

from agent_team import chat_storage, git_ops, team_config_ops
from agent_team.accounts import AccountStore, default_account_id_for
from agent_team.adapters import AgentRequest, create_adapter
from agent_team.attachments import (
    build_image_data_uris,
    format_attachments_for_prompt,
    resolve_attachments,
    uploads_dir,
)
from agent_team.config import (
    VALID_REVIEW_MODES,
    build_mock_config,
    global_config_path,
    save_config,
)
from agent_team.events import EventBus, emit_agent_activity
from agent_team.models import AgentSpec, RunState, TaskSpec, TeamConfig, utc_now_iso
from agent_team.progress import (
    DEFAULT_REVIEW_SECONDS,
    DurationStats,
    collect_worktree_file_stats,
    estimate_dag_remaining_seconds,
    estimate_worker_eta,
    format_file_stats_brief,
    format_tool_action,
    load_duration_stats,
    parse_iso_timestamp,
)
from agent_team.prompts import (
    OutputParseError,
    build_scout_brief,
    collect_compact_tree,
    collect_repo_snapshot,
    extract_json_object,
    load_role_prompt,
    parse_plan_metadata,
    parse_task_plan,
)
from agent_team.scheduler import DAGError, validate_dag
from agent_team.state import RunStore, validate_run_id
from agent_team.task_queue import ChatTaskQueue

MENTION_RE = re.compile(r"@([\w.-]+)")
BROADCAST_TOKENS = {"todos", "all", "equipo", "team"}

# Defaults used until TeamConfig exposes the configurable display names.
DEFAULT_TEAM_NAME = "equipo"
DEFAULT_LEAD_NAME = "Líder"
DEFAULT_ESCALATOR_NAME = "Escalador"


def _normalize_display_name(value: str) -> str:
    """Normalize a display name, tolerating older configs without the helper."""
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    try:
        from agent_team.config import normalize_display_name
    except ImportError:
        return text
    return str(normalize_display_name(text, ""))


@dataclass
class LiveAgent:
    """Live runtime state, session metadata, reasoning log, and 1-on-1 chat for one agent."""

    agent_id: str
    label: str
    role: str
    spec_name: str
    adapter: str
    preset: str
    model: str
    reasoning_effort: str = ""
    account_id: str = ""
    status: str = "idle"  # idle|thinking|working|running_tool|verifying|reviewing|completed|failed
    status_detail: str = "Listo"
    branch: str = ""
    worktree: str = ""
    session_id: str = ""
    context_brief: str = ""
    scope_files: list[str] = field(default_factory=list)
    task_title: str = ""
    depends_on: list[str] = field(default_factory=list)
    acceptance_criteria: list[str] = field(default_factory=list)
    effort: str = ""
    base_ref: str = ""
    has_verify: bool = False
    per_task_review: bool = False
    phase: str = ""
    attempt: int = 0
    max_attempts: int = 0
    started_at: str = ""
    phase_started_at: str = ""
    finished_at: str = ""
    last_activity_at: str = ""
    duration_seconds: float = 0.0
    expected_seconds: float = 0.0
    remaining_seconds: float | None = None
    overtime: bool = False
    plan_steps: list[dict[str, Any]] = field(default_factory=list)
    activity_log: list[dict[str, Any]] = field(default_factory=list)
    file_stats: dict[str, Any] = field(default_factory=dict)
    attempts: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    reasoning_log: list[dict[str, Any]] = field(default_factory=list)
    tool_log: list[dict[str, Any]] = field(default_factory=list)
    direct_messages: list[dict[str, Any]] = field(default_factory=list)
    http_history: list[dict[str, str]] = field(default_factory=list)

    def to_public_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("http_history", None)
        return data


def parse_team_mentions(
    content: str,
    agents: dict[str, LiveAgent],
    lead_id: str,
) -> tuple[str, list[str]]:
    """Resolve `#equipo` routing: @todos -> broadcast, @agent -> direct targets, none -> lead."""
    raw_mentions = [m.lower() for m in MENTION_RE.findall(content)]
    if any(tok in BROADCAST_TOKENS for tok in raw_mentions):
        return "broadcast", list(agents.keys())

    matched: list[str] = []
    for tok in raw_mentions:
        for aid, ag in agents.items():
            candidates = {
                aid.lower(),
                ag.role.lower(),
                ag.spec_name.lower(),
                aid.removeprefix("task:").lower(),
                ag.label.lower().replace(" ", ""),
            }
            if tok in candidates and aid not in matched:
                matched.append(aid)

    if matched:
        return "mention", matched

    if lead_id in agents:
        return "lead", [lead_id]
    first = next(iter(agents), "")
    return "lead", ([first] if first else [])


def _format_attachment_indicator(attachments: Any) -> str:
    """Return a compact ``[adjuntos: name (path)]`` suffix for history lines."""
    if not isinstance(attachments, list) or not attachments:
        return ""
    parts: list[str] = []
    for item in attachments:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        rel_path = str(item.get("rel_path") or "").strip()
        if name and rel_path:
            parts.append(f"{name} ({rel_path})")
        elif name or rel_path:
            parts.append(name or rel_path)
        else:
            fallback = str(item.get("url") or item.get("id") or "").strip()
            if fallback:
                parts.append(fallback)
    if not parts:
        return ""
    return f" [adjuntos: {', '.join(parts)}]"


def _history_message_text(message: dict[str, Any]) -> str:
    """Render one historical message, keeping attachment names/paths visible."""
    text = str(message.get("content", "")).strip()
    indicator = _format_attachment_indicator(message.get("attachments"))
    if text:
        return f"{text}{indicator}"
    return indicator.strip()


def _attachment_user_text(
    content: str, attachments: list[dict[str, Any]] | None
) -> str:
    """Return user text, or a clear note when only attachments were sent."""
    text = str(content or "").strip()
    if text:
        return text
    if attachments:
        return (
            "(El usuario adjuntó archivos sin texto adicional; "
            "consulta la sección «Adjuntos del usuario».)"
        )
    return text


def _format_compact_transcript(
    messages: list[dict[str, Any]],
    *,
    max_messages: int = 6,
    max_chars_per_msg: int = 320,
    max_total_chars: int = 1_800,
) -> str:
    """Keep recent #equipo history ultra-compact to minimize Lead input tokens."""
    filtered = [m for m in messages if m.get("sender_role") != "system"]
    lines: list[str] = []
    total = 0
    for msg in reversed(filtered[-max_messages:]):
        text = str(msg.get("content", "")).strip()
        indicator = _format_attachment_indicator(msg.get("attachments"))
        if not text and not indicator:
            continue
        if text:
            # Strip bulky fenced code blocks from old turns
            text = re.sub(r"```[\s\S]*?```", "[código omitido]", text)
            text = re.sub(r"\s+", " ", text).strip()
            if len(text) > max_chars_per_msg:
                text = text[: max_chars_per_msg - 1].rstrip() + "…"
            body = f"{text}{indicator}"
        else:
            body = indicator.strip()
        entry = f"[{msg.get('sender_label', '?')} (@{msg.get('sender_id', '?')})]: {body}"
        if total + len(entry) > max_total_chars and lines:
            break
        lines.append(entry)
        total += len(entry)
    lines.reverse()
    return "\n".join(lines) or "(sin historial previo)"


def _format_tok_num(value: int) -> str:
    if value >= 1_000:
        return f"{value / 1000:.1f}k"
    return str(value)


def _format_token_breakdown(token_usage: dict[str, dict[str, int]] | None) -> str:
    """Render concise per-tier token totals for `#equipo` summaries."""
    if not token_usage or not isinstance(token_usage, dict):
        return ""
    buckets: dict[str, int] = {}
    for tier, stats in token_usage.items():
        if not isinstance(stats, dict):
            continue
        total = int(stats.get("input", 0)) + int(stats.get("output", 0)) + int(stats.get("thinking", 0))
        if total <= 0:
            continue
        label = {
            "lead": "Lead",
            "reviewer": "Revisor",
            "escalator": "Escalador",
            "worker": "Workers",
            "scout": "Scout",
        }.get(tier, tier)
        buckets[label] = buckets.get(label, 0) + total
    if not buckets:
        return ""
    order = ("Lead", "Revisor", "Escalador", "Scout", "Workers")
    parts = [f"{k}: {_format_tok_num(buckets[k])}" for k in order if k in buckets]
    for k, v in buckets.items():
        if k not in order:
            parts.append(f"{k}: {_format_tok_num(v)}")
    return " · ".join(parts)


def _coerce_bool(value: Any, default: bool) -> bool:
    """Normalize JSON/TOML-ish booleans coming from API or policy payloads."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "si", "sí"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


class ChatHub:
    """Coordinates live agent statuses, 1-on-1 chats, `#equipo` chat, and orchestrated runs."""

    def __init__(
        self,
        *,
        repo_root: Path,
        config: TeamConfig,
        dry_run: bool = False,
        config_path: Path | None = None,
        account_store: AccountStore | None = None,
        config_required: bool = False,
    ) -> None:
        self.repo_root = git_ops.resolve_repo_root(repo_root)
        self.config = build_mock_config(preset=config.preset) if dry_run else config
        self.dry_run = dry_run
        self.config_required = config_required
        if config_required:
            self.config.auto_merge_target = False
        self.config_path: Path | None = config_path.expanduser().resolve() if config_path else None
        self.account_store = account_store or AccountStore()
        self.store = RunStore(self.repo_root / self.config.runs_root)
        self._lock = threading.RLock()
        self._git_op_lock = threading.Lock()
        self._agent_locks: dict[str, threading.Lock] = {}
        self._pool = ThreadPoolExecutor(max_workers=max(4, self.config.max_parallel + 2))
        self.bus = EventBus(log_path=self.repo_root / ".agent-team" / "ui-events.jsonl")
        git_ops.ensure_local_git_excludes(
            self.repo_root,
            (
                f"{self.config.runs_root.rstrip('/')}/",
                f"{self.config.worktree_root.rstrip('/')}/",
                ".agent-team/ui-events.jsonl",
                ".agent-team/workspace-chat.json",
            ),
        )

        self.agents: dict[str, LiveAgent] = {}
        self.team_messages: list[dict[str, Any]] = []
        self.active_run_id: str = ""
        self.active_run: RunState | None = None
        self._run_in_progress = False
        self._task_queue = ChatTaskQueue()
        self._queue_lock = threading.RLock()
        self._team_dispatch_active = False
        self._active_direct_agents: set[str] = set()
        self._active_cancel_events: dict[threading.Event, str] = {}
        self._running_cancel_event: threading.Event | None = None
        self._running_cancel_id: str | None = None
        self._execution_version = time.monotonic_ns() // 1000
        self._duration_stats: DurationStats | None = None
        self._live_run_meta: dict[str, Any] | None = None
        self._last_file_stats_mono: dict[str, float] = {}
        self._last_heartbeat_mono: dict[str, float] = {}
        self._last_run_progress_mono: float = 0.0
        self._pending_plan: dict[str, Any] | None = None
        self._plans_by_run: dict[str, dict[str, Any]] = {}
        self._task_updates_by_run: dict[str, dict[str, dict[str, Any]]] = {}
        self._delivery_notes_by_run: dict[str, list[str]] = {}

        self._init_base_roster()
        self._load_persisted_chat()

    def _get_duration_stats(self, *, refresh: bool = False) -> DurationStats:
        if refresh or self._duration_stats is None:
            self._duration_stats = load_duration_stats(self.store.list_runs())
        return self._duration_stats

    def _refresh_agent_eta(self, ag: LiveAgent) -> None:
        now_epoch = time.time()
        started_ep = parse_iso_timestamp(ag.started_at)
        phase_ep = parse_iso_timestamp(ag.phase_started_at) or started_ep
        elapsed = max(0.0, now_epoch - started_ep) if started_ep else float(ag.duration_seconds or 0.0)
        phase_elapsed = max(0.0, now_epoch - phase_ep) if phase_ep else 0.0

        stats = self._get_duration_stats()
        if ag.expected_seconds <= 0.0:
            wrole = ""
            if "·" in ag.label:
                wrole = ag.label.split("·", 1)[0].strip().lower()
            ag.expected_seconds = stats.expected_attempt_seconds(
                agent_name=ag.spec_name,
                worker_role=wrole,
                effort=ag.effort,
            )

        eta = estimate_worker_eta(
            status=ag.status,
            phase=ag.phase,
            elapsed_seconds=elapsed,
            phase_elapsed_seconds=phase_elapsed,
            expected_seconds=ag.expected_seconds,
            plan_steps=ag.plan_steps,
            has_verify=ag.has_verify,
            per_task_review=ag.per_task_review,
        )
        ag.expected_seconds = float(eta["expected_seconds"])
        ag.remaining_seconds = eta["remaining_seconds"]
        ag.overtime = bool(eta["overtime"])

    def build_run_progress(self) -> dict[str, Any] | None:
        """Build a concise snapshot of active run progress & DAG ETA for the UI."""
        with self._lock:
            meta = self._live_run_meta
            if meta is None:
                return None

            task_ids: list[str] = list(meta.get("task_order") or [])
            for aid, ag in self.agents.items():
                if aid.startswith("task:") and ag.role == "task":
                    tid = aid[5:]
                    if tid != "scout" and tid not in task_ids:
                        task_ids.append(tid)

            completed_ids = {
                tid
                for tid in task_ids
                if (self.agents.get(f"task:{tid}") and self.agents[f"task:{tid}"].status == "completed")
            }

            task_rows: list[dict[str, Any]] = []
            for tid in task_ids:
                aid = f"task:{tid}"
                ag = self.agents.get(aid)
                if ag is None:
                    continue
                self._refresh_agent_eta(ag)
                waiting_on = [d for d in ag.depends_on if d not in completed_ids]
                action = ag.status_detail
                if ag.status == "idle" and waiting_on:
                    action = f"Esperando: {', '.join(waiting_on)}"
                fs = ag.file_stats if isinstance(ag.file_stats, dict) else {}
                task_rows.append(
                    {
                        "task_id": tid,
                        "agent_id": aid,
                        "label": ag.label,
                        "title": ag.task_title or tid,
                        "status": ag.status,
                        "phase": ag.phase or ag.status,
                        "action": action,
                        "depends_on": list(ag.depends_on),
                        "waiting_on": waiting_on,
                        "started_at": ag.started_at,
                        "finished_at": ag.finished_at,
                        "last_activity_at": ag.last_activity_at,
                        "duration_seconds": ag.duration_seconds,
                        "expected_seconds": ag.expected_seconds,
                        "remaining_seconds": ag.remaining_seconds,
                        "overtime": ag.overtime,
                        "attempt": ag.attempt,
                        "max_attempts": ag.max_attempts,
                        "file_count": int(fs.get("file_count") or 0),
                        "additions": int(fs.get("additions") or 0),
                        "deletions": int(fs.get("deletions") or 0),
                    }
                )

            active_statuses = {"thinking", "working", "running_tool", "verifying", "reviewing"}
            completed_n = sum(1 for r in task_rows if r["status"] == "completed")
            running_n = sum(1 for r in task_rows if r["status"] in active_statuses)
            failed_n = sum(1 for r in task_rows if r["status"] == "failed")
            blocked_n = sum(1 for r in task_rows if r["status"] == "blocked")
            pending_n = max(0, len(task_rows) - completed_n - running_n - failed_n - blocked_n)

            run_status = str(meta.get("status") or "running")
            run_phase = str(meta.get("phase") or run_status)
            final_review_pending = (
                run_status in ("running", "planning")
                and str(meta.get("review_mode") or "") == "final"
                and run_phase != "final_review"
            )
            dag_eta = estimate_dag_remaining_seconds(
                task_rows,
                max_parallel=int(meta.get("max_parallel") or self.config.max_parallel or 6),
                final_review_pending=final_review_pending,
                final_review_seconds=DEFAULT_REVIEW_SECONDS,
            )
            est_rem = dag_eta["estimated_remaining_seconds"]
            est_overtime = bool(dag_eta["overtime"])
            if run_phase == "final_review" and run_status == "running":
                rev_ag = self.agents.get("reviewer")
                if rev_ag is not None:
                    self._refresh_agent_eta(rev_ag)
                    est_rem = rev_ag.remaining_seconds
                    est_overtime = rev_ag.overtime
                else:
                    est_rem = DEFAULT_REVIEW_SECONDS
            elif run_status in ("completed", "failed", "cancelled"):
                est_rem = 0.0
                est_overtime = False

            return {
                "run_id": str(meta.get("run_id") or self.active_run_id),
                "goal": str(meta.get("goal") or ""),
                "status": run_status,
                "phase": run_phase,
                "review_mode": str(meta.get("review_mode") or ""),
                "started_at": str(meta.get("started_at") or ""),
                "total_tasks": len(task_rows),
                "completed_tasks": completed_n,
                "running_tasks": running_n,
                "pending_tasks": pending_n,
                "failed_tasks": failed_n,
                "blocked_tasks": blocked_n,
                "estimated_remaining_seconds": est_rem,
                "estimated_total_seconds": dag_eta["estimated_total_seconds"],
                "overtime": est_overtime,
                "tasks": task_rows,
            }

    def _emit_run_progress(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_run_progress_mono) < 0.75:
            return
        payload = self.build_run_progress()
        if payload is None:
            return
        self._last_run_progress_mono = now
        self.bus.emit("run_progress", payload)

    def _execution_state_locked(self) -> dict[str, Any]:
        events = self._active_cancel_events
        by_channel: dict[str, list[threading.Event]] = {}
        for event, channel in events.items():
            by_channel.setdefault(channel, []).append(event)
        return {
            "cancellable": bool(events),
            "cancelling": bool(events) and all(event.is_set() for event in events),
            "execution_channels": {
                channel: {"cancellable": True, "cancelling": all(event.is_set() for event in group)}
                for channel, group in by_channel.items()
            },
            "execution_version": self._execution_version,
            "running_run_id": self._running_cancel_id or "",
        }

    def _emit_execution_state_locked(self) -> None:
        self._execution_version = max(self._execution_version + 1, time.monotonic_ns() // 1000)
        self.bus.emit("execution_state", self._execution_state_locked())

    def _begin_cancellable(self, channel: str = "team") -> threading.Event:
        ev = threading.Event()
        with self._lock:
            self._active_cancel_events[ev] = channel
            self._emit_execution_state_locked()
        return ev

    def _end_cancellable(self, ev: threading.Event) -> None:
        with self._lock:
            if self._active_cancel_events.pop(ev, None) is not None:
                self._emit_execution_state_locked()

    @contextmanager
    def _cancellable(
        self, channel: str, parent: threading.Event | None = None
    ) -> Iterator[threading.Event]:
        if parent is not None:
            yield parent
            return
        event = self._begin_cancellable(channel)
        try:
            yield event
        finally:
            self._end_cancellable(event)

    def has_active_work(self) -> bool:
        with self._lock:
            return bool(self._run_in_progress or self._active_cancel_events)

    def is_team_busy(self) -> bool:
        """Return True while a #equipo run or team chat dispatch is active."""
        return bool(self._run_in_progress or self._team_dispatch_active)

    def _emit_queue_update(self) -> None:
        """Broadcast the current pending queue snapshot to SSE/UI clients."""
        self.bus.emit("queue_update", {"queue": self._task_queue.snapshot()})

    def list_pending_queue(self, channel: str | None = None) -> list[dict[str, Any]]:
        """Return queued chat tasks in FIFO order, optionally scoped to a channel."""
        return self._task_queue.snapshot(channel)

    def _mark_queue_message(self, item: Any, status: str) -> None:
        """Keep the original chat row as the history of the queued request."""
        if not item.message_id:
            return
        with self._lock:
            if item.channel == "team":
                messages = self.team_messages
            else:
                agent = self.agents.get(item.agent_id or item.channel.removeprefix("agent:"))
                messages = agent.direct_messages if agent else []
            message = next((msg for msg in reversed(messages) if msg["id"] == item.message_id), None)
            if message is None:
                return
            message["meta"] = {**message.get("meta", {}), "queue_status": status}
            payload = {"channel": item.channel, "message_id": item.message_id, "status": status}
        self.bus.emit("queue_message_status", payload)
        self._save_persisted_chat()

    def remove_queued_task(self, item_id: str) -> bool:
        """Remove one queued task by id, returning whether it existed."""
        with self._queue_lock:
            removed = self._task_queue.remove(str(item_id or "").strip())
            if removed is not None:
                self._mark_queue_message(removed, "cancelled")
        self._emit_queue_update()
        return removed is not None

    def clear_pending_queue(self, channel: str | None = None) -> int:
        """Drop every queued task (or just one channel) and return how many were removed."""
        with self._queue_lock:
            removed = self._task_queue.clear(channel)
            for item in removed:
                self._mark_queue_message(item, "cancelled")
        self._emit_queue_update()
        return len(removed)

    def _drain_queued_task(self, *, agent_id: str | None = None) -> None:
        """Claim a free queue lane under ``_queue_lock`` and submit its next task.

        ``agent_id=None`` drains the shared #equipo lane; otherwise it drains the
        per-agent 1-on-1 lane. The busy check and slot claim stay atomic so a lane
        never runs two tasks concurrently.
        """
        channel = "team" if agent_id is None else f"agent:{agent_id}"
        with self._queue_lock:
            if agent_id is None:
                busy = self._run_in_progress or self._team_dispatch_active
            else:
                busy = agent_id in self._active_direct_agents
            if busy:
                return
            item = self._task_queue.pop_next(channel)
            if item is None:
                return
            if agent_id is None:
                self._team_dispatch_active = True
            else:
                self._active_direct_agents.add(agent_id)
            self._mark_queue_message(item, "running")
        self._emit_queue_update()
        if agent_id is None:
            self._pool.submit(
                self._dispatch_team_task,
                item.content,
                item.attachments,
                item.allow_delegation,
                item.auto_execute,
                queue_item=item,
            )
        else:
            self._pool.submit(
                self._dispatch_direct_task,
                agent_id,
                item.content,
                item.attachments,
                queue_item=item,
            )

    def _release_dispatch_lane(self, *, agent_id: str | None = None) -> None:
        """Clear a lane's busy flag under ``_queue_lock``, then drain its queue."""
        with self._queue_lock:
            if agent_id is None:
                self._team_dispatch_active = False
            else:
                self._active_direct_agents.discard(agent_id)
        if agent_id is None:
            self._maybe_drain_team_queue()
        else:
            self._maybe_drain_direct_queue(agent_id)

    def _maybe_drain_team_queue(self) -> None:
        """Start the next queued #equipo task when no run/dispatch is active."""
        self._drain_queued_task()

    def _maybe_drain_direct_queue(self, agent_id: str) -> None:
        """Start the next queued 1-on-1 message for an idle agent."""
        self._drain_queued_task(agent_id=agent_id)

    def cancel_active(
        self, run_id: str | None = None, clear_queue: bool = False, *, channel: str | None = None
    ) -> dict[str, Any]:
        """Cancel a specific run, a chat channel, or all work (legacy callers)."""
        if channel is not None and channel != "team" and not (
            channel.startswith("agent:") and channel.removeprefix("agent:") in self.agents
        ):
            raise ValueError("Canal desconocido.")
        with self._lock:
            running = self._running_cancel_event
            target_run = run_id or self._running_cancel_id
            if run_id is not None:
                events = [running] if running is not None and run_id == self._running_cancel_id else []
            else:
                events = [
                    event for event, owner in self._active_cancel_events.items()
                    if channel is None or channel == owner
                ]
            for event in events:
                event.set()
            cancelling_run = running is not None and running in events
            if cancelling_run and target_run and self._live_run_meta is not None:
                if self._live_run_meta.get("run_id") == target_run:
                    self._live_run_meta["status"] = "cancelling"
                    self._live_run_meta["phase"] = "cancelling"
            if events:
                self._emit_execution_state_locked()
                if cancelling_run and target_run:
                    self.bus.emit("run_status", {
                        "run_id": target_run, "status": "cancelling",
                        "detail": "Deteniendo agentes activos...",
                    })

        cleared = self.clear_pending_queue(channel) if clear_queue and run_id is None else 0
        if cancelling_run:
            self._emit_run_progress(force=True)
        result: dict[str, Any] = {
            "ok": True,
            "cancelled": bool(events),
            "count": len(events),
            "run_id": target_run if cancelling_run or run_id is not None else None,
        }
        if clear_queue:
            result["cleared"] = cleared
        return result

    def _chat_state_path(self) -> Path:
        return self.repo_root / ".agent-team" / "workspace-chat.json"

    def _lock_for_agent(self, agent_id: str) -> threading.Lock:
        with self._lock:
            if agent_id not in self._agent_locks:
                self._agent_locks[agent_id] = threading.Lock()
            return self._agent_locks[agent_id]

    def _init_base_roster(self) -> None:
        """Register only fixed team roles (Lead + fixed Reviewer); workers are dynamic per task."""
        branch = git_ops.run_git(
            self.repo_root, ["rev-parse", "--abbrev-ref", "HEAD"], check=False
        ).stdout.strip() or "HEAD"

        lead_spec_name = self.config.roles.get("lead")
        reviewer_spec_name = self.config.roles.get("reviewer") if self.config.review_enabled else None
        escalator_spec_name = self.config.roles.get("escalator")
        lead_name = str(getattr(self.config, "lead_name", "") or DEFAULT_LEAD_NAME)
        escalator_name = str(
            getattr(self.config, "escalator_name", "") or DEFAULT_ESCALATOR_NAME
        )

        # 1. Fixed Lead (frontier model)
        if lead_spec_name and lead_spec_name in self.config.agents:
            spec = self.config.agents[lead_spec_name]
            lead_label = lead_name
            if escalator_spec_name == lead_spec_name and escalator_spec_name != reviewer_spec_name:
                lead_label = f"{lead_name} / {escalator_name}"
            self.agents["lead"] = LiveAgent(
                agent_id="lead",
                label=lead_label,
                role="lead",
                spec_name=lead_spec_name,
                adapter=spec.adapter,
                preset=spec.preset or spec.adapter,
                model=spec.model or "(default CLI)",
                reasoning_effort=spec.reasoning_effort or "",
                account_id=spec.account_id or default_account_id_for(spec.adapter, spec.preset),
                branch=branch,
                worktree=str(self.repo_root),
            )

        # 2. Fixed Reviewer (1 single reviewer; shows "/ Escalador" if sharing the intermediate tier)
        if reviewer_spec_name and reviewer_spec_name in self.config.agents:
            spec = self.config.agents[reviewer_spec_name]
            rev_label = (
                f"Revisor / {escalator_name}"
                if escalator_spec_name == reviewer_spec_name
                else "Revisor"
            )
            self.agents["reviewer"] = LiveAgent(
                agent_id="reviewer",
                label=rev_label,
                role="reviewer",
                spec_name=reviewer_spec_name,
                adapter=spec.adapter,
                preset=spec.preset or spec.adapter,
                model=spec.model or "(default CLI)",
                reasoning_effort=spec.reasoning_effort or "",
                account_id=spec.account_id or default_account_id_for(spec.adapter, spec.preset),
                branch=branch,
                worktree=str(self.repo_root),
            )

        # 3. Dedicated Escalator only if configured as a distinct agent from Lead & Reviewer
        if (
            escalator_spec_name
            and escalator_spec_name in self.config.agents
            and escalator_spec_name not in (lead_spec_name, reviewer_spec_name)
        ):
            spec = self.config.agents[escalator_spec_name]
            self.agents["escalator"] = LiveAgent(
                agent_id="escalator",
                label=escalator_name,
                role="escalator",
                spec_name=escalator_spec_name,
                adapter=spec.adapter,
                preset=spec.preset or spec.adapter,
                model=spec.model or "(default CLI)",
                reasoning_effort=spec.reasoning_effort or "",
                account_id=spec.account_id or default_account_id_for(spec.adapter, spec.preset),
                branch=branch,
                worktree=str(self.repo_root),
            )

        if not self.agents and self.config.agents:
            first_name, spec = next(iter(self.config.agents.items()))
            self.agents[first_name] = LiveAgent(
                agent_id=first_name,
                label=first_name,
                role="lead",
                spec_name=first_name,
                adapter=spec.adapter,
                preset=spec.preset or spec.adapter,
                model=spec.model or "(default CLI)",
                reasoning_effort=spec.reasoning_effort or "",
                account_id=spec.account_id or default_account_id_for(spec.adapter, spec.preset),
                branch=branch,
                worktree=str(self.repo_root),
            )

        # Individual per-agent names win over the role-level display names.
        for raw_agent_id, raw_name in (getattr(self.config, "agent_names", {}) or {}).items():
            agent_id = str(raw_agent_id).strip()
            display_name = _normalize_display_name(raw_name)
            if agent_id and display_name and agent_id in self.agents:
                self.agents[agent_id].label = display_name

    def _save_persisted_chat(self) -> None:
        with self._lock:
            chat_storage.save_workspace_chat(
                self._chat_state_path(),
                active_run_id=self.active_run_id,
                team_messages=self.team_messages,
                agents=self.agents,
            )

    def _load_persisted_chat(self) -> None:
        data = chat_storage.load_workspace_chat(self._chat_state_path())
        if data is None:
            return
        self.team_messages = list(data.get("team_messages", []))
        saved_agents = data.get("agents", {})
        for aid, saved in saved_agents.items():
            if aid in self.agents and isinstance(saved, dict):
                ag = self.agents[aid]
                ag.session_id = str(saved.get("session_id", ""))
                ag.direct_messages = list(saved.get("direct_messages", []))
                ag.reasoning_log = list(saved.get("reasoning_log", []))
                ag.tool_log = list(saved.get("tool_log", []))
                ag.activity_log = list(saved.get("activity_log", []))
                ag.plan_steps = list(saved.get("plan_steps", []))
                if isinstance(saved.get("file_stats"), dict):
                    ag.file_stats = dict(saved["file_stats"])
                ag.attempts = list(saved.get("attempts", []))
                ag.duration_seconds = float(saved.get("duration_seconds", 0.0) or 0.0)
                ag.started_at = str(saved.get("started_at", "") or "")
                ag.finished_at = str(saved.get("finished_at", "") or "")
                ag.usage = dict(saved.get("usage", {}))
                ag.context_brief = str(saved.get("context_brief", ""))
                ag.scope_files = list(saved.get("scope_files", []))

        # The in-memory queue is not restored when the server restarts.
        for msg in self.team_messages + [msg for ag in self.agents.values() for msg in ag.direct_messages]:
            meta = msg.get("meta") or {}
            status = meta.get("queue_status")
            if status in {"queued", "running"} or (not status and meta.get("queued")):
                msg["meta"] = {**meta, "queue_status": "interrupted"}

        saved_run_id = str(data.get("active_run_id", "")).strip()
        if saved_run_id:
            try:
                self.select_run(saved_run_id)
            except (FileNotFoundError, ValueError):
                pass

    def _resolve_spec(self, agent: LiveAgent) -> AgentSpec:
        if agent.spec_name in self.config.agents:
            return self.config.agents[agent.spec_name]
        if agent.role in self.config.roles:
            return self.config.agent_for_role(agent.role)
        return next(iter(self.config.agents.values()))

    def register_or_update_agent(
        self,
        agent_id: str,
        *,
        label: str | None = None,
        role: str = "task",
        spec_name: str | None = None,
        branch: str = "",
        worktree: str = "",
        context_brief: str = "",
        scope_files: list[str] | None = None,
        status: str | None = None,
        status_detail: str | None = None,
        task_title: str | None = None,
        depends_on: list[str] | None = None,
        acceptance_criteria: list[str] | None = None,
        effort: str | None = None,
        base_ref: str | None = None,
        has_verify: bool | None = None,
        per_task_review: bool | None = None,
        phase: str | None = None,
        attempt: int | None = None,
        max_attempts: int | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
        duration_seconds: float | None = None,
        file_stats: dict[str, Any] | None = None,
        attempts: list[dict[str, Any]] | None = None,
    ) -> LiveAgent:
        with self._lock:
            now_iso = utc_now_iso()
            existing = self.agents.get(agent_id)
            if existing is None:
                sname = spec_name or self.config.roles.get("worker") or next(iter(self.config.agents))
                spec = self.config.agents.get(sname) or next(iter(self.config.agents.values()))
                existing = LiveAgent(
                    agent_id=agent_id,
                    label=label or agent_id,
                    role=role,
                    spec_name=spec.name,
                    adapter=spec.adapter,
                    preset=spec.preset or spec.adapter,
                    model=spec.model or "(default CLI)",
                    reasoning_effort=spec.reasoning_effort or "",
                    account_id=spec.account_id or default_account_id_for(spec.adapter, spec.preset),
                    branch=branch,
                    worktree=worktree or str(self.repo_root),
                    context_brief=context_brief,
                    scope_files=list(scope_files or []),
                    task_title=task_title or "",
                    depends_on=list(depends_on or []),
                    acceptance_criteria=list(acceptance_criteria or []),
                    effort=effort or "",
                    base_ref=base_ref or "",
                    has_verify=bool(has_verify) if has_verify is not None else False,
                    per_task_review=bool(per_task_review) if per_task_review is not None else False,
                    phase=phase or (status or "idle"),
                    attempt=int(attempt or 0),
                    max_attempts=int(max_attempts or 0),
                    started_at=started_at or "",
                    phase_started_at=started_at or (now_iso if status and status != "idle" else ""),
                    finished_at=finished_at or "",
                    last_activity_at=now_iso if started_at else "",
                    duration_seconds=float(duration_seconds or 0.0),
                    file_stats=dict(file_stats or {}),
                    attempts=list(attempts or []),
                    status=status or "idle",
                    status_detail=status_detail or "Listo",
                )
                self.agents[agent_id] = existing
            else:
                if label:
                    existing.label = label
                if spec_name and spec_name in self.config.agents:
                    spec = self.config.agents[spec_name]
                    existing.spec_name = spec.name
                    existing.adapter = spec.adapter
                    existing.preset = spec.preset or spec.adapter
                    existing.model = spec.model or "(default CLI)"
                    existing.reasoning_effort = spec.reasoning_effort or ""
                    existing.account_id = spec.account_id or default_account_id_for(spec.adapter, spec.preset)
                if branch:
                    existing.branch = branch
                if worktree:
                    existing.worktree = worktree
                if context_brief:
                    existing.context_brief = context_brief
                if scope_files is not None:
                    existing.scope_files = list(scope_files)
                if task_title is not None:
                    existing.task_title = task_title
                if depends_on is not None:
                    existing.depends_on = list(depends_on)
                if acceptance_criteria is not None:
                    existing.acceptance_criteria = list(acceptance_criteria)
                if effort is not None:
                    existing.effort = effort
                if base_ref is not None:
                    existing.base_ref = base_ref
                if has_verify is not None:
                    existing.has_verify = bool(has_verify)
                if per_task_review is not None:
                    existing.per_task_review = bool(per_task_review)
                if phase is not None and phase != existing.phase:
                    existing.phase = phase
                    existing.phase_started_at = now_iso
                if attempt is not None:
                    existing.attempt = int(attempt)
                if max_attempts is not None:
                    existing.max_attempts = int(max_attempts)
                if started_at and not existing.started_at:
                    existing.started_at = started_at
                if finished_at is not None:
                    existing.finished_at = finished_at
                if duration_seconds is not None:
                    existing.duration_seconds = float(duration_seconds)
                if file_stats is not None:
                    existing.file_stats = dict(file_stats)
                if attempts is not None:
                    existing.attempts = list(attempts)
                if status is not None:
                    existing.status = status
                if status_detail is not None:
                    existing.status_detail = status_detail
                if status and status not in ("idle", "pending"):
                    existing.last_activity_at = now_iso

            if existing.role == "task":
                self._refresh_agent_eta(existing)
            self.bus.emit("agent_registered", existing.to_public_dict())
            return existing

    def set_agent_status(
        self,
        agent_id: str,
        status: str,
        detail: str = "",
        *,
        phase: str | None = None,
        attempt: int | None = None,
        max_attempts: int | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
        duration_seconds: float | None = None,
        file_stats: dict[str, Any] | None = None,
        has_verify: bool | None = None,
        per_task_review: bool | None = None,
    ) -> None:
        with self._lock:
            ag = self.agents.get(agent_id)
            if ag is None:
                return
            now_iso = utc_now_iso()
            ag.status = status
            if detail:
                ag.status_detail = detail
            if phase is not None and phase != ag.phase:
                ag.phase = phase
                ag.phase_started_at = now_iso
            elif not ag.phase:
                ag.phase = status
            if attempt is not None:
                ag.attempt = int(attempt)
            if max_attempts is not None:
                ag.max_attempts = int(max_attempts)
            if has_verify is not None:
                ag.has_verify = bool(has_verify)
            if per_task_review is not None:
                ag.per_task_review = bool(per_task_review)
            if started_at:
                if not ag.started_at:
                    ag.started_at = started_at
                if not ag.phase_started_at:
                    ag.phase_started_at = started_at
            elif status in ("thinking", "working", "running_tool", "verifying", "reviewing") and not ag.started_at:
                ag.started_at = now_iso
                ag.phase_started_at = now_iso
            if finished_at:
                ag.finished_at = finished_at
            if duration_seconds is not None:
                ag.duration_seconds = float(duration_seconds)
            if file_stats is not None:
                ag.file_stats = dict(file_stats)
            if status in ("thinking", "working", "running_tool", "verifying", "reviewing", "completed", "failed", "cancelled"):
                ag.last_activity_at = now_iso
            if status in ("idle", "completed", "failed", "cancelled", "blocked") and ag.started_at and not ag.finished_at and status != "idle":
                ag.finished_at = now_iso
            if ag.role == "task" or status == "reviewing":
                self._refresh_agent_eta(ag)
            self.bus.emit(
                "agent_status",
                {
                    "agent_id": agent_id,
                    "status": ag.status,
                    "status_detail": ag.status_detail,
                    "phase": ag.phase,
                    "attempt": ag.attempt,
                    "max_attempts": ag.max_attempts,
                    "started_at": ag.started_at,
                    "phase_started_at": ag.phase_started_at,
                    "finished_at": ag.finished_at,
                    "last_activity_at": ag.last_activity_at,
                    "duration_seconds": ag.duration_seconds,
                    "expected_seconds": ag.expected_seconds,
                    "remaining_seconds": ag.remaining_seconds,
                    "overtime": ag.overtime,
                    "file_stats": ag.file_stats,
                    "usage": ag.usage,
                },
            )

    def _append_message(
        self,
        *,
        channel: str,
        sender_id: str,
        sender_label: str,
        sender_role: str,
        content: str,
        reasoning: str = "",
        tools: list[dict[str, Any]] | None = None,
        usage: dict[str, Any] | None = None,
        mentions: list[str] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        msg = {
            "id": uuid.uuid4().hex[:12],
            "channel": channel,
            "sender_id": sender_id,
            "sender_label": sender_label,
            "sender_role": sender_role,
            "content": content,
            "reasoning": reasoning,
            "tools": list(tools or []),
            "usage": dict(usage or {}),
            "mentions": list(mentions or []),
            "attachments": list(attachments or []),
            "meta": dict(meta or {}),
            "timestamp": utc_now_iso(),
        }
        with self._lock:
            if channel == "team":
                self.team_messages.append(msg)
            elif channel.startswith("agent:"):
                aid = channel.split(":", 1)[1]
                if aid in self.agents:
                    self.agents[aid].direct_messages.append(msg)
        self.bus.emit("chat_message", msg)
        self._save_persisted_chat()
        return msg

    def _cache_task_update(self, *, run_id: str, task_id: str, **fields: Any) -> None:
        """Remember per-task status details so the final run summary can list every task."""
        if not run_id or not task_id:
            return
        with self._lock:
            entry = self._task_updates_by_run.setdefault(run_id, {}).setdefault(task_id, {})
            entry["id"] = task_id
            for key, value in fields.items():
                if key == "files_changed":
                    paths = [str(p).strip() for p in (value or []) if str(p).strip()]
                    if paths:
                        current = list(entry.get("files_changed") or [])
                        for path in paths:
                            if path not in current:
                                current.append(path)
                        entry["files_changed"] = current
                elif value is not None and value != "":
                    entry[key] = value

    def _prepare_user_message(
        self,
        content: str,
        attachments: list[dict[str, Any]] | None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Strip user text, resolve uploads, and reject wholly empty messages."""
        resolved_attachments = resolve_attachments(self.repo_root, attachments)
        text = content.strip()
        if not text and not resolved_attachments:
            raise ValueError("El mensaje no puede estar vacío.")
        return text, resolved_attachments

    def _append_user_message(
        self,
        *,
        channel: str,
        content: str,
        attachments: list[dict[str, Any]],
        mentions: list[str] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append one user-authored chat message to its channel."""
        return self._append_message(
            channel=channel,
            sender_id="user",
            sender_label="Tú",
            sender_role="user",
            content=content,
            mentions=mentions,
            attachments=attachments,
            meta=meta,
        )

    def _append_attachment_section(
        self,
        prompt: str,
        attachments: list[dict[str, Any]] | None,
    ) -> str:
        """Append the formatted attachment brief once, if attachments exist."""
        block = format_attachments_for_prompt(self.repo_root, list(attachments or []))
        if not block.strip():
            return prompt
        if block.strip() in prompt:
            return prompt
        return f"{prompt.rstrip()}\n\n{block}"

    def _attachments_context_summary(
        self,
        attachments: list[dict[str, Any]] | None,
    ) -> str:
        """Render a compact attachment list with absolute paths for delegated goals."""
        items = [att for att in (attachments or []) if isinstance(att, dict)]
        if not items:
            return ""
        lines = ["## Adjuntos del usuario"]
        for att in items:
            name = str(att.get("name") or "adjunto").strip() or "adjunto"
            kind = str(att.get("kind") or "file").strip() or "file"
            mime_type = str(att.get("mime_type") or "application/octet-stream").strip()
            try:
                size = int(att.get("size", 0) or 0)
            except (TypeError, ValueError):
                size = 0
            rel_path = str(att.get("rel_path") or "").strip()
            path = ""
            if rel_path:
                candidate = (self.repo_root / rel_path).resolve()
                try:
                    candidate.relative_to(uploads_dir(self.repo_root).resolve())
                except ValueError:
                    candidate = None
                if candidate is not None and candidate.is_file():
                    path = str(candidate)
            lines.append(
                f"- {name} ({kind}, {mime_type}, {size} bytes): "
                f"{path or '(ruta no disponible)'}"
            )
        return "\n".join(lines)

    def _build_team_prompt(
        self,
        agent: LiveAgent,
        user_content: str,
        *,
        mode: str,
        attachments: list[dict[str, Any]] | None = None,
    ) -> str:
        attachments = list(attachments or [])
        team_name = self.get_team_names()["team"]
        roster_lines = [
            f"- @{aid} ({ag.label}, rol={ag.role}, estado={ag.status})"
            for aid, ag in self.agents.items()
        ]
        workdir = Path(agent.worktree) if agent.worktree else self.repo_root
        if agent.role in ("lead", "reviewer"):
            transcript = _format_compact_transcript(self.team_messages, max_messages=6)
            snapshot = collect_compact_tree(workdir)
        else:
            recent = self.team_messages[-10:]
            transcript = "\n".join(
                f"[{m['sender_label']} (@{m['sender_id']})]: {_history_message_text(m)}"
                for m in recent
            )
            snapshot = collect_repo_snapshot(workdir, scope_files=agent.scope_files[:6], max_total_bytes=10_000)

        role_instruction = (
            f"Eres el líder coordinador en #{team_name}. Sé breve para ahorrar tokens; si procede delegar, menciona @<id>."
            if (mode == "lead" and agent.role == "lead")
            else f"Eres @{agent.agent_id} ({agent.label}, rol={agent.role}) respondiendo en #{team_name}."
        )

        prompt = (
            f"{role_instruction}\n\n"
            f"# Equipo en {self.repo_root.name}\n"
            + "\n".join(roster_lines)
            + f"\n\n# Historial reciente\n{transcript}\n\n"
            f"# Mensaje actual\n{_attachment_user_text(user_content, attachments)}\n\n"
            f"{snapshot}\n"
        )
        return self._append_attachment_section(prompt, attachments)

    def _build_team_router_prompt(
        self,
        agent: LiveAgent,
        user_content: str,
        *,
        scout_brief: str = "",
        attachments: list[dict[str, Any]] | None = None,
    ) -> str:
        """Build a token-minimal Lead router prompt: chat vs cheap scout vs parallel dynamic workers."""
        attachments = list(attachments or [])
        team_name = self.get_team_names()["team"]
        lead_rules = load_role_prompt("lead", self.repo_root, self.config.roles_dir)
        transcript = _format_compact_transcript(self.team_messages, max_messages=6)
        compact_tree = collect_compact_tree(self.repo_root)
        can_scout = (
            self.config.scout_enabled
            and not scout_brief.strip()
            and "worker" in self.config.roles
        )
        worker_spec_name = self.config.roles.get("worker", "")
        worker_model = (
            self.config.agents[worker_spec_name].model
            if worker_spec_name in self.config.agents
            else ""
        )

        scout_option = ""
        if can_scout:
            scout_option = (
                '- `"mode": "scout"`: cuando necesites leer archivos del repo antes de planificar '
                '(`"intent": "plan"`) o para responder una pregunta profunda sobre el código '
                '(`"intent": "answer"`). Así un worker barato lee el código por ti y ahorras tus tokens.\n'
            )

        scout_schema = ""
        if can_scout:
            scout_schema = (
                "Si necesitas que un scout barato inspeccione archivos primero:\n"
                '```json\n{"mode": "scout", "intent": "plan", "reply": "Lanzo scout barato...", '
                '"questions": ["¿Qué archivos/firmas tocar?"], "paths": ["src/"]}\n```\n'
            )

        scout_block = (
            f"\n\n# Hallazgos del Scout (worker barato)\n{scout_brief.strip()}\n"
            "Ya tienes el contexto necesario: devuelve directamente `mode: \"execute\"` (o `chat` si no hay cambios)."
            if scout_brief.strip()
            else ""
        )

        prompt = (
            f"{lead_rules}\n\n"
            f"# Coordinador en #{team_name} ({self.repo_root.name})\n"
            f"Pool dinámico de workers baratos: `{worker_model or worker_spec_name or 'worker'}` "
            f"(hasta {self.config.max_parallel} en paralelo — crea los workers que sean óptimos).\n"
            "IMPORTANTE: NO abras ni leas archivos grandes tú mismo; decide directamente con el árbol compacto:\n"
            '- `"mode": "chat"`: saludos, aclaraciones, preguntas breves o seguimientos que ya puedas responder '
            f"con el historial reciente de #{team_name} o el árbol compacto (sin lanzar scout innecesario).\n"
            f"{scout_option}"
            '- `"mode": "execute"`: cualquier petición de crear/modificar/arreglar/refactorizar código. '
            "Crea tantos workers dinámicos independientes como convenga (con `worker_role` y `scope_files` disjuntos) "
            'y elige `review_mode`: `"none"` (trivial/docs), `"final"` (defecto, 1 revisión final), o `"per_task"` (crítico).\n\n'
            f"# Historial reciente\n{transcript}\n\n"
            f"# Mensaje actual del usuario\n{_attachment_user_text(user_content, attachments)}\n\n"
            f"{compact_tree}{scout_block}\n\n"
            "# Guía de respuesta\n"
            "`reply` must be 1-3 plain Spanish sentences that say what will be done and what the user "
            "will get, with no internal jargon.\n"
            "`plan_summary` must be one sentence understandable by a non-technical user.\n\n"
            "# Salida (SOLO JSON válido)\n"
            'Chat:\n```json\n{"mode": "chat", "reply": "Respuesta breve en español"}\n```\n'
            f"{scout_schema}"
            "Ejecución en worktrees:\n"
            "```json\n"
            "{\n"
            '  "mode": "execute",\n'
            '  "review_mode": "final",\n'
            '  "reply": "Resumen breve en español",\n'
            '  "plan_summary": "1-sentence plan",\n'
            '  "tasks": [\n'
            "    {\n"
            '      "id": "slug-id",\n'
            '      "worker_role": "backend",\n'
            '      "effort": "M",\n'
            '      "title": "Imperative title",\n'
            '      "description": "Self-contained instructions & contracts",\n'
            '      "depends_on": [],\n'
            '      "scope_files": ["path/to/file"],\n'
            '      "acceptance_criteria": ["Observable check"],\n'
            '      "verify_cmds": []\n'
            "    }\n"
            "  ]\n"
            "}\n"
            "```\n"
        )
        return self._append_attachment_section(prompt, attachments)

    def _build_direct_prompt(
        self,
        agent: LiveAgent,
        user_content: str,
        attachments: list[dict[str, Any]] | None = None,
    ) -> str:
        attachments = list(attachments or [])
        workdir = Path(agent.worktree) if agent.worktree else self.repo_root
        parts = [
            f"Eres el agente @{agent.agent_id} ({agent.label}, rol={agent.role}) trabajando en `{workdir}` (rama `{agent.branch or 'HEAD'}`).",
        ]
        if agent.context_brief:
            parts.append(f"# Contexto / tarea asignada\n{agent.context_brief[:4000]}")
        if not agent.session_id and len(agent.direct_messages) > 1:
            recent = agent.direct_messages[-10:]
            history_txt = "\n".join(
                f"[{m['sender_label']}]: {_history_message_text(m)}" for m in recent
            )
            parts.append(f"# Conversación previa 1-a-1\n{history_txt}")
        parts.append(
            f"# Mensaje del usuario\n{_attachment_user_text(user_content, attachments)}"
        )
        prompt = "\n\n".join(parts) + "\n"
        return self._append_attachment_section(prompt, attachments)

    def _emit_agent_activity(
        self, agent_id: str, state: str, detail: str | None = None
    ) -> None:
        """Broadcast an activity transition using the agent's visible name and role."""
        with self._lock:
            agent = self.agents.get(agent_id)
            if agent is None:
                return
            label, role = agent.label, agent.role
        emit_agent_activity(label, role, state, detail)

    def _make_stream_forwarder(
        self,
        agent_id: str,
        turn_id: str,
        stream_reasoning: list[str],
        stream_tools: list[dict[str, Any]],
        *,
        agent: LiveAgent | None = None,
        capture_session: bool = False,
        log_activity: bool = False,
        activity_started: bool = False,
    ) -> Callable[[dict[str, Any]], None]:
        """Build an adapter callback that forwards streamed reasoning/tools/usage."""

        activity_working = activity_started

        def _on_event(ev: dict[str, Any]) -> None:
            nonlocal activity_working
            etype = ev.get("type")
            if capture_session and etype == "session" and ev.get("session_id"):
                current = agent or self.agents.get(agent_id)
                if current is not None:
                    with self._lock:
                        current.session_id = str(ev["session_id"])
            elif etype == "reasoning_delta" and ev.get("delta"):
                delta = str(ev["delta"])
                stream_reasoning.append(delta)
                self.bus.emit(
                    "agent_reasoning",
                    {"agent_id": agent_id, "turn_id": turn_id, "delta": delta},
                )
            elif etype == "text_delta" and ev.get("delta"):
                if not activity_working:
                    activity_working = True
                    self._emit_agent_activity(
                        agent_id, "working", "Escribiendo respuesta..."
                    )
            elif etype == "tool" and isinstance(ev.get("tool"), dict):
                action = format_tool_action(ev["tool"])
                entry = {
                    **ev["tool"],
                    "timestamp": utc_now_iso(),
                    "summary": action["past"],
                    "active_summary": action["active"],
                    "kind": action["kind"],
                    "target": action["target"],
                    "ok": action["ok"],
                }
                stream_tools.append(entry)
                current = agent or self.agents.get(agent_id)
                if current is not None:
                    with self._lock:
                        current.tool_log.append(entry)
                        current.tool_log = current.tool_log[-100:]
                        if log_activity:
                            current.activity_log.append(
                                {
                                    "id": uuid.uuid4().hex[:8],
                                    "timestamp": entry["timestamp"],
                                    "kind": action["kind"],
                                    "summary": action["past"],
                                    "target": action["target"],
                                    "ok": action["ok"],
                                    "output": str(entry.get("output") or "")[:600],
                                    "error": entry.get("error"),
                                }
                            )
                            current.activity_log = current.activity_log[-60:]
                if not activity_working:
                    activity_working = True
                    self._emit_agent_activity(
                        agent_id, "working", action.get("active") or action["past"]
                    )
                self.set_agent_status(agent_id, "running_tool", action["active"])
                self.bus.emit("agent_tool", {"agent_id": agent_id, "turn_id": turn_id, **entry})
            elif etype == "usage" and isinstance(ev.get("usage"), dict):
                current = agent or self.agents.get(agent_id)
                if current is not None:
                    with self._lock:
                        current.usage = dict(ev["usage"])
                    self.set_agent_status(agent_id, current.status, current.status_detail)

        return _on_event

    def _invoke_agent_turn(
        self,
        agent_id: str,
        *,
        channel: str,
        prompt: str,
        user_content: str,
        attachments: list[dict[str, Any]] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any] | None:
        attachments = list(attachments or [])
        prompt = self._append_attachment_section(prompt, attachments)
        lock = self._lock_for_agent(agent_id)
        with lock:
            if cancel_event is not None and cancel_event.is_set():
                return
            agent = self.agents.get(agent_id)
            if agent is None:
                return None

            spec = self._resolve_spec(agent)
            adapter = create_adapter(spec)
            workdir = Path(agent.worktree) if agent.worktree and Path(agent.worktree).is_dir() else self.repo_root
            turn_id = uuid.uuid4().hex[:10]

            prompt_dir = self.repo_root / ".agent-team" / "chat-prompts"
            prompt_dir.mkdir(parents=True, exist_ok=True)
            prompt_file = prompt_dir / f"{agent_id.replace(':', '_')}-{turn_id}.md"
            prompt_file.write_text(prompt, encoding="utf-8")

            with self._lock:
                agent.context_brief = prompt[:12_000]
            self.bus.emit(
                "agent_context",
                {
                    "agent_id": agent_id,
                    "context_brief": agent.context_brief,
                    "scope_files": agent.scope_files,
                    "branch": agent.branch,
                    "worktree": str(workdir),
                    "usage": agent.usage,
                },
            )
            self.set_agent_status(agent_id, "thinking", "Procesando mensaje...")
            self._emit_agent_activity(agent_id, "thinking", "Procesando mensaje...")

            stream_reasoning: list[str] = []
            stream_tools: list[dict[str, Any]] = []
            activity_working = False

            def _on_event(ev: dict[str, Any]) -> None:
                nonlocal activity_working
                etype = ev.get("type")
                if etype == "session" and ev.get("session_id"):
                    with self._lock:
                        agent.session_id = str(ev["session_id"])
                elif etype == "reasoning_delta" and ev.get("delta"):
                    delta = str(ev["delta"])
                    stream_reasoning.append(delta)
                    self.set_agent_status(agent_id, "thinking", "Razonando...")
                    self.bus.emit(
                        "agent_reasoning",
                        {"agent_id": agent_id, "turn_id": turn_id, "delta": delta},
                    )
                elif etype == "tool" and isinstance(ev.get("tool"), dict):
                    action = format_tool_action(ev["tool"])
                    tool_entry = {
                        **ev["tool"],
                        "timestamp": utc_now_iso(),
                        "summary": action["past"],
                        "active_summary": action["active"],
                        "kind": action["kind"],
                        "target": action["target"],
                        "ok": action["ok"],
                    }
                    stream_tools.append(tool_entry)
                    with self._lock:
                        agent.tool_log.append(tool_entry)
                        agent.tool_log = agent.tool_log[-100:]
                        agent.last_activity_at = tool_entry["timestamp"]
                        if action.get("plan_steps"):
                            agent.plan_steps = list(action["plan_steps"])
                    if not activity_working:
                        activity_working = True
                        self._emit_agent_activity(
                            agent_id, "working", action.get("active") or action["past"]
                        )
                    self.set_agent_status(
                        agent_id,
                        "running_tool",
                        action["active"],
                    )
                    self.bus.emit("agent_tool", {"agent_id": agent_id, "turn_id": turn_id, **tool_entry})
                elif etype == "plan" and isinstance(ev.get("steps"), list):
                    with self._lock:
                        agent.plan_steps = list(ev["steps"])
                        agent.last_activity_at = utc_now_iso()
                    self.bus.emit("agent_plan", {"agent_id": agent_id, "steps": agent.plan_steps})
                elif etype == "text_delta" and ev.get("delta"):
                    if not activity_working:
                        activity_working = True
                        self._emit_agent_activity(
                            agent_id, "working", "Escribiendo respuesta..."
                        )
                    self.set_agent_status(agent_id, "working", "Escribiendo respuesta...")
                    self.bus.emit(
                        "agent_text",
                        {
                            "agent_id": agent_id,
                            "channel": channel,
                            "turn_id": turn_id,
                            "delta": str(ev["delta"]),
                        },
                    )
                elif etype == "usage" and isinstance(ev.get("usage"), dict):
                    with self._lock:
                        agent.usage = dict(ev["usage"])
                    self.bus.emit(
                        "agent_status",
                        {
                            "agent_id": agent_id,
                            "status": agent.status,
                            "status_detail": agent.status_detail,
                            "usage": agent.usage,
                        },
                    )

            http_messages: list[dict[str, str]] | None = None
            if spec.adapter == "http":
                with self._lock:
                    if not agent.http_history:
                        agent.http_history.append(
                            {
                                "role": "system",
                                "content": (
                                    f"Eres @{agent.agent_id} ({agent.label}, rol={agent.role}) "
                                    f"del equipo en el repositorio `{self.repo_root.name}`."
                                ),
                            }
                        )
                    if channel == "team":
                        http_user_content = prompt
                    else:
                        http_user_content = _attachment_user_text(user_content, attachments)
                        attachment_block = format_attachments_for_prompt(
                            self.repo_root, attachments
                        )
                        if attachment_block:
                            http_user_content = f"{http_user_content}\n\n{attachment_block}"
                    agent.http_history.append(
                        {"role": "user", "content": http_user_content}
                    )
                    http_messages = list(agent.http_history[-20:])

            image_attachments = (
                build_image_data_uris(self.repo_root, attachments)
                if attachments
                else []
            )
            try:
                with self._cancellable(channel, cancel_event) as cancel_ev:
                    req = AgentRequest(
                        role="chat",
                        prompt=prompt,
                        prompt_file=prompt_file,
                        workdir=workdir,
                        task_id=agent_id,
                        attempt=1,
                        allow_file_edits=False,
                        session_id=agent.session_id or None,
                        messages=http_messages,
                        on_event=_on_event,
                        cancel_event=cancel_ev,
                        attachments=image_attachments,
                    )
                    resp = adapter.invoke(req)
            except Exception as exc:
                detail = str(exc).strip() or exc.__class__.__name__
                self._emit_agent_activity(agent_id, "error", detail)
                self.set_agent_status(agent_id, "failed", detail)
                return self._append_message(channel=channel, sender_id=agent_id, sender_label=agent.label,
                                            sender_role=agent.role, content=f"⚠️ Error al ejecutar `{spec.name}`: {detail}",
                                            reasoning="".join(stream_reasoning), tools=stream_tools, usage=agent.usage)
            final_reasoning = resp.reasoning or "".join(stream_reasoning)
            final_tools = resp.tools or stream_tools
            if resp.session_id:
                with self._lock:
                    agent.session_id = resp.session_id
            if resp.usage:
                with self._lock:
                    agent.usage = dict(resp.usage)
            if final_reasoning:
                with self._lock:
                    agent.reasoning_log.append(
                        {"timestamp": utc_now_iso(), "turn_id": turn_id, "text": final_reasoning}
                    )
                    agent.reasoning_log = agent.reasoning_log[-80:]

            if cancel_ev.is_set() or resp.exit_code == -2:
                reply_text = "Respuesta detenida."
                self.set_agent_status(agent_id, "cancelled", "Detenido")
            elif resp.ok:
                reply_text = resp.output.strip() or "(Sin respuesta de texto)"
                if spec.adapter == "http":
                    with self._lock:
                        agent.http_history.append({"role": "assistant", "content": reply_text})
                self._emit_agent_activity(agent_id, "done", "Respuesta completada")
                self.set_agent_status(agent_id, "idle", "Listo")
            else:
                detail = resp.stderr or resp.summary or "Error"
                self._emit_agent_activity(agent_id, "error", detail)
                reply_text = f"⚠️ Error al ejecutar `{spec.name}`: {resp.stderr or resp.summary}"
                self.set_agent_status(agent_id, "failed", resp.summary or "Error")

            return self._append_message(
                channel=channel,
                sender_id=agent_id,
                sender_label=agent.label,
                sender_role=agent.role,
                content=reply_text,
                reasoning=final_reasoning,
                tools=final_tools,
                usage=agent.usage,
            )

    def _perform_direct_turn(
        self,
        agent_id: str,
        content: str,
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        """Build the 1-on-1 prompt and execute one agent turn."""
        agent = self.agents.get(agent_id)
        if agent is None:
            return None
        channel = f"agent:{agent_id}"
        with self._cancellable(channel) as cancel_event:
            prompt = self._build_direct_prompt(agent, content, attachments=attachments)
            return self._invoke_agent_turn(
                agent_id,
                channel=channel,
                prompt=prompt,
                user_content=content,
                attachments=attachments,
                cancel_event=cancel_event,
            )

    def _dispatch_direct_task(
        self,
        agent_id: str,
        content: str,
        attachments: list[dict[str, Any]] | None = None,
        *,
        queue_item: Any | None = None,
    ) -> None:
        """Run one direct turn, then drain that agent's FIFO queue when idle."""
        try:
            self._perform_direct_turn(agent_id, content, attachments)
        finally:
            if queue_item is not None:
                self._mark_queue_message(queue_item, "sent")
            self._release_dispatch_lane(agent_id=agent_id)

    def _require_team_config(self) -> None:
        if self.config_required:
            raise ValueError("Configura el modelo del Líder antes de enviar mensajes o iniciar tareas.")

    def send_direct_message(
        self,
        agent_id: str,
        content: str,
        *,
        attachments: list[dict[str, Any]] | None = None,
        async_exec: bool = True,
        client_message_id: str = "",
    ) -> dict[str, Any]:
        """Post a user message to an agent's 1-on-1 chat and trigger its reply."""
        self._require_team_config()
        message_meta = {"client_message_id": client_message_id} if client_message_id else {}
        content, resolved_attachments = self._prepare_user_message(content, attachments)
        if agent_id not in self.agents:
            raise KeyError(f"Agente desconocido: {agent_id}")

        channel = f"agent:{agent_id}"

        if not async_exec:
            user_msg = self._append_user_message(
                channel=channel,
                content=content,
                attachments=resolved_attachments,
                meta=message_meta or None,
            )
            self._perform_direct_turn(agent_id, content, resolved_attachments)
            return user_msg

        with self._queue_lock:
            should_queue = (
                agent_id in self._active_direct_agents
                or self._task_queue.size(channel) > 0
            )
            if should_queue:
                queued = self._task_queue.enqueue(
                    channel,
                    content,
                    attachments=resolved_attachments,
                    agent_id=agent_id,
                )
                user_msg = self._append_user_message(
                    channel=channel,
                    content=content,
                    attachments=resolved_attachments,
                    meta={**message_meta, "queued": True, "queue_id": queued.id, "queue_status": "queued"},
                )
                queued.message_id = user_msg["id"]
            else:
                self._active_direct_agents.add(agent_id)
                try:
                    user_msg = self._append_user_message(
                        channel=channel,
                        content=content,
                        attachments=resolved_attachments,
                        meta=message_meta or None,
                    )
                except Exception:
                    self._active_direct_agents.discard(agent_id)
                    raise

        if should_queue:
            self._emit_queue_update()
            return user_msg

        self._pool.submit(
            self._dispatch_direct_task, agent_id, content, resolved_attachments
        )
        return user_msg

    def _run_scout_worker(
        self,
        user_content: str,
        *,
        questions: list[str],
        paths: list[str],
        answer_directly: bool,
        attachments: list[dict[str, Any]] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Run a cheap read-only Scout worker so the frontier Lead never reads bulky files."""
        if cancel_event is not None and cancel_event.is_set():
            return "", {}
        attachments = list(attachments or [])
        worker_spec_name = self.config.roles.get("worker") or next(iter(self.config.agents))
        spec = self.config.agents[worker_spec_name]
        scout_spec = spec
        if spec.adapter in ("cli", "http") and (spec.reasoning_effort or "").strip().lower() in (
            "medium",
            "high",
            "xhigh",
            "max",
        ):
            # Provider-specific models may not support "low". Let the
            # provider choose its default instead of inventing a variant.
            scout_effort = None if spec.preset in ("opencode", "antigravity", "gemini") else "low"
            scout_spec = replace(spec, reasoning_effort=scout_effort)
        adapter = create_adapter(scout_spec)
        scout_aid = "task:scout"
        turn_id = uuid.uuid4().hex[:10]

        self.register_or_update_agent(
            scout_aid,
            label="scout · explorador",
            role="task",
            spec_name=worker_spec_name,
            worktree=str(self.repo_root),
            scope_files=paths[:10],
            status="working",
            status_detail="Explorando código (worker barato)...",
        )
        self._emit_agent_activity(scout_aid, "thinking", "Analizando exploración...")
        self._emit_agent_activity(
            scout_aid, "working", "Explorando código (worker barato)..."
        )

        role_prompt = load_role_prompt("scout", self.repo_root, self.config.roles_dir)
        compact_tree = collect_compact_tree(self.repo_root)
        prompt = build_scout_brief(
            role_prompt=role_prompt,
            goal=_attachment_user_text(user_content, attachments),
            questions=questions,
            paths=paths,
            repo_tree=compact_tree,
            answer_directly=answer_directly,
        )
        prompt = self._append_attachment_section(prompt, attachments)
        prompt_dir = self.repo_root / ".agent-team" / "chat-prompts"
        prompt_dir.mkdir(parents=True, exist_ok=True)
        prompt_file = prompt_dir / f"scout-{turn_id}.md"
        prompt_file.write_text(prompt, encoding="utf-8")

        stream_tools: list[dict[str, Any]] = []
        stream_reasoning: list[str] = []
        _on_event = self._make_stream_forwarder(
            scout_aid,
            turn_id,
            stream_reasoning,
            stream_tools,
            log_activity=True,
            activity_started=True,
        )

        try:
            with self._cancellable("team", cancel_event) as cancel_ev:
                resp = adapter.invoke(
                    AgentRequest(
                        role="scout",
                        prompt=prompt,
                        prompt_file=prompt_file,
                        workdir=self.repo_root,
                        task_id="scout",
                        attempt=1,
                        allow_file_edits=False,
                        on_event=_on_event,
                        cancel_event=cancel_ev,
                        attachments=(
                            build_image_data_uris(self.repo_root, attachments)
                            if attachments
                            else []
                        ),
                    )
                )
        except Exception as exc:
            detail = str(exc).strip() or exc.__class__.__name__
            self._emit_agent_activity(scout_aid, "error", detail)
            self.set_agent_status(scout_aid, "failed", detail)
            raise
        final_reasoning = resp.reasoning or "".join(stream_reasoning)
        final_tools = resp.tools or stream_tools
        if cancel_ev.is_set() or resp.exit_code == -2:
            self.set_agent_status(scout_aid, "cancelled", "Detenido")
            return "", dict(resp.usage or {})
        if resp.ok:
            summary = resp.output.strip() or "(Scout sin hallazgos)"
            self._emit_agent_activity(scout_aid, "done", "Exploración completada")
            self.set_agent_status(scout_aid, "completed", "Exploración completada")
            self._append_message(
                channel="team",
                sender_id=scout_aid,
                sender_label="scout · explorador",
                sender_role="task",
                content=summary if answer_directly else f"Resumen de exploración listo ({len(summary)} chars):\n\n{summary[:800]}",
                reasoning=final_reasoning,
                tools=final_tools,
                usage=resp.usage,
            )
            return summary[:2_400], dict(resp.usage or {})

        self._emit_agent_activity(
            scout_aid, "error", resp.summary or "Error en scout"
        )
        self.set_agent_status(scout_aid, "failed", resp.summary or "Error en scout")
        return "", dict(resp.usage or {})

    def _run_team_router_turn(
        self,
        lead_id: str,
        user_content: str,
        *,
        allow_delegation: bool,
        attachments: list[dict[str, Any]] | None = None,
        scout_brief: str = "",
        prior_lead_usage: dict[str, Any] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        """Let the Lead decide seamlessly between chat, cheap scout offload, or parallel dynamic workers."""
        attachments = list(attachments or [])
        lock = self._lock_for_agent(lead_id)
        plan_to_execute: tuple[str, list[TaskSpec]] | None = None
        review_mode_choice: str | None = None
        scout_request: dict[str, Any] | None = None
        chat_reply_msg: dict[str, Any] | None = None
        combined_lead_usage: dict[str, Any] = dict(prior_lead_usage or {})

        with lock:
            if cancel_event is not None and cancel_event.is_set():
                return
            agent = self.agents.get(lead_id)
            if agent is None:
                return
            spec = self._resolve_spec(agent)
            adapter = create_adapter(spec)
            turn_id = uuid.uuid4().hex[:10]
            prompt = self._build_team_router_prompt(
                agent,
                user_content,
                scout_brief=scout_brief,
                attachments=attachments,
            )

            prompt_dir = self.repo_root / ".agent-team" / "chat-prompts"
            prompt_dir.mkdir(parents=True, exist_ok=True)
            prompt_file = prompt_dir / f"{lead_id}-router-{turn_id}.md"
            prompt_file.write_text(prompt, encoding="utf-8")

            with self._lock:
                agent.context_brief = prompt[:12_000]
            self.set_agent_status(lead_id, "thinking", "Analizando petición y planificando...")
            self._emit_agent_activity(
                lead_id, "thinking", "Analizando petición y planificando..."
            )

            stream_reasoning: list[str] = []
            stream_tools: list[dict[str, Any]] = []
            _on_event = self._make_stream_forwarder(
                lead_id,
                turn_id,
                stream_reasoning,
                stream_tools,
                agent=agent,
                capture_session=True,
            )

            image_attachments = (
                build_image_data_uris(self.repo_root, attachments)
                if attachments
                else []
            )
            prior_session_id = agent.session_id or None
            try:
                with self._cancellable("team", cancel_event) as cancel_ev:
                    req = AgentRequest(
                        role="team_router",
                        prompt=prompt,
                        prompt_file=prompt_file,
                        workdir=self.repo_root,
                        task_id=lead_id,
                        attempt=1,
                        allow_file_edits=False,
                        allow_tools=False,
                        session_id=prior_session_id,
                        on_event=_on_event,
                        cancel_event=cancel_ev,
                        attachments=image_attachments,
                    )
                    resp = adapter.invoke(req)
                    if (
                        not resp.ok
                        and prior_session_id
                        and resp.exit_code != -2
                        and not cancel_ev.is_set()
                    ):
                        with self._lock:
                            agent.session_id = ""
                        retry_req = replace(req, session_id=None)
                        resp = adapter.invoke(retry_req)
            except Exception as exc:
                detail = str(exc).strip() or exc.__class__.__name__
                self._emit_agent_activity(lead_id, "error", detail)
                self.set_agent_status(lead_id, "failed", detail)
                self._append_message(channel="team", sender_id=lead_id, sender_label=agent.label,
                                     sender_role=agent.role, content=f"⚠️ Error al consultar a `{spec.name}`: {detail}")
                return
            if resp.session_id:
                with self._lock:
                    agent.session_id = resp.session_id

            final_reasoning = resp.reasoning or "".join(stream_reasoning)
            final_tools = resp.tools or stream_tools
            if resp.usage:
                with self._lock:
                    agent.usage = dict(resp.usage)
                for key in ("input_tokens", "output_tokens", "thinking_tokens", "prompt_tokens", "completion_tokens"):
                    if key in resp.usage:
                        combined_lead_usage[key] = int(combined_lead_usage.get(key, 0)) + int(resp.usage[key])
            if final_reasoning:
                with self._lock:
                    agent.reasoning_log.append(
                        {"timestamp": utc_now_iso(), "turn_id": turn_id, "text": final_reasoning}
                    )
                    agent.reasoning_log = agent.reasoning_log[-80:]

            if cancel_ev.is_set() or resp.exit_code == -2:
                self.set_agent_status(lead_id, "cancelled", "Detenido")
                self._append_message(
                    channel="team", sender_id=lead_id, sender_label=agent.label,
                    sender_role=agent.role, content="Respuesta detenida.",
                )
                return
            if not resp.ok:
                detail = resp.stderr or resp.summary or "Error"
                self._emit_agent_activity(lead_id, "error", detail)
                self.set_agent_status(lead_id, "failed", resp.summary or "Error")
                self._append_message(
                    channel="team",
                    sender_id=lead_id,
                    sender_label=agent.label,
                    sender_role=agent.role,
                    content=f"⚠️ Error al consultar a `{spec.name}`: {resp.stderr or resp.summary}",
                )
                return

            self._emit_agent_activity(lead_id, "done", "Respuesta completada")
            self.set_agent_status(lead_id, "idle", "Listo")

            # Parse structured router decision with graceful fallback to plain chat
            raw_out = resp.output.strip()
            parsed: dict[str, Any] | None = None
            try:
                parsed = extract_json_object(raw_out)
            except OutputParseError:
                parsed = None

            decision_mode = str(parsed.get("mode", "")).lower() if isinstance(parsed, dict) else ""

            if (
                decision_mode == "scout"
                and self.config.scout_enabled
                and not scout_brief.strip()
                and "worker" in self.config.roles
                and isinstance(parsed, dict)
            ):
                scout_request = {
                    "intent": str(parsed.get("intent", "plan")).strip().lower(),
                    "questions": [str(q) for q in parsed.get("questions", []) if str(q).strip()],
                    "paths": [str(p) for p in parsed.get("paths", []) if str(p).strip()],
                }
                intro = str(parsed.get("reply") or "Lanzo un scout barato para inspeccionar el código.").strip()
                self._append_message(
                    channel="team",
                    sender_id=lead_id,
                    sender_label=agent.label,
                    sender_role=agent.role,
                    content=intro,
                    reasoning=final_reasoning,
                    tools=final_tools,
                    usage=agent.usage,
                )
            elif decision_mode == "execute" and isinstance(parsed, dict):
                try:
                    raw_json = json.dumps(parsed, ensure_ascii=False)
                    plan_summary, tasks = parse_task_plan(raw_json)
                    plan_meta = parse_plan_metadata(raw_json)
                    review_mode_choice = plan_meta.get("review_mode")
                    validate_dag(tasks)
                    plan_to_execute = (plan_summary, tasks)
                    plan_summary_text = str(plan_summary or "").strip()
                    reply_text = str(parsed.get("reply") or "").strip()
                    plan_headline = plan_summary_text or reply_text or "Plan de trabajo"
                    detail_text = reply_text or plan_summary_text or "Reparto el trabajo en tareas paralelas."
                    review_mode_label = str(
                        review_mode_choice or getattr(self.config, "review_mode", "") or "final"
                    ).strip() or "final"

                    def _md_cell(value: Any) -> str:
                        text = " ".join(str(value or "").split())
                        return text.replace("|", "\\|")

                    table_rows: list[str] = []
                    for idx, task in enumerate(tasks, start=1):
                        verify_cmds = [str(cmd).strip() for cmd in task.verify_cmds if str(cmd).strip()]
                        verify_cell = f"`{verify_cmds[0]}`" if verify_cmds else "revisión"
                        table_rows.append(
                            f"| {idx} | {_md_cell(task.title)} (`{task.id}`) | "
                            f"{_md_cell(task.worker_role or 'worker')} | {_md_cell(verify_cell)} |"
                        )
                    plan_content = (
                        f"**📋 Plan:** {plan_headline}\n\n"
                        f"{detail_text}\n\n"
                        "| # | Tarea | Quién | Se verifica con |\n"
                        "|---|---|---|---|\n"
                        + "\n".join(table_rows)
                        + f"\n\n_Revisión: {review_mode_label}. Te aviso aquí cuando termine._"
                    )
                    plan_meta = {
                        "kind": "plan",
                        "run_id": str(self.active_run_id or ""),
                        "plan_summary": plan_summary_text or plan_headline,
                        "review_mode": review_mode_label,
                        "tasks": [
                            {
                                "id": task.id,
                                "title": task.title,
                                "worker_role": task.worker_role,
                                "effort": task.effort,
                                "depends_on": list(task.depends_on),
                                "verify_cmds": list(task.verify_cmds),
                            }
                            for task in tasks
                        ],
                    }
                    self._pending_plan = dict(plan_meta)
                    self._append_message(
                        channel="team",
                        sender_id=lead_id,
                        sender_label=agent.label,
                        sender_role=agent.role,
                        content=plan_content,
                        reasoning=final_reasoning,
                        tools=final_tools,
                        usage=agent.usage,
                        meta=plan_meta,
                    )
                except (OutputParseError, DAGError):
                    plan_to_execute = None

            if plan_to_execute is None and scout_request is None:
                if isinstance(parsed, dict) and parsed.get("reply"):
                    reply_text = str(parsed["reply"]).strip()
                else:
                    reply_text = raw_out or "(Sin respuesta de texto)"
                chat_reply_msg = self._append_message(
                    channel="team",
                    sender_id=lead_id,
                    sender_label=agent.label,
                    sender_role=agent.role,
                    content=reply_text,
                    reasoning=final_reasoning,
                    tools=final_tools,
                    usage=agent.usage,
                )

        # Outside the lead lock: run cheap scout offload, parallel worktree execution, or 1-hop delegation
        if cancel_ev.is_set():
            return
        if scout_request is not None:
            answer_directly = scout_request["intent"] == "answer"
            findings, _scout_usage = self._run_scout_worker(
                user_content,
                questions=scout_request["questions"],
                paths=scout_request["paths"],
                answer_directly=answer_directly,
                cancel_event=cancel_event,
                attachments=attachments,
            )
            if not answer_directly and findings:
                self._run_team_router_turn(
                    lead_id,
                    user_content,
                    allow_delegation=allow_delegation,
                    attachments=attachments,
                    scout_brief=findings,
                    cancel_event=cancel_event,
                    prior_lead_usage=combined_lead_usage,
                )
            return

        if plan_to_execute is not None:
            try:
                goal = _attachment_user_text(user_content, attachments)
                attachment_summary = self._attachments_context_summary(attachments)
                if attachment_summary:
                    goal = f"{goal}\n\n{attachment_summary}"
                self.start_run(
                    goal,
                    preset="lead-workers",
                    dry_run=self.dry_run,
                    async_exec=False,
                    preplanned_tasks=plan_to_execute,
                    review_mode_override=review_mode_choice,
                    lead_usage=combined_lead_usage or None,
                    parent_cancel_event=cancel_event,
                )
            except Exception as exc:
                with self._lock:
                    self._pending_plan = None
                self._append_message(
                    channel="team",
                    sender_id="system",
                    sender_label="Sistema",
                    sender_role="system",
                    content=f"⚠️ No se pudieron lanzar los worktrees: {exc}",
                    meta={"kind": "run_status", "run_id": self.active_run_id, "status": "failed"},
                )
            return

        if allow_delegation and chat_reply_msg and chat_reply_msg.get("content"):
            sub_mode, sub_targets = parse_team_mentions(
                str(chat_reply_msg["content"]), self.agents, lead_id
            )
            delegates = [t for t in sub_targets if t != lead_id]
            if sub_mode in ("mention", "broadcast") and delegates:
                futs = []
                for dt in delegates:
                    sub_prompt = self._build_team_prompt(
                        self.agents[dt],
                        f"El líder (@{lead_id}) te delegó en #{self.get_team_names()['team']}:\n{chat_reply_msg['content']}",
                        mode="mention",
                        attachments=attachments,
                    )
                    futs.append(
                        self._pool.submit(
                            self._invoke_agent_turn,
                            dt,
                            channel="team",
                            prompt=sub_prompt,
                            user_content=str(chat_reply_msg["content"]),
                            cancel_event=cancel_event,
                            attachments=attachments,
                        )
                    )
                for f in futs:
                    f.result()

    def _prepare_team_routing(self, content: str) -> tuple[str, str, list[str]]:
        """Register ad-hoc workers and resolve who should answer a #equipo message."""
        lead_id = "lead" if "lead" in self.agents else next(iter(self.agents), "")
        raw_mentions = [m.lower() for m in MENTION_RE.findall(content)]
        if (
            "worker" in raw_mentions
            and "worker" not in self.agents
            and "worker" in self.config.roles
        ):
            self.register_or_update_agent(
                "task:worker",
                label="worker · ad-hoc",
                role="task",
                spec_name=self.config.roles["worker"],
                worktree=str(self.repo_root),
                status="idle",
                status_detail="Worker dinámico",
            )
        mode, targets = parse_team_mentions(content, self.agents, lead_id)
        return lead_id, mode, targets

    def _perform_team_dispatch(
        self,
        content: str,
        attachments: list[dict[str, Any]] | None,
        *,
        allow_delegation: bool,
        auto_execute: bool,
    ) -> None:
        """Route one already-appended #equipo message to the right agent(s)."""
        with self._cancellable("team") as cancel_event:
            attachments = list(attachments or [])
            lead_id, mode, targets = self._prepare_team_routing(content)

            if mode == "lead" and targets:
                lead_target = targets[0]
                if auto_execute and not self._run_in_progress:
                    self._run_team_router_turn(
                        lead_target,
                        content,
                        allow_delegation=allow_delegation,
                        cancel_event=cancel_event,
                        attachments=attachments,
                    )
                    return

                prompt = self._build_team_prompt(
                    self.agents[lead_target],
                    content,
                    mode="lead",
                    attachments=attachments,
                )
                reply = self._invoke_agent_turn(
                    lead_target,
                    channel="team",
                    prompt=prompt,
                    user_content=content,
                    cancel_event=cancel_event,
                    attachments=attachments,
                )
                if not cancel_event.is_set() and allow_delegation and reply and reply.get("content"):
                    sub_mode, sub_targets = parse_team_mentions(
                        str(reply["content"]), self.agents, lead_id
                    )
                    delegates = [t for t in sub_targets if t != lead_target]
                    if sub_mode in ("mention", "broadcast") and delegates:
                        futs = []
                        for dt in delegates:
                            sub_prompt = self._build_team_prompt(
                                self.agents[dt],
                                f"El líder (@{lead_target}) te delegó en #{self.get_team_names()['team']}:\n{reply['content']}",
                                mode="mention",
                                attachments=attachments,
                            )
                            futs.append(
                                self._pool.submit(
                                    self._invoke_agent_turn,
                                    dt,
                                    channel="team",
                                    prompt=sub_prompt,
                                    user_content=str(reply["content"]),
                                    cancel_event=cancel_event,
                                    attachments=attachments,
                                )
                            )
                        for f in futs:
                            f.result()
                return

            futs = []
            for tid in targets:
                prompt = self._build_team_prompt(
                    self.agents[tid],
                    content,
                    mode=mode,
                    attachments=attachments,
                )
                futs.append(
                    self._pool.submit(
                        self._invoke_agent_turn,
                        tid,
                        channel="team",
                        prompt=prompt,
                        user_content=content,
                        cancel_event=cancel_event,
                        attachments=attachments,
                    )
                )
            for f in futs:
                f.result()

    def _dispatch_team_task(
        self,
        content: str,
        attachments: list[dict[str, Any]] | None,
        allow_delegation: bool,
        auto_execute: bool,
        *,
        queue_item: Any | None = None,
    ) -> None:
        """Run one team dispatch and hand the queue to the next task when done."""
        try:
            self._perform_team_dispatch(
                content,
                attachments,
                allow_delegation=allow_delegation,
                auto_execute=auto_execute,
            )
        finally:
            if queue_item is not None:
                self._mark_queue_message(queue_item, "sent")
            self._release_dispatch_lane()

    def send_team_message(
        self,
        content: str,
        *,
        attachments: list[dict[str, Any]] | None = None,
        allow_delegation: bool = True,
        auto_execute: bool = True,
        async_exec: bool = True,
        client_message_id: str = "",
    ) -> dict[str, Any]:
        """Post a message to `#equipo`; queue it when another task is still active."""
        self._require_team_config()
        message_meta = {"client_message_id": client_message_id} if client_message_id else {}
        content, resolved_attachments = self._prepare_user_message(content, attachments)

        _lead_id, _mode, targets = self._prepare_team_routing(content)

        if not async_exec:
            user_msg = self._append_user_message(
                channel="team",
                content=content,
                attachments=resolved_attachments,
                mentions=targets,
                meta=message_meta or None,
            )
            self._perform_team_dispatch(
                content,
                resolved_attachments,
                allow_delegation=allow_delegation,
                auto_execute=auto_execute,
            )
            return user_msg

        with self._queue_lock:
            should_queue = (
                self.is_team_busy() or self._task_queue.size("team") > 0
            )
            if should_queue:
                queued = self._task_queue.enqueue(
                    "team",
                    content,
                    attachments=resolved_attachments,
                    allow_delegation=allow_delegation,
                    auto_execute=auto_execute,
                )
                user_msg = self._append_user_message(
                    channel="team",
                    content=content,
                    attachments=resolved_attachments,
                    mentions=targets,
                    meta={**message_meta, "queued": True, "queue_id": queued.id, "queue_status": "queued"},
                )
                queued.message_id = user_msg["id"]
            else:
                self._team_dispatch_active = True
                try:
                    user_msg = self._append_user_message(
                        channel="team",
                        content=content,
                        attachments=resolved_attachments,
                        mentions=targets,
                        meta=message_meta or None,
                    )
                except Exception:
                    self._team_dispatch_active = False
                    raise

        if should_queue:
            self._emit_queue_update()
            return user_msg

        self._pool.submit(
            self._dispatch_team_task,
            content,
            resolved_attachments,
            allow_delegation,
            auto_execute,
        )
        return user_msg

    def handle_orchestrator_event(self, event_type: str, payload: dict[str, Any]) -> None:
        """Receive live lifecycle events emitted by Orchestrator/TaskExecutor."""
        if event_type == "run_initialized":
            run_id = str(payload.get("run_id", ""))
            with self._lock:
                self._clear_task_agents()
                self.active_run_id = str(payload.get("run_id", ""))
                if self._running_cancel_event is not None:
                    self._running_cancel_id = self.active_run_id
                self.active_run = None
                self._live_run_meta = {
                    "run_id": self.active_run_id,
                    "goal": str(payload.get("goal", "")),
                    "preset": str(payload.get("preset", self.config.preset)),
                    "base_sha": str(payload.get("base_sha", "")),
                    "review_mode": self.config.review_mode,
                    "max_parallel": self.config.max_parallel,
                    "status": "planning",
                    "phase": "planning",
                    "started_at": utc_now_iso(),
                    "task_order": [],
                }
                self._task_updates_by_run[run_id] = {}
                self._delivery_notes_by_run[run_id] = []
                if self._pending_plan is not None:
                    self._plans_by_run[run_id] = self._pending_plan
                    self._pending_plan = None
            self._append_message(
                channel="team",
                sender_id="system",
                sender_label="Sistema",
                sender_role="system",
                content=f"Worktrees aislados preparados en `{payload.get('integration_branch') or '-'}`.",
                meta={"kind": "run_status", "run_id": run_id, "status": "planning"},
            )
            self.bus.emit("run_status", payload)
            self._emit_run_progress(force=True)
            return

        if event_type == "run_plan":
            with self._lock:
                meta = self._live_run_meta or {
                    "run_id": str(payload.get("run_id", self.active_run_id)),
                    "started_at": str(payload.get("started_at") or utc_now_iso()),
                }
                meta["goal"] = str(payload.get("goal", meta.get("goal", "")))
                meta["preset"] = str(payload.get("preset", meta.get("preset", self.config.preset)))
                meta["review_mode"] = str(payload.get("review_mode", meta.get("review_mode", "")))
                meta["max_parallel"] = int(payload.get("max_parallel") or self.config.max_parallel)
                meta["status"] = "running"
                meta["phase"] = "running"
                meta["task_order"] = [
                    str(t["task_id"]) for t in payload.get("tasks", []) if isinstance(t, dict) and t.get("task_id")
                ]
                self._live_run_meta = meta
            self._emit_run_progress(force=True)
            return

        if event_type == "run_phase":
            with self._lock:
                if self._live_run_meta is not None:
                    self._live_run_meta["phase"] = str(payload.get("phase", self._live_run_meta.get("phase", "")))
            self._emit_run_progress(force=True)
            return

        if event_type == "task_registered":
            tid = str(payload["task_id"])
            aid = f"task:{tid}"
            wrole = str(payload.get("worker_role", "")).strip()
            existing = self.agents.get(aid)
            if wrole:
                label = f"{wrole} · {tid}"
            elif existing and existing.label and not existing.label.startswith("Tarea:"):
                label = existing.label
            else:
                label = f"worker · {tid}"
            self.register_or_update_agent(
                aid,
                label=label,
                role="task",
                spec_name=payload.get("spec_name"),
                branch=str(payload.get("branch", "")),
                worktree=str(payload.get("worktree", "")),
                context_brief=str(payload.get("brief", "")),
                scope_files=list(payload.get("scope_files", [])),
                status=str(payload.get("status", "idle")),
                status_detail=str(payload.get("detail", "")),
                task_title=str(payload.get("title", "")) if "title" in payload else None,
                depends_on=list(payload.get("depends_on", [])) if "depends_on" in payload else None,
                acceptance_criteria=(
                    list(payload.get("acceptance_criteria", []))
                    if "acceptance_criteria" in payload
                    else None
                ),
                effort=str(payload.get("effort", "")) if "effort" in payload else None,
                base_ref=str(payload.get("base_ref", "")) if "base_ref" in payload else None,
                has_verify=payload.get("has_verify") if "has_verify" in payload else None,
                per_task_review=payload.get("per_task_review") if "per_task_review" in payload else None,
                phase=str(payload.get("phase", "")) if "phase" in payload else None,
                max_attempts=payload.get("max_attempts") if "max_attempts" in payload else None,
                started_at=str(payload.get("started_at", "")) if payload.get("started_at") else None,
            )
            with self._lock:
                if self._live_run_meta is not None and tid not in self._live_run_meta.get("task_order", []):
                    self._live_run_meta.setdefault("task_order", []).append(tid)
                self._cache_task_update(
                    run_id=self.active_run_id,
                    task_id=tid,
                    title=str(
                        payload.get("title")
                        or (self.agents[aid].task_title if aid in self.agents else "")
                        or tid
                    ),
                    worker_role=wrole,
                )
            self._emit_run_progress(force=True)
            return

        if event_type == "agent_status":
            aid = str(payload["agent_id"])
            if aid not in self.agents and aid.startswith("task:"):
                self.register_or_update_agent(aid, label=f"Tarea: {aid[5:]}", role="task")
            if payload.get("spec_name") and aid in self.agents:
                self.register_or_update_agent(aid, spec_name=str(payload["spec_name"]))
            if payload.get("brief") and aid in self.agents:
                with self._lock:
                    self.agents[aid].context_brief = str(payload["brief"])[:12_000]
                self.bus.emit(
                    "agent_context",
                    {
                        "agent_id": aid,
                        "context_brief": self.agents[aid].context_brief,
                        "scope_files": self.agents[aid].scope_files,
                        "branch": self.agents[aid].branch,
                        "worktree": self.agents[aid].worktree,
                        "usage": self.agents[aid].usage,
                    },
                )
            self.set_agent_status(
                aid,
                str(payload.get("status", "working")),
                str(payload.get("detail", "")),
                phase=str(payload["phase"]) if payload.get("phase") else None,
                attempt=int(payload["attempt"]) if payload.get("attempt") is not None else None,
                max_attempts=int(payload["max_attempts"]) if payload.get("max_attempts") is not None else None,
                started_at=str(payload["started_at"]) if payload.get("started_at") else None,
                finished_at=str(payload["finished_at"]) if payload.get("finished_at") else None,
                duration_seconds=(
                    float(payload["duration_seconds"])
                    if payload.get("duration_seconds") is not None
                    else None
                ),
                file_stats=payload.get("file_stats") if isinstance(payload.get("file_stats"), dict) else None,
                has_verify=payload.get("has_verify") if "has_verify" in payload else None,
                per_task_review=payload.get("per_task_review") if "per_task_review" in payload else None,
            )
            status_name = str(payload.get("status", "working"))
            if aid.startswith("task:") and status_name in ("completed", "failed", "cancelled", "blocked"):
                file_stats = payload.get("file_stats") if isinstance(payload.get("file_stats"), dict) else {}
                files_changed = [
                    str(item.get("path")).strip()
                    for item in file_stats.get("files", [])
                    if isinstance(item, dict) and str(item.get("path", "")).strip()
                ]
                self._cache_task_update(
                    run_id=self.active_run_id,
                    task_id=aid[5:],
                    outcome="done" if status_name == "completed" else status_name,
                    attempt=int(payload["attempt"]) if payload.get("attempt") is not None else None,
                    summary=str(payload.get("detail", "")),
                    files_changed=files_changed,
                )
            self._emit_run_progress(force=True)
            return

        if event_type == "agent_heartbeat":
            aid = str(payload.get("agent_id", ""))
            ag = self.agents.get(aid)
            if ag is None:
                return
            now_iso = utc_now_iso()
            with self._lock:
                ag.last_activity_at = now_iso
            now_mono = time.monotonic()
            if (now_mono - self._last_heartbeat_mono.get(aid, 0.0)) >= 2.5:
                self._last_heartbeat_mono[aid] = now_mono
                self.bus.emit(
                    "agent_heartbeat",
                    {
                        "agent_id": aid,
                        "last_activity_at": now_iso,
                        "detail": str(payload.get("detail", ""))[:120],
                    },
                )
            return

        if event_type == "agent_activity":
            aid = str(payload.get("agent_id", ""))
            ag = self.agents.get(aid)
            if ag is None:
                return
            now_iso = utc_now_iso()
            entry = {
                "id": uuid.uuid4().hex[:8],
                "timestamp": now_iso,
                "kind": str(payload.get("kind", "step")),
                "summary": str(payload.get("summary", ""))[:160],
                "target": str(payload.get("target", ""))[:120],
                "ok": bool(payload.get("ok", True)),
                "output": str(payload.get("output", ""))[:600],
                "error": payload.get("error"),
            }
            with self._lock:
                ag.activity_log.append(entry)
                ag.activity_log = ag.activity_log[-60:]
                ag.last_activity_at = now_iso
            self.bus.emit("agent_activity", {"agent_id": aid, "entry": entry})
            return

        if event_type == "task_attempt":
            aid = str(payload.get("agent_id", ""))
            ag = self.agents.get(aid)
            att = payload.get("attempt")
            if ag is not None and isinstance(att, dict):
                with self._lock:
                    ag.attempts.append(dict(att))
                    ag.attempts = ag.attempts[-20:]
                    if isinstance(payload.get("file_stats"), dict):
                        ag.file_stats = dict(payload["file_stats"])
                    ag.duration_seconds = round(
                        sum(float(a.get("duration_seconds") or 0.0) for a in ag.attempts),
                        3,
                    )
                    self._refresh_agent_eta(ag)
                self.bus.emit(
                    "task_attempt",
                    {
                        "agent_id": aid,
                        "task_id": str(payload.get("task_id", "")),
                        "attempt": dict(att),
                        "attempts": list(ag.attempts),
                        "file_stats": dict(ag.file_stats),
                        "duration_seconds": ag.duration_seconds,
                    },
                )
                self._emit_run_progress(force=True)
            return

        if event_type == "agent_stream":
            aid = str(payload["agent_id"])
            ev = payload.get("event", {})
            etype = ev.get("type")
            ag = self.agents.get(aid)
            if ag is None:
                return
            now_iso = utc_now_iso()
            if etype == "reasoning_delta" and ev.get("delta"):
                delta = str(ev["delta"])
                with self._lock:
                    ag.reasoning_log.append({"timestamp": now_iso, "turn_id": "run", "text": delta})
                    ag.reasoning_log = ag.reasoning_log[-80:]
                    ag.last_activity_at = now_iso
                self.bus.emit("agent_reasoning", {"agent_id": aid, "turn_id": "run", "delta": delta})
            elif etype == "plan" and isinstance(ev.get("steps"), list):
                with self._lock:
                    ag.plan_steps = list(ev["steps"])[:20]
                    ag.last_activity_at = now_iso
                    self._refresh_agent_eta(ag)
                self.bus.emit(
                    "agent_plan",
                    {
                        "agent_id": aid,
                        "steps": ag.plan_steps,
                        "expected_seconds": ag.expected_seconds,
                        "remaining_seconds": ag.remaining_seconds,
                        "overtime": ag.overtime,
                        "last_activity_at": now_iso,
                    },
                )
                self._emit_run_progress()
            elif etype == "tool" and isinstance(ev.get("tool"), dict):
                action = format_tool_action(ev["tool"])
                entry = {
                    **ev["tool"],
                    "timestamp": now_iso,
                    "summary": action["past"],
                    "active_summary": action["active"],
                    "kind": action["kind"],
                    "target": action["target"],
                    "ok": action["ok"],
                }
                activity_entry = {
                    "id": uuid.uuid4().hex[:8],
                    "timestamp": now_iso,
                    "kind": action["kind"],
                    "summary": action["past"],
                    "target": action["target"],
                    "ok": action["ok"],
                    "output": str(entry.get("output") or "")[:600],
                    "error": entry.get("error"),
                }
                updated_file_stats: dict[str, Any] | None = None
                if action["is_mutating"] and ag.worktree:
                    now_mono = time.monotonic()
                    if (now_mono - self._last_file_stats_mono.get(aid, 0.0)) >= 1.5:
                        self._last_file_stats_mono[aid] = now_mono
                        base_ref = ag.base_ref or "HEAD"
                        updated_file_stats = collect_worktree_file_stats(ag.worktree, base_ref=base_ref)
                with self._lock:
                    ag.tool_log.append(entry)
                    ag.tool_log = ag.tool_log[-100:]
                    ag.activity_log.append(activity_entry)
                    ag.activity_log = ag.activity_log[-60:]
                    ag.last_activity_at = now_iso
                    if action.get("plan_steps"):
                        ag.plan_steps = list(action["plan_steps"])[:20]
                    if updated_file_stats is not None:
                        ag.file_stats = updated_file_stats
                self.set_agent_status(aid, "running_tool", action["active"])
                self.bus.emit(
                    "agent_tool",
                    {
                        "agent_id": aid,
                        "turn_id": "run",
                        **entry,
                        "activity": activity_entry,
                        "plan_steps": ag.plan_steps if action.get("plan_steps") else None,
                        "file_stats": ag.file_stats,
                        "expected_seconds": ag.expected_seconds,
                        "remaining_seconds": ag.remaining_seconds,
                        "overtime": ag.overtime,
                        "last_activity_at": now_iso,
                    },
                )
                self._emit_run_progress()
            elif etype == "usage" and isinstance(ev.get("usage"), dict):
                with self._lock:
                    ag.usage = dict(ev["usage"])
                    ag.last_activity_at = now_iso
                self.set_agent_status(aid, ag.status, ag.status_detail)
            elif etype == "text_delta" and ev.get("delta"):
                with self._lock:
                    ag.last_activity_at = now_iso
                self.bus.emit(
                    "agent_text",
                    {"agent_id": aid, "channel": f"agent:{aid}", "turn_id": "run", "delta": str(ev["delta"])},
                )
            return

        if event_type == "team_note":
            sender_id = str(payload.get("sender_id", "system"))
            ag = self.agents.get(sender_id)
            task_id = str(payload.get("task_id") or "").strip()
            outcome = str(payload.get("outcome") or "").strip().lower()
            if task_id and outcome:
                run_id = str(payload.get("run_id") or self.active_run_id or "")
                attempt: int | None = None
                if payload.get("attempt") is not None:
                    try:
                        attempt = int(payload["attempt"])
                    except (TypeError, ValueError):
                        attempt = None
                if attempt is None and ag is not None:
                    attempt = int(ag.attempt or 0) or None
                summary = str(payload.get("summary") or "").strip()
                sha = str(payload.get("sha") or payload.get("commit_sha") or "").strip()
                raw_files = payload.get("files_changed")
                files_changed = (
                    [str(item).strip() for item in raw_files if str(item).strip()]
                    if isinstance(raw_files, list)
                    else []
                )
                known = self._task_updates_by_run.get(run_id, {}).get(task_id, {})
                task_title = str(payload.get("task_title") or payload.get("title") or "").strip()
                if not task_title and ag is not None:
                    task_title = ag.task_title
                if not task_title:
                    task_title = str(known.get("title") or "").strip()
                task_title = task_title or task_id
                worker_role = str(payload.get("worker_role") or "").strip()
                if not worker_role and ag is not None and "·" in ag.label:
                    worker_role = ag.label.split("·", 1)[0].strip()
                if not worker_role:
                    worker_role = str(known.get("worker_role") or "").strip()
                worker_role = worker_role or "worker"

                if outcome == "done":
                    content = (
                        f"✅ `{task_id}` ({worker_role}) — {task_title}: "
                        f"completada en intento {attempt if attempt is not None else 0}"
                    )
                    if summary:
                        content += f" · {summary}"
                elif outcome == "failed":
                    content = (
                        f"❌ `{task_id}` ({worker_role}) — {task_title}: "
                        f"falló tras {attempt if attempt is not None else 0} intento(s)"
                    )
                    if summary:
                        content += f" · {summary}"
                elif outcome == "escalated":
                    content = f"⏫ `{task_id}`: escalada al escalador"
                elif outcome == "started":
                    content = f"▶️ `{task_id}` ({worker_role}) — {task_title}: empezando"
                else:
                    content = str(payload.get("content", ""))

                self._cache_task_update(
                    run_id=run_id,
                    task_id=task_id,
                    title=task_title,
                    worker_role=worker_role,
                    outcome=outcome,
                    attempt=attempt,
                    summary=summary,
                    sha=sha,
                    files_changed=files_changed,
                )
                self._append_message(
                    channel="team",
                    sender_id=sender_id,
                    sender_label=ag.label if ag else str(payload.get("sender_label", "Sistema")),
                    sender_role=ag.role if ag else str(payload.get("sender_role", "system")),
                    content=content,
                    reasoning=str(payload.get("reasoning", "")),
                    tools=payload.get("tools"),
                    usage=payload.get("usage"),
                    meta={
                        "kind": "task_update",
                        "run_id": run_id,
                        "task_id": task_id,
                        "outcome": outcome,
                        "attempt": attempt,
                        "sha": sha,
                        "summary": summary,
                        "files_changed": files_changed,
                    },
                )
                return
            self._append_message(
                channel="team",
                sender_id=sender_id,
                sender_label=ag.label if ag else str(payload.get("sender_label", "Sistema")),
                sender_role=ag.role if ag else str(payload.get("sender_role", "system")),
                content=str(payload.get("content", "")),
                reasoning=str(payload.get("reasoning", "")),
                tools=payload.get("tools"),
                usage=payload.get("usage"),
                meta={
                    "kind": "team_note",
                    "run_id": str(payload.get("run_id") or self.active_run_id or ""),
                },
            )
            return

        if event_type in (
            "run_auto_merged",
            "run_auto_merge_failed",
            "run_auto_pushed",
            "run_auto_push_failed",
        ):
            out_payload = dict(payload)
            if event_type == "run_auto_merged":
                out_payload["reload_recommended"] = True
            self.bus.emit(event_type, out_payload)

            run_id = str(payload.get("run_id", self.active_run_id)).strip()
            integration_branch = str(payload.get("integration_branch", "")).strip()
            if (
                not integration_branch
                and self.active_run is not None
                and getattr(self.active_run, "run_id", "") == run_id
            ):
                integration_branch = str(
                    getattr(self.active_run, "integration_branch", "") or ""
                ).strip()
            if not integration_branch and run_id:
                try:
                    integration_branch = self.store.load_state(run_id).integration_branch
                except FileNotFoundError:
                    integration_branch = ""

            target_branch = str(payload.get("target_branch", "")).strip()
            sha = str(payload.get("commit_sha", "")).strip()
            short_sha = sha[:8] if sha else ""
            remote = str(payload.get("remote", "origin")).strip() or "origin"
            branch = str(payload.get("branch", "")).strip()
            error = str(payload.get("error", "")).strip() or "motivo desconocido"

            if event_type == "run_auto_merged":
                where = f"`{target_branch}`" if target_branch else "la rama actual"
                suffix = f" ({short_sha})" if short_sha else ""
                note = f"✅ Cambios fusionados automáticamente en {where}{suffix}."
            elif event_type == "run_auto_merge_failed":
                where = f"`{target_branch}`" if target_branch else "la rama actual"
                integration = f"`{integration_branch}`" if integration_branch else "la rama de integración"
                note = (
                    f"⚠️ No se pudo fusionar automáticamente {integration} en {where}: {error}. "
                    f"La rama de integración queda disponible para fusionarla manualmente."
                )
            elif event_type == "run_auto_pushed":
                pushed_branch = branch or target_branch or "actual"
                note = (
                    f"🚀 Rama `{pushed_branch}` publicada en `{remote}` "
                    f"(`{remote}/{pushed_branch}`)."
                )
            else:
                pushed_branch = branch or target_branch or "la rama actual"
                integration = f"`{integration_branch}`" if integration_branch else "la rama de integración"
                note = (
                    f"⚠️ No se pudo publicar `{pushed_branch}` en `{remote}`: {error}. "
                    f"Los cambios siguen en {integration}; puedes fusionarlos o publicarlos manualmente."
                )

            with self._lock:
                notes = self._delivery_notes_by_run.setdefault(run_id, [])
                if note not in notes:
                    notes.append(note)
            self._append_message(
                channel="team",
                sender_id="system",
                sender_label="Sistema",
                sender_role="system",
                content=note,
                meta={"kind": "run_status", "run_id": run_id, "event": event_type},
            )
            return

        if event_type == "run_finished":
            self.active_run_id = str(payload.get("run_id", self.active_run_id))
            run_id = self.active_run_id
            finished_run = None
            try:
                finished_run = self.store.load_state(self.active_run_id)
                self.active_run = finished_run
            except FileNotFoundError:
                pass
            status_val = str(payload.get("status", "")) or "failed"
            with self._lock:
                self._duration_stats = None  # force fresh historical median on next run
                if self._live_run_meta is not None:
                    self._live_run_meta["status"] = status_val or "completed"
                    self._live_run_meta["phase"] = status_val or "completed"
                plan_info = dict(self._plans_by_run.get(run_id) or {})
                cached_tasks = {
                    tid: dict(info)
                    for tid, info in self._task_updates_by_run.get(run_id, {}).items()
                }
                delivery_notes = list(self._delivery_notes_by_run.get(run_id, []))

            branch = str(payload.get("integration_branch") or "").strip()
            if not branch and self.active_run is not None:
                branch = str(self.active_run.integration_branch or "").strip()
            branch = branch or "-"

            plan_summary = str(plan_info.get("plan_summary") or "").strip()
            if not plan_summary:
                plan_summary = str((self._live_run_meta or {}).get("goal") or "").strip()
            if not plan_summary:
                plan_summary = "Objetivo completado" if status_val == "completed" else "La ejecución no pudo completarse"

            if self.active_run is not None:
                for tid, ts in self.active_run.tasks.items():
                    info = cached_tasks.setdefault(tid, {"id": tid})
                    info.setdefault("title", ts.spec.title or tid)
                    if not info.get("worker_role"):
                        info["worker_role"] = ts.spec.worker_role
                    if ts.status == "completed":
                        info["outcome"] = "done"
                    elif ts.status in ("failed", "cancelled", "blocked"):
                        info["outcome"] = ts.status
                    if ts.commit_sha and not info.get("sha"):
                        info["sha"] = ts.commit_sha
                    if ts.last_error and not info.get("summary"):
                        info["summary"] = ts.last_error

            task_lines: list[str] = []
            files_changed: list[str] = []
            saw_failure = False
            for tid, info in cached_tasks.items():
                outcome = str(info.get("outcome") or "").strip().lower()
                done = outcome in ("done", "completed")
                if outcome in ("failed", "cancelled", "blocked"):
                    saw_failure = True
                marker = "✅" if done else "❌"
                title = str(info.get("title") or tid).strip() or tid
                task_lines.append(f"- {marker} `{tid}` — {title}")
                for path in info.get("files_changed") or []:
                    path_text = str(path).strip()
                    if path_text and path_text not in files_changed:
                        files_changed.append(path_text)
            if not task_lines:
                task_lines.append("- Sin tareas registradas.")

            if files_changed:
                shown = ", ".join(f"`{path}`" for path in files_changed[:12])
                if len(files_changed) > 12:
                    shown += f" y {len(files_changed) - 12} más"
                files_line = shown
            else:
                files_line = f"ver rama `{branch}`"

            verification_ok = status_val == "completed" and not saw_failure
            verification_line = "superada" if verification_ok else "fallida"
            error_text = str(payload.get("error") or "").strip()
            if not verification_ok and error_text:
                verification_line += f" · {error_text[:240]}"

            final_review = payload.get("final_review")
            if not isinstance(final_review, dict) and self.active_run is not None:
                final_review = self.active_run.final_review
            review_line = ""
            if isinstance(final_review, dict):
                review_ok = bool(final_review.get("approved"))
                review_summary = str(final_review.get("summary") or "").strip()
                review_line = f"**Revisión final:** {'aprobada' if review_ok else 'requiere cambios'}"
                if review_summary:
                    review_line += f" — {review_summary}"

            # Auto-apply the integration branch when the run is safe to deliver.
            # ``self.config`` is the TeamConfig the hub already holds; tolerate a
            # nested ``team`` section and a missing ``auto_apply`` attribute.
            auto_apply_enabled = True
            for config_section in (getattr(self.config, "team", None), self.config):
                if config_section is not None and hasattr(config_section, "auto_apply"):
                    auto_apply_enabled = bool(
                        getattr(config_section, "auto_apply", True)
                    )
                    break

            run_matches = (
                self.active_run is not None
                and getattr(self.active_run, "run_id", "") == run_id
            )
            already_merged = bool(str(payload.get("merged_to_branch") or "").strip())
            if not already_merged and run_matches:
                already_merged = bool(
                    str(getattr(self.active_run, "merged_to_branch", "") or "").strip()
                )
            if not already_merged:
                already_merged = any(
                    "fusionados automáticamente" in note for note in delivery_notes
                )
            review_rejected = (
                isinstance(final_review, dict)
                and final_review.get("approved") is False
            )
            base_branch_raw = str(payload.get("base_branch") or "").strip()
            if not base_branch_raw and run_matches:
                base_branch_raw = str(
                    getattr(self.active_run, "base_branch", "") or ""
                ).strip()
            base_branch = base_branch_raw or None

            apply_attempted = False
            apply_meta: dict[str, Any] | None = None
            apply_next_step = ""
            if (
                status_val == "completed"
                and verification_ok
                and not review_rejected
                and auto_apply_enabled
                and not already_merged
                and not self.dry_run
                and not payload.get("dry_run")
                and branch not in ("", "-")
            ):
                apply_attempted = True
                try:
                    apply_fn = getattr(git_ops, "apply_integration_branch", None)
                    if apply_fn is None:
                        raise AttributeError(
                            "agent_team.git_ops.apply_integration_branch no está disponible"
                        )
                    with self._git_op_lock:
                        apply_result = apply_fn(
                            self.repo_root,
                            branch,
                            base_branch=base_branch,
                        )
                    if isinstance(apply_result, dict):
                        result_ok = bool(apply_result.get("ok"))
                        result_method = str(apply_result.get("method") or "")
                        result_message = str(apply_result.get("message") or "").strip()
                        result_target = str(apply_result.get("target_branch") or "")
                        result_files = [
                            str(path) for path in (apply_result.get("files") or [])
                        ]
                    else:
                        result_ok = bool(getattr(apply_result, "ok", False))
                        result_method = str(getattr(apply_result, "method", "") or "")
                        result_message = str(
                            getattr(apply_result, "message", "") or ""
                        ).strip()
                        result_target = str(
                            getattr(apply_result, "target_branch", "") or ""
                        )
                        result_files = [
                            str(path)
                            for path in (getattr(apply_result, "files", []) or [])
                        ]
                    apply_meta = {
                        "ok": result_ok,
                        "method": result_method,
                        "target_branch": result_target,
                        "files": result_files,
                    }
                    if result_ok:
                        apply_next_step = (
                            f"✅ {result_message}" if result_message else "✅ Cambios aplicados."
                        )
                        normalized_files = [
                            path.replace("\\", "/").removeprefix("./")
                            for path in result_files
                        ]
                        if any(
                            path == "src/agent_team"
                            or path.startswith("src/agent_team/")
                            or "/src/agent_team/" in path
                            for path in normalized_files
                        ):
                            apply_next_step += (
                                " Reinicia `agent-team ui` para usar la nueva versión."
                            )
                    else:
                        detail = result_message or "motivo desconocido"
                        apply_next_step = (
                            f"⚠️ No apliqué los cambios automáticamente: {detail}. "
                            f"Para aplicarlos: `git merge {branch}`"
                        )
                except Exception as exc:
                    detail = str(exc).strip() or exc.__class__.__name__
                    apply_meta = {
                        "ok": False,
                        "method": "error",
                        "target_branch": "",
                        "files": [],
                    }
                    apply_next_step = (
                        f"⚠️ No apliqué los cambios automáticamente: {detail}. "
                        f"Para aplicarlos: `git merge {branch}`"
                    )

            headline = (
                f"🏁 **Terminado** — {plan_summary}"
                if status_val == "completed"
                else f"⚠️ **Terminado con problemas** ({status_val})"
            )
            lines = [headline, "", "**Tareas:**", *task_lines, "", f"**Archivos cambiados:** {files_line}"]
            lines.append(f"**Verificación:** {verification_line}")
            if review_line:
                lines.append(review_line)
            if status_val == "completed":
                lines.append(f"Cambios listos en `{branch}`.")
            else:
                lines.append(
                    f"El trabajo en worktrees terminó con estado **`{status_val}`** (`{branch}`)."
                )
            tok_summary = _format_token_breakdown(payload.get("token_usage"))
            lines.append(f"Tokens — {tok_summary or 'sin datos'}")
            if apply_attempted and apply_next_step:
                next_step = apply_next_step
            elif status_val == "completed":
                pr_url = str(getattr(self.active_run, "pr_url", "") or "").strip() if self.active_run else ""
                if pr_url:
                    next_step = f"Revisa y fusiona el PR: {pr_url}"
                elif delivery_notes:
                    next_step = " ".join(delivery_notes)
                else:
                    next_step = (
                        f"Fusiona la rama `{branch}` en tu rama actual o abre un PR desde ella."
                    )
            else:
                next_step = " ".join(delivery_notes)
                retry = f"Revisa el error y reintenta con `agent-team resume {run_id}`."
                next_step = f"{next_step} {retry}".strip() if next_step else retry
            lines.extend(["", f"**Siguiente paso:** {next_step}"])

            summary_meta: dict[str, Any] = {
                "kind": "run_summary",
                "run_id": run_id,
                "status": status_val,
                "plan_summary": plan_summary,
                "review_mode": str(payload.get("review_mode") or plan_info.get("review_mode") or ""),
                "tasks": [
                    {
                        "id": tid,
                        "title": str(info.get("title") or tid),
                        "outcome": str(info.get("outcome") or ""),
                        "attempt": info.get("attempt"),
                        "sha": str(info.get("sha") or ""),
                        "summary": str(info.get("summary") or ""),
                        "files_changed": list(info.get("files_changed") or []),
                    }
                    for tid, info in cached_tasks.items()
                ],
                "files_changed": files_changed,
                "verification": verification_ok,
                "final_review": final_review if isinstance(final_review, dict) else None,
                "delivery": delivery_notes,
            }
            if apply_meta is not None:
                summary_meta["apply"] = apply_meta
            if finished_run is not None:
                summary_meta["run_summary"] = self._finished_run_card(finished_run)
            self._append_message(
                channel="team",
                sender_id="system",
                sender_label="Sistema",
                sender_role="system",
                content="\n".join(lines),
                meta=summary_meta,
            )
            self.bus.emit("run_status", payload)
            self._emit_run_progress(force=True)

    def start_run(
        self,
        goal: str,
        *,
        preset: str | None = None,
        dry_run: bool = False,
        async_exec: bool = True,
        preplanned_tasks: tuple[str, list[TaskSpec]] | None = None,
        review_mode_override: str | None = None,
        lead_usage: dict[str, Any] | None = None,
        auto_merge: bool | None = None,
        auto_push: bool | None = None,
        parent_cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Launch a full orchestrated run wired into the live EventBus and UI."""
        self._require_team_config()
        goal = goal.strip()
        if not goal:
            raise ValueError("El objetivo no puede estar vacío.")
        with self._lock:
            if self._run_in_progress:
                raise RuntimeError("Ya hay trabajo en curso en worktrees. Espera a que termine.")
            if parent_cancel_event is not None and parent_cancel_event.is_set():
                return {"started": False, "cancelled": True}
            self._run_in_progress = True
            cancel_ev = parent_cancel_event or self._begin_cancellable()
            self._running_cancel_event = cancel_ev
            self._running_cancel_id = None

        from agent_team.presets import Orchestrator  # local import avoids circular dependency

        run_is_dry = dry_run or self.dry_run
        cfg = build_mock_config(preset=preset or self.config.preset) if run_is_dry else self.config
        if run_is_dry:
            # A dry run must never apply its integration branch to the user's active branch.
            cfg.auto_merge_target = False

        def _on_event(event_type: str, event_payload: dict[str, Any]) -> None:
            if run_is_dry and event_type == "run_finished":
                event_payload = {**event_payload, "dry_run": True}
            self.handle_orchestrator_event(event_type, event_payload)

        orch = Orchestrator(
            repo_root=self.repo_root,
            config=cfg,
            log=lambda _msg: None,
            on_event=_on_event,
            cancel_event=cancel_ev,
        )

        def _exec() -> RunState:
            try:
                state = orch.run(
                    goal,
                    preset_override=preset,
                    preplanned_tasks=preplanned_tasks,
                    review_mode_override=review_mode_override,
                    lead_usage=lead_usage,
                    auto_merge=auto_merge,
                    auto_push=auto_push,
                )
                with self._lock:
                    self.active_run_id = state.run_id
                    self.active_run = state
                self._save_persisted_chat()
                return state
            finally:
                with self._lock:
                    self._running_cancel_event = None
                    self._running_cancel_id = None
                    self._run_in_progress = False
                    if parent_cancel_event is None:
                        self._end_cancellable(cancel_ev)
                self._maybe_drain_team_queue()

        if async_exec:
            self._pool.submit(_exec)
            return {"started": True, "goal": goal, "preset": preset or cfg.preset}

        state = _exec()
        return {"started": True, "run_id": state.run_id, "status": state.status}

    def resume_run(
        self,
        run_id: str,
        *,
        async_exec: bool = True,
        require_failed: bool = False,
        auto_merge: bool | None = None,
        auto_push: bool | None = None,
    ) -> dict[str, Any]:
        """Resume a previously failed, interrupted, or cancelled run from its last checkpoint."""
        self._require_team_config()
        target_id = self._validate_run_id(run_id)
        with self._lock:
            existing = self.store.load_state(target_id)
            if require_failed and existing.status != "failed":
                raise ValueError("Solo se puede reintentar una ejecución que haya fallado.")
            if self._run_in_progress:
                raise RuntimeError("Ya hay trabajo en curso en worktrees. Espera a que termine.")
            self._run_in_progress = True
            cancel_ev = self._begin_cancellable()
            self._running_cancel_event = cancel_ev
            self._running_cancel_id = target_id

        from agent_team.presets import Orchestrator  # local import avoids circular dependency

        cfg = build_mock_config(preset=existing.preset) if self.dry_run else self.config
        if self.dry_run:
            cfg.auto_merge_target = False
        orch = Orchestrator(
            repo_root=self.repo_root,
            config=cfg,
            log=lambda _msg: None,
            on_event=self.handle_orchestrator_event,
            cancel_event=cancel_ev,
        )

        def _exec() -> RunState:
            try:
                self.bus.emit(
                    "run_status",
                    {"run_id": target_id, "status": "running", "action": "resume"},
                )
                state = orch.resume(
                    target_id,
                    auto_merge=auto_merge,
                    auto_push=auto_push,
                )
                with self._lock:
                    self.active_run_id = state.run_id
                    self.active_run = state
                self._save_persisted_chat()
                return state
            finally:
                with self._lock:
                    self._running_cancel_event = None
                    self._running_cancel_id = None
                    self._run_in_progress = False
                    self._end_cancellable(cancel_ev)
                self._maybe_drain_team_queue()

        if async_exec:
            self._pool.submit(_exec)
            return {"ok": True, "resumed": True, "run_id": target_id}

        state = _exec()
        return {"ok": True, "resumed": True, "run_id": state.run_id, "status": state.status}

    def _clear_task_agents(self) -> None:
        """Drop sidebar task agents belonging to the previously selected run."""
        for agent_id in [aid for aid, ag in self.agents.items() if ag.role == "task"]:
            self.agents.pop(agent_id, None)
            self._agent_locks.pop(agent_id, None)

    def select_run(self, run_id: str) -> RunState | None:
        """Load a recorded run into the sidebar roster, or clear it when `run_id` is empty."""
        run_id = run_id.strip()
        if not run_id:
            with self._lock:
                self._clear_task_agents()
                self.active_run_id = ""
                self.active_run = None
                self._live_run_meta = None
            self.bus.emit("run_status", {"run_id": "", "status": "idle"})
            return None

        state = self.store.load_state(run_id)
        with self._lock:
            self._clear_task_agents()
            self.active_run_id = state.run_id
            self.active_run = state
            self._live_run_meta = {
                "run_id": state.run_id,
                "goal": state.goal,
                "preset": state.preset,
                "base_sha": state.base_sha,
                "review_mode": state.review_mode,
                "max_parallel": self.config.max_parallel,
                "status": state.status,
                "phase": state.status,
                "started_at": state.created_at,
                "task_order": list(state.tasks.keys()),
            }
            for tid, ts in state.tasks.items():
                aid = f"task:{tid}"
                last_agent = ts.attempts[-1].agent_name if ts.attempts else self.config.roles.get("worker")
                wrole = ts.spec.worker_role.strip()
                label = f"{wrole} · {tid}" if wrole else f"worker · {tid}"
                attempts_list = [a.to_dict() for a in ts.attempts]
                total_dur = round(sum(float(a.duration_seconds or 0.0) for a in ts.attempts), 3)
                started_at = ts.attempts[0].started_at if ts.attempts else ""
                finished_at = ts.attempts[-1].finished_at if ts.attempts else ""
                file_stats = (
                    collect_worktree_file_stats(ts.worktree_path, base_ref=state.base_sha or "HEAD")
                    if ts.worktree_path and Path(ts.worktree_path).is_dir()
                    else {}
                )
                stats_brief = format_file_stats_brief(file_stats)
                detail = (
                    ts.last_error[:120]
                    if ts.last_error
                    else (stats_brief if (ts.status == "completed" and stats_brief) else ts.status)
                )
                self.register_or_update_agent(
                    aid,
                    label=label,
                    role="task",
                    spec_name=last_agent,
                    branch=ts.branch,
                    worktree=ts.worktree_path,
                    context_brief=ts.spec.description,
                    scope_files=ts.spec.scope_files,
                    task_title=ts.spec.title,
                    depends_on=ts.spec.depends_on,
                    acceptance_criteria=ts.spec.acceptance_criteria,
                    effort=ts.spec.effort,
                    base_ref=state.base_sha,
                    phase=ts.status,
                    attempt=len(ts.attempts),
                    max_attempts=self.config.max_attempts,
                    started_at=started_at,
                    finished_at=finished_at,
                    duration_seconds=total_dur,
                    file_stats=file_stats,
                    attempts=attempts_list,
                    status=ts.status,
                    status_detail=detail,
                )
        self.bus.emit("run_status", {"run_id": state.run_id, "status": state.status})
        return state

    def get_agent_diff(self, agent_id: str) -> str:
        """Return live git diff (uncommitted + branch commits vs base_sha) for an agent."""
        ag = self.agents.get(agent_id)
        if ag is None:
            raise KeyError(f"Agente desconocido: {agent_id}")
        wt = Path(ag.worktree) if ag.worktree else self.repo_root
        if not wt.is_dir():
            if self.active_run and ag.branch:
                return git_ops.run_git(
                    self.repo_root,
                    ["diff", f"{self.active_run.base_sha}..{ag.branch}"],
                    check=False,
                ).stdout
            return ""

        uncommitted = git_ops.get_worktree_diff(wt, base_ref="HEAD")
        committed = ""
        if self.active_run and self.active_run.base_sha and ag.role == "task":
            committed = git_ops.run_git(
                wt, ["diff", f"{self.active_run.base_sha}..HEAD"], check=False
            ).stdout
        parts = [p for p in (committed.strip(), uncommitted.strip()) if p]
        return "\n\n".join(parts)

    # ------------------------------------------------------------- run actions

    @staticmethod
    def _validate_run_id(run_id: str) -> str:
        return validate_run_id(run_id)

    def get_run(self, run_id: str) -> RunState:
        """Load a recorded run, rejecting path-like or empty identifiers."""
        return self.store.load_state(self._validate_run_id(run_id))

    def _ensure_run_idle(self, run_id: str) -> None:
        if self._run_in_progress:
            raise RuntimeError(
                "Hay una ejecución en curso. Espera a que termine antes de modificar el repositorio."
            )

    @staticmethod
    def _run_worktrees_count(state: RunState) -> int:
        count = 0
        for ts in state.tasks.values():
            if ts.worktree_path and Path(ts.worktree_path).is_dir():
                count += 1
        if state.integration_worktree and Path(state.integration_worktree).is_dir():
            count += 1
        return count

    def _finished_run_card(self, state: RunState) -> dict[str, Any]:
        branch = state.integration_branch
        files = []
        has_diff = bool(branch and git_ops.branch_exists(self.repo_root, branch))
        if has_diff:
            result = git_ops.run_git(
                self.repo_root, ["diff", "--name-only", "-z", f"{state.base_sha}..{branch}"], check=False
            )
            if result.returncode == 0:
                files = [path for path in result.stdout.split("\x00") if path]
            else:
                has_diff = False
        return {
            "run_id": state.run_id,
            "goal": state.goal,
            "status": state.status,
            "integration_branch": branch,
            "has_diff": has_diff,
            "files": files[:6],
            "file_count": len(files),
            "tasks_done": sum(task.status == "completed" for task in state.tasks.values()),
            "tasks_total": len(state.tasks),
            "verification": state.integration_verification,
            "checks_configured": bool(
                self.config.verify_cmds or any(task.spec.verify_cmds for task in state.tasks.values())
            ),
            "merged_to_branch": state.merged_to_branch,
            "error": state.error.splitlines()[0][:240] if state.error else "",
        }

    def _run_summary(self, state: RunState, branches: set[str]) -> dict[str, Any]:
        return {
            "run_id": state.run_id,
            "preset": state.preset,
            "status": state.status,
            "goal": state.goal,
            "created_at": state.created_at,
            "base_sha": state.base_sha,
            "integration_branch": state.integration_branch,
            "integration_exists": state.integration_branch in branches,
            "worktrees_count": self._run_worktrees_count(state),
            "merged_to_branch": state.merged_to_branch,
            "pr_url": state.pr_url,
            "tasks_done": sum(1 for t in state.tasks.values() if t.status == "completed"),
            "tasks_total": len(state.tasks),
        }

    def run_integrated_diff(self, run_id: str) -> dict[str, Any]:
        """Return the complete diff produced by a run's integration branch."""
        state = self.get_run(run_id)
        payload = git_ops.branch_diff(self.repo_root, state.base_sha, state.integration_branch)
        payload.update(
            {
                "run_id": state.run_id,
                "base_sha": state.base_sha,
                "integration_branch": state.integration_branch,
                "status": state.status,
            }
        )
        return payload

    def merge_run(self, run_id: str, *, squash: bool = False) -> dict[str, Any]:
        """Merge a finished run's integration branch into the current branch."""
        with self._git_op_lock:
            state = self.get_run(run_id)
            self._ensure_run_idle(state.run_id)
            message = f"Merge agent-team run {state.run_id}: {state.goal[:72]}"
            commit = git_ops.merge_branch(
                self.repo_root,
                state.integration_branch,
                squash=squash,
                message=message,
                allow_untracked=False,
            )
            status = git_ops.git_status(self.repo_root)
            state.merged_to_branch = status["branch"]
            state.merge_commit_sha = commit
            self.store.save_state(state)
            with self._lock:
                if self.active_run_id == state.run_id:
                    self.active_run = state
            self.bus.emit(
                "run_status",
                {"run_id": state.run_id, "status": state.status, "action": "merged"},
            )
            self.bus.emit(
                "run_auto_merged",
                {
                    "run_id": state.run_id,
                    "target_branch": status["branch"],
                    "commit_sha": commit,
                    "reload_recommended": True,
                },
            )
            return {
                "ok": True,
                "run_id": state.run_id,
                "integration_branch": state.integration_branch,
                "branch": status["branch"],
                "commit": commit,
                "squash": squash,
            }

    def _run_pr_body(self, state: RunState) -> str:
        lines = [
            f"## agent-team run `{state.run_id}`",
            "",
            f"**Objetivo:** {state.goal}",
            "",
            f"- Base: `{state.base_sha[:10]}`",
            f"- Rama de integración: `{state.integration_branch}`",
            f"- Preset: `{state.preset}`",
            "",
            "### Tareas",
        ]
        for tid, ts in state.tasks.items():
            lines.append(f"- `{tid}` — {ts.status}")
        return "\n".join(lines)

    def open_run_pr(self, run_id: str, *, draft: bool = True) -> dict[str, Any]:
        """Push a run's integration branch and open a GitHub PR via `gh`."""
        state = self.get_run(run_id)
        self._ensure_run_idle(state.run_id)
        title = f"[agent-team] {state.goal[:72]}"
        url = git_ops.create_github_pr(
            self.repo_root,
            state.integration_branch,
            title,
            self._run_pr_body(state),
            draft=draft,
        )
        state.pr_url = url
        self.store.save_state(state)
        self.bus.emit(
            "run_status",
            {"run_id": state.run_id, "status": state.status, "action": "pr"},
        )
        return {"ok": True, "run_id": state.run_id, "pr_url": url, "draft": draft}

    def cleanup_run(self, run_id: str, *, delete_branches: bool = False) -> dict[str, Any]:
        """Remove a run's worktrees (and optionally branches), keeping its run.json."""
        with self._git_op_lock:
            state = self.get_run(run_id)
            self._ensure_run_idle(state.run_id)

            removed = 0
            deleted: list[str] = []
            for ts in state.tasks.values():
                if ts.worktree_path and Path(ts.worktree_path).exists():
                    git_ops.remove_worktree(self.repo_root, Path(ts.worktree_path))
                    removed += 1
                if delete_branches and ts.branch and git_ops.branch_exists(self.repo_root, ts.branch):
                    git_ops.delete_branch(self.repo_root, ts.branch)
                    deleted.append(ts.branch)

            if state.integration_worktree and Path(state.integration_worktree).exists():
                git_ops.remove_worktree(self.repo_root, Path(state.integration_worktree))
                removed += 1
            if (
                delete_branches
                and state.integration_branch
                and git_ops.branch_exists(self.repo_root, state.integration_branch)
            ):
                git_ops.delete_branch(self.repo_root, state.integration_branch)
                deleted.append(state.integration_branch)

            git_ops.run_git(self.repo_root, ["worktree", "prune"], check=False)
            run_wt_dir = (self.repo_root / self.config.worktree_root / state.run_id).resolve()
            if run_wt_dir.is_dir():
                try:
                    run_wt_dir.rmdir()
                except OSError:
                    pass

            branches = git_ops.list_local_branches(self.repo_root)
            if delete_branches:
                with self._lock:
                    if self.active_run_id == state.run_id:
                        self._clear_task_agents()
                        self.active_run_id = ""
                        self.active_run = None
                        self._live_run_meta = None
            self.bus.emit(
                "run_status",
                {"run_id": state.run_id, "status": state.status, "action": "cleaned"},
            )
            return {
                "ok": True,
                "run_id": state.run_id,
                "removed_worktrees": removed,
                "deleted_branches": deleted,
                "integration_exists": state.integration_branch in branches,
                "worktrees_count": self._run_worktrees_count(state),
            }

    # ---------------------------------------------------------- models & config

    @staticmethod
    def list_available_providers() -> list[dict[str, Any]]:
        """List selectable CLI, HTTP, and mock providers with live local availability."""
        return team_config_ops.list_available_providers()

    @staticmethod
    def _serialize_tier_spec(spec: AgentSpec | None, agent_name: str = "") -> dict[str, Any]:
        return team_config_ops.serialize_tier_spec(spec, agent_name)

    def _copy_team_names(self, target: TeamConfig, *sources: TeamConfig) -> None:
        """Carry display-name attributes onto a rebuilt config when available."""
        for attr in ("team_name", "lead_name", "escalator_name", "agent_names"):
            for source in sources:
                if hasattr(source, attr):
                    value = getattr(source, attr)
                    if attr == "agent_names":
                        value = dict(value or {})
                    setattr(target, attr, value)
                    break

    def get_team_names(self) -> dict[str, Any]:
        """Return the configurable display names for the team, lead, and escalator."""
        with self._lock:
            names: dict[str, Any] = {
                "team": str(
                    getattr(self.config, "team_name", "") or DEFAULT_TEAM_NAME
                ),
                "lead": str(
                    getattr(self.config, "lead_name", "") or DEFAULT_LEAD_NAME
                ),
                "escalator": str(
                    getattr(self.config, "escalator_name", "") or DEFAULT_ESCALATOR_NAME
                ),
            }
            agent_names = {
                str(agent_id).strip(): str(name).strip()
                for agent_id, name in (getattr(self.config, "agent_names", {}) or {}).items()
                if str(agent_id).strip() and str(name).strip()
            }
            if agent_names:
                names["agents"] = agent_names
            return names

    def get_models_config_view(self) -> dict[str, Any]:
        """Return active 3-tier model configuration, policies, save targets, and providers."""
        with self._lock:
            view = team_config_ops.build_models_config_view(
                cfg=self.config,
                repo_root=self.repo_root,
                config_path=self.config_path,
                dry_run=self.dry_run,
            )
            view["team_names"] = self.get_team_names()
            return view

    def _build_tier_agent(
        self,
        raw: dict[str, Any],
        *,
        suffix: str,
        existing_names: set[str],
    ) -> AgentSpec:
        return team_config_ops.build_tier_agent(
            raw,
            account_store=self.account_store,
            suffix=suffix,
            existing_names=existing_names,
        )

    def sync_shared_team_config(self, source_cfg: TeamConfig, *, config_path: Path | None = None) -> None:
        """Apply shared global team model/policy settings to this hub while preserving chats."""
        with self._lock:
            if self._run_in_progress:
                return
            previous_cfg = self.config
            self.config = TeamConfig(
                preset=source_cfg.preset,
                base_ref=self.config.base_ref,
                max_parallel=source_cfg.max_parallel,
                max_attempts=source_cfg.max_attempts,
                escalate_after=source_cfg.escalate_after,
                review_enabled=source_cfg.review_enabled,
                review_mode=source_cfg.review_mode,
                scout_enabled=source_cfg.scout_enabled,
                auto_merge_integration=self.config.auto_merge_integration,
                auto_merge_target=source_cfg.auto_merge_target,
                auto_push=source_cfg.auto_push,
                push_remote=source_cfg.push_remote,
                auto_merge_squash=source_cfg.auto_merge_squash,
                enforce_scope=source_cfg.enforce_scope,
                cleanup_worktrees=self.config.cleanup_worktrees,
                fail_fast=self.config.fail_fast,
                verify_cmds=list(self.config.verify_cmds),
                verify_timeout_seconds=self.config.verify_timeout_seconds,
                worktree_root=self.config.worktree_root,
                runs_root=self.config.runs_root,
                roles_dir=self.config.roles_dir,
                roles=dict(source_cfg.roles),
                tournament_candidates=list(source_cfg.tournament_candidates),
                agents={
                    name: AgentSpec.from_dict(spec.to_dict())
                    for name, spec in source_cfg.agents.items()
                },
                opencode_relay=dict(source_cfg.opencode_relay),
            )
            self._copy_team_names(self.config, source_cfg, previous_cfg)
            if config_path is not None:
                self.config_path = config_path
                self.config_required = False
            self.dry_run = all(ag.adapter == "mock" for ag in self.config.agents.values())
            self._refresh_fixed_roster_preserving_chats()

    def _refresh_fixed_roster_preserving_chats(self) -> None:
        """Rebuild fixed roster entries after a live config change without wiping chat history."""
        old_agents = dict(self.agents)
        task_agents = {aid: ag for aid, ag in old_agents.items() if ag.role == "task"}
        self.agents = {}
        self._init_base_roster()
        for aid, new_ag in self.agents.items():
            prev = old_agents.get(aid)
            if prev is None:
                continue
            new_ag.direct_messages = list(prev.direct_messages)
            new_ag.reasoning_log = list(prev.reasoning_log)
            new_ag.tool_log = list(prev.tool_log)
            same_model = (
                prev.adapter == new_ag.adapter
                and prev.preset == new_ag.preset
                and prev.account_id == new_ag.account_id
                and prev.model == new_ag.model
                and prev.reasoning_effort == new_ag.reasoning_effort
            )
            if same_model:
                new_ag.session_id = prev.session_id
                new_ag.http_history = list(prev.http_history)
                new_ag.usage = dict(prev.usage)
        self.agents.update(task_agents)

    def update_models_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Apply updated 3-tier models/policies live and optionally save `team.toml`."""
        with self._lock:
            if self._run_in_progress:
                raise RuntimeError("Hay worktrees en curso. Espera a que terminen antes de cambiar los modelos.")

            lead_raw = payload.get("lead")
            if not isinstance(lead_raw, dict):
                raise ValueError("Falta la configuración del nivel 'lead'.")
            worker_raw = payload.get("worker") if isinstance(payload.get("worker"), dict) else {}
            reviewer_raw = payload.get("reviewer") if isinstance(payload.get("reviewer"), dict) else {}
            policies_raw = payload.get("policies") if isinstance(payload.get("policies"), dict) else {}

            new_agents: dict[str, AgentSpec] = {}
            lead_spec = self._build_tier_agent(lead_raw, suffix="lead", existing_names=set())
            if self.config_required and lead_spec.adapter == "mock":
                raise ValueError("Elige primero un modelo para el Líder.")
            new_agents[lead_spec.name] = lead_spec

            if bool(worker_raw.get("same_as_lead", False)):
                worker_name = lead_spec.name
            else:
                worker_spec = self._build_tier_agent(
                    worker_raw or lead_raw,
                    suffix="worker",
                    existing_names=set(new_agents.keys()),
                )
                new_agents[worker_spec.name] = worker_spec
                worker_name = worker_spec.name

            rev_mode = str(reviewer_raw.get("mode", "custom")).strip().lower()
            if rev_mode == "same_worker":
                reviewer_name = worker_name
            elif rev_mode == "same_lead":
                reviewer_name = lead_spec.name
            else:
                reviewer_spec = self._build_tier_agent(
                    reviewer_raw or worker_raw or lead_raw,
                    suffix="reviewer",
                    existing_names=set(new_agents.keys()),
                )
                new_agents[reviewer_spec.name] = reviewer_spec
                reviewer_name = reviewer_spec.name

            cur = self.config
            max_parallel = int(policies_raw.get("max_parallel", cur.max_parallel))
            escalate_after = int(policies_raw.get("escalate_after", cur.escalate_after))
            if "max_attempts" in policies_raw and policies_raw["max_attempts"] is not None:
                max_attempts = int(policies_raw["max_attempts"])
            else:
                max_attempts = min(20, max(cur.max_attempts, escalate_after + 2))
            review_enabled = bool(policies_raw.get("review_enabled", cur.review_enabled))
            review_mode = str(policies_raw.get("review_mode", cur.review_mode)).strip().lower()
            scout_enabled = bool(policies_raw.get("scout_enabled", cur.scout_enabled))
            auto_merge_target = _coerce_bool(
                policies_raw.get("auto_merge_target", payload.get("auto_merge_target")),
                cur.auto_merge_target,
            )
            auto_push = _coerce_bool(
                policies_raw.get("auto_push", payload.get("auto_push")),
                cur.auto_push,
            )
            auto_merge_squash = _coerce_bool(
                policies_raw.get("auto_merge_squash", payload.get("auto_merge_squash")),
                cur.auto_merge_squash,
            )
            enforce_scope = _coerce_bool(
                policies_raw.get("enforce_scope", payload.get("enforce_scope")),
                cur.enforce_scope,
            )
            push_remote_raw = policies_raw.get("push_remote")
            if push_remote_raw is None:
                push_remote_raw = payload.get("push_remote")
            push_remote = (
                str(push_remote_raw).strip() if push_remote_raw is not None else cur.push_remote
            ) or cur.push_remote

            if max_parallel < 1 or max_parallel > 32:
                raise ValueError("max_parallel debe estar entre 1 y 32.")
            if escalate_after < 0 or escalate_after > 20:
                raise ValueError("escalate_after debe estar entre 0 y 20.")
            if max_attempts < 1 or max_attempts > 20:
                raise ValueError("max_attempts debe estar entre 1 y 20.")
            if escalate_after > max_attempts:
                raise ValueError("escalate_after debe estar entre 0 y max_attempts.")
            if review_mode not in VALID_REVIEW_MODES:
                raise ValueError(f"review_mode inválido: {review_mode!r}.")

            if cur.opencode_relay:
                for spec in new_agents.values():
                    if spec.preset == "opencode" and not spec.opencode_relay:
                        spec.opencode_relay = dict(cur.opencode_relay)

            new_cfg = TeamConfig(
                preset=cur.preset,
                base_ref=cur.base_ref,
                max_parallel=max_parallel,
                max_attempts=max_attempts,
                escalate_after=escalate_after,
                review_enabled=review_enabled,
                review_mode=review_mode,
                scout_enabled=scout_enabled,
                auto_merge_integration=cur.auto_merge_integration,
                auto_merge_target=auto_merge_target,
                auto_push=auto_push,
                push_remote=push_remote,
                auto_merge_squash=auto_merge_squash,
                enforce_scope=enforce_scope,
                cleanup_worktrees=cur.cleanup_worktrees,
                fail_fast=cur.fail_fast,
                verify_cmds=list(cur.verify_cmds),
                verify_timeout_seconds=cur.verify_timeout_seconds,
                worktree_root=cur.worktree_root,
                runs_root=cur.runs_root,
                roles_dir=cur.roles_dir,
                roles={
                    "lead": lead_spec.name,
                    "spec": lead_spec.name,
                    "worker": worker_name,
                    "escalator": reviewer_name,
                    "reviewer": reviewer_name,
                    "judge": reviewer_name,
                },
                tournament_candidates=list(new_agents.keys()),
                agents=new_agents,
                opencode_relay=dict(cur.opencode_relay),
            )
            self._copy_team_names(new_cfg, cur)

            save_scope = str(payload.get("save_scope", "memory")).strip().lower()
            saved_path = ""
            if save_scope == "project":
                target = self.repo_root / ".agent-team" / "team.toml"
                if target.resolve() != target:
                    raise ValueError("No se puede guardar team.toml a través de un enlace simbólico.")
                save_config(new_cfg, target)
                self.config_path = target
                saved_path = str(target)
            elif save_scope == "global":
                target = global_config_path()
                save_config(new_cfg, target)
                self.config_path = target
                saved_path = str(target)
            elif save_scope != "memory":
                raise ValueError(f"save_scope inválido: {save_scope!r}")

            self.config = new_cfg
            if new_cfg.agent_for_role("lead").adapter != "mock":
                self.config_required = False
            self.dry_run = all(ag.adapter == "mock" for ag in new_cfg.agents.values())
            self._refresh_fixed_roster_preserving_chats()

        self.bus.emit(
            "config_updated",
            {"saved_path": saved_path, "save_scope": save_scope},
        )
        return {
            "ok": True,
            "saved_path": saved_path,
            "save_scope": save_scope,
            "config": self.get_models_config_view(),
            "state": self.snapshot(),
        }

    def update_member_config(self, member_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Update model/effort for a single fixed member, the worker template, or an active task."""
        member = (member_id or "").strip()
        if not member:
            raise ValueError("Identificador de integrante vacío.")

        if member in ("lead", "reviewer", "escalator", "worker_template", "worker"):
            view = self.get_models_config_view()
            tiers = view["tiers"]
            policies = dict(view["policies"])
            if isinstance(payload.get("policies"), dict):
                policies.update(payload["policies"])
            for pkey in (
                "max_parallel",
                "max_attempts",
                "escalate_after",
                "review_enabled",
                "review_mode",
                "scout_enabled",
                "auto_merge_target",
                "auto_push",
                "push_remote",
                "auto_merge_squash",
                "enforce_scope",
            ):
                if pkey in payload and payload[pkey] is not None:
                    policies[pkey] = payload[pkey]
            if "review_mode" in policies and "review_enabled" not in payload:
                policies["review_enabled"] = str(policies["review_mode"]).lower() != "none"

            lead_cfg = dict(tiers["lead"])
            worker_cfg = dict(tiers["worker"])
            reviewer_cfg = dict(tiers["reviewer"])

            if member == "lead":
                for k in ("adapter", "preset", "account_id", "model", "reasoning_effort", "api_base", "api_key_env", "api_style"):
                    if k in payload:
                        lead_cfg[k] = payload[k]
            elif member in ("worker_template", "worker"):
                has_explicit_model = any(
                    k in payload for k in ("adapter", "preset", "account_id", "model", "reasoning_effort")
                )
                if "same_as_lead" in payload:
                    worker_cfg["same_as_lead"] = bool(payload["same_as_lead"])
                elif has_explicit_model:
                    worker_cfg["same_as_lead"] = False
                for k in ("adapter", "preset", "account_id", "model", "reasoning_effort", "api_base", "api_key_env", "api_style"):
                    if k in payload:
                        worker_cfg[k] = payload[k]
            else:  # reviewer / escalator
                has_explicit_model = any(
                    k in payload for k in ("adapter", "preset", "account_id", "model", "reasoning_effort")
                )
                if "mode" in payload:
                    reviewer_cfg["mode"] = str(payload["mode"]).strip().lower()
                elif has_explicit_model:
                    reviewer_cfg["mode"] = "custom"
                for k in ("adapter", "preset", "account_id", "model", "reasoning_effort", "api_base", "api_key_env", "api_style"):
                    if k in payload:
                        reviewer_cfg[k] = payload[k]

            save_scope = str(payload.get("save_scope") or view["config_scope"] or "memory").strip().lower()
            res = self.update_models_config(
                {
                    "save_scope": save_scope,
                    "lead": lead_cfg,
                    "worker": worker_cfg,
                    "reviewer": reviewer_cfg,
                    "policies": policies,
                }
            )
            res["member_id"] = member
            return res

        # Individual dynamic worker override (in-memory for this task's 1-on-1 context)
        with self._lock:
            ag = self.agents.get(member)
            if ag is None:
                raise KeyError(f"Integrante desconocido: {member}")
            spec = self._build_tier_agent(
                payload,
                suffix=member.replace(":", "_"),
                existing_names=set(self.config.agents.keys()) - {ag.spec_name},
            )
            self.config.agents[spec.name] = spec
            changed = (
                ag.adapter != spec.adapter
                or ag.preset != (spec.preset or spec.adapter)
                or ag.account_id != (spec.account_id or default_account_id_for(spec.adapter, spec.preset))
                or ag.model != (spec.model or "(default CLI)")
                or ag.reasoning_effort != (spec.reasoning_effort or "")
            )
            ag.spec_name = spec.name
            ag.adapter = spec.adapter
            ag.preset = spec.preset or spec.adapter
            ag.account_id = spec.account_id or default_account_id_for(spec.adapter, spec.preset)
            ag.model = spec.model or "(default CLI)"
            ag.reasoning_effort = spec.reasoning_effort or ""
            if changed:
                ag.session_id = ""
                ag.http_history = []
            self.bus.emit("agent_registered", ag.to_public_dict())

        self.bus.emit("config_updated", {"member_id": member, "save_scope": "memory"})
        return {
            "ok": True,
            "member_id": member,
            "saved_path": "",
            "save_scope": "memory",
            "config": self.get_models_config_view(),
            "state": self.snapshot(),
        }

    def update_team_names(
        self,
        team: str | None = None,
        lead: str | None = None,
        escalator: str | None = None,
        save_scope: str = "project",
    ) -> dict[str, Any]:
        """Rename team/lead/escalator display labels, update members, and persist."""
        names = self.get_team_names()
        if team is not None:
            names["team"] = _normalize_display_name(team) or names["team"]
        if lead is not None:
            names["lead"] = _normalize_display_name(lead) or names["lead"]
        if escalator is not None:
            names["escalator"] = _normalize_display_name(escalator) or names["escalator"]

        scope = str(save_scope or "memory").strip().lower()
        if scope not in ("memory", "project", "global"):
            raise ValueError(f"save_scope inválido: {scope!r}")

        updated_members: list[str] = []
        with self._lock:
            self.config.team_name = names["team"]
            self.config.lead_name = names["lead"]
            self.config.escalator_name = names["escalator"]

            roles = self.config.roles
            lead_spec = roles.get("lead")
            reviewer_spec = roles.get("reviewer") if self.config.review_enabled else None
            escalator_spec = roles.get("escalator")

            lead_agent = self.agents.get("lead")
            if lead_agent is not None:
                shares_escalator = bool(
                    escalator_spec
                    and escalator_spec == lead_spec
                    and escalator_spec != reviewer_spec
                )
                lead_agent.label = (
                    f"{names['lead']} / {names['escalator']}"
                    if shares_escalator
                    else names["lead"]
                )
                updated_members.append("lead")

            escalator_agent = self.agents.get("escalator")
            if escalator_agent is not None:
                escalator_agent.label = names["escalator"]
                updated_members.append("escalator")

            reviewer_agent = self.agents.get("reviewer")
            if (
                reviewer_agent is not None
                and escalator_spec
                and escalator_spec == reviewer_spec
            ):
                reviewer_agent.label = f"Revisor / {names['escalator']}"
                updated_members.append("reviewer")

            if scope == "project":
                target = (self.repo_root / ".agent-team" / "team.toml").resolve()
                save_config(self.config, target)
                self.config_path = target
            elif scope == "global":
                target = global_config_path()
                save_config(self.config, target)
                self.config_path = target

        for member_id in updated_members:
            agent = self.agents.get(member_id)
            if agent is not None:
                self.bus.emit("agent_registered", agent.to_public_dict())
        self.bus.emit("team_names_updated", dict(names))
        return dict(names)

    def update_agent_names(
        self,
        names: dict[str, str],
        save_scope: str = "memory",
    ) -> dict[str, Any]:
        """Rename individual agents by id, update live labels, and persist by scope."""
        if not isinstance(names, dict):
            raise ValueError("Los nombres de agentes deben ser un objeto {agent_id: nombre}.")

        scope = str(save_scope or "memory").strip().lower()
        if scope not in ("memory", "project", "global"):
            raise ValueError(f"save_scope inválido: {scope!r}")

        updated_members: list[str] = []
        with self._lock:
            agent_names = {
                str(agent_id).strip(): str(name).strip()
                for agent_id, name in (getattr(self.config, "agent_names", {}) or {}).items()
                if str(agent_id).strip() and str(name).strip()
            }

            for raw_agent_id, raw_name in names.items():
                agent_id = str(raw_agent_id or "").strip()
                if not agent_id:
                    raise ValueError("El identificador de agente no puede estar vacío.")
                display_name = _normalize_display_name(raw_name)
                if not display_name:
                    continue
                agent_names[agent_id] = display_name
                agent = self.agents.get(agent_id)
                if agent is not None:
                    agent.label = display_name
                    updated_members.append(agent_id)

            self.config.agent_names = agent_names

            if scope == "project":
                target = (self.repo_root / ".agent-team" / "team.toml").resolve()
                save_config(self.config, target)
                self.config_path = target
            elif scope == "global":
                target = global_config_path()
                save_config(self.config, target)
                self.config_path = target

            names_view = self.get_team_names()
            names_view["agents"] = dict(agent_names)

        for member_id in updated_members:
            agent = self.agents.get(member_id)
            if agent is not None:
                self.bus.emit("agent_registered", agent.to_public_dict())
        self.bus.emit("team_names_updated", dict(names_view))
        return dict(names_view)

    def snapshot(self) -> dict[str, Any]:
        """Return full serializable state for initial UI load (`GET /api/state`)."""
        with self._lock:
            branches = git_ops.list_local_branches(self.repo_root)
            runs = [
                self._run_summary(r, branches)
                for r in self.store.list_runs()[:25]
            ]
            lead_name = self.config.roles.get("lead", "")
            worker_name = self.config.roles.get("worker", lead_name)
            worker_spec = self.config.agents.get(worker_name)
            reviewer_name = self.config.roles.get("reviewer") or self.config.roles.get("escalator") or worker_name
            if reviewer_name == worker_name and reviewer_name != lead_name:
                rev_mode = "same_worker"
            elif reviewer_name == lead_name and reviewer_name != worker_name:
                rev_mode = "same_lead"
            elif reviewer_name == worker_name == lead_name:
                rev_mode = "same_worker"
            else:
                rev_mode = "custom"

            return {
                "repo_name": self.repo_root.name,
                "repo_root": str(self.repo_root),
                "preset": self.config.preset,
                "dry_run": self.dry_run,
                "config_required": self.config_required,
                "team_names": self.get_team_names(),
                "run_in_progress": self._run_in_progress,
                **self._execution_state_locked(),
                "git_status": git_ops.git_status(self.repo_root),
                "active_run_id": self.active_run_id,
                "active_run": self.active_run.to_dict() if self.active_run else None,
                "run_progress": self.build_run_progress(),
                "runs": runs,
                "agents": {aid: ag.to_public_dict() for aid, ag in self.agents.items()},
                "worker_template": {
                    **self._serialize_tier_spec(worker_spec, worker_name),
                    "same_as_lead": bool(worker_name == lead_name),
                    "max_parallel": self.config.max_parallel,
                    "escalate_after": self.config.escalate_after,
                    "review_mode": self.config.review_mode,
                    "reviewer_mode": rev_mode,
                    "scout_enabled": self.config.scout_enabled,
                },
                "team_messages": list(self.team_messages[-200:]),
                "pending_queue": self._task_queue.snapshot(),
            }
