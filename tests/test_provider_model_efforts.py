import os
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_team.adapters.base import AgentRequest
from agent_team.adapters.cli import CLIAdapter
from agent_team.config import _build_agent_spec
from agent_team.model_discovery import ModelOption, discover_models, group_models_for_picker
from agent_team.opencode_catalog import parse_opencode_model_metadata, parse_opencode_verbose_output


class ProviderModelEffortTests(unittest.TestCase):
    def test_v2_metadata_uses_real_provider_id_and_variant_keys(self):
        meta = {"data": [
            {"providerID":"opencode", "id":"a", "modelID":"different", "name":"A",
             "variants":[{"id":"Deep-Review"},{"id":"high"},{"id":"hidden","enabled":False}]},
            {"providerID":"opencode", "id":"deepseek-v4.1-flash-free", "name":"Free", "variants":[]},
        ]}
        self.assertEqual(parse_opencode_model_metadata(meta), {
            "opencode/a": ("A", ("Deep-Review", "high")),
            "opencode/deepseek-v4.1-flash-free": ("Free", ()),
        })

    def test_legacy_verbose_catalog_and_id_only_default(self):
        raw = 'opencode/a\n{\n  "id": "a", "name": "A", "variants": {"high":{}, "medium":{"disabled":true}}\n}\n'
        self.assertEqual(parse_opencode_verbose_output(raw), {"opencode/a":("A",("high",))})
        with patch("agent_team.model_discovery.OpenCodeRelayClient.is_active", return_value=False), patch(
            "agent_team.model_discovery._run_quick_cmd", side_effect=["opencode/a\nopencode/b\n", "", raw]
        ):
            models, source = discover_models("cli","opencode",directory=Path("/fixture"))
        self.assertEqual(source, "opencode models")
        self.assertEqual([x.id for x in models],["opencode/a","opencode/b"])
        grouped=group_models_for_picker(models,preset="opencode")
        self.assertEqual([x["efforts"] for x in grouped],[["","high"],[""]])

    def test_failed_cli_catalog_does_not_invent_catalog_or_efforts(self):
        with patch("agent_team.model_discovery.OpenCodeRelayClient.is_active", return_value=False), patch(
            "agent_team.model_discovery._run_quick_cmd", return_value=""
        ):
            self.assertEqual(discover_models("cli","opencode")[0], [])
            self.assertEqual(discover_models("cli","antigravity")[0], [])
        self.assertEqual(group_models_for_picker([ModelOption("orchestrator")],preset="antigravity")[0]["efforts"],[""])

    def test_gemini_account_catalog_never_inherits_effort(self):
        with patch.dict(os.environ,{"TEST_GEMINI_KEY":"test-key"}), patch(
            "agent_team.model_discovery.native_gemini_catalog",
            return_value=[("gemini-3.1-pro-preview","Gemini Pro"),("gemini-future","Future")],
        ) as getter:
            models,_=discover_models("http","gemini",api_base="https://generativelanguage.googleapis.com/v1beta/openai",api_key_env="TEST_GEMINI_KEY")
        getter.assert_called_once()
        data=group_models_for_picker(models,preset="gemini")
        self.assertEqual(data[0]["efforts"],["","low","medium","high"])
        self.assertEqual(data[1]["efforts"],[""])

    def test_agy_catalog_uses_selected_account_provider_mode(self):
        output="gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)\ngemini-4-neon-high\tGemini 4 Neon (High)\n"
        with patch.dict(os.environ,{"TEST_GEMINI_KEY":"test-key"}), patch(
            "agent_team.model_discovery._run_quick_cmd",return_value=output
        ) as run:
            models,_=discover_models("cli","antigravity",api_key_env="TEST_GEMINI_KEY",extra_env={"AGENT_TEAM_AGY_MODEL_PROVIDER":"gemini"})
        self.assertEqual(run.call_args.args[0],["agy","--settings",'{"modelProvider":"gemini"}',"models"])
        self.assertEqual(run.call_args.kwargs["extra_env"]["GEMINI_API_KEY"],"test-key")
        result=group_models_for_picker(models,preset="antigravity")[0]
        self.assertEqual(result["efforts"],["","high","xhigh"])

    def test_cli_preserves_exact_opencode_variant_and_uses_verified_agy_slug(self):
        req=AgentRequest(role="chat", prompt="fixture", prompt_file=Path("/a"), workdir=Path("/b"))
        spec=_build_agent_spec("o",{"adapter":"cli","preset":"opencode","model":"opencode/a","reasoning_effort":"Deep-Review"})
        cli=CLIAdapter(spec)
        self.assertIn("opencode/a#Deep-Review", cli._render_command(req,streaming=False))
        agy=_build_agent_spec("g",{"adapter":"cli","preset":"antigravity","model":"gemini-4-carbon-high","reasoning_effort":"xhigh"})
        args=CLIAdapter(agy)._render_command(req,streaming=False)
        self.assertIn("gemini-4-carbon-high",args)
        self.assertNotIn("--effort",args)
