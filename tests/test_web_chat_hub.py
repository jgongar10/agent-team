"""Tests for EventBus, streaming adapters, ChatHub (1-on-1 + #equipo), and local Web UI server."""

from __future__ import annotations

import http.server
import json
import re
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from agent_team.adapters.base import AgentRequest
from agent_team.adapters.cli import (
    _parse_antigravity_event,
    _parse_claude_event,
    _parse_opencode_event,
)
from agent_team.adapters.http import HTTPAdapter
from agent_team.chat_hub import ChatHub, parse_team_mentions
from agent_team.config import build_mock_config
from agent_team.events import EventBus, load_events_jsonl
from agent_team.models import AgentSpec, TeamConfig
from agent_team.web_server import _read_web_asset, create_web_server


_WEB_ASSETS_DIR = Path(__file__).resolve().parents[1] / "src" / "agent_team" / "assets" / "web"


def _load_web_asset(filename: str) -> str:
    """Read a Web UI asset from this checkout, falling back to the packaged resource.

    Preferring the repository source keeps the contract test deterministic even when
    an editable install points `agent_team` at a different worktree.
    """
    local = _WEB_ASSETS_DIR / filename
    if local.is_file():
        return local.read_text(encoding="utf-8")
    return _read_web_asset(filename).decode("utf-8")


def _init_git_repo(root: Path) -> Path:
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "UI Test"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.email", "ui@example.com"], cwd=str(root), check=True)
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)
    return root


class _SSELLMHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        chunks = [
            {"choices": [{"delta": {"reasoning_content": "Step 1: check code."}}]},
            {"choices": [{"delta": {"content": "Hello "}}]},
            {"choices": [{"delta": {"content": "world!"}}]},
            {"choices": [], "usage": {"prompt_tokens": 50, "completion_tokens": 12}},
        ]
        body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        encoded = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


class WebAndChatHubTests(unittest.TestCase):
    def test_event_bus_persists_and_replays(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "events.jsonl"
            bus = EventBus(log_path=log_file)
            sub = bus.subscribe()
            ev1 = bus.emit("agent_status", {"agent_id": "lead", "status": "thinking"})
            ev2 = bus.emit("chat_message", {"channel": "team", "content": "hola"})
            self.assertEqual(sub.get(timeout=1).seq, ev1.seq)
            self.assertEqual(sub.get(timeout=1).seq, ev2.seq)
            self.assertEqual(len(bus.history(since_seq=1)), 1)
            loaded = load_events_jsonl(log_file)
            self.assertEqual(len(loaded), 2)
            self.assertEqual(loaded[0]["type"], "agent_status")
            bus.unsubscribe(sub)

    def test_cli_ndjson_stream_parsers(self) -> None:
        events: list[dict[str, Any]] = []
        state = {
            "session_id": "",
            "text_parts": [],
            "reasoning_parts": [],
            "tools": [],
            "usage": {},
            "final_response": "",
            "error_msg": "",
        }
        _parse_antigravity_event(
            {"event": "init", "conversation_id": "conv-123"},
            state=state,
            emit=events.append,
        )
        _parse_antigravity_event(
            {
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "state": "DONE",
                    "tool_info": {"parameters": {"CommandLine": "pytest"}, "output": "ok"},
                },
            },
            state=state,
            emit=events.append,
        )
        _parse_antigravity_event(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-123",
                    "status": "SUCCESS",
                    "response": "Done!",
                    "usage": {"input_tokens": 100, "output_tokens": 20, "thinking_tokens": 15},
                },
            },
            state=state,
            emit=events.append,
        )
        self.assertEqual(state["session_id"], "conv-123")
        self.assertEqual(state["final_response"], "Done!")
        self.assertEqual(len(state["tools"]), 1)
        self.assertEqual(state["usage"]["thinking_tokens"], 15)

        # OpenCode JSON events
        oc_state = {
            "session_id": "",
            "text_parts": [],
            "reasoning_parts": [],
            "tools": [],
            "usage": {},
            "final_response": "",
            "error_msg": "",
        }
        _parse_opencode_event(
            {"sessionID": "oc-9", "type": "reasoning", "part": {"text": "Thinking..."}},
            state=oc_state,
            emit=lambda _: None,
        )
        _parse_opencode_event(
            {"sessionID": "oc-9", "type": "text", "part": {"text": "Answer"}},
            state=oc_state,
            emit=lambda _: None,
        )
        self.assertEqual(oc_state["session_id"], "oc-9")
        self.assertEqual("".join(oc_state["reasoning_parts"]), "Thinking...")
        self.assertEqual("".join(oc_state["text_parts"]), "Answer")

        # Claude stream-json events
        cl_state = {
            "session_id": "",
            "text_parts": [],
            "reasoning_parts": [],
            "tools": [],
            "usage": {},
            "final_response": "",
            "error_msg": "",
        }
        _parse_claude_event(
            {
                "session_id": "cl-7",
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "thinking", "thinking": "Deep thought"},
                        {"type": "text", "text": "Hi"},
                    ]
                },
            },
            state=cl_state,
            emit=lambda _: None,
        )
        self.assertEqual(cl_state["session_id"], "cl-7")
        self.assertEqual("".join(cl_state["reasoning_parts"]), "Deep thought")

    def test_http_adapter_streams_sse_reasoning_and_text(self) -> None:
        server = http.server.HTTPServer(("127.0.0.1", 0), _SSELLMHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                spec = AgentSpec(
                    name="sse-http",
                    adapter="http",
                    api_base=f"http://127.0.0.1:{port}/v1",
                    api_key_env=None,
                    api_style="openai",
                    model="qwen3",
                )
                streamed: list[dict[str, Any]] = []
                resp = HTTPAdapter(spec).invoke(
                    AgentRequest(
                        role="chat",
                        prompt="hi",
                        prompt_file=Path(tmp) / "p.md",
                        workdir=Path(tmp),
                        allow_file_edits=False,
                        on_event=streamed.append,
                    )
                )
                self.assertTrue(resp.ok, resp.stderr)
                self.assertEqual(resp.output, "Hello world!")
                self.assertEqual(resp.reasoning, "Step 1: check code.")
                self.assertEqual(resp.usage.get("prompt_tokens"), 50)
                self.assertTrue(any(e["type"] == "reasoning_delta" for e in streamed))
                self.assertTrue(any(e["type"] == "text_delta" for e in streamed))
        finally:
            server.shutdown()
            server.server_close()

    def test_chat_hub_routing_direct_delegation_and_live_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            cfg = TeamConfig(
                preset="lead-workers",
                roles={"lead": "lead_m", "worker": "worker_m", "reviewer": "rev_m"},
                agents={
                    "lead_m": AgentSpec(
                        name="lead_m",
                        adapter="mock",
                        mock_script={"chat_reply": "Buen plan. @worker por favor revisa los archivos."},
                    ),
                    "worker_m": AgentSpec(
                        name="worker_m",
                        adapter="mock",
                        mock_script={"chat_reply": "Recibido líder, revisando ahora mismo."},
                    ),
                    "rev_m": AgentSpec(
                        name="rev_m",
                        adapter="mock",
                        mock_script={"chat_reply": "Listo para revisar diffs."},
                    ),
                },
            )
            hub = ChatHub(repo_root=repo, config=cfg)

            # Mention parsing rules
            self.assertEqual(parse_team_mentions("hola equipo", hub.agents, "lead"), ("lead", ["lead"]))
            self.assertEqual(parse_team_mentions("@worker haz esto", hub.agents, "lead"), ("mention", ["worker"]))
            mode_all, all_ids = parse_team_mentions("@todos estado", hub.agents, "lead")
            self.assertEqual(mode_all, "broadcast")
            self.assertEqual(set(all_ids), {"lead", "worker", "reviewer"})

            # 1-on-1 direct chat
            hub.send_direct_message("worker", "Explica tu tarea", async_exec=False)
            self.assertEqual(len(hub.agents["worker"].direct_messages), 2)
            self.assertTrue(hub.agents["worker"].reasoning_log)
            self.assertTrue(hub.agents["worker"].tool_log)

            # #equipo without mention -> lead replies AND 1-hop delegates to @worker!
            hub.send_team_message("Organicemos la release", allow_delegation=True, async_exec=False)
            senders = [m["sender_id"] for m in hub.team_messages]
            self.assertEqual(senders, ["user", "lead", "worker"])

            # #equipo @todos -> all 3 agents answer
            hub.send_team_message("@todos reportad estado", async_exec=False)
            after_broadcast = {m["sender_id"] for m in hub.team_messages[-3:]}
            self.assertEqual(after_broadcast, {"lead", "worker", "reviewer"})

            # Live orchestrated run updates roster + diffs
            run_res = hub.start_run("Build demo modules", dry_run=True, async_exec=False)
            self.assertEqual(run_res["status"], "completed")
            self.assertIn("task:core-module", hub.agents)
            diff_txt = hub.get_agent_diff("task:core-module")
            self.assertIn("agent_output_core-module.txt", diff_txt)

    def test_web_ui_dom_contract_and_theme_assets(self) -> None:
        """Static UI assets must stay consistent: DOM ids, theme/drawer CSS, JS handlers."""
        html = _load_web_asset("index.html")
        css = _load_web_asset("styles.css")
        js = _load_web_asset("app.js")

        # 1. Every document.getElementById("<id>") in app.js must have an id="<id>" in index.html.
        html_ids = set(re.findall(r'\bid="([^"]+)"', html))
        js_get_ids = set(re.findall(r'getElementById\(\s*["\']([^"\']+)["\']\s*\)', js))
        self.assertTrue(js_get_ids, "app.js should query the DOM via getElementById")
        missing_ids = sorted(js_get_ids - html_ids)
        self.assertEqual(
            missing_ids,
            [],
            f"app.js references DOM ids missing from index.html: {missing_ids}",
        )

        # 2. Key upgraded UI controls are present in the DOM.
        required_controls = [
            "toggleSidebarBtn",
            "themeToggleBtn",
            "toggleInspectorBtn",
            "agentSearchInput",
            "activeRunBanner",
            "chatSearchInput",
            "scrollToBottomBtn",
            "mentionPopover",
            "copyDiffBtn",
            "toastContainer",
        ]
        for control in required_controls:
            with self.subTest(control=control):
                self.assertIn(control, html_ids)

        # 3. Stylesheet defines the light theme, responsive drawer/collapse rules and popover/toast.
        required_css_tokens = [
            ':root[data-theme="light"]',
            ".drawer-open",
            ".sidebar-collapsed",
            ".inspector-collapsed",
            ".mention-popover",
            ".toast-container",
        ]
        for token in required_css_tokens:
            with self.subTest(css_token=token):
                self.assertIn(token, css)
        self.assertIn("@media", css, "responsive drawer/collapse rules require a media query")

        # 4. JavaScript wires theme persistence, @mention popover, smart auto-scroll and toasts.
        self.assertIn("localStorage.setItem", js, "theme choice should be persisted")
        self.assertIn("localStorage.getItem", js, "theme choice should be restored on load")
        self.assertIn("mentionPopover", js, "@mention popover handlers are required")
        self.assertIn("scrollToBottom", js, "smart auto-scroll handling is required")
        self.assertIn("function toast", js, "toast notification helper is required")
        self.assertIn("toastContainer", js, "toasts must be mounted in the toast container")

        # 5. The UI stays fully offline: no external CDN references in the JS bundle.
        self.assertNotIn("https://cdn", js)
        self.assertNotIn("http://cdn", js)

    def test_web_server_rest_and_sse_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            hub = ChatHub(repo_root=repo, config=build_mock_config(), dry_run=True)
            server = create_web_server(hub, host="127.0.0.1", port=0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                # Static UI assets
                for path in ("/", "/styles.css", "/app.js"):
                    with urllib.request.urlopen(f"{base}{path}", timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertGreater(len(resp.read()), 100)

                # Initial state JSON
                with urllib.request.urlopen(f"{base}/api/state", timeout=5) as resp:
                    snap = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(snap["repo_name"], repo.name)
                    self.assertIn("lead", snap["agents"])

                # Subscribe SSE in background and trigger direct chat POST
                sse_received: list[str] = []

                def _read_sse() -> None:
                    with urllib.request.urlopen(f"{base}/api/events", timeout=5) as resp:
                        for _ in range(12):
                            line = resp.readline().decode("utf-8", errors="replace")
                            sse_received.append(line)
                            if "chat_message" in line:
                                break

                sse_t = threading.Thread(target=_read_sse, daemon=True)
                sse_t.start()
                time.sleep(0.1)

                req = urllib.request.Request(
                    f"{base}/api/chat/team",
                    data=json.dumps({"content": "@lead hola sala"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 202)

                sse_t.join(timeout=4)
                self.assertTrue(any("chat_message" in ln for ln in sse_received))

                # Wait briefly for async mock reply to settle
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    with urllib.request.urlopen(f"{base}/api/state", timeout=5) as resp:
                        snap2 = json.loads(resp.read().decode("utf-8"))
                    if len(snap2["team_messages"]) >= 2:
                        break
                    time.sleep(0.05)
                self.assertGreaterEqual(len(snap2["team_messages"]), 2)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
