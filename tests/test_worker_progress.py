"""Deterministic offline tests for worker progress telemetry, verifier streaming, and ETA estimation."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from agent_team.adapters.cli import (
    _parse_antigravity_event,
    _parse_claude_event,
    _parse_opencode_event,
)
from agent_team.chat_hub import ChatHub
from agent_team.config import build_mock_config
from agent_team.models import AttemptRecord, RunState, TaskSpec, TaskState
from agent_team.progress import (
    DurationStats,
    collect_worktree_file_stats,
    estimate_dag_remaining_seconds,
    estimate_worker_eta,
    extract_plan_steps,
    format_file_stats_brief,
    format_tool_action,
    load_duration_stats,
)
from agent_team.verifier import run_verification


def _init_git_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Progress Test"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.email", "progress@example.com"], cwd=str(root), check=True)
    (root / "app.py").write_text("line1\nline2\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)
    return root


class WorkerProgressTests(unittest.TestCase):
    def test_format_tool_action_produces_readable_spanish_summaries(self) -> None:
        edit_act = format_tool_action(
            {"name": "edit_file", "parameters": {"Path": "/repo/src/agent_team/scheduler.py"}}
        )
        self.assertEqual(edit_act["kind"], "edit")
        self.assertEqual(edit_act["active"], "Editando agent_team/scheduler.py")
        self.assertEqual(edit_act["past"], "Editó agent_team/scheduler.py")
        self.assertTrue(edit_act["is_mutating"])

        cmd_act = format_tool_action(
            {"name": "bash", "parameters": {"command": "cd /tmp && pytest tests/test_dag.py -q"}}
        )
        self.assertEqual(cmd_act["kind"], "command")
        self.assertEqual(cmd_act["active"], "Ejecutando pytest tests/test_dag.py -q")
        self.assertTrue(cmd_act["is_mutating"])

        read_act = format_tool_action(
            {"name": "read_file", "parameters": {"file_path": "src/agent_team/chat_hub.py"}}
        )
        self.assertEqual(read_act["kind"], "read")
        self.assertEqual(read_act["active"], "Leyendo agent_team/chat_hub.py")
        self.assertFalse(read_act["is_mutating"])

        grep_act = format_tool_action(
            {"name": "grep_search", "parameters": {"Query": "parse_task_plan"}}
        )
        self.assertEqual(grep_act["kind"], "search")
        self.assertEqual(grep_act["active"], "Buscando «parse_task_plan»")

    def test_extract_plan_steps_and_cli_parsers_emit_plan_events(self) -> None:
        steps = extract_plan_steps(
            {
                "name": "TodoWrite",
                "parameters": {
                    "todos": [
                        {"content": "Leer modelos", "status": "completed"},
                        {"content": "Añadir cálculo ETA", "status": "in_progress"},
                        {"content": "Ejecutar tests", "status": "pending"},
                    ]
                },
            }
        )
        self.assertEqual(
            steps,
            [
                {"title": "Leer modelos", "status": "done"},
                {"title": "Añadir cálculo ETA", "status": "in_progress"},
                {"title": "Ejecutar tests", "status": "pending"},
            ],
        )

        for parser, payload in (
            (
                _parse_antigravity_event,
                {
                    "event": "step_update",
                    "step_update": {
                        "step_type": "tool",
                        "tool_name": "update_steps",
                        "state": "DONE",
                        "tool_info": {
                            "parameters": {
                                "steps": [
                                    {"title": "Step A", "status": "done"},
                                    {"title": "Step B", "status": "in_progress"},
                                ]
                            }
                        },
                    },
                },
            ),
            (
                _parse_opencode_event,
                {
                    "sessionID": "s1",
                    "type": "tool_use",
                    "part": {
                        "tool": "todowrite",
                        "state": {
                            "status": "completed",
                            "input": {
                                "todos": [
                                    {"content": "Step A", "status": "completed"},
                                    {"content": "Step B", "status": "in_progress"},
                                ]
                            },
                        },
                    },
                },
            ),
            (
                _parse_claude_event,
                {
                    "session_id": "c1",
                    "type": "assistant",
                    "message": {
                        "content": [
                            {
                                "type": "tool_use",
                                "name": "TodoWrite",
                                "input": {
                                    "todos": [
                                        {"content": "Step A", "status": "completed"},
                                        {"content": "Step B", "status": "in_progress"},
                                    ]
                                },
                            }
                        ]
                    },
                },
            ),
        ):
            emitted: list[dict[str, Any]] = []
            st: dict[str, Any] = {
                "session_id": "",
                "text_parts": [],
                "reasoning_parts": [],
                "tools": [],
                "usage": {},
                "final_response": "",
                "error_msg": "",
            }
            parser(payload, state=st, emit=emitted.append)
            plan_evs = [e for e in emitted if e.get("type") == "plan"]
            self.assertEqual(len(plan_evs), 1, f"parser {parser.__name__} should emit plan event")
            self.assertEqual(plan_evs[0]["steps"][0]["status"], "done")
            self.assertEqual(plan_evs[0]["steps"][1]["status"], "in_progress")

    def test_collect_worktree_file_stats_counts_tracked_and_untracked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            (repo / "app.py").write_text("line1\nline2_mod\nline3\n", encoding="utf-8")
            (repo / "extra.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")

            stats = collect_worktree_file_stats(repo, base_ref="HEAD")
            self.assertEqual(stats["file_count"], 2)
            self.assertEqual(stats["additions"], 5)
            self.assertEqual(stats["deletions"], 1)
            self.assertEqual(format_file_stats_brief(stats), "2 archivos · +5/-1")

    def test_duration_stats_and_worker_eta_honesty(self) -> None:
        run = RunState(
            run_id="20260101-000001-abcdef",
            preset="lead-workers",
            goal="demo",
            repo_root="/tmp/demo",
            base_ref="HEAD",
            base_sha="abc",
            integration_branch="agent-team/demo/integration",
            integration_worktree="/tmp/demo/wt",
            tasks={
                "t1": TaskState(
                    spec=TaskSpec(id="t1", title="T1", description="", worker_role="backend", effort="M"),
                    status="completed",
                    attempts=[
                        AttemptRecord(
                            attempt=1,
                            role="worker",
                            agent_name="w1",
                            status="passed",
                            started_at="2026-01-01T00:00:00Z",
                            finished_at="2026-01-01T00:01:00Z",
                            duration_seconds=60.0,
                            summary="ok",
                            verify_passed=True,
                        )
                    ],
                ),
                "t2": TaskState(
                    spec=TaskSpec(id="t2", title="T2", description="", worker_role="backend", effort="M"),
                    status="completed",
                    attempts=[
                        AttemptRecord(
                            attempt=1,
                            role="worker",
                            agent_name="w1",
                            status="passed",
                            started_at="2026-01-01T00:01:00Z",
                            finished_at="2026-01-01T00:02:40Z",
                            duration_seconds=100.0,
                            summary="ok",
                            verify_passed=True,
                        )
                    ],
                ),
            },
        )
        stats: DurationStats = load_duration_stats([run])
        # P50 of [60, 100] = 80s; effort L multiplies by 1.75 -> 140s
        self.assertEqual(stats.expected_attempt_seconds(agent_name="w1", effort="M"), 80.0)
        self.assertEqual(stats.expected_attempt_seconds(agent_name="w1", effort="L"), 140.0)
        self.assertEqual(stats.expected_attempt_seconds(agent_name="w1", effort="S"), 48.0)

        # In-progress with plan steps (2/4 done in 40s -> projected 80s blended with 100s)
        eta_plan = estimate_worker_eta(
            status="running_tool",
            phase="implementing",
            elapsed_seconds=40.0,
            expected_seconds=100.0,
            plan_steps=[
                {"title": "1", "status": "done"},
                {"title": "2", "status": "done"},
                {"title": "3", "status": "in_progress"},
                {"title": "4", "status": "pending"},
            ],
        )
        self.assertFalse(eta_plan["overtime"])
        self.assertIsNotNone(eta_plan["remaining_seconds"])
        self.assertGreater(eta_plan["remaining_seconds"], 35.0)
        self.assertLess(eta_plan["remaining_seconds"], 60.0)

        # Overtime (>115% of expected) switches to honest overtime with remaining_seconds=None
        eta_over = estimate_worker_eta(
            status="working",
            phase="implementing",
            elapsed_seconds=130.0,
            expected_seconds=90.0,
        )
        self.assertTrue(eta_over["overtime"])
        self.assertIsNone(eta_over["remaining_seconds"])

    def test_dag_remaining_seconds_respects_dependencies_parallelism_and_pace(self) -> None:
        # t1 completed in 50s (expected 100s -> pace_ratio = 0.5)
        # t2 running with 20s left; t3 depends on t2 (expected 100s -> recalibrated 50s)
        dag = estimate_dag_remaining_seconds(
            [
                {
                    "task_id": "t1",
                    "status": "completed",
                    "depends_on": [],
                    "expected_seconds": 100.0,
                    "duration_seconds": 50.0,
                    "remaining_seconds": 0.0,
                    "overtime": False,
                },
                {
                    "task_id": "t2",
                    "status": "working",
                    "depends_on": [],
                    "expected_seconds": 100.0,
                    "duration_seconds": 0.0,
                    "remaining_seconds": 20.0,
                    "overtime": False,
                },
                {
                    "task_id": "t3",
                    "status": "idle",
                    "depends_on": ["t2"],
                    "expected_seconds": 100.0,
                    "duration_seconds": 0.0,
                    "remaining_seconds": 100.0,
                    "overtime": False,
                },
            ],
            max_parallel=4,
            final_review_pending=False,
        )
        # Critical path: t2 (20s) -> t3 (100 * 0.5 = 50s) => 70s
        self.assertEqual(dag["estimated_remaining_seconds"], 70.0)
        self.assertFalse(dag["overtime"])

        # Parallel bottleneck with max_parallel=1 serializes two independent pending tasks
        serial = estimate_dag_remaining_seconds(
            [
                {"task_id": "a", "status": "idle", "depends_on": [], "expected_seconds": 40.0},
                {"task_id": "b", "status": "idle", "depends_on": [], "expected_seconds": 30.0},
            ],
            max_parallel=1,
        )
        parallel = estimate_dag_remaining_seconds(
            [
                {"task_id": "a", "status": "idle", "depends_on": [], "expected_seconds": 40.0},
                {"task_id": "b", "status": "idle", "depends_on": [], "expected_seconds": 30.0},
            ],
            max_parallel=2,
        )
        self.assertEqual(serial["estimated_remaining_seconds"], 70.0)
        self.assertEqual(parallel["estimated_remaining_seconds"], 40.0)

    def test_verifier_streams_progress_and_supports_cancellation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            events: list[dict[str, Any]] = []
            cmd = f'{sys.executable} -c "print(\'running check ok\')"'
            res = run_verification(Path(tmp), [cmd], timeout_seconds=10, on_progress=events.append)
            self.assertTrue(res.passed)
            types = [e["type"] for e in events]
            self.assertIn("verify_cmd_start", types)
            self.assertIn("verify_output", types)
            self.assertIn("verify_cmd_done", types)

            # Cancellation stops a slow verification command cleanly
            cancel_ev = threading.Event()
            slow_cmd = f'{sys.executable} -c "import time; time.sleep(5)"'

            def _trigger_cancel() -> None:
                time.sleep(0.2)
                cancel_ev.set()

            t = threading.Thread(target=_trigger_cancel, daemon=True)
            t.start()
            started = time.monotonic()
            res_c = run_verification(Path(tmp), [slow_cmd], timeout_seconds=10, cancel_event=cancel_ev)
            elapsed = time.monotonic() - started
            self.assertFalse(res_c.passed)
            self.assertLess(elapsed, 3.0)

    def test_chat_hub_emits_rich_worker_progress_and_run_progress_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            hub = ChatHub(repo_root=repo, config=build_mock_config(), dry_run=True)

            sub = hub.bus.subscribe(maxsize=2048)
            try:
                res = hub.start_run("Implement progress telemetry", dry_run=True, async_exec=False)
                self.assertEqual(res["status"], "completed")

                seen_types: set[str] = set()
                while not sub.empty():
                    seen_types.add(sub.get_nowait().type)

                self.assertIn("run_progress", seen_types)
                self.assertIn("task_attempt", seen_types)
                self.assertIn("agent_tool", seen_types)
                self.assertIn("agent_status", seen_types)

                snap = hub.snapshot()
                self.assertIsNotNone(snap["run_progress"])
                self.assertEqual(snap["run_progress"]["status"], "completed")
                self.assertEqual(
                    snap["run_progress"]["completed_tasks"],
                    snap["run_progress"]["total_tasks"],
                )

                worker = snap["agents"]["task:core-module"]
                self.assertEqual(worker["status"], "completed")
                self.assertTrue(worker["started_at"])
                self.assertTrue(worker["finished_at"])
                self.assertTrue(worker["attempts"])
                self.assertGreaterEqual(worker["file_stats"]["file_count"], 1)
                self.assertTrue(worker["activity_log"])
                self.assertIn("archivo", worker["status_detail"])
            finally:
                hub.bus.unsubscribe(sub)

    def test_web_ui_wires_live_progress_sse_and_minimal_markup(self) -> None:
        web_dir = Path(__file__).resolve().parents[1] / "src" / "agent_team" / "assets" / "web"
        html = (web_dir / "index.html").read_text(encoding="utf-8")
        js = (web_dir / "app.js").read_text(encoding="utf-8")
        helpers = (web_dir / "ui_helpers.js").read_text(encoding="utf-8")
        css = (web_dir / "styles.css").read_text(encoding="utf-8")

        self.assertIn('id="runProgressStrip"', html)
        self.assertIn('id="runStripTasks"', html)
        for ev in (
            '"agent_tool"',
            '"agent_activity"',
            '"agent_plan"',
            '"agent_reasoning"',
            '"agent_heartbeat"',
            '"task_attempt"',
            '"run_progress"',
        ):
            self.assertIn(ev, js)
        self.assertIn("renderWorkerProgressBlock", js)
        self.assertIn("tickLiveTimers", js)
        self.assertIn("computeLiveTiming", helpers)
        self.assertIn(".run-strip", css)
        self.assertIn(".worker-progress", css)


if __name__ == "__main__":
    unittest.main()
