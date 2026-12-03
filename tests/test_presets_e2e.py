"""End-to-end tests with real git worktrees for all presets, escalation, review, and resume."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agent_team import git_ops
from agent_team.config import build_mock_config
from agent_team.models import AgentSpec, TeamConfig
from agent_team.presets import Orchestrator
from agent_team.prompts import collect_compact_tree, compact_diff_for_review


def _init_temp_git_repo(root: Path) -> Path:
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test Bot"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(root), check=True)
    (root / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
    subprocess.run(["git", "commit", "-m", "initial commit"], cwd=str(root), check=True, capture_output=True)
    return root


class PresetsE2ETests(unittest.TestCase):
    def test_lead_workers_parallel_dag_preserves_main_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_temp_git_repo(Path(tmp))
            cfg = build_mock_config(preset="lead-workers")
            orch = Orchestrator(repo_root=repo, config=cfg, log=lambda _: None)
            state = orch.run("Build parallel modules and integrate them")

            self.assertEqual(state.status, "completed")
            self.assertEqual(len(state.tasks), 3)
            for ts in state.tasks.values():
                self.assertEqual(ts.status, "completed")
                self.assertTrue(ts.merged)

            # Main working tree must remain completely untouched
            self.assertFalse((repo / "agent_output_core-module.txt").exists())
            self.assertFalse(git_ops.has_uncommitted_changes(repo))

            # Integration worktree must contain ALL merged task artifacts
            int_wt = Path(state.integration_worktree)
            self.assertTrue((int_wt / "agent_output_core-module.txt").is_file())
            self.assertTrue((int_wt / "agent_output_helper-module.txt").is_file())
            self.assertTrue((int_wt / "agent_output_integration-summary.txt").is_file())

            # Cleanup removes temporary worktrees cleanly
            orch.cleanup(state.run_id, delete_branches=True)
            self.assertFalse(int_wt.exists())
            self.assertFalse(git_ops.branch_exists(repo, state.integration_branch))

    def test_automatic_escalation_after_verify_failures_and_review_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_temp_git_repo(Path(tmp))

            # Verify command checks that target.txt contains "FIXED_BY_ESCALATOR"
            verify_cmd = (
                f'{sys.executable} -c '
                '"import pathlib, sys; p = pathlib.Path(\'target.txt\'); '
                'sys.exit(0 if p.is_file() and \'FIXED_BY_ESCALATOR\' in p.read_text() else 1)"'
            )

            cfg = TeamConfig(
                preset="lead-workers",
                max_parallel=1,
                max_attempts=4,
                escalate_after=2,
                review_enabled=True,
                verify_cmds=[verify_cmd],
                roles={
                    "lead": "lead_mock",
                    "worker": "weak_worker",
                    "escalator": "strong_escalator",
                    "reviewer": "strict_reviewer",
                },
                agents={
                    "lead_mock": AgentSpec(
                        name="lead_mock",
                        adapter="mock",
                        mock_script={
                            "tasks": [
                                {
                                    "id": "fix-bug",
                                    "title": "Fix bug in target.txt",
                                    "description": "Write FIXED_BY_ESCALATOR to target.txt",
                                    "depends_on": [],
                                }
                            ]
                        },
                    ),
                    "weak_worker": AgentSpec(
                        name="weak_worker",
                        adapter="mock",
                        mock_script={
                            "fail_attempts": [1, 2],
                            "broken_files": {"target.txt": "BROKEN\n"},
                        },
                    ),
                    "strong_escalator": AgentSpec(
                        name="strong_escalator",
                        adapter="mock",
                        mock_script={"files": {"target.txt": "FIXED_BY_ESCALATOR\n"}},
                    ),
                    "strict_reviewer": AgentSpec(
                        name="strict_reviewer",
                        adapter="mock",
                        # Reject first passing attempt (attempt 3), approve attempt 4
                        mock_script={"reject_attempts": [3]},
                    ),
                },
            )

            orch = Orchestrator(repo_root=repo, config=cfg, log=lambda _: None)
            state = orch.run("Fix critical bug with escalation and review")

            self.assertEqual(state.status, "completed")
            ts = state.tasks["fix-bug"]
            self.assertEqual(ts.status, "completed")
            self.assertEqual(len(ts.attempts), 4)
            # Attempts 1 & 2 ran worker and failed verify
            self.assertEqual([a.role for a in ts.attempts[:2]], ["worker", "worker"])
            self.assertEqual([a.status for a in ts.attempts[:2]], ["verify_failed", "verify_failed"])
            # Attempt 3 escalated to escalator, passed verify, rejected by reviewer
            self.assertEqual(ts.attempts[2].role, "escalator")
            self.assertEqual(ts.attempts[2].agent_name, "strong_escalator")
            self.assertEqual(ts.attempts[2].status, "review_rejected")
            # Attempt 4 escalated to escalator, passed verify and approved by reviewer
            self.assertEqual(ts.attempts[3].role, "escalator")
            self.assertEqual(ts.attempts[3].status, "passed")

    def test_blocked_downstream_when_upstream_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_temp_git_repo(Path(tmp))
            cfg = TeamConfig(
                preset="lead-workers",
                max_parallel=2,
                max_attempts=1,
                escalate_after=1,
                review_enabled=False,
                verify_cmds=[f"{sys.executable} -c \"import sys; sys.exit(1)\""],
                roles={"lead": "m_lead", "worker": "m_worker"},
                agents={
                    "m_lead": AgentSpec(
                        name="m_lead",
                        adapter="mock",
                        mock_script={
                            "tasks": [
                                {"id": "step-1", "title": "Step 1", "description": "fails"},
                                {
                                    "id": "step-2",
                                    "title": "Step 2",
                                    "description": "blocked",
                                    "depends_on": ["step-1"],
                                },
                            ]
                        },
                    ),
                    "m_worker": AgentSpec(name="m_worker", adapter="mock"),
                },
            )
            orch = Orchestrator(repo_root=repo, config=cfg, log=lambda _: None)
            state = orch.run("Trigger failure cascade")
            self.assertEqual(state.status, "failed")
            self.assertEqual(state.tasks["step-1"].status, "failed")
            self.assertEqual(state.tasks["step-2"].status, "blocked")

    def test_pipeline_preset_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_temp_git_repo(Path(tmp))
            cfg = build_mock_config(preset="pipeline")
            orch = Orchestrator(repo_root=repo, config=cfg, log=lambda _: None)
            state = orch.run("Add structured healthcheck endpoint")

            self.assertEqual(state.status, "completed")
            self.assertIn("Mock Specification", state.spec_markdown)
            self.assertEqual(state.tasks["implement"].status, "completed")
            self.assertTrue((Path(state.integration_worktree) / "agent_output_implement.txt").is_file())

    def test_tournament_preset_selects_and_merges_winner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_temp_git_repo(Path(tmp))
            cfg = TeamConfig(
                preset="tournament",
                max_parallel=2,
                max_attempts=1,
                roles={"judge": "judge_agent"},
                tournament_candidates=["cand_a", "cand_b"],
                agents={
                    "cand_a": AgentSpec(
                        name="cand_a",
                        adapter="mock",
                        mock_script={"files": {"solution.txt": "from candidate A\n"}},
                    ),
                    "cand_b": AgentSpec(
                        name="cand_b",
                        adapter="mock",
                        mock_script={"files": {"solution.txt": "from candidate B (cleaner)\n"}},
                    ),
                    "judge_agent": AgentSpec(
                        name="judge_agent",
                        adapter="mock",
                        mock_script={
                            "winner_task_id": "candidate-2-cand_b",
                            "rationale": "Candidate B produced a cleaner implementation.",
                        },
                    ),
                },
            )
            orch = Orchestrator(repo_root=repo, config=cfg, log=lambda _: None)
            state = orch.run("Solve hard optimization problem")

            self.assertEqual(state.status, "completed")
            self.assertEqual(state.winner_task_id, "candidate-2-cand_b")
            content = (Path(state.integration_worktree) / "solution.txt").read_text(encoding="utf-8")
            self.assertEqual(content, "from candidate B (cleaner)\n")

    def test_resume_continues_interrupted_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_temp_git_repo(Path(tmp))
            cfg = build_mock_config(preset="lead-workers")
            orch = Orchestrator(repo_root=repo, config=cfg, log=lambda _: None)
            first = orch.run("Initial run")
            self.assertEqual(first.status, "completed")

            # Simulate interruption: reset last task to running and clear its merged flag
            persisted = orch.store.load_state(first.run_id)
            persisted.status = "running"
            last_task = persisted.tasks["integration-summary"]
            last_task.status = "running"
            last_task.attempts = []
            last_task.merged = False
            orch.store.save_state(persisted)

            resumed = orch.resume(first.run_id)
            self.assertEqual(resumed.status, "completed")
            # Already completed tasks must NOT have been re-executed
            self.assertEqual(len(resumed.tasks["core-module"].attempts), 1)
            self.assertEqual(resumed.tasks["integration-summary"].status, "completed")

    def test_merge_conflict_resets_and_recovers_via_escalator(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_temp_git_repo(Path(tmp))
            # Create a shared file that two parallel tasks will both touch
            (repo / "shared.txt").write_text("base\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-m", "add shared"], cwd=str(repo), check=True, capture_output=True)

            cfg = TeamConfig(
                preset="lead-workers",
                max_parallel=2,
                max_attempts=3,
                escalate_after=1,
                review_enabled=False,
                roles={
                    "lead": "lead_m",
                    "worker": "conflict_worker",
                    "escalator": "resolver_esc",
                },
                agents={
                    "lead_m": AgentSpec(
                        name="lead_m",
                        adapter="mock",
                        mock_script={
                            "tasks": [
                                {"id": "t-one", "title": "Edit shared A", "description": "A"},
                                {"id": "t-two", "title": "Edit shared B", "description": "B"},
                            ]
                        },
                    ),
                    "conflict_worker": AgentSpec(
                        name="conflict_worker",
                        adapter="mock",
                        mock_script={
                            "files_by_task": {
                                "t-one": {"shared.txt": "line from task one\n"},
                                "t-two": {"shared.txt": "line from task two\n"},
                            }
                        },
                    ),
                    "resolver_esc": AgentSpec(
                        name="resolver_esc",
                        adapter="mock",
                        mock_script={
                            "files": {"shared.txt": "line from task one\nline from task two\n"}
                        },
                    ),
                },
            )
            orch = Orchestrator(repo_root=repo, config=cfg, log=lambda _: None)
            state = orch.run("Resolve parallel edits cleanly")

            self.assertEqual(state.status, "completed")
            # Whichever task hit the merge conflict must have recovered cleanly
            merged_content = (Path(state.integration_worktree) / "shared.txt").read_text(encoding="utf-8")
            self.assertIn("task one", merged_content)
            self.assertIn("task two", merged_content)

    def test_token_optimization_single_final_review_and_fixup_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_temp_git_repo(Path(tmp))
            cfg = TeamConfig(
                preset="lead-workers",
                max_parallel=4,
                max_attempts=3,
                escalate_after=2,
                review_enabled=True,
                review_mode="auto",
                roles={
                    "lead": "lead_m",
                    "worker": "worker_m",
                    "escalator": "mid_esc",
                    "reviewer": "mid_rev",
                },
                agents={
                    "lead_m": AgentSpec(name="lead_m", adapter="mock"),
                    "worker_m": AgentSpec(name="worker_m", adapter="mock"),
                    "mid_esc": AgentSpec(name="mid_esc", adapter="mock"),
                    # Reject round 1 final review -> triggers cheap worker fixup -> incremental round 2 approves!
                    "mid_rev": AgentSpec(
                        name="mid_rev",
                        adapter="mock",
                        mock_script={"reject_final_attempts": [1]},
                    ),
                },
            )
            orch = Orchestrator(repo_root=repo, config=cfg, log=lambda _: None)
            state = orch.run("Build 3 parallel modules with single final review")

            self.assertEqual(state.status, "completed")
            # Auto review mode resolves to single integrated final review for multi-task runs
            self.assertEqual(state.review_mode, "final")
            self.assertIsNotNone(state.final_review)
            self.assertTrue(state.final_review["approved"])
            self.assertEqual(state.final_review["round"], 2)
            # Frontier Lead was ONLY invoked once (never called again during fixup!)
            self.assertEqual(state.token_usage["lead"]["calls"], 1)
            # Reviewer was called twice (round 1 full + round 2 incremental), NOT per-task (which would be 3+)
            self.assertEqual(state.token_usage["reviewer"]["calls"], 2)
            # Workers did the 3 parallel tasks + 1 targeted fixup commit
            self.assertEqual(state.token_usage["worker"]["calls"], 4)
            # Fixup artifact was merged into integration worktree
            self.assertTrue((Path(state.integration_worktree) / "agent_output_review-fix-1.txt").is_file())

    def test_final_review_cannot_approve_failing_integration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_temp_git_repo(Path(tmp))
            cfg = build_mock_config(preset="lead-workers")
            cfg.review_mode = "final"
            cfg.verify_cmds = [
                f'"{sys.executable}" -c "from pathlib import Path; '
                "raise SystemExit(Path.cwd().name == '_integration')\""
            ]
            orch = Orchestrator(repo_root=repo, config=cfg, log=lambda _: None)
            state = orch.run("Exercise failing integrated verification")

            self.assertTrue(all(t.attempts[-1].verify_passed for t in state.tasks.values()))
            self.assertEqual(state.status, "failed")
            self.assertFalse(state.final_review["approved"])
            self.assertIn("Integrated verification failed", state.error)

    def test_final_review_completes_after_fixup_passes_integrated_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_temp_git_repo(Path(tmp))
            cfg = build_mock_config(preset="lead-workers")
            cfg.review_mode = "final"
            cfg.verify_cmds = [
                f'"{sys.executable}" -c "from pathlib import Path; '
                "raise SystemExit(Path.cwd().name == '_integration' and "
                "not Path('agent_output_review-fix-1.txt').is_file())\""
            ]
            orch = Orchestrator(repo_root=repo, config=cfg, log=lambda _: None)
            state = orch.run("Exercise repaired integrated verification")

            self.assertEqual(state.status, "completed")
            self.assertTrue(state.final_review["approved"])
            self.assertEqual(state.final_review["round"], 2)
            self.assertTrue((Path(state.integration_worktree) / "agent_output_review-fix-1.txt").is_file())

    def test_compact_tree_and_diff_compactor_strip_noise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src" / "app.py").write_text("print(1)\n", encoding="utf-8")
            (root / "src" / "util.py").write_text("x = 2\n", encoding="utf-8")
            (root / "package-lock.json").write_text("{}", encoding="utf-8")
            (root / "bundle.min.js").write_text("var a=1;", encoding="utf-8")

            tree = collect_compact_tree(root)
            self.assertIn("src/: app.py, util.py", tree)
            self.assertNotIn("package-lock.json", tree)
            self.assertNotIn("bundle.min.js", tree)

            raw_diff = (
                "diff --git a/package-lock.json b/package-lock.json\n"
                "index 111..222 100644\n"
                "--- a/package-lock.json\n"
                "+++ b/package-lock.json\n"
                "@@ -1 +1 @@\n"
                "-old lock blob\n"
                "+new lock blob\n"
                "diff --git a/src/app.py b/src/app.py\n"
                "index 333..444 100644\n"
                "--- a/src/app.py\n"
                "+++ b/src/app.py\n"
                "@@ -1 +1 @@\n"
                "-print(1)\n"
                "+print(42)\n"
            )
            compacted = compact_diff_for_review(raw_diff)
            self.assertIn("package-lock.json (+1/-1) [hunks omitted: generated/lockfile]", compacted)
            self.assertNotIn("new lock blob", compacted)
            self.assertIn("=== src/app.py ===", compacted)
            self.assertIn("+print(42)", compacted)


if __name__ == "__main__":
    unittest.main()
