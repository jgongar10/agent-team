"""Adapter factory for CLI, HTTP, and Mock agents."""

from __future__ import annotations

from agent_team.adapters.base import AdapterError, AgentAdapter, AgentRequest, AgentResponse
from agent_team.adapters.cli import CLIAdapter
from agent_team.adapters.http import HTTPAdapter
from agent_team.adapters.mock import MockAdapter
from agent_team.models import AgentSpec


def create_adapter(spec: AgentSpec) -> AgentAdapter:
    """Instantiate the concrete AgentAdapter for an AgentSpec."""
    if spec.adapter == "cli":
        return CLIAdapter(spec)
    if spec.adapter == "http":
        return HTTPAdapter(spec)
    if spec.adapter == "mock":
        return MockAdapter(spec)
    raise AdapterError(f"Unsupported adapter type: {spec.adapter!r}")


__all__ = [
    "AdapterError",
    "AgentAdapter",
    "AgentRequest",
    "AgentResponse",
    "CLIAdapter",
    "HTTPAdapter",
    "MockAdapter",
    "create_adapter",
]
