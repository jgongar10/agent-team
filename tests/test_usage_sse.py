"""Deterministic offline tests for the usage REST endpoints and SSE wiring."""

from __future__ import annotations

import json
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from typing import Any

from agent_team.chat_hub import ChatHub
from agent_team.config import build_mock_config
from agent_team.usage_monitor import UsageMonitor
from agent_team.web_server import create_web_server


def _init_git_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Usage Test"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.email", "usage@example.com"], cwd=str(root), check=True)
    (root / "README.md").write_text("# Usage\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)
    return root


def _gemini_account() -> dict[str, Any]:
    return {
        "id": "default:antigravity",
        "provider": "antigravity",
        "label": "Principal",
        "installed": True,
        "authenticated": True,
        "status_label": "Conectada",
        "detail": "Sesión activa",
        "quota": [
            {
                "group": "Gemini Models",
                "window": "Weekly",
                "remaining": "16%",
                "resets_at": "2026-12-10T09:00",
            },
            {
                "group": "Gemini Models",
                "window": "5 hours",
                "remaining": "66%",
                "resets_at": "2026-12-03T20:00",
            },
        ],
    }


def _opencode_account() -> dict[str, Any]:
    return {
        "id": "default:opencode",
        "provider": "opencode",
        "label": "Principal",
        "installed": True,
        "authenticated": True,
        "status_label": "Conectada",
        "detail": "Sesión activa",
    }


def _get_json(base_url: str, path: str) -> dict[str, Any]:
    with urllib.request.urlopen(f"{base_url}{path}", timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _wait_for(predicate, timeout: float = 3.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class _UsageHarness:
    """A live web server wired to a UsageMonitor with fast in-memory probes."""

    def __init__(self, tmp: Path, *, accounts_gate: threading.Event | None = None) -> None:
        self.repo = _init_git_repo(tmp / "repo")
        self.hub = ChatHub(repo_root=self.repo, config=build_mock_config(), dry_run=True)
        self._lock = threading.Lock()
        self.probe_calls = {"accounts": 0, "relay": 0}
        self.accounts = [_gemini_account(), _opencode_account()]
        self._accounts_gate = accounts_gate

        self.monitor = UsageMonitor(
            self.hub.bus,
            self._accounts_probe,
            relay_probe=self._relay_probe,
            poll_interval_s=60.0,
            debounce_s=60.0,
        )
        self.server = create_web_server(
            self.hub,
            host="127.0.0.1",
            port=0,
            recent_projects_file=tmp / "recent.json",
            usage_monitor=self.monitor,
        )
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def _accounts_probe(self, refresh: bool = False) -> list[dict[str, Any]]:
        self.assert_probe_refresh(refresh)
        if self._accounts_gate is not None:
            self._accounts_gate.wait(timeout=5.0)
        with self._lock:
            self.probe_calls["accounts"] += 1
        return self.accounts

    def _relay_probe(self, refresh: bool = False) -> dict[str, Any]:
        self.assert_probe_refresh(refresh)
        with self._lock:
            self.probe_calls["relay"] += 1
        return {
            "installed": True,
            "active": True,
            "proxy_ok": True,
            "capacity": 256,
            "free_blocks": 253,
            "requests": 27,
            "session_id": "ses_live_123",
        }

    def assert_probe_refresh(self, refresh: bool) -> None:
        if not refresh:
            raise AssertionError("UsageMonitor must request fresh provider probes")

    def calls(self) -> dict[str, int]:
        with self._lock:
            return dict(self.probe_calls)

    def close(self) -> None:
        try:
            self.server.shutdown()
        finally:
            self.server.server_close()
        self._thread.join(timeout=3.0)


class UsageWebServerTests(unittest.TestCase):
    def test_usage_endpoint_returns_snapshot_and_supports_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            harness = _UsageHarness(Path(tmp))
            try:
                # Constructing the server must not start slow provider probes.
                self.assertEqual(harness.calls(), {"accounts": 0, "relay": 0})

                payload = _get_json(harness.base_url, "/api/usage?refresh=1")
                self.assertIn("ts", payload)
                self.assertEqual(
                    [account["provider"] for account in payload["accounts"]],
                    ["antigravity", "opencode"],
                )
                self.assertEqual(
                    [account["icon"] for account in payload["accounts"]],
                    ["gemini", "opencode"],
                )
                gemini = payload["accounts"][0]
                self.assertEqual(len(gemini["rings"]), 1)
                self.assertEqual(gemini["rings"][0]["id"], "5h")
                self.assertEqual(gemini["rings"][0]["remaining"], 66)
                self.assertEqual(gemini["rings"][0]["level"], "ok")
                self.assertEqual(
                    [group["name"] for group in gemini["groups"]],
                    ["Gemini"],
                )
                self.assertEqual(
                    [window["label"] for window in gemini["groups"][0]["windows"]],
                    ["5 horas", "Semanal"],
                )
                opencode = payload["accounts"][1]
                self.assertEqual(opencode["label"], "OpenCode")
                self.assertEqual(opencode["account_name"], "")
                self.assertEqual(opencode["rings"][0]["id"], "relay_ips")
                self.assertEqual(opencode["rings"][0]["label"], "IPs disponibles")
                self.assertEqual(opencode["rings"][0]["remaining"], 99)
                self.assertEqual(opencode["rings"][0]["level"], "ok")
                self.assertEqual(opencode["rings"][0]["resets_at"], "253/256 IPs")
                self.assertEqual(
                    [group["name"] for group in opencode["groups"]],
                    ["opencode-relay"],
                )
                worker_windows = opencode["groups"][0]["windows"]
                self.assertEqual(len(worker_windows), 1)
                self.assertEqual(worker_windows[0]["label"], "Tokens workers")
                self.assertTrue(worker_windows[0]["metric_only"])
                self.assertEqual(worker_windows[0]["total_tokens"], 0)
                self.assertEqual(worker_windows[0]["value_text"], "0 tokens")
                self.assertEqual(harness.calls(), {"accounts": 1, "relay": 1})

                cached = _get_json(harness.base_url, "/api/usage")
                self.assertEqual(cached["accounts"], payload["accounts"])
                self.assertEqual(harness.calls(), {"accounts": 1, "relay": 1})
            finally:
                harness.close()
                self.assertIsNone(harness.monitor._listener_thread)
                self.assertIsNone(harness.monitor._poll_thread)

    def test_state_includes_cached_usage_without_blocking_on_probes(self) -> None:
        gate = threading.Event()
        with tempfile.TemporaryDirectory() as tmp:
            harness = _UsageHarness(Path(tmp), accounts_gate=gate)
            try:
                started = time.monotonic()
                state = _get_json(harness.base_url, "/api/state")
                elapsed = time.monotonic() - started

                # The initial snapshot is returned immediately even though the probe is gated.
                self.assertLess(elapsed, 2.0)
                self.assertIn("usage", state)
                self.assertEqual(state["usage"]["accounts"], [])

                gate.set()
                self.assertTrue(
                    _wait_for(
                        lambda: bool(
                            _get_json(harness.base_url, "/api/state")["usage"]["accounts"]
                        )
                    )
                )
                refreshed = _get_json(harness.base_url, "/api/state")
                self.assertEqual(
                    [account["provider"] for account in refreshed["usage"]["accounts"]],
                    ["antigravity", "opencode"],
                )
            finally:
                gate.set()
                harness.close()

    def test_sse_emits_usage_update_on_live_agent_activity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            harness = _UsageHarness(Path(tmp))
            try:
                # Seed account data before subscribing so the payload is fully populated.
                harness.monitor.get_snapshot(refresh=True)

                received: list[dict[str, Any]] = []
                ready = threading.Event()

                def _read_sse() -> None:
                    with urllib.request.urlopen(
                        f"{harness.base_url}/api/events", timeout=5
                    ) as resp:
                        event_type = ""
                        while not received:
                            line = resp.readline().decode("utf-8", errors="replace").strip()
                            if line == ": connected":
                                ready.set()
                            elif line.startswith("event: "):
                                event_type = line[len("event: ") :]
                            elif line.startswith("data: ") and event_type == "usage_update":
                                received.append(json.loads(line[len("data: ") :])["payload"])
                                break

                reader = threading.Thread(target=_read_sse, daemon=True)
                reader.start()
                self.assertTrue(ready.wait(timeout=3.0))
                self.assertTrue(_wait_for(harness.server.has_sse_clients))

                harness.hub.bus.emit(
                    "agent_status",
                    {
                        "agent_id": "worker-1",
                        "provider": "antigravity",
                        "status": "working",
                        "usage": {
                            "input_tokens": 120,
                            "output_tokens": 40,
                            "thinking_tokens": 12,
                        },
                    },
                )

                reader.join(timeout=4.0)
                self.assertFalse(reader.is_alive(), "SSE usage_update was not delivered")
                self.assertEqual(len(received), 1)
                payload = received[0]
                self.assertIn("ts", payload)
                gemini = next(
                    account
                    for account in payload["accounts"]
                    if account["provider"] == "antigravity"
                )
                self.assertTrue(gemini["live"]["active"])
                self.assertEqual(gemini["live"]["input_tokens"], 120)
                self.assertEqual(gemini["live"]["output_tokens"], 40)
                self.assertEqual(gemini["live"]["thinking_tokens"], 12)
            finally:
                harness.close()
                self.assertIsNone(harness.monitor._listener_thread)
                self.assertIsNone(harness.monitor._poll_thread)

    def test_sse_accumulates_opencode_worker_tokens_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            harness = _UsageHarness(Path(tmp))
            try:
                harness.monitor.get_snapshot(refresh=True)

                received: list[dict[str, Any]] = []
                ready = threading.Event()

                def _read_sse() -> None:
                    with urllib.request.urlopen(
                        f"{harness.base_url}/api/events", timeout=5
                    ) as resp:
                        event_type = ""
                        while True:
                            line = resp.readline().decode("utf-8", errors="replace").strip()
                            if line == ": connected":
                                ready.set()
                            elif line.startswith("event: "):
                                event_type = line[len("event: ") :]
                            elif line.startswith("data: ") and event_type == "usage_update":
                                payload = json.loads(line[len("data: ") :])["payload"]
                                received.append(payload)
                                opencode = next(
                                    account
                                    for account in payload["accounts"]
                                    if account["provider"] == "opencode"
                                )
                                if opencode["live"]["worker_tokens"] >= 125:
                                    break

                reader = threading.Thread(target=_read_sse, daemon=True)
                reader.start()
                self.assertTrue(ready.wait(timeout=3.0))
                self.assertTrue(_wait_for(harness.server.has_sse_clients))

                usage = {"input_tokens": 100, "output_tokens": 20, "thinking_tokens": 5}
                harness.hub.bus.emit(
                    "agent_registered",
                    {"agent_id": "task:opencode-1", "preset": "opencode"},
                )
                harness.hub.bus.emit(
                    "agent_stream",
                    {
                        "agent_id": "task:opencode-1",
                        "event": {"type": "usage", "usage": usage},
                    },
                )
                # Completion snapshots carry the same cumulative usage: they must
                # not double-count the streamed totals.
                harness.hub.bus.emit(
                    "agent_status",
                    {"agent_id": "task:opencode-1", "status": "completed", "usage": usage},
                )
                harness.hub.bus.emit(
                    "team_note",
                    {"sender_id": "task:opencode-1", "content": "done", "usage": usage},
                )

                reader.join(timeout=4.0)
                self.assertFalse(reader.is_alive(), "SSE usage_update was not delivered")
                self.assertTrue(received)
                opencode = next(
                    account
                    for account in received[-1]["accounts"]
                    if account["provider"] == "opencode"
                )
                self.assertEqual(opencode["live"]["worker_tokens"], 125)
                self.assertEqual(opencode["groups"][0]["name"], "opencode-relay")
                self.assertEqual(
                    opencode["groups"][0]["windows"][0]["total_tokens"], 125
                )
                self.assertEqual(
                    opencode["groups"][0]["windows"][0]["value_text"], "125 tokens"
                )

                final = _get_json(harness.base_url, "/api/usage")
                final_opencode = next(
                    account
                    for account in final["accounts"]
                    if account["provider"] == "opencode"
                )
                self.assertEqual(final_opencode["live"]["worker_tokens"], 125)
                gemini = next(
                    account
                    for account in final["accounts"]
                    if account["provider"] == "antigravity"
                )
                self.assertEqual(gemini["live"]["worker_tokens"], 0)
            finally:
                harness.close()
                self.assertIsNone(harness.monitor._listener_thread)
                self.assertIsNone(harness.monitor._poll_thread)


if __name__ == "__main__":
    unittest.main()
