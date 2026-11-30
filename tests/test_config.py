"""Tests for team.toml loading, preset expansion, and validation."""

from __future__ import annotations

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

    def test_find_config_path_checks_standard_locations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ConfigError):
                find_config_path(root)
            cfg_file = root / ".agent-team" / "team.toml"
            cfg_file.parent.mkdir(parents=True)
            cfg_file.write_text("[agents.a]\nadapter='mock'\n", encoding="utf-8")
            self.assertEqual(find_config_path(root), cfg_file.resolve())


if __name__ == "__main__":
    unittest.main()
