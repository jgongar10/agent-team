"""Tests for multi-account provider registry, isolated profiles, and OpenBot model grouping."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any

from agent_team.accounts import AccountStore
from agent_team.adapters.base import AgentRequest
from agent_team.adapters.cli import CLIAdapter
from agent_team.config import build_agent_spec, load_config, save_config
from agent_team.model_discovery import ModelOption, group_models_for_picker
from agent_team.models import TeamConfig


class AccountsAndGroupingTests(unittest.TestCase):
    def test_group_models_for_picker_collapses_antigravity_efforts(self) -> None:
        raw = [
            ModelOption("gemini-4-neon-high", "Gemini 4 Neon (High)"),
            ModelOption("gemini-4-neon-xhigh", "Gemini 4 Neon (XHigh)"),
            ModelOption("gemini-4-neon-medium", "Gemini 4 Neon (Medium)"),
            ModelOption("gemini-4-neon-low", "Gemini 4 Neon (Low)"),
            ModelOption("gemini-pro-orchestrator-neon", "Orchestrator (Neon)"),
            ModelOption("claude-opus-5-5-low", "Claude Opus 5.5 (Low)"),
            ModelOption("claude-opus-5-5-high", "Claude Opus 5.5 (High)"),
        ]
        grouped = group_models_for_picker(raw, preset="antigravity")
        self.assertEqual([g["label"] for g in grouped], ["Gemini 4 Neon", "Orchestrator (Neon)", "Claude Opus 5.5"])
        self.assertEqual(grouped[0]["efforts"], ["", "low", "medium", "high", "xhigh"])
        self.assertEqual(grouped[0]["default_id"], "gemini-4-neon-high")
        self.assertEqual(grouped[0]["variants"]["xhigh"], "gemini-4-neon-xhigh")
        # Orchestrator has no effort suffix -> stays single row
        self.assertEqual(grouped[1]["default_id"], "gemini-pro-orchestrator-neon")
        self.assertEqual(grouped[1]["efforts"], [""])
        self.assertEqual(grouped[2]["efforts"], ["", "low", "high"])
        self.assertEqual(grouped[2]["default_id"], "claude-opus-5-5-high")

        # Non-antigravity presets do not strip hyphens
        codex_grouped = group_models_for_picker(
            [ModelOption("gpt-5.2-codex", "GPT-5.2 Codex")],
            preset="codex",
        )
        self.assertEqual(codex_grouped[0]["default_id"], "gpt-5.2-codex")
        self.assertEqual(codex_grouped[0]["label"], "GPT-5.2 Codex")

        # OpenCode models show clean slug + provider subtitle, native free models first
        oc_grouped = group_models_for_picker(
            [
                ModelOption("google/gemini-4-neon", ""),
                ModelOption("ollama/qwen3.5:9b", ""),
                ModelOption("opencode/claude-sonnet-5-5", ""),
                ModelOption("opencode/deepseek-v4.1-flash-free", ""),
            ],
            preset="opencode",
        )
        self.assertEqual(
            [g["default_id"] for g in oc_grouped],
            [
                "opencode/deepseek-v4.1-flash-free",
                "opencode/claude-sonnet-5-5",
                "google/gemini-4-neon",
                "ollama/qwen3.5:9b",
            ],
        )
        self.assertEqual(oc_grouped[0]["label"], "deepseek-v4.1-flash-free")
        self.assertEqual(oc_grouped[0]["sub"], "opencode")

    def test_focus_ui_rail_only_lists_agy_and_opencode_with_standalone_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            probe_cmds: list[list[str]] = []

            def _runner(argv: list[str], _env: dict[str, str] | None, _t: float) -> tuple[int, str, str]:
                probe_cmds.append(list(argv))
                if "opencode" in argv[0]:
                    return 0, "OpenCode  Personal  stored\n", ""
                return 0, "", ""

            store = AccountStore(
                accounts_file=base / "accounts.json",
                profiles_dir=base / "profiles",
                runner=_runner,
                which_fn=lambda name: f"/usr/bin/{name}" if name in ("agy", "opencode") else None,
                agy_status_fn=lambda: {
                    "installed": True,
                    "binary": "/usr/bin/agy",
                    "authenticated": True,
                    "auth_mode": "oauth",
                    "quota": [],
                    "models_count": 8,
                    "terminal_available": True,
                    "terminal": "ghostty",
                    "detail": "OK",
                },
                terminal_detector=lambda: ("ghostty", ["ghostty", "-e"]),
                popen_fn=lambda _argv, **_kw: object(),
            )

            view = store.list_accounts_with_status()
            self.assertEqual([a["provider"] for a in view["accounts"]], ["antigravity", "opencode"])
            self.assertEqual([p["provider"] for p in view["providers"]], ["antigravity", "opencode"])

            # Switching account on default opencode launches `opencode auth switch`
            sw = store.launch_login("default:opencode", {"mode": "switch"})
            self.assertTrue(sw["launched"])
            self.assertIn("auth switch", sw["command"])

            # Extra opencode account uses `--standalone` in probes, login, and CLIAdapter execution
            added_oc = store.add_account({"provider": "opencode", "label": "Cuenta 2"})
            oc2_id = added_oc["account"]["id"]
            self.assertTrue(any("--standalone" in cmd for cmd in probe_cmds))
            oc2_login = store.launch_login(oc2_id, {"mode": "oauth"})
            self.assertIn("--standalone auth login", oc2_login["command"])

            overlay = store.runtime_overlay(oc2_id)
            spec = build_agent_spec(
                "oc2_worker",
                {
                    "adapter": "cli",
                    "preset": "opencode",
                    "account_id": oc2_id,
                    "model": "opencode/deepseek-v4.1-flash-free",
                    "reasoning_effort": "low",
                    "env": overlay["env"],
                },
            )
            req = AgentRequest(
                role="worker",
                prompt="edit",
                prompt_file=base / "p.md",
                workdir=base,
                allow_file_edits=True,
            )
            cmd = CLIAdapter(spec)._render_command(req, streaming=True)
            self.assertIn("--standalone", cmd)
            self.assertIn("--auto", cmd)
            self.assertIn("opencode/deepseek-v4.1-flash-free#low", cmd)

    def test_multi_account_crud_numbering_isolation_and_no_secret_leak(self) -> None:
        old_env_or = os.environ.get("OPENROUTER_API_KEY_2")
        old_env_gem = os.environ.get("GEMINI_API_KEY_2")
        try:
            os.environ.pop("OPENROUTER_API_KEY_2", None)
            os.environ.pop("GEMINI_API_KEY_2", None)
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                accounts_file = base / "accounts.json"
                profiles_dir = base / "profiles"
                launched: list[list[str]] = []

                def _fake_which(name: str) -> str | None:
                    if name in ("claude", "codex", "opencode", "agy", "ollama"):
                        return f"/usr/bin/{name}"
                    return None

                def _fake_runner(
                    argv: list[str],
                    extra_env: dict[str, str] | None,
                    _timeout: float,
                ) -> tuple[int, str, str]:
                    binary = Path(argv[0]).name
                    if binary == "claude":
                        if extra_env and extra_env.get("CLAUDE_CONFIG_DIR"):
                            return 0, json.dumps({"loggedIn": True, "email": "work@example.com"}), ""
                        return 0, json.dumps({"loggedIn": False, "authMethod": "none"}), ""
                    if binary == "codex":
                        if extra_env and extra_env.get("CODEX_HOME"):
                            return 1, "", "Not logged in"
                        return 0, "Logged in using ChatGPT\n", ""
                    if binary == "opencode":
                        return 0, "OpenCode  Personal  stored\n", ""
                    return 0, "", ""

                def _fake_agy_status() -> dict[str, Any]:
                    return {
                        "installed": True,
                        "binary": "/usr/bin/agy",
                        "authenticated": True,
                        "auth_mode": "oauth",
                        "quota": [
                            {"group": "Gemini Models", "window": "Weekly Limit Remaining", "remaining": "81%", "resets_at": ""}
                        ],
                        "models_count": 20,
                        "terminal_available": True,
                        "terminal": "ghostty",
                        "detail": "Sesión activa en Antigravity (20 modelos).",
                    }

                store = AccountStore(
                    accounts_file=accounts_file,
                    profiles_dir=profiles_dir,
                    runner=_fake_runner,
                    which_fn=_fake_which,
                    agy_status_fn=_fake_agy_status,
                    terminal_detector=lambda: ("ghostty", ["ghostty", "-e"]),
                    popen_fn=lambda argv, **_kw: launched.append(argv) or object(),
                )

                # Add 2nd Codex account (isolated CODEX_HOME)
                added_cx = store.add_account({"provider": "codex", "label": "Trabajo"})
                self.assertTrue(added_cx["ok"])
                cx2 = added_cx["account"]
                self.assertEqual(cx2["provider"], "codex")
                self.assertTrue(Path(cx2["profile_dir"]).is_dir())
                self.assertFalse(cx2["authenticated"])

                # Add 2nd Claude account (isolated CLAUDE_CONFIG_DIR)
                added_cl = store.add_account({"provider": "claude", "label": "Empresa"})
                cl2 = added_cl["account"]
                self.assertTrue(cl2["authenticated"])
                self.assertEqual(cl2["subtitle"], "work@example.com")

                # Add 2nd Antigravity account (official Gemini API Key mode; secret NEVER written to disk)
                added_agy = store.add_account(
                    {
                        "provider": "antigravity",
                        "label": "API Key 2",
                        "api_key": "AIza-super-secret-never-on-disk",
                    }
                )
                agy2 = added_agy["account"]
                self.assertTrue(agy2["authenticated"])
                self.assertEqual(agy2["api_key_env"], "GEMINI_API_KEY_2")
                self.assertNotIn("AIza-super-secret-never-on-disk", accounts_file.read_text(encoding="utf-8"))

                # Add 2nd OpenRouter account with in-session API key
                added_or = store.add_account(
                    {
                        "provider": "openrouter",
                        "label": "Equipo",
                        "api_key": "sk-or-secret-never-on-disk",
                    }
                )
                or2 = added_or["account"]
                self.assertTrue(or2["authenticated"])
                self.assertNotIn("sk-or-secret-never-on-disk", accounts_file.read_text(encoding="utf-8"))

                # Listing assigns OpenBot-style 1, 2 numbering to multi-account providers
                view = store.list_accounts_with_status()
                codex_accs = [a for a in view["accounts"] if a["provider"] == "codex"]
                self.assertEqual(len(codex_accs), 2)
                self.assertEqual([a["account_number"] for a in codex_accs], [1, 2])
                self.assertTrue(all(a["provider_count"] == 2 for a in codex_accs))
                self.assertTrue(codex_accs[0]["authenticated"])
                self.assertFalse(codex_accs[1]["authenticated"])

                # Launch login on codex-2 exports CODEX_HOME cleanly
                login_res = store.launch_login(cx2["id"], {"mode": "oauth"})
                self.assertTrue(login_res["launched"])
                self.assertIn("CODEX_HOME=", login_res["command"])
                self.assertIn("codex", login_res["command"])
                self.assertTrue(launched)

                # Runtime overlay for agy-2 injects --settings '{"modelProvider":"gemini"}' in CLIAdapter
                overlay_agy2 = store.runtime_overlay(agy2["id"])
                spec_agy2 = build_agent_spec(
                    "agy_2",
                    {
                        "adapter": "cli",
                        "preset": "antigravity",
                        "account_id": agy2["id"],
                        "model": "gemini-4-neon-high",
                        "api_key_env": overlay_agy2["api_key_env"],
                        "env": overlay_agy2["env"],
                    },
                )
                req = AgentRequest(
                    role="chat",
                    prompt="hola",
                    prompt_file=base / "p.md",
                    workdir=base,
                    allow_file_edits=False,
                )
                rendered_cmd = CLIAdapter(spec_agy2)._render_command(req, streaming=True)
                self.assertIn("--settings", rendered_cmd)
                self.assertEqual(rendered_cmd[rendered_cmd.index("--settings") + 1], '{"modelProvider":"gemini"}')

                # team.toml round-trips account_id + non-secret env cleanly
                cfg_path = base / "team.toml"
                cfg = TeamConfig(
                    roles={"lead": "agy_2", "worker": "agy_2"},
                    agents={"agy_2": spec_agy2},
                )
                save_config(cfg, cfg_path)
                toml_text = cfg_path.read_text(encoding="utf-8")
                self.assertNotIn("AIza-super-secret-never-on-disk", toml_text)
                reloaded = load_config(cfg_path)
                self.assertEqual(reloaded.agents["agy_2"].account_id, agy2["id"])
                self.assertEqual(reloaded.agents["agy_2"].api_key_env, "GEMINI_API_KEY_2")
                self.assertEqual(
                    reloaded.agents["agy_2"].env.get("AGENT_TEAM_AGY_MODEL_PROVIDER"),
                    "gemini",
                )

                # Deleting extra account works; default account cannot be deleted
                with self.assertRaises(ValueError):
                    store.delete_account("default:codex")
                del_res = store.delete_account(cx2["id"])
                self.assertTrue(del_res["ok"])
                self.assertIsNone(store.get_account(cx2["id"]))
        finally:
            if old_env_or is None:
                os.environ.pop("OPENROUTER_API_KEY_2", None)
            else:
                os.environ["OPENROUTER_API_KEY_2"] = old_env_or
            if old_env_gem is None:
                os.environ.pop("GEMINI_API_KEY_2", None)
            else:
                os.environ["GEMINI_API_KEY_2"] = old_env_gem


if __name__ == "__main__":
    unittest.main()
