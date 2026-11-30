"""Tests for live model discovery parsers and keyword filtering."""

from __future__ import annotations

import http.server
import json
import threading
import unittest
from typing import Any

from agent_team.model_discovery import (
    ModelOption,
    discover_models,
    filter_models,
    parse_agy_models_output,
    parse_ollama_list_output,
    parse_opencode_models_output,
)


class _FakeModelsHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:
        body = json.dumps(
            {
                "data": [
                    {"id": "z-model", "name": "Z Model"},
                    {"id": "a-coder", "name": "A Coder"},
                ]
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ModelDiscoveryTests(unittest.TestCase):
    def test_parse_agy_models_output(self) -> None:
        raw = (
            "Fetching available models...\n"
            "gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)\n"
            "claude-sonnet-5-5-high\tClaude Sonnet 5.5 (High)\n"
        )
        parsed = parse_agy_models_output(raw)
        self.assertEqual(
            parsed,
            [
                ModelOption("gemini-4-neon-xhigh", "Gemini 4 Neon (XHigh)"),
                ModelOption("claude-sonnet-5-5-high", "Claude Sonnet 5.5 (High)"),
            ],
        )

    def test_parse_opencode_models_output(self) -> None:
        raw = (
            "opencode/beam-free\n"
            "opencode/deepseek-v4.1-flash-free\n"
            "ollama/qwen3.5:9b\n"
            "some random header text\n"
        )
        parsed = parse_opencode_models_output(raw)
        self.assertEqual(
            [m.id for m in parsed],
            [
                "opencode/beam-free",
                "opencode/deepseek-v4.1-flash-free",
                "ollama/qwen3.5:9b",
            ],
        )

    def test_parse_ollama_list_output(self) -> None:
        raw = (
            "NAME               ID              SIZE      MODIFIED\n"
            "qwen3.5:9b         56671c2ab938    6.6 GB    9 days ago\n"
            "qwen3.5:4b         d8b0f5e9760c    3.3 GB    9 days ago\n"
        )
        parsed = parse_ollama_list_output(raw)
        self.assertEqual([m.id for m in parsed], ["qwen3.5:9b", "qwen3.5:4b"])
        self.assertIn("6.6 GB", parsed[0].label)

    def test_filter_models_multi_token_case_insensitive(self) -> None:
        models = [
            ModelOption("opencode/deepseek-v4.1-flash-free", ""),
            ModelOption("opencode/deepseek-v4-pro", ""),
            ModelOption("gemini-4-neon-xhigh", "Gemini 4 Neon (XHigh)"),
        ]
        matched = filter_models(models, "deepseek free")
        self.assertEqual([m.id for m in matched], ["opencode/deepseek-v4.1-flash-free"])
        matched2 = filter_models(models, "xhigh")
        self.assertEqual([m.id for m in matched2], ["gemini-4-neon-xhigh"])

    def test_discover_http_openai_compat_models_live(self) -> None:
        server = http.server.HTTPServer(("127.0.0.1", 0), _FakeModelsHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            models, source = discover_models(
                "http",
                None,
                api_base=f"http://127.0.0.1:{port}/v1",
                api_key_env=None,
                api_style="openai",
                allow_network=True,
            )
            self.assertIn("/models", source)
            self.assertEqual([m.id for m in models], ["a-coder", "z-model"])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
