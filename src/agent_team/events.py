"""Thread-safe real-time event bus with persistent JSONL log and SSE subscriber queues."""

from __future__ import annotations

import json
import queue
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_team.models import utc_now_iso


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

    def __init__(self, log_path: Path | None = None, max_history: int = 2000) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._history: list[LiveEvent] = []
        self._max_history = max_history
        self._subscribers: list[queue.Queue[LiveEvent]] = []
        self._log_path = log_path
        if self._log_path is not None:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)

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
                with self._log_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(ev.to_dict(), ensure_ascii=False) + "\n")

            dead: list[queue.Queue[LiveEvent]] = []
            for sub in self._subscribers:
                try:
                    sub.put_nowait(ev)
                except queue.Full:
                    # Drop oldest item if subscriber fell behind
                    try:
                        sub.get_nowait()
                        sub.put_nowait(ev)
                    except queue.Empty:
                        dead.append(sub)
            for sub in dead:
                if sub in self._subscribers:
                    self._subscribers.remove(sub)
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
