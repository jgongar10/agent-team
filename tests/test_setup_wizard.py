"""Automated tests for the interactive `agent-team setup` / `menu` wizard."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_team.config import load_config
from agent_team.setup_wizard import (
    AgentDraft,
    WizardIO,
    WizardState,
    detect_verify_suggestions,
    render_team_toml,
    run_setup_wizard,
)


def _init_git_repo(root: Path) -> Path:
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Wizard Test"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.email", "wiz@example.com"], cwd=str(root), check=True)
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_ok.py").write_text("import unittest\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)
    return root


class SetupWizardTests(unittest.TestCase):
    def test_full_interactive_wizard_with_cli_and_http_agents_and_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))

            # Script every prompt in order from Step 1 to Step 8
            answers = iter(
                [
                    # Paso 1: repo, AGENTS.md, workflow
                    "",          # default repo path
                    "s",         # AGENTS.md
                    "s",         # GitHub workflow
                    # Paso 2: preset & policies
                    "1",         # lead-workers
                    "HEAD",      # base_ref
                    "4",         # max_parallel
                    "5",         # max_attempts
                    "2",         # escalate_after
                    "s",         # review_enabled
                    "s",         # auto_merge_integration
                    "n",         # fail_fast
                    "n",         # cleanup_worktrees
                    # Paso 3: agents -> agent 1 (CLI claude)
                    "1",         # adapter: cli
                    "claude",    # preset: claude
                    "claude-sonnet-4",  # model
                    "900",       # timeout
                    "lead_claude",      # alias
                    # menu after 1st agent -> add 2nd agent (HTTP openrouter)
                    "2",         # add another agent
                    "2",         # adapter: http
                    "openrouter",  # preset: openrouter
                    "anthropic/claude-sonnet-4",  # model
                    "0.0",       # temperature
                    "240",       # timeout
                    "rev_or",    # alias
                    # menu after 2nd agent -> continue
                    "1",         # continue
                    # Paso 4: roles (lead, spec, worker, escalator, reviewer, judge) + tournament
                    "lead_claude",  # lead
                    "lead_claude",  # spec
                    "rev_or",       # worker
                    "lead_claude",  # escalator
                    "rev_or",       # reviewer
                    "rev_or",       # judge
                    "1,2",          # tournament candidates
                    # Paso 5: verify commands (auto-detected tests/ -> accept, add custom, finish)
                    "s",            # accept detected verify command
                    "n",            # don't clear list
                    "ruff check .", # extra custom verify command
                    "",             # finish adding verify commands
                    "180",          # verify timeout
                    # Paso 6: review & save
                    "1",            # save
                    # Paso 8: doctor + dry-run
                    "s",            # run doctor
                    "s",            # run dry-run smoke test
                ]
            )
            transcript: list[str] = []

            def fake_input(prompt: str) -> str:
                transcript.append(prompt)
                return next(answers)

            io = WizardIO(input_fn=fake_input, output_fn=transcript.append, use_color=False)
            code = run_setup_wizard(repo, io=io)

            self.assertEqual(code, 0, "\n".join(transcript[-30:]))
            cfg_path = repo / ".agent-team" / "team.toml"
            self.assertTrue(cfg_path.is_file())
            self.assertTrue((repo / "AGENTS.md").is_file())
            self.assertTrue((repo / ".github" / "workflows" / "agent-team.yml").is_file())

            loaded = load_config(cfg_path)
            self.assertEqual(loaded.preset, "lead-workers")
            self.assertEqual(loaded.max_parallel, 4)
            self.assertEqual(loaded.max_attempts, 5)
            self.assertEqual(loaded.escalate_after, 2)
            self.assertEqual(loaded.verify_timeout_seconds, 180)
            self.assertIn("ruff check .", loaded.verify_cmds)
            self.assertEqual(loaded.roles["lead"], "lead_claude")
            self.assertEqual(loaded.roles["worker"], "rev_or")
            self.assertEqual(loaded.roles["reviewer"], "rev_or")
            self.assertEqual(loaded.tournament_candidates, ["lead_claude", "rev_or"])
            self.assertEqual(loaded.agents["lead_claude"].preset, "claude")
            self.assertEqual(loaded.agents["rev_or"].preset, "openrouter")

            full_output = "\n".join(transcript)
            self.assertIn("Smoke test completado", full_output)

    def test_cancel_in_review_writes_no_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            answers = iter(
                [
                    "", "n", "n",                      # step 1
                    "2", "", "", "", "", "n", "", "", "",  # step 2 (pipeline, no review)
                    "3", "m1", "1",                    # step 3 (mock agent + continue)
                    "1", "1", "1", "1", "1",           # step 4 (roles, reviewer skipped)
                    "n", "", "",                       # step 5 (reject detected, no custom, default timeout)
                    "6",                               # step 6 -> cancel
                ]
            )
            io = WizardIO(input_fn=lambda _: next(answers), output_fn=lambda _: None, use_color=False)
            code = run_setup_wizard(repo, io=io)
            self.assertEqual(code, 0)
            self.assertFalse((repo / ".agent-team" / "team.toml").exists())

    def test_keyboard_interrupt_returns_130_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))

            def abort_input(_prompt: str) -> str:
                raise KeyboardInterrupt()

            io = WizardIO(input_fn=abort_input, output_fn=lambda _: None, use_color=False)
            code = run_setup_wizard(repo, io=io)
            self.assertEqual(code, 130)

    def test_render_team_toml_round_trips_custom_cli_and_custom_http(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = WizardState(
                repo_root=root,
                preset="tournament",
                verify_cmds=['python3 -c "print(1)"'],
                agents={
                    "custom_cli": AgentDraft(
                        name="custom_cli",
                        adapter="cli",
                        command=["my-cli", "--file", "{prompt_file}"],
                        input_mode="file",
                        timeout_seconds=300,
                    ),
                    "custom_anth": AgentDraft(
                        name="custom_anth",
                        adapter="http",
                        api_base="https://api.anthropic.com/v1",
                        api_key_env="ANTHROPIC_API_KEY",
                        api_style="anthropic",
                        model="claude-sonnet-4-20250514",
                        temperature=0.1,
                        timeout_seconds=180,
                    ),
                },
                roles={
                    "lead": "custom_anth",
                    "worker": "custom_cli",
                    "escalator": "custom_anth",
                    "reviewer": "custom_anth",
                    "judge": "custom_anth",
                },
                tournament_candidates=["custom_cli", "custom_anth"],
            )
            rendered = render_team_toml(state)
            cfg_file = root / "team.toml"
            cfg_file.write_text(rendered, encoding="utf-8")
            loaded = load_config(cfg_file)
            self.assertEqual(loaded.preset, "tournament")
            self.assertEqual(loaded.agents["custom_cli"].input_mode, "file")
            self.assertEqual(loaded.agents["custom_anth"].api_style, "anthropic")
            self.assertEqual(loaded.verify_cmds, ['python3 -c "print(1)"'])

    def test_global_mode_saves_to_xdg_config_with_antigravity(self) -> None:
        old_xdg = os.environ.get("XDG_CONFIG_HOME")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                xdg = Path(tmp) / "xdg"
                os.environ["XDG_CONFIG_HOME"] = str(xdg)
                answers = iter(
                    [
                        # Paso 2: policies (accept defaults)
                        "1", "", "", "", "", "", "", "", "",
                        # Paso 3: agent 1 -> cli antigravity
                        "1", "antigravity", "", "600", "agy_lead",
                        # add agent 2 -> cli opencode
                        "2", "1", "opencode", "", "600", "opencode_worker",
                        # continue
                        "1",
                        # Paso 4: roles + tournament
                        "agy_lead", "agy_lead", "opencode_worker", "agy_lead", "agy_lead", "agy_lead", "1,2",
                        # Paso 5: verify (none + default timeout)
                        "", "",
                        # Paso 6: save
                        "1",
                        # Paso 8: doctor
                        "s",
                    ]
                )
                io = WizardIO(input_fn=lambda _: next(answers), output_fn=lambda _: None, use_color=False)
                code = run_setup_wizard(Path(tmp), global_mode=True, io=io)
                self.assertEqual(code, 0)

                global_cfg = xdg / "agent-team" / "team.toml"
                self.assertTrue(global_cfg.is_file())
                # Must not pollute target dir with AGENTS.md or .github
                self.assertFalse((Path(tmp) / "AGENTS.md").exists())
                self.assertFalse((Path(tmp) / ".github").exists())

                loaded = load_config(global_cfg)
                self.assertEqual(loaded.agents["agy_lead"].preset, "antigravity")
                self.assertEqual(loaded.agents["agy_lead"].command[0], "agy")
                self.assertEqual(loaded.roles["worker"], "opencode_worker")
        finally:
            if old_xdg is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = old_xdg

    def test_detect_verify_suggestions_for_node_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package.json").write_text(
                json.dumps({"scripts": {"test": "vitest", "lint": "eslint ."}}),
                encoding="utf-8",
            )
            detected = detect_verify_suggestions(root)
            self.assertEqual(detected, ["npm run lint", "npm test"])


if __name__ == "__main__":
    unittest.main()
