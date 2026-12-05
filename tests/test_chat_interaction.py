"""Offline tests for typed #equipo interaction: plans, task updates, and run summaries."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

from agent_team.chat_hub import ChatHub
from agent_team.config import build_mock_config
from agent_team.models import AgentSpec, TeamConfig
from agent_team.presets import Orchestrator
from agent_team.web_server import _read_web_asset


_WEB_ASSETS_DIR = Path(__file__).resolve().parents[1] / "src" / "agent_team" / "assets" / "web"


def _load_web_asset(filename: str) -> str:
    """Read a Web UI asset from this checkout, falling back to the packaged resource."""
    local = _WEB_ASSETS_DIR / filename
    if local.is_file():
        return local.read_text(encoding="utf-8")
    return _read_web_asset(filename).decode("utf-8")


def _init_git_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Chat Interaction Test"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.email", "chat@example.com"], cwd=str(root), check=True)
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)
    return root


def _team_note_payload(
    *,
    run_id: str,
    task_id: str,
    outcome: str,
    attempt: int,
    task_title: str,
    worker_role: str,
    summary: str = "",
    files_changed: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "sender_id": f"task:{task_id}",
        "run_id": run_id,
        "task_id": task_id,
        "outcome": outcome,
        "attempt": attempt,
        "task_title": task_title,
        "worker_role": worker_role,
        "summary": summary,
        "files_changed": list(files_changed or []),
    }


class ChatInteractionTests(unittest.TestCase):
    def test_execute_router_turn_posts_structured_plan(self) -> None:
        tasks = [
            {
                "id": "api-endpoint",
                "title": "Crear endpoint API",
                "description": "Implement the API endpoint.",
                "depends_on": [],
                "worker_role": "backend",
                "scope_files": ["agent_output_api-endpoint.txt"],
                "acceptance_criteria": ["agent_output_api-endpoint.txt exists"],
            },
            {
                "id": "docs-page",
                "title": "Documentar endpoint",
                "description": "Write the endpoint documentation.",
                "depends_on": [],
                "worker_role": "docs",
                "scope_files": ["agent_output_docs-page.txt"],
                "acceptance_criteria": ["agent_output_docs-page.txt exists"],
            },
        ]
        expected_ids = {task["id"] for task in tasks}

        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            cfg = TeamConfig(
                preset="lead-workers",
                max_parallel=2,
                max_attempts=2,
                review_enabled=False,
                auto_merge_target=False,
                roles={"lead": "lead_m", "worker": "worker_m"},
                agents={
                    "lead_m": AgentSpec(
                        name="lead_m",
                        adapter="mock",
                        mock_script={
                            "router_mode": "execute",
                            "plan_summary": "Dos tareas en paralelo",
                            "execute_reply": "Lanzo dos tareas en worktrees paralelos.",
                            "tasks": tasks,
                        },
                    ),
                    "worker_m": AgentSpec(name="worker_m", adapter="mock"),
                },
            )
            hub = ChatHub(repo_root=repo, config=cfg)

            hub.send_team_message("Implementa el endpoint y su documentación", async_exec=False)

            plan_messages = [
                msg for msg in hub.team_messages if msg.get("meta", {}).get("kind") == "plan"
            ]
            self.assertEqual(len(plan_messages), 1, "execute router must post exactly one plan message")
            plan = plan_messages[0]
            self.assertIn("📋 Plan", plan["content"])
            self.assertIn("| # | Tarea | Quién |", plan["content"])
            for task_id in expected_ids:
                self.assertIn(task_id, plan["content"])
            self.assertEqual(
                {task["id"] for task in plan["meta"]["tasks"]},
                expected_ids,
                "plan metadata must expose every task id to the UI",
            )
            self.assertIsNotNone(hub.active_run)
            self.assertEqual(hub.active_run.status, "completed")

    def test_team_note_done_posts_task_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = ChatHub(repo_root=_init_git_repo(Path(tmp)), config=build_mock_config())
            hub.handle_orchestrator_event(
                "team_note",
                _team_note_payload(
                    run_id="run-done",
                    task_id="core-module",
                    outcome="done",
                    attempt=1,
                    task_title="Implement core module",
                    worker_role="backend",
                    summary="Core module implemented.",
                    files_changed=["core.py"],
                ),
            )

            msg = hub.team_messages[-1]
            self.assertEqual(msg["meta"]["kind"], "task_update")
            self.assertEqual(msg["meta"]["task_id"], "core-module")
            self.assertEqual(msg["meta"]["outcome"], "done")
            self.assertEqual(msg["meta"]["attempt"], 1)
            self.assertIn("✅", msg["content"])
            self.assertIn("completada en intento 1", msg["content"])

    def test_team_note_failed_posts_task_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = ChatHub(repo_root=_init_git_repo(Path(tmp)), config=build_mock_config())
            hub.handle_orchestrator_event(
                "team_note",
                _team_note_payload(
                    run_id="run-failed",
                    task_id="docs-page",
                    outcome="failed",
                    attempt=2,
                    task_title="Write docs",
                    worker_role="docs",
                    summary="Verification failed.",
                ),
            )

            msg = hub.team_messages[-1]
            self.assertEqual(msg["meta"]["kind"], "task_update")
            self.assertEqual(msg["meta"]["task_id"], "docs-page")
            self.assertEqual(msg["meta"]["outcome"], "failed")
            self.assertIn("❌", msg["content"])
            self.assertIn("falló tras 2 intento(s)", msg["content"])

    def test_run_finished_posts_single_run_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = ChatHub(repo_root=_init_git_repo(Path(tmp)), config=build_mock_config())
            run_id = "run-summary"
            hub.handle_orchestrator_event(
                "team_note",
                _team_note_payload(
                    run_id=run_id,
                    task_id="core-module",
                    outcome="done",
                    attempt=1,
                    task_title="Implement core module",
                    worker_role="backend",
                    summary="Done.",
                    files_changed=["core.py"],
                ),
            )
            hub.handle_orchestrator_event(
                "team_note",
                _team_note_payload(
                    run_id=run_id,
                    task_id="docs-page",
                    outcome="failed",
                    attempt=2,
                    task_title="Write docs",
                    worker_role="docs",
                    summary="Verification failed.",
                ),
            )
            hub.handle_orchestrator_event(
                "run_finished",
                {
                    "run_id": run_id,
                    "status": "completed",
                    "token_usage": {"worker": {"input": 100, "output": 20, "thinking": 0}},
                },
            )

            summaries = [
                msg for msg in hub.team_messages if msg.get("meta", {}).get("kind") == "run_summary"
            ]
            self.assertEqual(len(summaries), 1, "run_finished must post exactly one run summary")
            summary = summaries[0]
            self.assertIn("Tareas:", summary["content"])
            self.assertIn("Siguiente paso:", summary["content"])
            self.assertIn("Tokens —", summary["content"])
            self.assertIn("core-module", summary["content"])
            self.assertIn("docs-page", summary["content"])
            self.assertEqual(
                {task["id"] for task in summary["meta"]["tasks"]},
                {"core-module", "docs-page"},
            )

    def test_scheduler_success_team_note_has_structured_fields(self) -> None:
        """Drive the real scheduler with the mock adapter; there is no shared scheduler test helper."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            cfg = TeamConfig(
                preset="lead-workers",
                max_parallel=1,
                max_attempts=2,
                review_enabled=False,
                roles={"lead": "lead_m", "worker": "worker_m"},
                agents={
                    "lead_m": AgentSpec(
                        name="lead_m",
                        adapter="mock",
                        mock_script={
                            "tasks": [
                                {
                                    "id": "artifact",
                                    "title": "Create artifact",
                                    "description": "Write the artifact file.",
                                    "depends_on": [],
                                    "scope_files": ["agent_output_artifact.txt"],
                                    "acceptance_criteria": ["agent_output_artifact.txt exists"],
                                }
                            ]
                        },
                    ),
                    "worker_m": AgentSpec(name="worker_m", adapter="mock"),
                },
            )
            events: list[tuple[str, dict[str, Any]]] = []
            orch = Orchestrator(
                repo_root=repo,
                config=cfg,
                log=lambda _message: None,
                on_event=lambda event_type, payload: events.append((event_type, payload)),
            )
            state = orch.run("Create the artifact", auto_merge=False)
            try:
                self.assertEqual(state.status, "completed")
                done_notes = [
                    payload
                    for event_type, payload in events
                    if event_type == "team_note" and payload.get("outcome") == "done"
                ]
                self.assertTrue(done_notes, "scheduler must emit a done team_note for the completed task")
                note = done_notes[-1]
                for key in ("task_id", "outcome", "attempt", "summary", "files_changed"):
                    self.assertIn(key, note)
                self.assertEqual(note["task_id"], "artifact")
                self.assertEqual(note["outcome"], "done")
                self.assertEqual(note["attempt"], 1)
                self.assertIn("agent_output_artifact.txt", note["files_changed"])
                self.assertTrue(note["summary"])
            finally:
                orch.cleanup(state.run_id, delete_branches=True)

    def test_ui_helpers_expose_typed_message_helpers(self) -> None:
        helpers = _load_web_asset("ui_helpers.js")
        self.assertIn("messageKind", helpers)
        self.assertIn("taskChipClass", helpers)
        self.assertIn("planProgress", helpers)

    def test_app_js_renders_plan_card(self) -> None:
        app = _load_web_asset("app.js")
        self.assertIn("msg-card--plan", app)


if __name__ == "__main__":
    unittest.main()
