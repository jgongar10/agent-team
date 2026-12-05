"""Offline tests for router session reuse, low-effort scout capping, and verifier PYTHONPATH."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_team.adapters.base import AgentAdapter, AgentRequest, AgentResponse
from agent_team.chat_hub import ChatHub
from agent_team.models import AgentSpec, TeamConfig
from agent_team.verifier import _verification_env, run_verification


def _init_git_repo(root: Path) -> Path:
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@local"], cwd=str(root), check=True, capture_output=True)
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)
    return root


class LatencyAndVerifierTests(unittest.TestCase):
    def test_verifier_prepends_src_to_pythonpath_sync_and_streaming(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "src" / "demo_pkg"
            pkg.mkdir(parents=True)
            (pkg / "__init__.py").write_text("VALUE = 42\n", encoding="utf-8")

            env = _verification_env(root)
            first_entry = env["PYTHONPATH"].split(os.pathsep)[0]
            self.assertEqual(Path(first_entry).resolve(), (root / "src").resolve())

            cmd = f'{sys.executable} -c "import demo_pkg; assert demo_pkg.VALUE == 42"'
            with mock.patch.dict(os.environ, {"PYTHONPATH": ""}, clear=False):
                res_sync = run_verification(root, [cmd], timeout_seconds=15)
                self.assertTrue(res_sync.passed, res_sync.failure_report())

                events: list[dict[str, object]] = []
                res_stream = run_verification(
                    root,
                    [cmd],
                    timeout_seconds=15,
                    on_progress=events.append,
                )
                self.assertTrue(res_stream.passed, res_stream.failure_report())
                self.assertTrue(any(ev.get("type") == "verify_cmd_done" for ev in events))

    def test_team_router_reuses_session_id_and_retries_fresh_on_stale_session(self) -> None:
        seen_sessions: list[str | None] = []

        class FakeRouterAdapter(AgentAdapter):
            def invoke(self, request: AgentRequest) -> AgentResponse:
                seen_sessions.append(request.session_id)
                if request.session_id == "stale-session":
                    return AgentResponse(
                        ok=False,
                        output="",
                        stderr="conversation not found",
                        exit_code=1,
                        summary="conversation not found",
                    )
                new_sid = request.session_id or f"sess-{len(seen_sessions)}"
                if request.on_event is not None:
                    request.on_event({"type": "session", "session_id": new_sid})
                payload = json.dumps({"mode": "chat", "reply": f"ok:{new_sid}"})
                return AgentResponse(
                    ok=True,
                    output=payload,
                    exit_code=0,
                    session_id=new_sid,
                    summary="ok",
                )

        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            cfg = TeamConfig(
                preset="lead-workers",
                roles={"lead": "lead_cli", "worker": "worker_cli"},
                agents={
                    "lead_cli": AgentSpec(name="lead_cli", adapter="cli", preset="antigravity"),
                    "worker_cli": AgentSpec(
                        name="worker_cli",
                        adapter="cli",
                        preset="opencode",
                        reasoning_effort="max",
                    ),
                },
            )
            hub = ChatHub(repo_root=repo, config=cfg)

            with mock.patch("agent_team.chat_hub.create_adapter", side_effect=lambda s: FakeRouterAdapter(s)):
                # Turn 1 starts fresh and saves session_id
                hub.send_team_message("hola", async_exec=False)
                self.assertEqual(seen_sessions, [None])
                self.assertEqual(hub.agents["lead"].session_id, "sess-1")

                # Turn 2 reuses sess-1
                hub.send_team_message("ya?", async_exec=False)
                self.assertEqual(seen_sessions, [None, "sess-1"])
                self.assertEqual(hub.agents["lead"].session_id, "sess-1")

                # Turn 3 with a stale session retries cleanly with session_id=None
                hub.agents["lead"].session_id = "stale-session"
                hub.send_team_message("seguimos", async_exec=False)
                self.assertEqual(seen_sessions, [None, "sess-1", "stale-session", None])
                self.assertEqual(hub.agents["lead"].session_id, "sess-4")

    def test_scout_uses_provider_default_instead_of_guessing_effort(self) -> None:
        captured_specs: list[AgentSpec] = []

        class FakeScoutAdapter(AgentAdapter):
            def invoke(self, request: AgentRequest) -> AgentResponse:
                return AgentResponse(ok=True, output="Resumen compacto.", exit_code=0, summary="ok")

        def _fake_create_adapter(spec: AgentSpec) -> AgentAdapter:
            captured_specs.append(spec)
            return FakeScoutAdapter(spec)

        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            cfg = TeamConfig(
                preset="lead-workers",
                roles={"lead": "lead_cli", "worker": "worker_cli"},
                agents={
                    "lead_cli": AgentSpec(name="lead_cli", adapter="cli", preset="antigravity"),
                    "worker_cli": AgentSpec(
                        name="worker_cli",
                        adapter="cli",
                        preset="opencode",
                        model="opencode/deepseek-v4.1-flash-free",
                        reasoning_effort="max",
                    ),
                },
            )
            hub = ChatHub(repo_root=repo, config=cfg)

            with mock.patch("agent_team.chat_hub.create_adapter", side_effect=_fake_create_adapter):
                summary, _usage = hub._run_scout_worker(
                    "¿Qué hace verifier.py?",
                    questions=["Explica verifier.py"],
                    paths=["src/agent_team/verifier.py"],
                    answer_directly=True,
                )

            self.assertEqual(summary, "Resumen compacto.")
            self.assertEqual(len(captured_specs), 1)
            self.assertIsNone(captured_specs[0].reasoning_effort)
            # Original configured worker spec stays untouched for code implementation tasks
            self.assertEqual(cfg.agents["worker_cli"].reasoning_effort, "max")


if __name__ == "__main__":
    unittest.main()
