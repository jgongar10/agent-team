"""Thread-safe real-time event bus with persistent JSONL log and SSE subscriber queues."""

from __future__ import annotations

import json
import os
import queue
import threading
import uuid
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_team.models import utc_now_iso

DEFAULT_MAX_LOG_BYTES = 5_000_000
AGENT_ACTIVITY_STATES = frozenset({"thinking", "working", "done", "error"})

# Live buses are tracked weakly so module-level helpers can broadcast without
# keeping abandoned hubs (or test instances) alive.
_event_buses: weakref.WeakSet["EventBus"] = weakref.WeakSet()
_event_buses_lock = threading.Lock()


@dataclass
class LiveEvent:
    """A single structured runtime event broadcast to UI clients and persisted to disk."""

    seq: int
    event_id: str
    type: str
    timestamp: str
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "event_id": self.event_id,
            "type": self.type,
            "timestamp": self.timestamp,
            "payload": self.payload,
        }

    def to_sse(self) -> str:
        data = json.dumps(self.to_dict(), ensure_ascii=False)
        return f"id: {self.seq}\nevent: {self.type}\ndata: {data}\n\n"


class EventBus:
    """In-memory pub/sub event bus with optional append-only JSONL persistence."""

    def __init__(
        self,
        log_path: Path | None = None,
        max_history: int = 2000,
        max_log_bytes: int = DEFAULT_MAX_LOG_BYTES,
    ) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._history: list[LiveEvent] = []
        self._max_history = max_history
        self._max_log_bytes = max(0, int(max_log_bytes))
        self._subscribers: list[queue.Queue[LiveEvent]] = []
        self._log_path = log_path
        if self._log_path is not None:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
        with _event_buses_lock:
            _event_buses.add(self)

    def set_log_path(self, log_path: Path | None) -> None:
        with self._lock:
            self._log_path = log_path
            if self._log_path is not None:
                self._log_path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, event_type: str, payload: dict[str, Any]) -> LiveEvent:
        """Emit an event to history, disk JSONL, and all connected SSE subscribers."""
        with self._lock:
            self._seq += 1
            ev = LiveEvent(
                seq=self._seq,
                event_id=uuid.uuid4().hex[:12],
                type=event_type,
                timestamp=utc_now_iso(),
                payload=dict(payload),
            )
            self._history.append(ev)
            if len(self._history) > self._max_history:
                self._history = self._history[-self._max_history :]

            if self._log_path is not None:
                if (
                    self._max_log_bytes > 0
                    and self._log_path.is_file()
                    and self._log_path.stat().st_size >= self._max_log_bytes
                ):
                    backup = self._log_path.with_name(f"{self._log_path.name}.1")
                    os.replace(self._log_path, backup)
                with self._log_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(ev.to_dict(), ensure_ascii=False) + "\n")

            for sub in list(self._subscribers):
                try:
                    sub.put_nowait(ev)
                except queue.Full:
                    # Drop oldest item if subscriber fell behind; if consumer drained
                    # between Full and get_nowait, retry put_nowait instead of dropping sub.
                    try:
                        sub.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        sub.put_nowait(ev)
                    except queue.Full:
                        pass
            return ev

    def history(self, since_seq: int = 0) -> list[LiveEvent]:
        with self._lock:
            if since_seq <= 0:
                return list(self._history)
            return [ev for ev in self._history if ev.seq > since_seq]

    def subscribe(self, maxsize: int = 512) -> queue.Queue[LiveEvent]:
        q: queue.Queue[LiveEvent] = queue.Queue(maxsize=maxsize)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[LiveEvent]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)


def load_events_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read persisted events from an events.jsonl file."""
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def emit_agent_activity(
    agent: str,
    role: str,
    state: str,
    detail: str | None = None,
) -> None:
    """Broadcast one agent lifecycle transition to every live event bus.

    The emitted SSE event is always ``agent_activity`` and its payload has
    exactly ``agent``, ``role``, ``state``, ``detail`` and ``ts`` keys. The
    helper is thread-safe, tolerates buses with no SSE subscribers, and never
    propagates delivery failures to the caller.
    """
    normalized_state = str(state or "").strip().lower()
    if normalized_state not in AGENT_ACTIVITY_STATES:
        raise ValueError(
            f"Estado de actividad inválido: {state!r}. "
            f"Válidos: {', '.join(sorted(AGENT_ACTIVITY_STATES))}."
        )

    payload = {
        "agent": str(agent),
        "role": str(role),
        "state": normalized_state,
        "detail": detail,
        "ts": utc_now_iso(),
    }

    with _event_buses_lock:
        buses = list(_event_buses)

    for bus in buses:
        try:
            bus.emit("agent_activity", payload)
        except Exception:
            # Activity telemetry is best-effort: a broken/closed bus must never
            # interrupt the agent response that triggered the transition.
            continue
