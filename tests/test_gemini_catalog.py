"""Gemini discovery and request payloads, with no live model calls."""

from __future__ import annotations

import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_team.adapters.base import AgentRequest
from agent_team.adapters.http import HTTPAdapter
from agent_team.gemini_catalog import gemini_efforts, native_gemini_catalog
from agent_team.models import AgentSpec


def _model(name: str, *methods: str, label: str = "") -> dict[str, object]:
    return {
        "name": f"models/{name}",
        "displayName": label,
        "supportedGenerationMethods": list(methods),
    }


def _page(**payload: object) -> io.BytesIO:
    return io.BytesIO(json.dumps(payload).encode())


class GeminiCatalogTests(unittest.TestCase):
    def test_paginated_native_list_filters_and_uses_header_only(self) -> None:
        first = _page(
            models=[
                _model("gemini-4-neon", "generateContent", label="Gemini 4 Neon"),
                _model("gemini-4-live", "bidiGenerateContent"),
                _model("gemini-3.1-flash-lite-image", "generateContent"),
                _model("gemini-2.5-flash", "generateContent"),
                _model("gemini-embed-no-real-chat", "embedContent"),
                _model("gemini-4-neon:bad", "generateContent"),
            ],
            nextPageToken="p+/=",
        )
        second = _page(models=[
            _model("gemini-4-neon", "generateContent", label="Duplicate"),
            _model("gemini-3.8-flash", "generateContent", label=" Gemini 3.8 Flash "),
        ])
        base = "https://generativelanguage.googleapis.com/v1beta/openai/"
        with patch("agent_team.gemini_catalog.urllib.request.urlopen", side_effect=[first, second]) as get:
            models = native_gemini_catalog(base, "test-secret")
        self.assertEqual(models, [
            ("gemini-3.8-flash", "Gemini 3.8 Flash"),
            ("gemini-4-neon", "Gemini 4 Neon"),
        ])
        requests = [call.args[0] for call in get.call_args_list]
        self.assertEqual(requests[0].full_url, "https://generativelanguage.googleapis.com/v1beta/models")
        self.assertTrue(requests[1].full_url.endswith("?pageToken=p%2B%2F%3D"))
        for request in requests:
            self.assertEqual(request.get_header("X-goog-api-key"), "test-secret")
            self.assertNotIn("X-goog-api-key", request.headers)
            self.assertNotIn("test-secret", request.full_url)

    def test_repeated_page_or_request_failure_returns_no_partial_catalog(self) -> None:
        first = _page(models=[_model("gemini-4-neon", "generateContent")], nextPageToken="repeat")
        second = _page(models=[], nextPageToken="repeat")
        with patch("agent_team.gemini_catalog.urllib.request.urlopen", side_effect=[first, second]):
            self.assertEqual(native_gemini_catalog("https://example.test", "secret"), [])
        with patch("agent_team.gemini_catalog.urllib.request.urlopen", side_effect=OSError("secret")):
            self.assertEqual(native_gemini_catalog("https://example.test", "secret"), [])

    def test_only_documented_efforts_are_exposed(self) -> None:
        self.assertEqual(gemini_efforts("models/gemini-4-neon"), ("low", "medium", "high", "xhigh"))
        self.assertEqual(gemini_efforts("gemini-4-carbon"), ("low", "medium", "high"))
        self.assertEqual(gemini_efforts("gemini-3.5-flash-lite"), ("minimal", "low", "medium", "high"))
        self.assertEqual(gemini_efforts("gemini-4-neon-xhigh"), ())
        self.assertEqual(gemini_efforts("gemini-unknown-model"), ())

    def test_http_request_uses_different_provider_payloads_and_omits_invalid_levels(self) -> None:
        request = AgentRequest("lead", "hello", Path("unused"), Path("."))
        compatible_base = "https://generativelanguage.googleapis.com/v1beta/openai"
        native_base = "https://generativelanguage.googleapis.com/v1beta"
        for preset, model, base, effort, expected in (
            ("gemini", "gemini-4-neon", compatible_base, "xhigh", "xhigh"),
            ("gemini", "gemini-4-carbon", compatible_base, "max", None),
            ("gemini", "gemini-undocumented", compatible_base, "low", None),
            (None, "gemini-4-carbon", compatible_base, "xhigh", None),
            ("openai", "other", "https://example.test/v1", "high", "high"),
            ("gemini", "gemini-3.5-flash-lite", native_base, "minimal", "MINIMAL"),
            ("gemini", "gemini-4-carbon", native_base, "minimal", None),
        ):
            with self.subTest(preset=preset, model=model, base=base, effort=effort):
                spec = AgentSpec("lead", adapter="http", preset=preset, model=model,
                                 api_base=base, reasoning_effort=effort)
                url, _, body = HTTPAdapter(spec)._build_http_request(request)
                if base == native_base:
                    self.assertTrue(url.endswith(":generateContent"))
                    self.assertEqual(body["generationConfig"].get("thinkingConfig"),
                                     {"thinkingLevel": expected} if expected else None)
                    self.assertNotIn("reasoning_effort", body)
                else:
                    self.assertTrue(url.endswith("/chat/completions"))
                    self.assertEqual(body.get("reasoning_effort"), expected)


if __name__ == "__main__":
    unittest.main()
