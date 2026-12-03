"""Thread-safe per-channel FIFO queue for chat tasks awaiting execution."""

from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any

PREVIEW_MAX_CHARS = 120


def _single_line_preview(content: str) -> str:
    """Collapse whitespace so a preview always fits on one line."""
    return " ".join(content.split())[:PREVIEW_MAX_CHARS]


@dataclass
class QueuedChatTask:
    """A chat message that is waiting for the current task to finish."""

    id: str
    channel: str
    content: str
    attachments: list[dict[str, Any]] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    message_id: str = ""
    allow_delegation: bool = True
    auto_execute: bool = True
    agent_id: str = ""

    def __post_init__(self) -> None:
        # Never share attachment dictionaries with the caller's payload.
        self.attachments = [dict(item) for item in (self.attachments or [])]

    def to_dict(self, position: int) -> dict[str, Any]:
        """Return the JSON-friendly representation shown by list endpoints."""
        return {
            "id": self.id,
            "channel": self.channel,
            "content": self.content,
            "preview": _single_line_preview(self.content),
            "attachments_count": len(self.attachments),
            "created_at": self.created_at,
            "message_id": self.message_id,
            "agent_id": self.agent_id,
            "position": position,
        }


class ChatTaskQueue:
    """FIFO chat task queue with independent ordering per channel.

    All public operations are guarded by a re-entrant lock so callers may
    safely enqueue and dequeue from multiple worker threads.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._channels: dict[str, deque[QueuedChatTask]] = {}
        self._channel_by_id: dict[str, str] = {}

    def enqueue(
        self,
        channel: str,
        content: str,
        *,
        attachments: list[dict[str, Any]] | None = None,
        message_id: str = "",
        allow_delegation: bool = True,
        auto_execute: bool = True,
        agent_id: str = "",
    ) -> QueuedChatTask:
        """Append a task to the end of a channel's FIFO queue."""
        with self._lock:
            task_id = f"q-{uuid.uuid4().hex[:8]}"
            while task_id in self._channel_by_id:
                task_id = f"q-{uuid.uuid4().hex[:8]}"
            task = QueuedChatTask(
                id=task_id,
                channel=channel,
                content=content,
                attachments=attachments or [],
                created_at=time.time(),
                message_id=message_id,
                allow_delegation=allow_delegation,
                auto_execute=auto_execute,
                agent_id=agent_id,
            )
            self._channels.setdefault(channel, deque()).append(task)
            self._channel_by_id[task.id] = channel
            return task

    def pop_next(self, channel: str) -> QueuedChatTask | None:
        """Remove and return the oldest task for ``channel``, if any."""
        with self._lock:
            items = self._channels.get(channel)
            if not items:
                return None
            task = items.popleft()
            self._channel_by_id.pop(task.id, None)
            if not items:
                self._channels.pop(channel, None)
            return task

    def remove(self, item_id: str) -> QueuedChatTask | None:
        """Remove a task by id from whichever channel currently holds it."""
        with self._lock:
            channel = self._channel_by_id.pop(item_id, None)
            if channel is None:
                return None
            items = self._channels.get(channel)
            if items is None:
                return None
            for index, task in enumerate(items):
                if task.id == item_id:
                    del items[index]
                    if not items:
                        self._channels.pop(channel, None)
                    return task
            return None

    def clear(self, channel: str | None = None) -> list[QueuedChatTask]:
        """Remove and return every queued task for one channel, or all channels."""
        with self._lock:
            if channel is not None:
                items = self._channels.pop(channel, None)
                if not items:
                    return []
                removed = list(items)
                for task in removed:
                    self._channel_by_id.pop(task.id, None)
                return removed

            removed: list[QueuedChatTask] = []
            for items in self._channels.values():
                removed.extend(items)
            self._channels.clear()
            self._channel_by_id.clear()
            return removed

    def size(self, channel: str | None = None) -> int:
        """Return the number of pending tasks in one channel, or in total."""
        with self._lock:
            if channel is not None:
                items = self._channels.get(channel)
                return len(items) if items else 0
            return sum(len(items) for items in self._channels.values())

    def list_items(self, channel: str | None = None) -> list[QueuedChatTask]:
        """Return pending tasks in FIFO order for one channel, or all channels."""
        with self._lock:
            if channel is not None:
                items = self._channels.get(channel)
                return list(items) if items else []
            tasks: list[QueuedChatTask] = []
            for items in self._channels.values():
                tasks.extend(items)
            return tasks

    def snapshot(self, channel: str | None = None) -> list[dict[str, Any]]:
        """Return serialized tasks with 1-based FIFO positions per channel."""
        with self._lock:
            if channel is not None:
                items = self._channels.get(channel)
                if not items:
                    return []
                return [task.to_dict(position) for position, task in enumerate(items, start=1)]

            snapshot: list[dict[str, Any]] = []
            for items in self._channels.values():
                snapshot.extend(
                    task.to_dict(position) for position, task in enumerate(items, start=1)
                )
            return snapshot
