"""Tests for CLI and HTTP adapters (including path-traversal protection)."""

from __future__ import annotations

import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

from agent_team.adapters import AgentRequest, CLIAdapter, HTTPAdapter
from agent_team.adapters.base import AdapterError
from agent_team.adapters.http import apply_file_mutations
from agent_team.models import AgentSpec


class _FakeLLMHandler(http.server.BaseHTTPRequestHandler):
    last_headers: dict[str, str] = {}
    last_path: str = ""
    response_payload: dict[str, Any] = {}

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        type(self).last_headers = {k.lower(): v for k, v in self.headers.items()}
        type(self).last_path = self.path
        encoded = json.dumps(type(self).response_payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


class AdapterTests(unittest.TestCase):
    def test_cli_adapter_stdin_and_file_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prompt_file = root / "prompt.md"
            prompt_file.write_text("hello from file", encoding="utf-8")

            # stdin mode
            stdin_spec = AgentSpec(
                name="py-stdin",
                adapter="cli",
                command=[
                    sys.executable,
                    "-c",
                    "import os, sys; print(os.environ['AGENT_TEAM_ROLE'] + ':' + sys.stdin.read().strip())",
                ],
                input_mode="stdin",
            )
            resp = CLIAdapter(stdin_spec).invoke(
                AgentRequest(
                    role="worker",
                    prompt="hello stdin",
                    prompt_file=prompt_file,
                    workdir=root,
                    task_id="t1",
                    attempt=2,
                )
            )
            self.assertTrue(resp.ok)
            self.assertEqual(resp.output.strip(), "worker:hello stdin")

            # file mode with {prompt_file} placeholder
            file_spec = AgentSpec(
                name="py-file",
                adapter="cli",
                command=[
                    sys.executable,
                    "-c",
                    "import pathlib, sys; print(pathlib.Path(sys.argv[1]).read_text())",
                    "{prompt_file}",
                ],
                input_mode="file",
            )
            resp2 = CLIAdapter(file_spec).invoke(
                AgentRequest(
                    role="lead",
                    prompt="ignored stdin",
                    prompt_file=prompt_file,
                    workdir=root,
                )
            )
            self.assertTrue(resp2.ok)
            self.assertEqual(resp2.output.strip(), "hello from file")

    def test_cli_adapter_missing_binary_reports_clean_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = AgentSpec(
                name="missing",
                adapter="cli",
                command=["definitely-nonexistent-binary-xyz-999"],
                input_mode="stdin",
            )
            resp = CLIAdapter(spec).invoke(
                AgentRequest(role="worker", prompt="hi", prompt_file=root / "p.md", workdir=root)
            )
            self.assertFalse(resp.ok)
            self.assertEqual(resp.exit_code, 127)
            self.assertIn("not found in PATH", resp.stderr)

    def test_http_adapter_openai_file_edits_and_anthropic_style(self) -> None:
        server = http.server.HTTPServer(("127.0.0.1", 0), _FakeLLMHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "obsolete.txt").write_text("bye", encoding="utf-8")

                # 1. OpenAI-compatible worker applying file write + delete
                worker_json = json.dumps(
                    {
                        "summary": "Created hello.py and deleted obsolete.txt",
                        "files": [
                            {"path": "src/hello.py", "action": "write", "content": "x = 42\n"},
                            {"path": "obsolete.txt", "action": "delete"},
                        ],
                    }
                )
                _FakeLLMHandler.response_payload = {
                    "choices": [{"message": {"content": f"```json\n{worker_json}\n```"}}]
                }

                os.environ["TEST_FAKE_OPENAI_KEY"] = "sk-test-123"
                spec = AgentSpec(
                    name="http-worker",
                    adapter="http",
                    api_base=f"http://127.0.0.1:{port}/v1",
                    api_key_env="TEST_FAKE_OPENAI_KEY",
                    api_style="openai",
                    model="fake-model",
                )
                resp = HTTPAdapter(spec).invoke(
                    AgentRequest(
                        role="worker",
                        prompt="build hello.py",
                        prompt_file=root / "p.md",
                        workdir=root,
                        allow_file_edits=True,
                    )
                )
                self.assertTrue(resp.ok, resp.stderr)
                self.assertEqual(_FakeLLMHandler.last_path, "/v1/chat/completions")
                self.assertEqual(_FakeLLMHandler.last_headers.get("authorization"), "Bearer sk-test-123")
                self.assertEqual((root / "src" / "hello.py").read_text(encoding="utf-8"), "x = 42\n")
                self.assertFalse((root / "obsolete.txt").exists())

                # 2. Anthropic native Messages API for reviewer
                _FakeLLMHandler.response_payload = {
                    "content": [{"type": "text", "text": '{"approved": true, "summary": "LGTM"}'}]
                }
                os.environ["TEST_FAKE_ANTHROPIC_KEY"] = "ant-key-456"
                anth_spec = AgentSpec(
                    name="anth-rev",
                    adapter="http",
                    api_base=f"http://127.0.0.1:{port}/v1",
                    api_key_env="TEST_FAKE_ANTHROPIC_KEY",
                    api_style="anthropic",
                    model="claude-test",
                )
                rev_resp = HTTPAdapter(anth_spec).invoke(
                    AgentRequest(
                        role="reviewer",
                        prompt="review diff",
                        prompt_file=root / "r.md",
                        workdir=root,
                        allow_file_edits=False,
                    )
                )
                self.assertTrue(rev_resp.ok, rev_resp.stderr)
                self.assertEqual(_FakeLLMHandler.last_path, "/v1/messages")
                self.assertEqual(_FakeLLMHandler.last_headers.get("x-api-key"), "ant-key-456")
                self.assertIn("LGTM", rev_resp.output)
        finally:
            server.shutdown()
            server.server_close()
            os.environ.pop("TEST_FAKE_OPENAI_KEY", None)
            os.environ.pop("TEST_FAKE_ANTHROPIC_KEY", None)

    def test_apply_file_mutations_blocks_path_traversal_and_git_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(AdapterError):
                apply_file_mutations(
                    root,
                    {"files": [{"path": "../escape.txt", "action": "write", "content": "bad"}]},
                )
            with self.assertRaises(AdapterError):
                apply_file_mutations(
                    root,
                    {"files": [{"path": ".git/config", "action": "write", "content": "bad"}]},
                )
            with self.assertRaises(AdapterError):
                apply_file_mutations(
                    root,
                    {"files": [{"path": "/etc/passwd", "action": "write", "content": "bad"}]},
                )


if __name__ == "__main__":
    unittest.main()
