"""Automated tests for the streamlined 4-step `agent-team setup` wizard."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_team.config import load_config
from agent_team.model_discovery import ModelOption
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


def _fake_discover(adapter: str, preset: str | None, **_kwargs):
    if preset == "antigravity":
        return (
            [
                ModelOption("gemini-4-neon-xhigh", "Gemini 4 Neon (XHigh)"),
                ModelOption("gemini-3.8-flash-high", "Gemini 3.8 Flash (High)"),
            ],
            "agy models",
        )
    if preset == "opencode":
        return (
            [
                ModelOption("opencode/claude-sonnet-5-5", ""),
                ModelOption("opencode/deepseek-v4.1-flash-free", ""),
                ModelOption("ollama/qwen3.5:9b", ""),
            ],
            "opencode models",
        )
    if preset == "openrouter":
        return (
            [
                ModelOption("anthropic/claude-sonnet-4", "Claude Sonnet 4"),
                ModelOption("deepseek/deepseek-chat-v3", "DeepSeek V3"),
            ],
            "openrouter /models",
        )
    return [ModelOption("default-model", "Default")], "sugeridos"


class SetupWizardTests(unittest.TestCase):
    def test_quick_4_step_lead_workers_with_model_filter_and_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            answers = iter(
                [
                    # Paso 1: destino (accept detected repo)
                    "",
                    # Paso 2: receta -> lead-workers (default)
                    "",
                    # Paso 3: Agente principal -> cli:antigravity, pick #1 (gemini-4-neon-xhigh)
                    "cli:antigravity",
                    "1",
                    # Paso 3: Agente trabajador -> cli:opencode, filter "flash", then Enter selects top match!
                    "cli:opencode",
                    "flash",
                    "",
                    # Paso 3: Agente intermedio (reviewer + escalator) -> cli:antigravity, pick #2 (flash-high)
                    "cli:antigravity",
                    "2",
                    # Paso 4: accept auto-detected verify commands
                    "s",
                    # Resumen -> 1 (Guardar y comprobar)
                    "1",
                    # Post-save: dry-run smoke test
                    "s",
                ]
            )
            transcript: list[str] = []

            def fake_input(prompt: str) -> str:
                transcript.append(prompt)
                return next(answers)

            io = WizardIO(input_fn=fake_input, output_fn=transcript.append, use_color=False)
            code = run_setup_wizard(repo, io=io, discover_models_fn=_fake_discover)

            self.assertEqual(code, 0, "\n".join(transcript[-30:]))
            cfg_path = repo / ".agent-team" / "team.toml"
            self.assertTrue(cfg_path.is_file())
            self.assertTrue((repo / "AGENTS.md").is_file())
            self.assertTrue((repo / ".github" / "workflows" / "agent-team.yml").is_file())

            loaded = load_config(cfg_path)
            self.assertEqual(loaded.preset, "lead-workers")
            # Best-practice 3-tier defaults automatically applied
            self.assertEqual(loaded.max_parallel, 6)
            self.assertEqual(loaded.max_attempts, 5)
            self.assertEqual(loaded.escalate_after, 3)
            self.assertTrue(loaded.review_enabled)
            self.assertEqual(loaded.review_mode, "auto")
            self.assertTrue(loaded.scout_enabled)
            # 3 tiers configured via live picker + filter
            self.assertEqual(loaded.agents["antigravity_lead"].model, "gemini-4-neon-xhigh")
            self.assertEqual(loaded.agents["opencode_worker"].model, "opencode/deepseek-v4.1-flash-free")
            self.assertEqual(loaded.agents["antigravity_reviewer"].model, "gemini-3.8-flash-high")
            self.assertEqual(loaded.roles["lead"], "antigravity_lead")
            self.assertEqual(loaded.roles["escalator"], "antigravity_reviewer")
            self.assertEqual(loaded.roles["reviewer"], "antigravity_reviewer")
            self.assertEqual(loaded.roles["worker"], "opencode_worker")
            self.assertIn("Smoke test completado", "\n".join(transcript))

    def test_global_mode_and_advanced_menu_override(self) -> None:
        old_xdg = os.environ.get("XDG_CONFIG_HOME")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                xdg = Path(tmp) / "xdg"
                os.environ["XDG_CONFIG_HOME"] = str(xdg)
                answers = iter(
                    [
                        # Paso 2: lead-workers
                        "1",
                        # Paso 3: lead = cli:antigravity (Enter = CLI default)
                        "cli:antigravity",
                        "",
                        # Paso 3: worker = http:openrouter, pick #2 (deepseek)
                        "http:openrouter",
                        "2",
                        # Paso 3: reviewer+escalator -> Enter reuses worker (2-tier fallback)
                        "",
                        # Resumen -> 3 (Ajustes avanzados)
                        "3",
                        # Advanced -> exec (change parallel=5, attempts=6, escalate=3)
                        "exec",
                        "main",
                        "5",
                        "6",
                        "3",
                        # Advanced -> flags (review=n, scout=n, auto_merge=s, fail_fast=s, cleanup=s)
                        "flags",
                        "n",
                        "n",
                        "s",
                        "s",
                        "s",
                        # Advanced -> back
                        "back",
                        # Resumen -> save
                        "save",
                    ]
                )
                io = WizardIO(input_fn=lambda _: next(answers), output_fn=lambda _: None, use_color=False)
                code = run_setup_wizard(Path(tmp), global_mode=True, io=io, discover_models_fn=_fake_discover)
                self.assertEqual(code, 0)

                global_cfg = xdg / "agent-team" / "team.toml"
                self.assertTrue(global_cfg.is_file())
                self.assertFalse((Path(tmp) / "AGENTS.md").exists())

                loaded = load_config(global_cfg)
                self.assertEqual(loaded.base_ref, "main")
                self.assertEqual(loaded.max_parallel, 5)
                self.assertEqual(loaded.max_attempts, 6)
                self.assertEqual(loaded.escalate_after, 3)
                self.assertFalse(loaded.review_enabled)
                self.assertFalse(loaded.scout_enabled)
                self.assertTrue(loaded.fail_fast)
                self.assertTrue(loaded.cleanup_worktrees)
                self.assertIsNone(loaded.agents["antigravity_lead"].model)
                self.assertEqual(loaded.agents["openrouter_worker"].model, "deepseek/deepseek-chat-v3")
                self.assertEqual(loaded.roles["reviewer"], "openrouter_worker")
                self.assertEqual(loaded.roles["escalator"], "openrouter_worker")
        finally:
            if old_xdg is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = old_xdg

    def test_cancel_in_summary_writes_no_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            answers = iter(
                [
                    "",           # repo path
                    "2",          # pipeline (1 agent)
                    "mock:mock",  # mock agent
                    "n",          # skip detected verify
                    "",           # no custom verify
                    "4",          # cancel
                ]
            )
            io = WizardIO(input_fn=lambda _: next(answers), output_fn=lambda _: None, use_color=False)
            code = run_setup_wizard(repo, io=io, discover_models_fn=_fake_discover)
            self.assertEqual(code, 0)
            self.assertFalse((repo / ".agent-team" / "team.toml").exists())

    def test_keyboard_interrupt_returns_130_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))

            def abort_input(_prompt: str) -> str:
                raise KeyboardInterrupt()

            io = WizardIO(input_fn=abort_input, output_fn=lambda _: None, use_color=False)
            code = run_setup_wizard(repo, io=io, discover_models_fn=_fake_discover)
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
