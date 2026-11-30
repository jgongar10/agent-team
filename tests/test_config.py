"""Tests for team.toml loading, preset expansion, and validation."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from agent_team.config import ConfigError, find_config_path, load_config


class ConfigTests(unittest.TestCase):
    def test_load_mixed_cli_and_http_presets(self) -> None:
        toml_text = """
[team]
preset = "lead-workers"
max_parallel = 4
max_attempts = 5
escalate_after = 2

[verify]
commands = ["python3 -m unittest"]

[roles]
lead = "claude_lead"
worker = "codex_worker"
escalator = "claude_lead"
reviewer = "anthropic_rev"
judge = "ollama_local"

[tournament]
candidates = ["codex_worker", "ollama_local"]

[agents.claude_lead]
adapter = "cli"
preset = "claude"
model = "claude-sonnet-4"

[agents.codex_worker]
adapter = "cli"
preset = "codex"

[agents.anthropic_rev]
adapter = "http"
preset = "anthropic"
temperature = 0.0

[agents.ollama_local]
adapter = "http"
preset = "ollama"
model = "qwen2.5-coder:7b"
"""
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "team.toml"
            cfg_path.write_text(toml_text, encoding="utf-8")
            cfg = load_config(cfg_path)

            self.assertEqual(cfg.preset, "lead-workers")
            self.assertEqual(cfg.max_parallel, 4)
            self.assertEqual(cfg.verify_cmds, ["python3 -m unittest"])

            lead = cfg.agent_for_role("lead")
            self.assertEqual(lead.adapter, "cli")
            self.assertIn("--model", lead.command)
            self.assertIn("claude-sonnet-4", lead.command)

            rev = cfg.agent_for_role("reviewer")
            self.assertEqual(rev.adapter, "http")
            self.assertEqual(rev.api_style, "anthropic")
            self.assertEqual(rev.api_key_env, "ANTHROPIC_API_KEY")

            ollama = cfg.agent_for_role("judge")
            self.assertIsNone(ollama.api_key_env)
            self.assertEqual(ollama.api_base, "http://127.0.0.1:11434/v1")

    def test_rejects_unknown_role_target(self) -> None:
        toml_text = """
[team]
preset = "pipeline"

[roles]
worker = "nonexistent"

[agents.real_one]
adapter = "mock"
"""
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "team.toml"
            cfg_path.write_text(toml_text, encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(cfg_path)

    def test_rejects_invalid_preset(self) -> None:
        toml_text = """
[team]
preset = "chaos-mode"

[agents.a]
adapter = "mock"
"""
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "team.toml"
            cfg_path.write_text(toml_text, encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(cfg_path)

    def test_antigravity_preset_and_aliases(self) -> None:
        toml_text = """
[team]
preset = "pipeline"

[roles]
lead = "agy_main"
worker = "agy_alias"

[agents.agy_main]
adapter = "cli"
preset = "antigravity"
model = "gemini-4-neon-xhigh"

[agents.agy_alias]
adapter = "cli"
preset = "agy"
"""
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "team.toml"
            cfg_path.write_text(toml_text, encoding="utf-8")
            cfg = load_config(cfg_path)

            main_ag = cfg.agent_for_role("lead")
            self.assertEqual(main_ag.preset, "antigravity")
            self.assertEqual(main_ag.command[0], "agy")
            self.assertEqual(main_ag.input_mode, "arg")
            self.assertEqual(main_ag.command[-1], "-p")
            self.assertIn("--model", main_ag.command)
            self.assertIn("gemini-4-neon-xhigh", main_ag.command)

            alias_ag = cfg.agent_for_role("worker")
            self.assertEqual(alias_ag.preset, "antigravity")
            self.assertEqual(alias_ag.command[0], "agy")

    def test_find_config_path_checks_standard_locations_and_global_fallback(self) -> None:
        old_xdg = os.environ.get("XDG_CONFIG_HOME")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "repo"
                root.mkdir()
                xdg_dir = Path(tmp) / "xdg"
                os.environ["XDG_CONFIG_HOME"] = str(xdg_dir)

                with self.assertRaises(ConfigError):
                    find_config_path(root)

                # Global fallback
                global_cfg = xdg_dir / "agent-team" / "team.toml"
                global_cfg.parent.mkdir(parents=True)
                global_cfg.write_text("[agents.a]\nadapter='mock'\n", encoding="utf-8")
                self.assertEqual(find_config_path(root), global_cfg.resolve())

                # Project-local overrides global
                cfg_file = root / ".agent-team" / "team.toml"
                cfg_file.parent.mkdir(parents=True)
                cfg_file.write_text("[agents.a]\nadapter='mock'\n", encoding="utf-8")
                self.assertEqual(find_config_path(root), cfg_file.resolve())
        finally:
            if old_xdg is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = old_xdg


if __name__ == "__main__":
    unittest.main()
