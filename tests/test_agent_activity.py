"""Deterministic offline tests for live agent activity events and Web UI indicators."""

from __future__ import annotations

import re
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest import mock

from agent_team.chat_hub import ChatHub
from agent_team.config import build_mock_config
from agent_team.events import AGENT_ACTIVITY_STATES, EventBus, emit_agent_activity

_WEB_ASSETS_DIR = Path(__file__).resolve().parents[1] / "src" / "agent_team" / "assets" / "web"
_ACTIVITY_KEYS = {"agent", "role", "state", "detail", "ts"}


def _init_git_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Activity Test"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.email", "activity@example.com"], cwd=str(root), check=True)
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)
    return root


def _drain_activity(sub: Any) -> list[dict[str, Any]]:
    """Return only per-agent activity payloads (the ones carrying a ``state``)."""
    payloads: list[dict[str, Any]] = []
    while not sub.empty():
        event = sub.get_nowait()
        if event.type == "agent_activity" and "state" in event.payload:
            payloads.append(dict(event.payload))
    return payloads


class AgentActivityHelperTests(unittest.TestCase):
    def test_helper_broadcasts_exact_payload_with_iso_timestamp(self) -> None:
        bus = EventBus()
        sub = bus.subscribe(maxsize=64)
        try:
            emit_agent_activity("Ana", "lead", "thinking", "Procesando mensaje...")
            event = sub.get_nowait()
        finally:
            bus.unsubscribe(sub)

        self.assertEqual(event.type, "agent_activity")
        self.assertEqual(set(event.payload), _ACTIVITY_KEYS)
        self.assertEqual(event.payload["agent"], "Ana")
        self.assertEqual(event.payload["role"], "lead")
        self.assertEqual(event.payload["state"], "thinking")
        self.assertEqual(event.payload["detail"], "Procesando mensaje...")

        ts = event.payload["ts"]
        parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        self.assertIsNotNone(parsed.tzinfo)
        self.assertRegex(ts, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$")

    def test_helper_accepts_every_lifecycle_state(self) -> None:
        self.assertEqual(AGENT_ACTIVITY_STATES, {"thinking", "working", "done", "error"})

        bus = EventBus()
        sub = bus.subscribe(maxsize=64)
        try:
            for state in ("thinking", "working", "done", "error"):
                emit_agent_activity("Worker", "worker", state, f"detail-{state}")
            payloads = _drain_activity(sub)
        finally:
            bus.unsubscribe(sub)

        self.assertEqual([p["state"] for p in payloads], ["thinking", "working", "done", "error"])
        for payload in payloads:
            self.assertEqual(set(payload), _ACTIVITY_KEYS)
            self.assertEqual(payload["agent"], "Worker")
            self.assertEqual(payload["role"], "worker")
            self.assertEqual(payload["detail"], f"detail-{payload['state']}")

    def test_helper_normalizes_state_and_rejects_unknown_states(self) -> None:
        bus = EventBus()
        sub = bus.subscribe(maxsize=16)
        try:
            emit_agent_activity("Lead", "lead", "WORKING", None)
            payload = sub.get_nowait().payload
        finally:
            bus.unsubscribe(sub)

        self.assertEqual(payload["state"], "working")
        self.assertIsNone(payload["detail"])

        with self.assertRaises(ValueError):
            emit_agent_activity("Lead", "lead", "idle", "no es una transición")


class AgentActivityTransitionTests(unittest.TestCase):
    def _make_hub(self, root: Path) -> ChatHub:
        return ChatHub(repo_root=_init_git_repo(root), config=build_mock_config(), dry_run=True)

    def test_direct_turn_emits_thinking_working_and_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = self._make_hub(Path(tmp))
            lead = hub.agents["lead"]
            sub = hub.bus.subscribe(maxsize=4096)
            try:
                hub.send_direct_message("lead", "Hola equipo", async_exec=False)
                payloads = _drain_activity(sub)
            finally:
                hub.bus.unsubscribe(sub)

            self.assertEqual([p["state"] for p in payloads], ["thinking", "working", "done"])
            for payload in payloads:
                self.assertEqual(set(payload), _ACTIVITY_KEYS)
                self.assertEqual(payload["agent"], lead.label)
                self.assertEqual(payload["role"], "lead")
                self.assertTrue(payload["detail"])

            self.assertEqual(payloads[0]["detail"], "Procesando mensaje...")
            self.assertEqual(payloads[-1]["detail"], "Respuesta completada")

    def test_failed_direct_turn_emits_error_transition(self) -> None:
        class _ExplodingAdapter:
            def invoke(self, request: Any) -> Any:
                raise RuntimeError("fallo simulado del adaptador")

        with tempfile.TemporaryDirectory() as tmp:
            hub = self._make_hub(Path(tmp))
            lead = hub.agents["lead"]
            sub = hub.bus.subscribe(maxsize=4096)
            try:
                with mock.patch(
                    "agent_team.chat_hub.create_adapter",
                    return_value=_ExplodingAdapter(),
                ):
                    hub.send_direct_message("lead", "Hola equipo", async_exec=False)
                payloads = _drain_activity(sub)
            finally:
                hub.bus.unsubscribe(sub)

            self.assertEqual([p["state"] for p in payloads], ["thinking", "error"])
            error = payloads[-1]
            self.assertEqual(set(error), _ACTIVITY_KEYS)
            self.assertEqual(error["agent"], lead.label)
            self.assertEqual(error["role"], "lead")
            self.assertEqual(error["detail"], "fallo simulado del adaptador")
            self.assertEqual(hub.agents["lead"].status, "failed")


class AgentActivityWebContractTests(unittest.TestCase):
    def test_web_ui_exposes_agent_activity_markup_styles_and_handler(self) -> None:
        html = (_WEB_ASSETS_DIR / "index.html").read_text(encoding="utf-8")
        js = (_WEB_ASSETS_DIR / "app.js").read_text(encoding="utf-8")
        css = (_WEB_ASSETS_DIR / "styles.css").read_text(encoding="utf-8")

        container = re.search(r'<div[^>]*id="agent-activity"[^>]*>', html)
        self.assertIsNotNone(container, "index.html must expose #agent-activity")
        self.assertIn("aria-live", container.group(0))

        for token in (
            "agent_activity",
            "agent-activity-item",
            "agent-activity-dot",
            "agent-activity-label",
        ):
            self.assertIn(token, js)

        self.assertIn("agent-pulse", css)
        self.assertIn("prefers-reduced-motion", css)


if __name__ == "__main__":
    unittest.main()
