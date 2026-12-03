"""Offline tests for 0-token scope/diff guardrails, integrated verify gate, and tool-less review."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_team import git_ops
from agent_team.adapters.base import AgentAdapter, AgentRequest, AgentResponse
from agent_team.adapters.cli import CLIAdapter
from agent_team.config import load_config, save_config
from agent_team.models import AgentSpec, TaskSpec, TeamConfig
from agent_team.presets import Orchestrator
from agent_team.verifier import validate_worktree_changes


def _init_git_repo(root: Path) -> Path:
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@local"], cwd=str(root), check=True, capture_output=True)
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    (root / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "other.py").write_text("OTHER = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)
    return root


class VerificationGuardrailsTests(unittest.TestCase):
    def test_validate_worktree_changes_exact_prefix_glob_and_empty(self) -> None:
        # Empty diff rejected when scope_files expects changes
        ok, err = validate_worktree_changes([], ["src/foo.py"])
        self.assertFalse(ok)
        self.assertIn("No files were modified", err)

        # Empty diff allowed when scope_files is empty
        ok, err = validate_worktree_changes([], [])
        self.assertTrue(ok)
        self.assertEqual(err, "")

        # Exact, directory prefix, and glob patterns pass
        ok, err = validate_worktree_changes(
            ["src/foo.py", "tests/test_foo.py", "docs/guide/intro.md"],
            ["./src/foo.py", "tests/test_*.py", "docs/"],
        )
        self.assertTrue(ok, err)

        # Out-of-scope edits are rejected with concrete filenames
        ok, err = validate_worktree_changes(
            ["src/foo.py", "src/secret_other.py"],
            ["src/foo.py"],
        )
        self.assertFalse(ok)
        self.assertIn("src/secret_other.py", err)
        self.assertIn("Out-of-scope", err)

    def test_cli_adapter_disables_tools_for_antigravity_and_claude(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pfile = root / "prompt.md"
            pfile.write_text("review diff", encoding="utf-8")

            # 1. Antigravity preset: allow_tools=False -> --mode plan + permissions.deny
            agy_spec = AgentSpec(
                name="agy_rev",
                adapter="cli",
                preset="antigravity",
                command=["agy", "--output-format", "text", "--mode", "auto", "-p"],
                input_mode="arg",
                env={"AGENT_TEAM_AGY_MODEL_PROVIDER": "gemini"},
            )
            agy_adapter = CLIAdapter(agy_spec)
            req_no_tools = AgentRequest(
                role="reviewer",
                prompt="audit",
                prompt_file=pfile,
                workdir=root,
                allow_file_edits=False,
                allow_tools=False,
            )
            argv = agy_adapter._render_command(req_no_tools, streaming=True)
            self.assertIn("--mode", argv)
            self.assertEqual(argv[argv.index("--mode") + 1], "plan")
            self.assertIn("--settings", argv)
            settings_obj = json.loads(argv[argv.index("--settings") + 1])
            self.assertEqual(settings_obj.get("modelProvider"), "gemini")
            deny_rules = settings_obj.get("permissions", {}).get("deny", [])
            self.assertIn("read_file(*)", deny_rules)
            self.assertIn("command(*)", deny_rules)
            self.assertIn("write_file(*)", deny_rules)

            # With allow_tools=True, mode stays auto and no deny rules injected
            req_tools = AgentRequest(
                role="worker",
                prompt="code",
                prompt_file=pfile,
                workdir=root,
                allow_file_edits=True,
                allow_tools=True,
            )
            argv_tools = agy_adapter._render_command(req_tools, streaming=True)
            self.assertEqual(argv_tools[argv_tools.index("--mode") + 1], "auto")
            settings_tools = json.loads(argv_tools[argv_tools.index("--settings") + 1])
            self.assertNotIn("permissions", settings_tools)

            # 2. Claude preset: allow_tools=False -> --tools ""
            claude_spec = AgentSpec(
                name="claude_rev",
                adapter="cli",
                preset="claude",
                command=["claude", "-p", "--output-format", "text"],
                input_mode="stdin",
            )
            claude_adapter = CLIAdapter(claude_spec)
            c_argv = claude_adapter._render_command(req_no_tools, streaming=True)
            self.assertIn("--tools", c_argv)
            self.assertEqual(c_argv[c_argv.index("--tools") + 1], "")

    def test_executor_catches_lying_empty_worker_and_out_of_scope_worker_at_zero_tokens(self) -> None:
        reviewer_calls: list[AgentRequest] = []

        class ScriptedAdapter(AgentAdapter):
            def invoke(self, request: AgentRequest) -> AgentResponse:
                if request.role == "reviewer":
                    reviewer_calls.append(request)
                    return AgentResponse(
                        ok=True,
                        output=json.dumps({"approved": True, "summary": "OK", "issues": []}),
                        exit_code=0,
                    )
                if request.role == "worker":
                    if request.attempt == 1:
                        # Lying worker: claims success without touching any file!
                        return AgentResponse(ok=True, output="All done!", exit_code=0, summary="All done!")
                    if request.attempt == 2:
                        # Drifting worker: edits target AND an unrelated out-of-scope file!
                        (request.workdir / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
                        (request.workdir / "other.py").write_text("BROKEN = 999\n", encoding="utf-8")
                        return AgentResponse(ok=True, output="Updated files", exit_code=0, summary="Updated")
                    # Attempt 3: reverts unrelated file and keeps only scoped change
                    git_ops.run_git(request.workdir, ["checkout", "--", "other.py"])
                    (request.workdir / "app.py").write_text("VALUE = 3\n", encoding="utf-8")
                    return AgentResponse(ok=True, output="Fixed scope", exit_code=0, summary="Fixed scope")
                return AgentResponse(ok=True, output="{}", exit_code=0)

        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            cfg = TeamConfig(
                preset="lead-workers",
                max_attempts=4,
                escalate_after=3,
                review_enabled=True,
                review_mode="per_task",
                enforce_scope=True,
                auto_merge_target=False,
                roles={"lead": "l", "worker": "w", "reviewer": "r"},
                agents={
                    "l": AgentSpec(name="l", adapter="mock"),
                    "w": AgentSpec(name="w", adapter="mock"),
                    "r": AgentSpec(name="r", adapter="mock"),
                },
            )
            task = TaskSpec(
                id="edit-app",
                title="Update app.py",
                description="Change VALUE in app.py",
                scope_files=["app.py"],
            )
            orch = Orchestrator(repo_root=repo, config=cfg, log=lambda _: None)
            with mock.patch("agent_team.scheduler.create_adapter", side_effect=lambda s: ScriptedAdapter(s)):
                state = orch.run("Update app.py", preplanned_tasks=("Single task", [task]))

            self.assertEqual(state.status, "completed")
            attempts = state.tasks["edit-app"].attempts
            self.assertEqual([a.status for a in attempts], ["scope_failed", "scope_failed", "passed"])
            self.assertIn("No files were modified", attempts[0].feedback)
            self.assertIn("other.py", attempts[1].feedback)
            # Reviewer was NEVER called on the 2 bad attempts — only once on the valid attempt!
            self.assertEqual(len(reviewer_calls), 1)
            self.assertFalse(reviewer_calls[0].allow_tools)

    def test_final_review_runs_integrated_verify_before_spending_reviewer_tokens(self) -> None:
        reviewer_calls: list[AgentRequest] = []

        class IntegrationFixAdapter(AgentAdapter):
            def invoke(self, request: AgentRequest) -> AgentResponse:
                if request.role == "reviewer":
                    reviewer_calls.append(request)
                    return AgentResponse(
                        ok=True,
                        output=json.dumps({"approved": True, "summary": "Clean integration", "issues": []}),
                        exit_code=0,
                    )
                if request.task_id == "task-a":
                    (request.workdir / "a.txt").write_text("A\n", encoding="utf-8")
                    return AgentResponse(ok=True, output="wrote a", exit_code=0, summary="wrote a")
                if request.task_id == "task-b":
                    (request.workdir / "b.txt").write_text("B\n", encoding="utf-8")
                    return AgentResponse(ok=True, output="wrote b", exit_code=0, summary="wrote b")
                if request.task_id.startswith("review-fix-"):
                    # Cheap worker fixes the integration check without Reviewer ever having been called!
                    (request.workdir / "combined.txt").write_text("A+B\n", encoding="utf-8")
                    return AgentResponse(ok=True, output="fixed integration", exit_code=0, summary="fixed")
                return AgentResponse(ok=True, output="{}", exit_code=0)

        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            # Task A checks a.txt, Task B checks b.txt, and an integrated check requires combined.txt!
            # Wait: to simulate passing individual worktrees but failing on integration, we make
            # task-a verify a.txt and task-b verify b.txt, while task-b's verify checks that if a.txt
            # ALSO exists then combined.txt must exist!
            cross_check = (
                "python3 -c \"import pathlib, sys; "
                "sys.exit(1 if (pathlib.Path('a.txt').exists() and pathlib.Path('b.txt').exists() "
                "and not pathlib.Path('combined.txt').exists()) else 0)\""
            )
            cfg = TeamConfig(
                preset="lead-workers",
                max_parallel=2,
                max_attempts=2,
                review_enabled=True,
                review_mode="final",
                auto_merge_target=False,
                roles={"lead": "l", "worker": "w", "reviewer": "r"},
                agents={
                    "l": AgentSpec(name="l", adapter="mock"),
                    "w": AgentSpec(name="w", adapter="mock"),
                    "r": AgentSpec(name="r", adapter="mock"),
                },
            )
            tasks = [
                TaskSpec(id="task-a", title="Write A", description="Write a.txt", scope_files=["a.txt"], verify_cmds=[cross_check]),
                TaskSpec(id="task-b", title="Write B", description="Write b.txt", scope_files=["b.txt"], verify_cmds=[cross_check]),
            ]
            orch = Orchestrator(repo_root=repo, config=cfg, log=lambda _: None)
            with (
                mock.patch("agent_team.scheduler.create_adapter", side_effect=lambda s: IntegrationFixAdapter(s)),
                mock.patch("agent_team.presets.create_adapter", side_effect=lambda s: IntegrationFixAdapter(s)),
            ):
                state = orch.run("Build A and B", preplanned_tasks=("Parallel A+B", tasks))

            self.assertEqual(state.status, "completed")
            # Reviewer was invoked ONLY ONCE (after cheap worker fixed the integration failure),
            # NOT on round 1 when integration verification failed!
            self.assertEqual(len(reviewer_calls), 1)
            self.assertFalse(reviewer_calls[0].allow_tools)
            self.assertTrue((Path(state.integration_worktree) / "combined.txt").is_file())

    def test_enforce_scope_roundtrips_in_team_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "team.toml"
            cfg = TeamConfig(
                enforce_scope=False,
                roles={"lead": "m", "worker": "m"},
                agents={"m": AgentSpec(name="m", adapter="mock")},
            )
            save_config(cfg, path)
            reloaded = load_config(path)
            self.assertFalse(reloaded.enforce_scope)


if __name__ == "__main__":
    unittest.main()
