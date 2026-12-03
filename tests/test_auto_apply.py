"""Deterministic offline tests for the auto-apply delivery pipeline.

Covers config/model defaults, untracked-safe git operations, Orchestrator
auto-merge/auto-push/failure paths, and ChatHub/WebServer event forwarding.
"""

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
from unittest import mock

from agent_team import git_ops
from agent_team.chat_hub import ChatHub
from agent_team.config import build_mock_config, load_config, render_config_toml
from agent_team.models import RunState, TeamConfig
from agent_team.presets import Orchestrator
from agent_team.web_server import create_web_server

_AUTO_EVENTS = {
    "run_auto_merged",
    "run_auto_merge_failed",
    "run_auto_pushed",
    "run_auto_push_failed",
}


def _run_git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        text=True,
        capture_output=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(root: Path, *, bare: bool = False) -> Path:
    if bare:
        subprocess.run(
            ["git", "init", "--bare", "-b", "main", str(root)],
            check=True,
            capture_output=True,
        )
        return root
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "-b", "main"],
        cwd=str(root),
        check=True,
        capture_output=True,
    )
    _run_git(root, "config", "user.name", "Auto Apply Test")
    _run_git(root, "config", "user.email", "auto-apply@example.com")
    (root / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    _run_git(root, "add", "-A")
    _run_git(root, "commit", "-m", "initial commit")
    return root


def _commit_file(repo: Path, relative_path: str, content: str, message: str) -> str:
    target = repo / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _run_git(repo, "add", "-A")
    _run_git(repo, "commit", "-m", message)
    return _run_git(repo, "rev-parse", "HEAD")


def _event_payload(
    events: list[tuple[str, dict[str, Any]]], event_type: str
) -> dict[str, Any]:
    return next(payload for name, payload in events if name == event_type)


def _run_orchestrator(
    repo: Path,
    *,
    auto_merge: bool | None = None,
    auto_push: bool | None = None,
) -> tuple[RunState, list[tuple[str, dict[str, Any]]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    orchestrator = Orchestrator(
        repo_root=repo,
        config=build_mock_config(preset="lead-workers"),
        log=lambda _message: None,
        on_event=lambda event_type, payload: events.append((event_type, dict(payload))),
    )
    state = orchestrator.run(
        "Implement the auto-apply delivery pipeline",
        auto_merge=auto_merge,
        auto_push=auto_push,
    )
    return state, events


class ConfigAndModelAutoApplyTests(unittest.TestCase):
    def test_team_config_auto_apply_defaults(self) -> None:
        config = TeamConfig()

        self.assertTrue(config.auto_merge_target)
        self.assertFalse(config.auto_push)
        self.assertEqual(config.push_remote, "origin")
        self.assertFalse(config.auto_merge_squash)

    def test_minimal_team_toml_uses_auto_apply_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "team.toml"
            config_path.write_text(
                """
[team]
preset = "lead-workers"

[agents.mock]
adapter = "mock"
""",
                encoding="utf-8",
            )

            config = load_config(config_path)

            self.assertTrue(config.auto_merge_target)
            self.assertFalse(config.auto_push)
            self.assertEqual(config.push_remote, "origin")
            self.assertFalse(config.auto_merge_squash)

    def test_team_toml_render_and_load_roundtrip(self) -> None:
        config = build_mock_config(preset="lead-workers")
        config.auto_merge_target = False
        config.auto_push = True
        config.push_remote = "upstream"
        config.auto_merge_squash = True

        rendered = render_config_toml(config)
        self.assertIn("auto_merge_target = false", rendered)
        self.assertIn("auto_push = true", rendered)
        self.assertIn('push_remote = "upstream"', rendered)
        self.assertIn("auto_merge_squash = true", rendered)

        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "team.toml"
            config_path.write_text(rendered, encoding="utf-8")
            loaded = load_config(config_path)

        self.assertFalse(loaded.auto_merge_target)
        self.assertTrue(loaded.auto_push)
        self.assertEqual(loaded.push_remote, "upstream")
        self.assertTrue(loaded.auto_merge_squash)
        self.assertEqual(loaded.preset, config.preset)
        self.assertEqual(loaded.roles, config.roles)

    def test_run_state_delivery_metadata_roundtrip(self) -> None:
        state = RunState(
            run_id="20261203-120000-abcdef",
            preset="lead-workers",
            goal="Ship the auto-apply pipeline",
            repo_root="/tmp/repo",
            base_ref="HEAD",
            base_sha="a" * 40,
            integration_branch="agent-team/run/integration",
            integration_worktree="/tmp/repo/.agent-team/worktrees/run/_integration",
            status="completed",
            merged_to_branch="main",
            merge_commit_sha="b" * 40,
            pushed_remote="origin",
            pushed_branch="main",
        )

        serialized = state.to_dict()
        self.assertEqual(serialized["merged_to_branch"], "main")
        self.assertEqual(serialized["merge_commit_sha"], "b" * 40)
        self.assertEqual(serialized["pushed_remote"], "origin")
        self.assertEqual(serialized["pushed_branch"], "main")

        restored = RunState.from_dict(json.loads(json.dumps(serialized)))

        self.assertEqual(restored.merged_to_branch, "main")
        self.assertEqual(restored.merge_commit_sha, "b" * 40)
        self.assertEqual(restored.pushed_remote, "origin")
        self.assertEqual(restored.pushed_branch, "main")
        self.assertEqual(restored.to_dict(), serialized)


class GitOpsAutoApplyTests(unittest.TestCase):
    def test_merge_ignores_untracked_but_rejects_tracked_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp) / "repo")

            _run_git(repo, "checkout", "-b", "feature")
            _commit_file(repo, "feature.txt", "feature work\n", "add feature")
            _run_git(repo, "checkout", "main")

            _run_git(repo, "checkout", "-b", "feature-two")
            _commit_file(repo, "feature-two.txt", "second feature\n", "add feature two")
            _run_git(repo, "checkout", "main")

            (repo / "ui-server.log").write_text("runtime log\n", encoding="utf-8")
            (repo / ".impeccable").mkdir()
            (repo / ".impeccable" / "state.json").write_text(
                '{"phase": "verify"}\n', encoding="utf-8"
            )

            self.assertEqual(git_ops.current_branch(repo), "main")

            tracked_status = git_ops.git_status(repo, include_untracked=False)
            self.assertEqual(tracked_status["branch"], "main")
            self.assertFalse(tracked_status["dirty"])
            self.assertEqual(tracked_status["changed_count"], 0)

            all_status = git_ops.git_status(repo)
            self.assertTrue(all_status["dirty"])
            self.assertEqual(all_status["changed_count"], 2)

            # Untracked artifacts alone must block a strict merge...
            with self.assertRaises(git_ops.WorkingTreeDirtyError) as strict_ctx:
                git_ops.merge_branch(repo, "feature", allow_untracked=False)
            self.assertEqual(strict_ctx.exception.changed_count, 2)

            # ...but allow_untracked lets the same merge proceed.
            merge_sha = git_ops.merge_branch(repo, "feature", allow_untracked=True)
            self.assertEqual(merge_sha, _run_git(repo, "rev-parse", "HEAD"))
            self.assertTrue((repo / "feature.txt").is_file())
            self.assertTrue((repo / "ui-server.log").is_file())
            self.assertTrue((repo / ".impeccable" / "state.json").is_file())

            # A modified tracked file still blocks the merge, even with allow_untracked.
            (repo / "README.md").write_text("# locally modified\n", encoding="utf-8")
            dirty_status = git_ops.git_status(repo, include_untracked=False)
            self.assertTrue(dirty_status["dirty"])
            self.assertEqual(dirty_status["changed_count"], 1)

            with self.assertRaises(git_ops.WorkingTreeDirtyError) as dirty_ctx:
                git_ops.merge_branch(repo, "feature-two", allow_untracked=True)
            self.assertEqual(dirty_ctx.exception.changed_count, 1)
            self.assertEqual(dirty_ctx.exception.branch, "main")
            self.assertFalse((repo / "feature-two.txt").exists())
            self.assertEqual(
                (repo / "README.md").read_text(encoding="utf-8"),
                "# locally modified\n",
            )

    def test_push_branch_to_local_bare_remote(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = _init_repo(base / "repo")
            remote = _init_repo(base / "remote.git", bare=True)
            _run_git(repo, "remote", "add", "origin", str(remote))
            head_sha = _run_git(repo, "rev-parse", "HEAD")

            pushed = git_ops.push_branch(repo, "main", remote="origin")

            self.assertEqual(pushed, "origin/main")
            self.assertEqual(_run_git(remote, "rev-parse", "refs/heads/main"), head_sha)
            self.assertEqual(
                _run_git(repo, "rev-parse", "--abbrev-ref", "main@{upstream}"),
                "origin/main",
            )


class OrchestratorAutoApplyTests(unittest.TestCase):
    def test_completed_run_auto_merges_into_active_branch_with_untracked_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp) / "repo")
            (repo / "ui-server.log").write_text("runtime log\n", encoding="utf-8")
            (repo / ".impeccable").mkdir()
            (repo / ".impeccable" / "state.json").write_text(
                '{"phase": "verify"}\n', encoding="utf-8"
            )

            state, events = _run_orchestrator(repo)

            self.assertEqual(state.status, "completed")
            self.assertEqual(state.merged_to_branch, "main")
            self.assertTrue(state.merge_commit_sha)
            self.assertEqual(state.merge_commit_sha, _run_git(repo, "rev-parse", "HEAD"))

            event_types = [event_type for event_type, _ in events]
            self.assertIn("run_auto_merged", event_types)
            payload = _event_payload(events, "run_auto_merged")
            self.assertEqual(payload["run_id"], state.run_id)
            self.assertEqual(payload["target_branch"], "main")
            self.assertEqual(payload["commit_sha"], state.merge_commit_sha)
            self.assertEqual(payload["integration_branch"], state.integration_branch)

            self.assertTrue((repo / "agent_output_core-module.txt").is_file())
            self.assertTrue((repo / "ui-server.log").is_file())
            self.assertTrue((repo / ".impeccable" / "state.json").is_file())
            self.assertFalse(git_ops.git_status(repo, include_untracked=False)["dirty"])

    def test_auto_merge_disabled_keeps_active_branch_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp) / "repo")
            initial_head = _run_git(repo, "rev-parse", "HEAD")

            state, events = _run_orchestrator(repo, auto_merge=False)

            self.assertEqual(state.status, "completed")
            self.assertIsNone(state.merged_to_branch)
            self.assertIsNone(state.merge_commit_sha)
            self.assertNotIn("run_auto_merged", [name for name, _ in events])
            self.assertEqual(_run_git(repo, "rev-parse", "HEAD"), initial_head)
            self.assertFalse((repo / "agent_output_core-module.txt").exists())

    def test_dirty_tracked_file_emits_failure_without_downgrading_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp) / "repo")
            (repo / "README.md").write_text("# local uncommitted edit\n", encoding="utf-8")

            state, events = _run_orchestrator(repo)

            self.assertEqual(state.status, "completed")
            self.assertIsNone(state.merged_to_branch)
            self.assertIsNone(state.merge_commit_sha)
            self.assertEqual(state.error, "")

            event_types = [event_type for event_type, _ in events]
            self.assertIn("run_auto_merge_failed", event_types)
            self.assertNotIn("run_auto_merged", event_types)
            payload = _event_payload(events, "run_auto_merge_failed")
            self.assertEqual(payload["run_id"], state.run_id)
            self.assertEqual(payload["integration_branch"], state.integration_branch)
            self.assertIn("sin commitear", payload["error"])

            self.assertEqual(
                (repo / "README.md").read_text(encoding="utf-8"),
                "# local uncommitted edit\n",
            )
            self.assertFalse((repo / "agent_output_core-module.txt").exists())

    def test_auto_push_publishes_merged_branch_to_local_remote(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = _init_repo(base / "repo")
            remote = _init_repo(base / "remote.git", bare=True)
            _run_git(repo, "remote", "add", "origin", str(remote))

            state, events = _run_orchestrator(repo, auto_push=True)

            self.assertEqual(state.status, "completed")
            self.assertEqual(state.merged_to_branch, "main")
            self.assertEqual(state.pushed_remote, "origin")
            self.assertEqual(state.pushed_branch, "main")

            event_types = [event_type for event_type, _ in events]
            self.assertIn("run_auto_merged", event_types)
            self.assertIn("run_auto_pushed", event_types)
            payload = _event_payload(events, "run_auto_pushed")
            self.assertEqual(payload["run_id"], state.run_id)
            self.assertEqual(payload["remote"], "origin")
            self.assertEqual(payload["branch"], "main")
            self.assertEqual(payload["commit_sha"], state.merge_commit_sha)
            self.assertEqual(
                _run_git(remote, "rev-parse", "refs/heads/main"),
                state.merge_commit_sha,
            )


class ChatHubAutoApplyTests(unittest.TestCase):
    def test_start_run_forwards_auto_merge_and_auto_push(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp) / "repo")
            hub = ChatHub(repo_root=repo, config=build_mock_config())
            state = RunState(
                run_id="run-forward-flags",
                preset="lead-workers",
                goal="Forward delivery flags",
                repo_root=str(repo),
                base_ref="HEAD",
                base_sha="a" * 40,
                integration_branch="agent-team/run-forward-flags/integration",
                integration_worktree=str(
                    repo / ".agent-team" / "worktrees" / "run-forward-flags" / "_integration"
                ),
                status="completed",
            )

            with mock.patch(
                "agent_team.presets.Orchestrator.run", return_value=state
            ) as run_mock:
                result = hub.start_run(
                    "Forward delivery flags",
                    async_exec=False,
                    auto_merge=False,
                    auto_push=True,
                )

            self.assertEqual(result["run_id"], "run-forward-flags")
            kwargs = run_mock.call_args.kwargs
            self.assertIs(kwargs["auto_merge"], False)
            self.assertIs(kwargs["auto_push"], True)

    def test_handle_orchestrator_event_publishes_events_and_team_messages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp) / "repo")
            hub = ChatHub(repo_root=repo, config=build_mock_config())
            merged_payload = {
                "run_id": "run-merged",
                "integration_branch": "agent-team/run-merged/integration",
                "target_branch": "main",
                "commit_sha": "abcdef1234567890",
            }
            failed_payload = {
                "run_id": "run-failed",
                "integration_branch": "agent-team/run-failed/integration",
                "target_branch": "main",
                "error": "Hay 1 archivo(s) sin commitear en la rama 'main'.",
            }
            pushed_payload = {
                "run_id": "run-merged",
                "remote": "origin",
                "branch": "main",
                "commit_sha": "abcdef1234567890",
            }

            hub.handle_orchestrator_event("run_auto_merged", merged_payload)
            hub.handle_orchestrator_event("run_auto_merge_failed", failed_payload)
            hub.handle_orchestrator_event("run_auto_pushed", pushed_payload)

            published = {
                event.type: event
                for event in hub.bus.history()
                if event.type in _AUTO_EVENTS
            }
            self.assertEqual(
                set(published),
                {"run_auto_merged", "run_auto_merge_failed", "run_auto_pushed"},
            )
            self.assertTrue(published["run_auto_merged"].payload["reload_recommended"])
            self.assertEqual(published["run_auto_merged"].payload["target_branch"], "main")
            self.assertEqual(
                published["run_auto_merge_failed"].payload["error"],
                failed_payload["error"],
            )
            self.assertNotIn(
                "reload_recommended", published["run_auto_merge_failed"].payload
            )
            self.assertEqual(published["run_auto_pushed"].payload["remote"], "origin")
            self.assertEqual(published["run_auto_pushed"].payload["branch"], "main")

            team_messages = [
                message
                for message in hub.team_messages
                if message["sender_id"] == "system"
            ]
            self.assertEqual(len(team_messages), 3)
            self.assertTrue(all(msg["channel"] == "team" for msg in team_messages))
            self.assertIn("fusionados automáticamente", team_messages[0]["content"])
            self.assertIn("No se pudo fusionar", team_messages[1]["content"])
            self.assertIn("publicada", team_messages[2]["content"])
            self.assertIn("origin/main", team_messages[2]["content"])

    def test_web_server_streams_auto_merge_event_with_reload_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp) / "repo")
            hub = ChatHub(repo_root=repo, config=build_mock_config())
            server = create_web_server(hub, host="127.0.0.1", port=0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            sse_lines: list[str] = []

            def _read_sse() -> None:
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/api/events", timeout=5
                    ) as response:
                        for _ in range(20):
                            line = response.readline().decode("utf-8", errors="replace")
                            if not line:
                                break
                            sse_lines.append(line)
                            if line.startswith("data:") and '"type": "run_auto_merged"' in line:
                                break
                except OSError:
                    pass

            reader = threading.Thread(target=_read_sse, daemon=True)
            reader.start()
            time.sleep(0.1)
            try:
                hub.handle_orchestrator_event(
                    "run_auto_merged",
                    {
                        "run_id": "run-sse",
                        "integration_branch": "agent-team/run-sse/integration",
                        "target_branch": "main",
                        "commit_sha": "1234567890abcdef",
                    },
                )
                reader.join(timeout=4)
                data_lines = [line for line in sse_lines if line.startswith("data:")]
                self.assertTrue(
                    any('"type": "run_auto_merged"' in line for line in data_lines)
                )
                merged_line = next(
                    line
                    for line in data_lines
                    if '"type": "run_auto_merged"' in line
                )
                self.assertIn('"reload_recommended": true', merged_line)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
