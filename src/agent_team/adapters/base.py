"""Base protocol and data structures for agent execution adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
import threading
from typing import Any, Callable

from agent_team.models import AgentSpec

EventCallback = Callable[[dict[str, Any]], None]


class AdapterError(RuntimeError):
    """Raised when an adapter fails to invoke or apply an agent response."""


@dataclass
class AgentRequest:
    """Self-contained execution request passed to an adapter."""

    role: str
    prompt: str
    prompt_file: Path
    workdir: Path
    task_id: str = ""
    attempt: int = 1
    allow_file_edits: bool = False
    allow_tools: bool = True
    session_id: str | None = None
    messages: list[dict[str, str]] | None = None
    on_event: EventCallback | None = None
    cancel_event: threading.Event | None = None
    attachments: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class AgentResponse:
    """Normalized result returned by any adapter."""

    ok: bool
    output: str
    stderr: str = ""
    exit_code: int = 0
    duration_seconds: float = 0.0
    summary: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    session_id: str = ""
    reasoning: str = ""
    tools: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)


class AgentAdapter(ABC):
    """Common interface implemented by CLI, HTTP, and Mock adapters."""

    def __init__(self, spec: AgentSpec) -> None:
        self.spec = spec

    @property
    def uses_http_file_protocol(self) -> bool:
        """Whether code-editing roles need JSON file-edit instructions in the prompt."""
        return False

    @abstractmethod
    def invoke(self, request: AgentRequest) -> AgentResponse:
        """Execute the agent with `request` and return an AgentResponse."""
