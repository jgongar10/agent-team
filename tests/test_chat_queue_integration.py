"""Deterministic offline tests for #equipo/1-on-1 chat queueing and queue APIs."""

from __future__ import annotations

import json
import queue
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

from agent_team.adapters.base import AgentResponse
from agent_team.chat_hub import ChatHub
from agent_team.config import build_mock_config
from agent_team.models import RunState
from agent_team.presets import Orchestrator
from agent_team.web_server import create_web_server


def _init_git_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Queue Test"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.email", "queue@example.com"], cwd=str(root), check=True)
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=str(root),
        check=True,
        capture_output=True,
    )
    return root


def _make_hub(repo: Path) -> ChatHub:
    return ChatHub(repo_root=repo, config=build_mock_config(), dry_run=True)


def _wait_for(predicate: Any, timeout: float = 10.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def _next_event(sub: queue.Queue, event_type: str, timeout: float = 2.0) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        remaining = max(0.0, deadline - time.monotonic())
        ev = sub.get(timeout=remaining)
        if ev.type == event_type:
            return ev


def _get_json(base_url: str, path: str) -> dict[str, Any]:
    with urllib.request.urlopen(f"{base_url}{path}", timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _request_json(
    method: str,
    base_url: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8"))
        finally:
            exc.close()


class ChatQueueIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = _init_git_repo(Path(self._tmp.name) / "repo")
        self.hub = _make_hub(self.repo)

    def _queued_team_contents(self) -> list[str]:
        return [row["content"] for row in self.hub.list_pending_queue("team")]

    def _user_team_contents(self) -> list[str]:
        return [
            msg["content"]
            for msg in self.hub.team_messages
            if msg.get("sender_role") == "user"
        ]

    def test_queued_team_task_starts_after_active_run_finishes(self) -> None:
        """Task 2 must wait while Task 1's run is active and auto-start right after."""
        run_entered = threading.Event()
        release_run = threading.Event()
        second_dispatch = threading.Event()
        dispatches: list[tuple[str, bool]] = []
        real_run = Orchestrator.run

        def gated_run(orch: Orchestrator, goal: str, **kwargs: Any) -> Any:
            run_entered.set()
            self.assertTrue(release_run.wait(10), "test run release timed out")
            return real_run(orch, goal, **kwargs)

        def fake_dispatch(
            content: str,
            attachments: list[dict[str, Any]] | None,
            *,
            allow_delegation: bool,
            auto_execute: bool,
        ) -> None:
            dispatches.append((content, auto_execute))
            second_dispatch.set()

        with mock.patch.object(Orchestrator, "run", gated_run), mock.patch.object(
            self.hub, "_perform_team_dispatch", side_effect=fake_dispatch
        ):
            self.hub.start_run("Tarea uno", dry_run=True, async_exec=True)
            self.assertTrue(run_entered.wait(5), "first run did not start")
            self.assertTrue(self.hub._run_in_progress)

            second = self.hub.send_team_message("Tarea dos", async_exec=True)

            self.assertTrue(second["meta"]["queued"])
            queue_id = second["meta"]["queue_id"]
            self.assertEqual(self._queued_team_contents(), ["Tarea dos"])
            self.assertEqual(
                [row["id"] for row in self.hub.snapshot()["pending_queue"]],
                [queue_id],
            )
            # The user sees the queued message immediately, before Task 1 finishes.
            self.assertIn(second["id"], [msg["id"] for msg in self.hub.team_messages])
            self.assertFalse(second_dispatch.is_set())

            release_run.set()
            self.assertTrue(second_dispatch.wait(10), "queued task never dispatched")
            self.assertTrue(
                _wait_for(
                    lambda: not self.hub.list_pending_queue("team")
                    and not self.hub._team_dispatch_active
                )
            )

        self.assertFalse(self.hub._run_in_progress)
        self.assertEqual([content for content, _ in dispatches], ["Tarea dos"])
        self.assertTrue(dispatches[0][1])
        self.assertEqual(self._user_team_contents().count("Tarea dos"), 1)

    def test_multiple_queued_team_tasks_keep_fifo_order_without_duplicates(self) -> None:
        first_started = threading.Event()
        release_first = threading.Event()
        self.addCleanup(release_first.set)
        calls: list[str] = []

        def fake_dispatch(
            content: str,
            attachments: list[dict[str, Any]] | None,
            *,
            allow_delegation: bool,
            auto_execute: bool,
        ) -> None:
            calls.append(content)
            if content == "Tarea A":
                first_started.set()
                self.assertTrue(release_first.wait(10), "first dispatch release timed out")

        with mock.patch.object(
            self.hub, "_perform_team_dispatch", side_effect=fake_dispatch
        ):
            first = self.hub.send_team_message("Tarea A", async_exec=True)
            self.assertTrue(first_started.wait(5), "first task did not dispatch")

            second = self.hub.send_team_message("Tarea B", async_exec=True)
            third = self.hub.send_team_message("Tarea C", async_exec=True)

            self.assertFalse(first["meta"].get("queued"))
            self.assertTrue(second["meta"]["queued"])
            self.assertTrue(third["meta"]["queued"])
            self.assertEqual(self._queued_team_contents(), ["Tarea B", "Tarea C"])
            rows = self.hub.list_pending_queue("team")
            self.assertEqual([row["position"] for row in rows], [1, 2])
            self.assertEqual(
                [row["message_id"] for row in rows],
                [second["id"], third["id"]],
            )

            release_first.set()
            self.assertTrue(
                _wait_for(
                    lambda: calls == ["Tarea A", "Tarea B", "Tarea C"]
                    and not self.hub.list_pending_queue("team")
                    and not self.hub._team_dispatch_active
                ),
                f"queued dispatches did not drain in FIFO order: {calls}",
            )

        self.assertEqual(calls, ["Tarea A", "Tarea B", "Tarea C"])
        user_contents = self._user_team_contents()
        for content in ("Tarea A", "Tarea B", "Tarea C"):
            self.assertEqual(user_contents.count(content), 1)

    def test_queue_update_sse_events_track_enqueue_remove_and_clear(self) -> None:
        sub = self.hub.bus.subscribe()
        self.addCleanup(self.hub.bus.unsubscribe, sub)

        self.hub._run_in_progress = True
        first = self.hub.send_team_message("En espera", async_exec=True)
        queue_id = first["meta"]["queue_id"]

        event = _next_event(sub, "queue_update")
        self.assertEqual([row["id"] for row in event.payload["queue"]], [queue_id])
        self.assertEqual(
            [row["content"] for row in self.hub.snapshot()["pending_queue"]],
            ["En espera"],
        )

        self.assertTrue(self.hub.remove_queued_task(queue_id))
        event = _next_event(sub, "queue_update")
        self.assertEqual(event.payload["queue"], [])

        second = self.hub.send_team_message("Otra en espera", async_exec=True)
        self.assertTrue(second["meta"]["queued"])
        event = _next_event(sub, "queue_update")
        self.assertEqual(len(event.payload["queue"]), 1)

        self.hub._run_in_progress = False
        self.assertEqual(self.hub.clear_pending_queue("team"), 1)
        event = _next_event(sub, "queue_update")
        self.assertEqual(event.payload["queue"], [])

    def test_web_state_queue_get_and_delete_endpoints(self) -> None:
        server = create_web_server(
            self.hub,
            host="127.0.0.1",
            port=0,
            recent_projects_file=Path(self._tmp.name) / "recent.json",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            self.hub._run_in_progress = True
            first = self.hub.send_team_message("Pendiente uno", async_exec=True)
            second = self.hub.send_team_message("Pendiente dos", async_exec=True)
            ids = [first["meta"]["queue_id"], second["meta"]["queue_id"]]

            state = _get_json(base, "/api/state")
            self.assertEqual([row["id"] for row in state["pending_queue"]], ids)

            listed = _get_json(base, "/api/queue")
            self.assertTrue(listed["ok"])
            self.assertEqual([row["id"] for row in listed["queue"]], ids)

            team_only = _get_json(base, "/api/queue?" + urllib.parse.urlencode({"channel": "team"}))
            self.assertEqual([row["id"] for row in team_only["queue"]], ids)
            direct_only = _get_json(
                base, "/api/queue?" + urllib.parse.urlencode({"channel": "agent:lead"})
            )
            self.assertEqual(direct_only["queue"], [])

            status, removed = _request_json(
                "DELETE", base, f"/api/queue/{ids[0]}"
            )
            self.assertEqual(status, 200)
            self.assertTrue(removed["ok"])
            self.assertTrue(removed["removed"])
            self.assertEqual([row["id"] for row in removed["queue"]], [ids[1]])
            self.assertTrue(self.hub._run_in_progress)

            status, missing = _request_json(
                "DELETE", base, "/api/queue/q-does-not-exist"
            )
            self.assertEqual(status, 404)
            self.assertFalse(missing["ok"])
            self.assertEqual(missing["error"], "Not found")
            self.assertEqual([row["id"] for row in missing["queue"]], [ids[1]])

            status, cleared = _request_json(
                "DELETE",
                base,
                "/api/queue?" + urllib.parse.urlencode({"channel": "team"}),
            )
            self.assertEqual(status, 200)
            self.assertTrue(cleared["ok"])
            self.assertEqual(cleared["cleared"], 1)
            self.assertEqual(cleared["queue"], [])
        finally:
            self.hub._run_in_progress = False
            self.hub.clear_pending_queue()
            server.shutdown()
            server.server_close()

    def test_direct_agent_messages_queue_per_agent_and_drain_fifo(self) -> None:
        first_started = threading.Event()
        release_first = threading.Event()
        self.addCleanup(release_first.set)
        calls: list[tuple[str, str]] = []

        def fake_turn(
            agent_id: str,
            content: str,
            attachments: list[dict[str, Any]] | None = None,
        ) -> None:
            calls.append((agent_id, content))
            if content == "primer mensaje":
                first_started.set()
                self.assertTrue(release_first.wait(10), "direct turn release timed out")

        with mock.patch.object(self.hub, "_perform_direct_turn", side_effect=fake_turn):
            first = self.hub.send_direct_message("lead", "primer mensaje", async_exec=True)
            self.assertTrue(first_started.wait(5), "first direct message did not start")

            second = self.hub.send_direct_message("lead", "segundo mensaje", async_exec=True)
            third = self.hub.send_direct_message("lead", "tercer mensaje", async_exec=True)

            self.assertFalse(first["meta"].get("queued"))
            self.assertTrue(second["meta"]["queued"])
            self.assertTrue(third["meta"]["queued"])
            self.assertEqual(
                [row["content"] for row in self.hub.list_pending_queue("agent:lead")],
                ["segundo mensaje", "tercer mensaje"],
            )
            self.assertEqual(
                [row["message_id"] for row in self.hub.list_pending_queue("agent:lead")],
                [second["id"], third["id"]],
            )

            # A different agent is not blocked by the lead's active turn.
            other = self.hub.send_direct_message("reviewer", "otro agente", async_exec=True)
            self.assertFalse(other["meta"].get("queued"))

            release_first.set()
            self.assertTrue(
                _wait_for(
                    lambda: len(calls) == 4 and not self.hub._active_direct_agents
                ),
                f"direct queue did not drain: {calls}",
            )

        lead_calls = [content for agent_id, content in calls if agent_id == "lead"]
        self.assertEqual(lead_calls, ["primer mensaje", "segundo mensaje", "tercer mensaje"])
        for content in ("segundo mensaje", "tercer mensaje"):
            direct_contents = [
                msg["content"] for msg in self.hub.agents["lead"].direct_messages
            ]
            self.assertEqual(direct_contents.count(content), 1)

    def test_stop_direct_chat_emits_idle_after_cancel_request(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        adapter = mock.Mock()

        def reply(request):
            entered.set()
            if request.cancel_event.wait(5):
                release.wait(5)
            return AgentResponse(ok=False, output="", stderr="Cancelled by user.",
                                 exit_code=-2, duration_seconds=0.0, summary="Cancelled by user")

        adapter.invoke.side_effect = reply
        sub = self.hub.bus.subscribe()
        server = create_web_server(
            self.hub, host="127.0.0.1", port=0,
            recent_projects_file=Path(self._tmp.name) / "recent.json",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with mock.patch("agent_team.chat_hub.create_adapter", return_value=adapter):
                status, _ = _request_json("POST", base, "/api/chat/agent/lead", {"content": "Hola"})
                self.assertEqual(status, 202)
                self.assertTrue(entered.wait(2))
                status, result = _request_json("POST", base, "/api/cancel", {})
                self.assertEqual(status, 200)
                self.assertTrue(result["cancelled"])
                self.assertTrue(_get_json(base, "/api/state")["cancellable"])
                release.set()
                self.assertTrue(_wait_for(lambda: not self.hub.has_active_work(), timeout=2))
                events = [_next_event(sub, "execution_state").payload for _ in range(3)]
                self.assertEqual([(e["cancellable"], e["cancelling"]) for e in events],
                                 [(True, False), (True, True), (False, False)])
                self.assertEqual([e["execution_version"] for e in events],
                                 sorted({e["execution_version"] for e in events}))
                snapshot = _get_json(base, "/api/state")
                self.assertFalse(snapshot["cancellable"])
                self.assertFalse(snapshot["cancelling"])
        finally:
            release.set()
            self.hub.bus.unsubscribe(sub)
            server.shutdown()
            server.server_close()

    def test_stop_endpoint_only_cancels_the_requested_channel(self) -> None:
        for first in ("team", "agent:reviewer"):
            with self.subTest(first=first):
                self._check_simultaneous_channels(first)

    def _check_simultaneous_channels(self, first: str) -> None:
        entered = {channel: threading.Event() for channel in ("team", "agent:reviewer")}
        released = {channel: threading.Event() for channel in entered}
        events = {}
        adapter = mock.Mock()

        def reply(request):
            channel = "team" if request.task_id == "lead" else "agent:reviewer"
            events[channel] = request.cancel_event
            entered[channel].set()
            released[channel].wait(5)
            return AgentResponse(ok=True, output="Normal response", exit_code=0,
                                 duration_seconds=0.0, summary="Normal response")

        adapter.invoke.side_effect = reply
        server = create_web_server(self.hub, host="127.0.0.1", port=0,
                                   recent_projects_file=Path(self._tmp.name) / "recent.json")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        second = next(channel for channel in entered if channel != first)
        try:
            with mock.patch("agent_team.chat_hub.create_adapter", return_value=adapter):
                self.assertEqual(_request_json("POST", base, "/api/chat/team",
                                               {"content": "Hola equipo", "auto_execute": False})[0], 202)
                self.assertEqual(_request_json("POST", base, "/api/chat/agent/reviewer",
                                               {"content": "Hola reviewer"})[0], 202)
                self.assertTrue(all(event.wait(2) for event in entered.values()))
                self.assertEqual(set(_get_json(base, "/api/state")["execution_channels"]), set(entered))

                status, _ = _request_json("POST", base, "/api/cancel", {"channel": None})
                self.assertEqual(status, 400)
                status, _ = _request_json("POST", base, "/api/cancel", {"channel": "worker_template"})
                self.assertEqual(status, 400)
                self.assertFalse(any(event.is_set() for event in events.values()))

                status, result = _request_json("POST", base, "/api/cancel", {"channel": first})
                self.assertEqual(status, 200)
                self.assertEqual(result["count"], 1)
                self.assertTrue(events[first].is_set())
                self.assertFalse(events[second].is_set())
                snapshot = _get_json(base, "/api/state")["execution_channels"]
                self.assertTrue(snapshot[first]["cancelling"])
                self.assertFalse(snapshot[second]["cancelling"])

                released[first].set()
                self.assertTrue(_wait_for(lambda: first not in self.hub.snapshot()["execution_channels"], timeout=2))
                self.assertFalse(events[second].is_set())
                released[second].set()
                self.assertTrue(_wait_for(lambda: not self.hub.has_active_work(), timeout=2))
                self.assertTrue(_wait_for(lambda: not self.hub.is_team_busy(), timeout=2))
        finally:
            for event in released.values():
                event.set()
            server.shutdown()
            server.server_close()
            thread.join()

    def test_chat_correlation_id_survives_queue_and_snapshot_reconciliation(self) -> None:
        self.hub._team_dispatch_active = True
        self.hub._active_direct_agents.add("lead")
        server = create_web_server(self.hub, host="127.0.0.1", port=0,
                                   recent_projects_file=Path(self._tmp.name) / "recent.json")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            for path, token in (("/api/chat/team", "client-team"), ("/api/chat/agent/lead", "client-direct")):
                status, result = _request_json("POST", base, path, {
                    "content": "Existing draft", "client_message_id": token,
                })
                self.assertEqual(status, 202)
                self.assertEqual(result["message"]["meta"]["client_message_id"], token)
                self.assertTrue(result["queued"])
            status, _ = _request_json("POST", base, "/api/chat/team", {
                "content": "Not accepted", "client_message_id": {"invalid": True},
            })
            self.assertEqual(status, 400)
            snapshot = _get_json(base, "/api/state")
            for msg, token in ((snapshot["team_messages"][-1], "client-team"),
                               (snapshot["agents"]["lead"]["direct_messages"][-1], "client-direct")):
                self.assertEqual(msg["meta"]["client_message_id"], token)
            restarted = _make_hub(self.repo)
            self.assertEqual(restarted.team_messages[-1]["meta"]["client_message_id"], "client-team")
            self.assertEqual(restarted.agents["lead"].direct_messages[-1]["meta"]["client_message_id"], "client-direct")
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_ui_retry_requires_persisted_failure_and_reports_actual_running_id(self) -> None:
        run_id = "20261203-120000-abcdef"
        saved = RunState(
            run_id=run_id, preset="lead-workers", goal="Existing run", repo_root=str(self.repo),
            base_ref="main", base_sha="", integration_branch="temp", integration_worktree="", status="cancelled",
        )
        self.hub.store.save_state(saved)
        entered, release = threading.Event(), threading.Event()

        def run_saved(_orch, received_id, **_kwargs):
            self.assertEqual(received_id, run_id)
            entered.set()
            self.assertTrue(release.wait(5))
            saved.status = "completed"
            self.hub.store.save_state(saved)
            return saved

        server = create_web_server(self.hub, host="127.0.0.1", port=0,
                                   recent_projects_file=Path(self._tmp.name) / "recent.json")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        path = f"/api/runs/{run_id}/resume"
        try:
            with mock.patch.object(Orchestrator, "resume", autospec=True, side_effect=run_saved) as resume:
                self.assertEqual(_request_json("POST", base, path, {"require_failed": True})[0], 400)
                resume.assert_not_called()
                saved.status = "failed"
                self.hub.store.save_state(saved)
                status, result = _request_json("POST", base, path, {"require_failed": True})
                self.assertEqual(status, 202)
                self.assertEqual(result["run_id"], run_id)
                self.assertTrue(entered.wait(2))
                self.assertEqual(_get_json(base, "/api/state")["running_run_id"], run_id)
                self.assertGreaterEqual(_request_json("POST", base, path, {"require_failed": True})[0], 400)
                release.set()
                self.assertTrue(_wait_for(lambda: not self.hub.has_active_work(), timeout=3))
                self.assertEqual(_get_json(base, "/api/state")["running_run_id"], "")
                self.assertEqual(_request_json("POST", base, path, {"require_failed": True})[0], 400)
                self.assertEqual(resume.call_count, 1)
        finally:
            release.set()
            server.shutdown()
            server.server_close()
            thread.join()

    def test_run_specific_cancel_ignores_historic_run_and_direct_chat(self) -> None:
        live_id = "20261203-120000-abcdef"
        historical_id = "20261203-120100-abcdef"
        run = self.hub._begin_cancellable("team")
        direct = self.hub._begin_cancellable("agent:reviewer")
        try:
            self.hub._running_cancel_event = run
            self.hub._running_cancel_id = live_id
            self.hub.active_run_id = historical_id
            self.assertFalse(self.hub.cancel_active(run_id=historical_id)["cancelled"])
            self.assertFalse(run.is_set())
            self.assertTrue(self.hub.cancel_active(run_id=live_id)["cancelled"])
            self.assertTrue(run.is_set())
            self.assertFalse(direct.is_set())
        finally:
            self.hub._end_cancellable(run)
            self.hub._end_cancellable(direct)

    def test_stop_preserves_pending_messages_and_clear_marks_the_original_row(self) -> None:
        self.hub._team_dispatch_active = True
        event = self.hub._begin_cancellable()
        try:
            queued = self.hub.send_team_message("Mensaje que espera", async_exec=True)
            self.assertEqual(queued["meta"]["queue_status"], "queued")
            result = self.hub.cancel_active(clear_queue=False)
            self.assertTrue(result["cancelled"])
            self.assertTrue(event.is_set())
            self.assertEqual(self._queued_team_contents(), ["Mensaje que espera"])
            self.assertEqual(self.hub.clear_pending_queue("team"), 1)
            self.assertEqual(self._queued_team_contents(), [])
            row = next(msg for msg in self.hub.team_messages if msg["id"] == queued["id"])
            self.assertEqual(row["meta"]["queue_status"], "cancelled")
            restarted = _make_hub(self.repo)
            restored = next(msg for msg in restarted.team_messages if msg["id"] == queued["id"])
            self.assertEqual(restored["meta"]["queue_status"], "cancelled")
        finally:
            self.hub._team_dispatch_active = False
            self.hub._end_cancellable(event)

    def test_cancel_endpoint_clears_active_and_queued_work_by_default(self) -> None:
        cancel_event = self.hub._begin_cancellable()
        self.hub._run_in_progress = True
        with self.hub._queue_lock:
            self.hub._active_direct_agents.add("lead")
        self.addCleanup(self.hub._end_cancellable, cancel_event)
        self.addCleanup(self.hub._active_direct_agents.clear)

        server = create_web_server(
            self.hub,
            host="127.0.0.1",
            port=0,
            recent_projects_file=Path(self._tmp.name) / "recent.json",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            team_msg = self.hub.send_team_message("Tarea pendiente", async_exec=True)
            direct_msg = self.hub.send_direct_message(
                "lead", "Mensaje directo pendiente", async_exec=True
            )
            self.assertTrue(team_msg["meta"]["queued"])
            self.assertTrue(direct_msg["meta"]["queued"])
            self.assertEqual(len(self.hub.list_pending_queue()), 2)

            status, cancelled = _request_json("POST", base, "/api/cancel", {})
            self.assertEqual(status, 200)
            self.assertTrue(cancelled["cancelled"])
            self.assertTrue(cancel_event.is_set())
            self.assertEqual(cancelled["cleared"], 2)
            self.assertEqual(self.hub.list_pending_queue(), [])

            # Single-run cancellation keeps the pending queue so the next task can proceed.
            pending = self.hub.send_team_message("Siguiente tarea", async_exec=True)
            self.assertTrue(pending["meta"]["queued"])
            run_id = "20261203-120000-abcdef"
            status, run_cancelled = _request_json(
                "POST", base, f"/api/runs/{run_id}/cancel", {}
            )
            self.assertEqual(status, 200)
            self.assertNotIn("cleared", run_cancelled)
            self.assertEqual(self._queued_team_contents(), ["Siguiente tarea"])

            # An explicit clear_queue=False on the global endpoint also preserves pending work.
            status, kept = _request_json(
                "POST", base, "/api/cancel", {"clear_queue": False}
            )
            self.assertEqual(status, 200)
            self.assertNotIn("cleared", kept)
            self.assertEqual(self._queued_team_contents(), ["Siguiente tarea"])
        finally:
            self.hub._run_in_progress = False
            self.hub.clear_pending_queue()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
