"""Tests for official Antigravity CLI (`agy`) auth helpers and TeamConfig TOML persistence."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any

from agent_team.adapters.base import AgentRequest
from agent_team.adapters.cli import CLIAdapter
from agent_team.adapters.http import HTTPAdapter
from agent_team.agy_auth import (
    configure_agy_gemini_api_key,
    get_agy_status,
    launch_agy_login,
    parse_agy_usage_output,
)
from agent_team.config import build_agent_spec, load_config, save_config
from agent_team.models import TeamConfig


class AgyAuthAndConfigSaveTests(unittest.TestCase):
    def test_parse_agy_usage_tsv_and_spinner_text(self) -> None:
        tsv = (
            "Gemini Models\tWeekly Limit Remaining\t86%\t2026-12-08T18:54:38Z\n"
            "Claude and GPT models\tWeekly Limit Remaining\t97%\t2026-12-05T13:27:11Z\n"
        )
        parsed = parse_agy_usage_output(tsv)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["group"], "Gemini Models")
        self.assertEqual(parsed[0]["remaining"], "86%")
        self.assertEqual(parsed[1]["group"], "Claude and GPT models")
        self.assertEqual(parsed[1]["remaining"], "97%")

        aligned = (
            "\r⠋ Fetching usage...\rQuota:\n"
            "Gemini Models          Weekly Limit Remaining     84%   2026-12-08 CET\n"
        )
        parsed2 = parse_agy_usage_output(aligned)
        self.assertEqual(len(parsed2), 1)
        self.assertEqual(parsed2[0]["remaining"], "84%")

    def test_get_agy_status_oauth_unauthenticated_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"

            # 1. Missing binary
            st_missing = get_agy_status(settings_path=settings, binary_path="")
            self.assertFalse(st_missing["installed"])
            self.assertFalse(st_missing["authenticated"])

            # 2. Authenticated via OAuth with live quota + models
            def _ok_runner(argv: list[str], _timeout: float) -> tuple[int, str, str]:
                if argv[1] == "usage":
                    return (
                        0,
                        "Gemini Models\tWeekly Limit Remaining\t90%\t2026-12-08T18:00:00Z\n",
                        "",
                    )
                return (
                    0,
                    "gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)\ngemini-4-carbon-medium\tGemini 4 Carbon\n",
                    "",
                )

            st_ok = get_agy_status(
                settings_path=settings,
                binary_path="/usr/bin/agy",
                runner=_ok_runner,
                terminal_detector=lambda: ("ghostty", ["ghostty", "-e"]),
            )
            self.assertTrue(st_ok["installed"])
            self.assertTrue(st_ok["authenticated"])
            self.assertEqual(st_ok["auth_mode"], "oauth")
            self.assertEqual(st_ok["models_count"], 2)
            self.assertEqual(st_ok["quota"][0]["remaining"], "90%")
            self.assertEqual(st_ok["terminal"], "ghostty")

            # 3. Unauthenticated
            st_unauth = get_agy_status(
                settings_path=settings,
                binary_path="/usr/bin/agy",
                runner=lambda _argv, _t: (1, "", "Not logged in"),
                terminal_detector=lambda: None,
            )
            self.assertFalse(st_unauth["authenticated"])
            self.assertEqual(st_unauth["auth_mode"], "none")
            self.assertIn("Not logged in", st_unauth["detail"])

    def test_launch_agy_login_desktop_and_headless(self) -> None:
        launched_cmds: list[list[str]] = []

        def _fake_popen(argv: list[str], **_kwargs: Any) -> object:
            launched_cmds.append(argv)
            return object()

        res = launch_agy_login(
            switch_account=False,
            binary_path="/usr/bin/agy",
            terminal_detector=lambda: ("xdg-terminal-exec", ["xdg-terminal-exec"]),
            popen_fn=_fake_popen,
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["launched"])
        self.assertEqual(res["terminal"], "xdg-terminal-exec")
        self.assertEqual(launched_cmds[0][0], "xdg-terminal-exec")
        self.assertIn("/usr/bin/agy", launched_cmds[0][-1])

        res_headless = launch_agy_login(
            binary_path="/usr/bin/agy",
            terminal_detector=lambda: None,
        )
        self.assertFalse(res_headless["launched"])
        self.assertEqual(res_headless["command"], "agy")

    def test_configure_agy_gemini_api_key_preserves_settings_and_never_writes_secret(self) -> None:
        old_key = os.environ.get("GEMINI_API_KEY")
        try:
            os.environ.pop("GEMINI_API_KEY", None)
            with tempfile.TemporaryDirectory() as tmp:
                settings = Path(tmp) / "settings.json"
                settings.write_text(json.dumps({"colorScheme": "tokyo night"}), encoding="utf-8")

                enabled = configure_agy_gemini_api_key(
                    enabled=True,
                    api_key="AIza-test-only-token",
                    settings_path=settings,
                )
                self.assertTrue(enabled["ok"])
                self.assertEqual(enabled["model_provider"], "gemini")
                saved_text = settings.read_text(encoding="utf-8")
                self.assertNotIn("AIza-test-only-token", saved_text)
                saved_data = json.loads(saved_text)
                self.assertEqual(saved_data["colorScheme"], "tokyo night")
                self.assertEqual(saved_data["modelProvider"], "gemini")

                st = get_agy_status(settings_path=settings, binary_path="/usr/bin/agy")
                self.assertTrue(st["authenticated"])
                self.assertEqual(st["auth_mode"], "gemini_api_key")

                cleared = configure_agy_gemini_api_key(enabled=False, settings_path=settings)
                self.assertEqual(cleared["model_provider"], "")
                saved_after = json.loads(settings.read_text(encoding="utf-8"))
                self.assertNotIn("modelProvider", saved_after)
                self.assertEqual(saved_after["colorScheme"], "tokyo night")
        finally:
            if old_key is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = old_key

    def test_save_config_round_trips_3_tier_team_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "team.toml"
            cfg = TeamConfig(
                preset="lead-workers",
                max_parallel=7,
                max_attempts=5,
                escalate_after=3,
                review_enabled=True,
                review_mode="final",
                scout_enabled=True,
                roles={
                    "lead": "antigravity_lead",
                    "spec": "antigravity_lead",
                    "worker": "opencode_worker",
                    "escalator": "antigravity_reviewer",
                    "reviewer": "antigravity_reviewer",
                    "judge": "antigravity_reviewer",
                },
                agents={
                    "antigravity_lead": build_agent_spec(
                        "antigravity_lead",
                        {
                            "adapter": "cli",
                            "preset": "antigravity",
                            "model": "gemini-4-neon-xhigh",
                            "reasoning_effort": "xhigh",
                        },
                    ),
                    "opencode_worker": build_agent_spec(
                        "opencode_worker",
                        {
                            "adapter": "cli",
                            "preset": "opencode",
                            "model": "opencode/deepseek-v4.1-flash-free",
                            "reasoning_effort": "low",
                        },
                    ),
                    "antigravity_reviewer": build_agent_spec(
                        "antigravity_reviewer",
                        {
                            "adapter": "cli",
                            "preset": "antigravity",
                            "model": "gemini-4-carbon-medium",
                            "reasoning_effort": "medium",
                        },
                    ),
                },
            )
            save_config(cfg, cfg_path)
            loaded = load_config(cfg_path)
            self.assertEqual(loaded.max_parallel, 7)
            self.assertEqual(loaded.review_mode, "final")
            self.assertEqual(loaded.agents["antigravity_lead"].model, "gemini-4-neon-xhigh")
            self.assertEqual(loaded.agents["antigravity_lead"].reasoning_effort, "xhigh")
            self.assertIn("gemini-4-neon-xhigh", loaded.agents["antigravity_lead"].command)
            self.assertEqual(loaded.agents["opencode_worker"].model, "opencode/deepseek-v4.1-flash-free")
            self.assertEqual(loaded.agents["opencode_worker"].reasoning_effort, "low")
            self.assertEqual(loaded.roles["reviewer"], "antigravity_reviewer")

    def test_reasoning_effort_propagates_to_cli_and_http_adapters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            req = AgentRequest(
                role="chat",
                prompt="hi",
                prompt_file=Path(tmp) / "p.md",
                workdir=Path(tmp),
                allow_file_edits=False,
            )

            agy_spec = build_agent_spec(
                "agy_lead",
                {"adapter": "cli", "preset": "antigravity", "model": "gemini-4-neon-high", "reasoning_effort": "xhigh"},
            )
            agy_cmd = CLIAdapter(agy_spec)._render_command(req, streaming=True)
            # The exact catalog id already encodes High. An old xhigh
            # setting must not override this model or dispatch an invalid tier.
            self.assertIn("gemini-4-neon-high", agy_cmd)
            self.assertNotIn("--effort", agy_cmd)

            cl_spec = build_agent_spec(
                "cl_lead",
                {"adapter": "cli", "preset": "claude", "model": "opus", "reasoning_effort": "xhigh"},
            )
            cl_cmd = CLIAdapter(cl_spec)._render_command(req, streaming=False)
            self.assertIn("--effort", cl_cmd)
            self.assertEqual(cl_cmd[cl_cmd.index("--effort") + 1], "max")

            cx_spec = build_agent_spec(
                "cx_lead",
                {"adapter": "cli", "preset": "codex", "model": "o3", "reasoning_effort": "medium"},
            )
            cx_cmd = CLIAdapter(cx_spec)._render_command(req, streaming=False)
            self.assertIn('model_reasoning_effort="medium"', cx_cmd)

            oc_spec = build_agent_spec(
                "oc_w",
                {"adapter": "cli", "preset": "opencode", "model": "opencode/deepseek-v4.1-flash-free", "reasoning_effort": "low"},
            )
            oc_cmd = CLIAdapter(oc_spec)._render_command(req, streaming=False)
            self.assertIn("opencode/deepseek-v4.1-flash-free#low", oc_cmd)

            http_spec = build_agent_spec(
                "http_lead",
                {"adapter": "http", "preset": "ollama", "model": "qwen3", "reasoning_effort": "high"},
            )
            _url, _headers, body = HTTPAdapter(http_spec)._build_http_request(req)
            self.assertEqual(body.get("reasoning_effort"), "high")


if __name__ == "__main__":
    unittest.main()
