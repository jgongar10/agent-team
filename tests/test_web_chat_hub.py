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
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

from agent_team import git_ops
from agent_team.accounts import AccountStore
from agent_team.adapters.base import AgentRequest
from agent_team.adapters.cli import (
    _parse_antigravity_event,
    _parse_claude_event,
    _parse_opencode_event,
)
from agent_team.adapters.http import HTTPAdapter
from agent_team.chat_hub import ChatHub, parse_team_mentions
from agent_team.config import build_mock_config, global_config_path, load_config
from agent_team.events import EventBus, load_events_jsonl
from agent_team.model_discovery import ModelOption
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
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "UI Test"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.email", "ui@example.com"], cwd=str(root), check=True)
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)
    return root


def _write_team_toml(root: Path, reply: str) -> None:
    (root / "team.toml").write_text(
        f"""
[team]
preset = "lead-workers"

[roles]
lead = "lead_m"
worker = "worker_m"
reviewer = "reviewer_m"

[agents.lead_m]
adapter = "mock"
mock_script = {{ chat_reply = "{reply}" }}

[agents.worker_m]
adapter = "mock"
mock_script = {{ chat_reply = "worker listo" }}

[agents.reviewer_m]
adapter = "mock"
mock_script = {{ chat_reply = "reviewer listo" }}
""",
        encoding="utf-8",
    )


def _get_json(base_url: str, path: str) -> dict[str, Any]:
    with urllib.request.urlopen(f"{base_url}{path}", timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _post_json(
    base_url: str, path: str, payload: dict[str, Any]
) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8"))
        finally:
            exc.close()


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
                        mock_script={"chat_reply": "Buen plan. @reviewer por favor revisa los archivos."},
                    ),
                    "worker_m": AgentSpec(
                        name="worker_m",
                        adapter="mock",
                        mock_script={"chat_reply": "worker dinámico listo."},
                    ),
                    "rev_m": AgentSpec(
                        name="rev_m",
                        adapter="mock",
                        mock_script={"chat_reply": "Recibido líder, revisando ahora mismo."},
                    ),
                },
            )
            hub = ChatHub(repo_root=repo, config=cfg)

            # Fixed roster has only lead + reviewer (workers are dynamic!)
            self.assertEqual(set(hub.agents.keys()), {"lead", "reviewer"})

            # Mention parsing rules
            self.assertEqual(parse_team_mentions("hola equipo", hub.agents, "lead"), ("lead", ["lead"]))
            self.assertEqual(parse_team_mentions("@reviewer revisa esto", hub.agents, "lead"), ("mention", ["reviewer"]))
            mode_all, all_ids = parse_team_mentions("@todos estado", hub.agents, "lead")
            self.assertEqual(mode_all, "broadcast")
            self.assertEqual(set(all_ids), {"lead", "reviewer"})

            # 1-on-1 direct chat with fixed reviewer
            hub.send_direct_message("reviewer", "Explica tu criterio", async_exec=False)
            self.assertEqual(len(hub.agents["reviewer"].direct_messages), 2)
            self.assertTrue(hub.agents["reviewer"].reasoning_log)
            self.assertTrue(hub.agents["reviewer"].tool_log)

            # #equipo without mention -> lead replies AND 1-hop delegates to @reviewer!
            hub.send_team_message("Organicemos la release", allow_delegation=True, async_exec=False)
            senders = [m["sender_id"] for m in hub.team_messages]
            self.assertEqual(senders, ["user", "lead", "reviewer"])

            # Explicit @worker mention spawns an ad-hoc dynamic worker cleanly
            hub.send_team_message("@worker chequea rápido", async_exec=False)
            self.assertIn("task:worker", hub.agents)
            self.assertEqual(hub.team_messages[-1]["sender_id"], "task:worker")

            # #equipo @todos -> all active agents answer
            hub.send_team_message("@todos reportad estado", async_exec=False)
            after_broadcast = {m["sender_id"] for m in hub.team_messages[-3:]}
            self.assertEqual(after_broadcast, {"lead", "reviewer", "task:worker"})

            # Live orchestrated run spawns dynamic workers + diffs
            run_res = hub.start_run("Build demo modules", dry_run=True, async_exec=False)
            self.assertEqual(run_res["status"], "completed")
            self.assertIn("task:core-module", hub.agents)
            diff_txt = hub.get_agent_diff("task:core-module")
            self.assertIn("agent_output_core-module.txt", diff_txt)

    def test_team_chat_cheap_scout_answer_and_plan_offload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))

            # 1. Scout intent="answer": cheap worker answers code question directly (no worktrees!)
            cfg_answer = TeamConfig(
                preset="lead-workers",
                roles={"lead": "lead_m", "worker": "worker_m", "reviewer": "rev_m"},
                agents={
                    "lead_m": AgentSpec(
                        name="lead_m",
                        adapter="mock",
                        mock_script={"router_mode": "scout", "scout_intent": "answer"},
                    ),
                    "worker_m": AgentSpec(
                        name="worker_m",
                        adapter="mock",
                        mock_script={"scout_reply": "Respuesta directa del scout tras leer README.md."},
                    ),
                    "rev_m": AgentSpec(name="rev_m", adapter="mock"),
                },
            )
            hub_ans = ChatHub(repo_root=repo, config=cfg_answer)
            hub_ans.send_team_message("¿Cómo está estructurado este proyecto?", async_exec=False)
            self.assertEqual(hub_ans.active_run_id, "")
            self.assertIn("task:scout", hub_ans.agents)
            self.assertEqual(hub_ans.team_messages[-1]["sender_id"], "task:scout")
            self.assertIn("Respuesta directa del scout", hub_ans.team_messages[-1]["content"])

            # 2. Scout intent="plan": cheap worker inspects -> hands digest to Lead -> Lead launches dynamic workers!
            cfg_plan = TeamConfig(
                preset="lead-workers",
                roles={"lead": "lead_m", "worker": "worker_m", "reviewer": "rev_m"},
                agents={
                    "lead_m": AgentSpec(
                        name="lead_m",
                        adapter="mock",
                        mock_script={"router_mode": "scout", "scout_intent": "plan"},
                    ),
                    "worker_m": AgentSpec(
                        name="worker_m",
                        adapter="mock",
                        mock_script={"scout_reply": "Hallazgo compacto: README.md existe en raíz."},
                    ),
                    "rev_m": AgentSpec(name="rev_m", adapter="mock"),
                },
            )
            hub_plan = ChatHub(repo_root=repo, config=cfg_plan)
            hub_plan.send_team_message("Implementa un módulo nuevo completo", async_exec=False)
            self.assertTrue(hub_plan.active_run_id)
            self.assertIsNotNone(hub_plan.active_run)
            self.assertEqual(hub_plan.active_run.status, "completed")
            self.assertEqual(hub_plan.active_run.review_mode, "final")
            self.assertIn("task:core-module", hub_plan.agents)
            self.assertEqual(hub_plan.agents["task:core-module"].label, "backend · core-module")
            # Final system summary in #equipo displays token breakdown by tier
            self.assertIn("Tokens —", hub_plan.team_messages[-1]["content"])

    def test_run_card_records_checks_files_and_manual_application(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            cfg = build_mock_config(preset="lead-workers")
            cfg.review_mode = "final"
            cfg.verify_cmds = ["git diff --check"]
            cfg.auto_merge_target = False
            hub = ChatHub(repo_root=repo, config=cfg, dry_run=False)
            result = hub.start_run("Genera archivos de prueba", async_exec=False, auto_merge=False)
            self.assertEqual(result["status"], "completed")
            run_id = result["run_id"]
            notes = [
                msg["meta"]["run_summary"] for msg in hub.team_messages
                if msg.get("meta", {}).get("run_summary")
            ]
            self.assertEqual(len(notes), 1)
            card = notes[0]
            self.assertEqual(card["run_id"], run_id)
            self.assertEqual(card["tasks_done"], 3)
            self.assertEqual(len(card["files"]), 3)
            self.assertTrue(card["has_diff"])
            self.assertFalse(card["merged_to_branch"])
            self.assertEqual(card["verification"]["checks"], [
                {"command": "git diff --check", "passed": True, "timed_out": False},
            ])
            hub.merge_run(run_id)
            run = next(run for run in hub.snapshot()["runs"] if run["run_id"] == run_id)
            self.assertEqual(run["merged_to_branch"], git_ops.git_status(repo)["branch"])

    def test_team_chat_auto_worktree_routing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            hub = ChatHub(repo_root=repo, config=build_mock_config(), dry_run=True)

            # Greeting/question stays in chat mode without spawning worktrees.
            hub.send_team_message("hola", async_exec=False)
            self.assertEqual(hub.active_run_id, "")
            self.assertFalse(any(aid.startswith("task:") for aid in hub.agents))
            self.assertEqual(len(hub.team_messages), 2)

            # Actionable request in #equipo automatically plans and executes parallel worktrees.
            hub.send_team_message("Crea el módulo de exportación JSON", async_exec=False)
            self.assertTrue(hub.active_run_id)
            self.assertIsNotNone(hub.active_run)
            self.assertEqual(hub.active_run.status, "completed")
            task_ids = {aid for aid in hub.agents if aid.startswith("task:")}
            self.assertEqual(
                task_ids,
                {"task:core-module", "task:helper-module", "task:integration-summary"},
            )
            diff_payload = hub.run_integrated_diff(hub.active_run_id)
            self.assertIn("agent_output_core-module.txt", diff_payload["diff"])

            # Discarding changes cleans up worktrees, branches, and sidebar task agents.
            run_id = hub.active_run_id
            cleaned = hub.cleanup_run(run_id, delete_branches=True)
            self.assertFalse(cleaned["integration_exists"])
            self.assertEqual(cleaned["worktrees_count"], 0)
            self.assertEqual(hub.active_run_id, "")
            self.assertFalse(any(aid.startswith("task:") for aid in hub.agents))

    def test_web_ui_dom_contract_and_theme_assets(self) -> None:
        """Static UI assets must stay consistent: 2-column chat-first DOM, CSS, and JS handlers."""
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

        # 2. Inspector, Runs UI, worktree changes bar, and light-theme toggle were removed.
        removed_ids = [
            "inspector",
            "toggleInspectorBtn",
            "inspectorAgentSelect",
            "runSelect",
            "openRunModalBtn",
            "runModal",
            "activeRunBanner",
            "changesBar",
            "changesDiffBtn",
            "changesMergeBtn",
            "themeToggleBtn",
            "delegationToggle",
            "photoBtn",
            "photoInput",
            "attachBtn",
            "githubRepoBranchInput",
            "projectPickerBtn",
            "projectModal",
            "relayPill",
            "relayPillDot",
            "relayPillText",
            "accountsBtn",
            "accountsBtnDot",
            "accountsBtnText",
            "chatSearchInput",
            "cleanupRunBtn",
        ]
        for old_id in removed_ids:
            with self.subTest(removed_id=old_id):
                self.assertNotIn(old_id, html_ids)

        # The chat message search and worktree cleanup controls were removed entirely.
        self.assertNotIn('aria-label="Buscar mensajes"', html)
        self.assertNotIn("Limpiar WT", html)
        self.assertNotIn("chatSearchInput", js)
        self.assertNotIn("cleanupRunBtn", js)
        self.assertNotIn("messageQuery", js)

        # 3. Chat-first controls, OpenBot-style model/accounts panel, worker template & diff modal are present.
        required_controls = [
            "toggleSidebarBtn",
            "repoName",
            "agentSearchInput",
            "agentDiffBtn",
            "diffModal",
            "diffViewer",
            "copyDiffBtn",
            "scrollToBottomBtn",
            "mentionPopover",
            "toastContainer",
            "usageRingsBar",
            "settingsBtn",
            "usageHoverPopover",
            "modelAccountPopover",
            "popoverTargetBar",
            "openbotPopoverMount",
            "workerTemplateBtn",
            "workerTemplatePane",
            "taskAgentsCount",
            "wtSaveBtn",
            "memberConfigBar",
            "memberModelPickerBtn",
            "memberTriggerModel",
            "memberTriggerEffort",
            "composerAddBtn",
            "composerAddMenu",
            "menuAttachLocalBtn",
            "projectPicker",
            "openProjectFromGithubBtn",
            "githubRepoModal",
        ]
        for control in required_controls:
            with self.subTest(control=control):
                self.assertIn(control, html_ids)

        # The topbar right side holds the live usage rings followed by the global
        # settings gear, which is the only trigger for the model/accounts popover.
        topbar_right = html[html.index('<div class="topbar-right">'):html.index("</header>")]
        self.assertNotIn('id="connPill"', topbar_right)
        self.assertNotIn('id="connText"', topbar_right)
        self.assertIn('id="usageRingsBar"', topbar_right)
        self.assertIn('id="settingsBtn"', topbar_right)
        self.assertLess(
            topbar_right.index('id="usageRingsBar"'),
            topbar_right.index('id="settingsBtn"'),
            "settings gear must sit to the right of the usage rings",
        )
        settings_start = topbar_right.index('<button id="settingsBtn"')
        settings_markup = topbar_right[settings_start:topbar_right.index("</button>", settings_start)]
        self.assertIn('class="settings-gear-btn"', settings_markup)
        self.assertIn('type="button"', settings_markup)
        self.assertIn('title="Configuración de modelos y cuentas"', settings_markup)
        self.assertIn('aria-label="Configuración de modelos y cuentas"', settings_markup)
        self.assertIn('aria-haspopup="dialog"', settings_markup)
        self.assertIn('aria-expanded="false"', settings_markup)
        self.assertIn('width="20" height="20"', settings_markup)
        self.assertIn('viewBox="0 0 24 24"', settings_markup)
        self.assertIn('fill="none"', settings_markup)
        self.assertIn('stroke="currentColor"', settings_markup)
        self.assertIn('stroke-width="1.5"', settings_markup)
        self.assertIn('stroke-linecap="round"', settings_markup)
        self.assertIn('stroke-linejoin="round"', settings_markup)
        self.assertIn('shape-rendering="geometricPrecision"', settings_markup)
        self.assertIn('aria-hidden="true"', settings_markup)
        self.assertIn("<svg", settings_markup)
        self.assertIn("<path", settings_markup)
        self.assertIn("<circle", settings_markup)
        gear_path = re.search(r'<path d="([^"]+)"/>', settings_markup)
        self.assertIsNotNone(gear_path, settings_markup)
        self.assertEqual(gear_path.group(1).count("A"), 12)
        self.assertEqual(gear_path.group(1).count("C"), 12)
        # The gear must be a transparent inline outline, never an opaque image/rect badge.
        self.assertNotIn("<rect", settings_markup)
        self.assertNotIn('fill="#', settings_markup)
        self.assertIn('id="usageHoverPopover"', html)
        self.assertNotIn("connPill", js)
        self.assertNotIn("connText", js)
        self.assertIn("USAGE_VIEWPORT_RIGHT_MARGIN = 24", js)
        self.assertIn('settingsBtn: document.getElementById("settingsBtn")', js)

        # GitHub modal copy is simplified and branch input is removed.
        self.assertIn('id="openProjectFromGithubBtn"', html)
        self.assertNotIn('id="menuAddGithubRepoBtn"', html)
        self.assertIn('<h2 id="githubRepoModalTitle">Abrir desde GitHub</h2>', html)
        self.assertIn('placeholder="https://github.com/owner/repo"', html)
        self.assertIn('<button id="githubRepoSubmitBtn" class="btn-primary" type="submit">Añadir</button>', html)
        self.assertNotIn("githubRepoBranchInput", js)
        self.assertIn("JSON.stringify({ repo, switch: true })", js)
        self.assertIn('submitBtn.textContent = "Añadir";', js)

        # Plantilla workers sits inside "Equipo fijo" (before "Workers dinámicos"), and redundant scope/mode dropdowns are gone.
        self.assertNotIn("memberRevModeSelect", html_ids)
        self.assertNotIn("memberSaveScope", html_ids)
        self.assertLess(
            html.index('id="workerTemplateBtn"'),
            html.index('id="taskGroup"'),
            "Plantilla workers should live inside Equipo fijo above Workers dinámicos",
        )

        # 4. Stylesheet is dark-only and defines OpenBot-style two-column panel & 2-column workbench.
        self.assertNotIn(':root[data-theme="light"]', css)
        self.assertNotIn(".changes-bar", css)
        self.assertIn(
            ".workbench.sidebar-collapsed { grid-template-columns: minmax(0, 1fr); }",
            css,
            "collapsing the sidebar must collapse the grid to 1 full-width column so chat-pane never shrinks to 0px",
        )
        required_css_tokens = [
            "color-scheme: dark;",
            ".drawer-open",
            ".sidebar-collapsed",
            ".member-config-bar",
            ".model-trigger-pill",
            ".template-pane",
            ".usage-rings-bar",
            ".usage-ring-btn",
            ".settings-gear-btn",
            ".usage-ring-arc",
            ".usage-popover",
            ".ob-popover",
            ".ob-panel",
            ".ob-rail",
            ".ob-rail-num",
            ".ob-rail-dot",
            ".ob-model-row",
            ".ob-radio",
            ".ob-effort-select",
            ".mention-popover",
            ".mention-item",
            ".toast-container",
            ".toast-warning",
        ]
        for token in required_css_tokens:
            with self.subTest(css_token=token):
                self.assertIn(token, css)
        self.assertIn("@media", css, "responsive drawer/collapse rules require a media query")

        # The gear keeps the topbar visual language and comfortable edge spacing.
        self.assertIn(".topbar-right {\n  gap: 8px;\n  margin-right: 12px;\n}", css)

        gear_css_start = css.index("\n.settings-gear-btn {")
        gear_css = css[gear_css_start:css.index(".usage-popover {", gear_css_start)]
        self.assertIn("width: 32px;", gear_css)
        self.assertIn("height: 32px;", gear_css)
        self.assertIn("border-radius: 999px;", gear_css)
        self.assertIn("background: transparent;", gear_css)
        self.assertIn("color: var(--text-secondary);", gear_css)
        self.assertIn("color: #f4f4f5;", gear_css)
        self.assertIn("rgba(255, 255, 255, 0.08)", gear_css)
        self.assertIn("width: 20px;", gear_css)
        self.assertIn("height: 20px;", gear_css)
        self.assertIn(".settings-gear-btn.is-open", css)
        self.assertIn(".settings-gear-btn:focus-visible", css)

        gear_base = re.search(r"\.settings-gear-btn\s*\{([^}]*)\}", css)
        gear_active = re.search(r"\.settings-gear-btn:active\s*\{([^}]*)\}", css)
        self.assertIsNotNone(gear_base)
        self.assertIsNotNone(gear_active)
        base_body = gear_base.group(1)
        self.assertIn("transform: none", base_body)
        self.assertIn("transform: none", gear_active.group(1))
        gear_transition = re.search(r"transition:\s*([^;]+);", base_body)
        self.assertIsNotNone(gear_transition)
        self.assertNotIn("transform", gear_transition.group(1))
        self.assertNotIn("scale(", gear_css, "the settings gear must not jump or shrink when pressed")

        # 5. JavaScript wires auto_execute, OpenBot accounts/models picker, worker template & diff modal.
        self.assertIn("auto_execute", js, "#equipo should trigger automatic worktree orchestration")
        self.assertIn("mentionPopover", js, "@mention popover handlers are required")
        self.assertIn("scrollToBottom", js, "smart auto-scroll handling is required")
        self.assertIn("function toast", js, "toast notification helper is required")
        self.assertIn("toastContainer", js, "toasts must be mounted in the toast container")
        self.assertIn("/api/accounts", js, "accounts API endpoint must be called from the UI")
        self.assertIn("/api/models/config", js, "models config endpoint must be called from the UI")
        self.assertIn("/api/models/discover", js, "models discovery endpoint must be called from the UI")
        self.assertIn("/api/agents/worker_template/config", js, "worker template config endpoint must be called")
        self.assertIn("openDiffModal", js, "on-demand diff modal must be wired")

        # 6. Live usage rings: startup snapshot, streaming SSE updates, and hover popover.
        self.assertIn("state.usageAccounts", js)
        self.assertIn("hoveredUsageAccountId", js)
        self.assertIn("function applyUsageSnapshot", js)
        self.assertIn("function fetchUsage", js)
        self.assertIn("/api/usage", js, "usage endpoint must be fetched without a page reload")
        self.assertIn('handle("usage_update"', js, "usage_update SSE events must update the rings")
        self.assertIn("renderUsageRingsHtml", js)
        self.assertIn("renderUsagePopoverHtml", js)
        self.assertIn("stroke-dashoffset", js, "ring arcs must update in place for smooth depletion")
        self.assertIn("USAGE_HOVER_HIDE_MS", js, "hover must use a short grace timer")
        self.assertIn("visibilitychange", js, "returning to the tab must refresh usage")
        self.assertNotIn("accountsBtn", js, "the old text accounts pill must not be queried anymore")
        self.assertNotIn("relayPill", js, "the old relay text pill must not be queried anymore")
        self.assertIn("usageRingsBar", html)
        self.assertIn("usageHoverPopover", html)
        self.assertNotIn('id="relayPill"', html)
        self.assertNotIn('id="accountsBtn"', html)

        # 7. The settings gear owns the model/accounts popover; rings only preview usage.
        self.assertIn("openModelPopover(els.settingsBtn", js)
        self.assertIn('els.settingsBtn.classList.toggle("is-open"', js)
        self.assertIn('els.settingsBtn.setAttribute("aria-expanded"', js)
        settings_click_start = js.index('on(els.settingsBtn, "click"')
        settings_click = js[settings_click_start:js.index("});", settings_click_start)]
        self.assertIn("hideUsageHoverPopover()", settings_click)
        self.assertIn("openModelPopover(els.settingsBtn", settings_click)
        ring_click_start = js.index('on(els.usageRingsBar, "click"')
        ring_click = js[ring_click_start:js.index("});", ring_click_start)]
        self.assertNotIn("openModelPopover", ring_click)
        self.assertIn("showUsageHoverPopover", ring_click)
        mousedown_start = js.index('on(document, "mousedown"')
        mousedown_block = js[mousedown_start:js.index('on(window, "resize"', mousedown_start)]
        self.assertIn("els.settingsBtn && els.settingsBtn.contains(target)", mousedown_block)

        # 8. The UI stays fully offline: no external CDN references in the JS bundle.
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


    def test_web_server_project_switching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base_dir = Path(tmp)
            repo_a = _init_git_repo(base_dir / "repo-a")
            repo_b = _init_git_repo(base_dir / "repo-b")
            _write_team_toml(repo_a, "Hola desde A")
            _write_team_toml(repo_b, "Hola desde B")
            plain_dir = base_dir / "plain"
            plain_dir.mkdir()

            hub_a = ChatHub(repo_root=repo_a, config=load_config(repo_a / "team.toml"))
            recent_file = base_dir / "recent-projects.json"
            server = create_web_server(
                hub_a,
                host="127.0.0.1",
                port=0,
                recent_projects_file=recent_file,
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{port}"

            def _get(path: str) -> dict[str, Any]:
                with urllib.request.urlopen(f"{base_url}{path}", timeout=5) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            def _post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
                req = urllib.request.Request(
                    f"{base_url}{path}",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    try:
                        return exc.code, json.loads(exc.read().decode("utf-8"))
                    finally:
                        exc.close()

            try:
                # Listing: active project, no recent yet, sibling repos detected.
                listing = _get("/api/projects")
                self.assertEqual(Path(listing["active"]["path"]), repo_a)
                self.assertEqual(listing["recent"], [])
                sibling_paths = {Path(item["path"]) for item in listing["siblings"]}
                self.assertIn(repo_b, sibling_paths)
                self.assertNotIn(repo_a, sibling_paths)

                # Directory explorer marks git repos and team.toml folders.
                browsed = _get(
                    "/api/projects/browse?path=" + urllib.parse.quote(str(base_dir))
                )
                self.assertEqual(Path(browsed["path"]), base_dir)
                self.assertFalse(browsed["is_git"])
                entries = {entry["name"]: entry for entry in browsed["entries"]}
                self.assertTrue(entries["repo-a"]["is_git"])
                self.assertTrue(entries["repo-a"]["has_team_config"])
                self.assertTrue(entries["repo-b"]["is_git"])
                self.assertIn("plain", entries)
                self.assertFalse(entries["plain"]["is_git"])

                # Invalid paths are rejected with clear errors.
                status, error = _post(
                    "/api/projects/select", {"path": str(base_dir / "missing")}
                )
                self.assertEqual(status, 404)
                self.assertIn("no existe", error["error"])

                status, error = _post("/api/projects/select", {"path": str(plain_dir)})
                self.assertEqual(status, 400)
                self.assertIn("repositorio git", error["error"])

                # Unreadable sibling folder (e.g. lost+found) must not crash /api/projects or browse.
                locked_dir = base_dir / "lost+found"
                locked_dir.mkdir()
                locked_dir.chmod(0o000)
                try:
                    self.assertIn("siblings", _get("/api/projects"))
                    browsed_locked = _get(
                        f"/api/projects/browse?path={urllib.parse.quote(str(base_dir))}"
                    )
                    self.assertIn("entries", browsed_locked)
                finally:
                    locked_dir.chmod(0o755)

                # Build some history in the original project.
                hub_a.send_team_message(
                    "Hola equipo A", allow_delegation=False, async_exec=False
                )
                self.assertGreaterEqual(len(hub_a.team_messages), 2)

                # SSE clients attached to the old bus get a project_changed notice.
                sse_lines: list[str] = []

                def _read_sse() -> None:
                    try:
                        with urllib.request.urlopen(
                            f"{base_url}/api/events", timeout=6
                        ) as resp:
                            for _ in range(40):
                                line = resp.readline().decode("utf-8", errors="replace")
                                if not line:
                                    break
                                sse_lines.append(line)
                                if "project_changed" in line:
                                    break
                    except OSError:
                        pass

                sse_thread = threading.Thread(target=_read_sse, daemon=True)
                sse_thread.start()
                time.sleep(0.15)

                status, switched = _post("/api/projects/select", {"path": str(repo_b)})
                self.assertEqual(status, 200)
                self.assertEqual(Path(switched["state"]["repo_root"]), repo_b)
                self.assertEqual(switched["state"]["repo_name"], "repo-b")
                self.assertEqual(Path(switched["project"]["path"]), repo_b)
                self.assertEqual(Path(_get("/api/state")["repo_root"]), repo_b)

                sse_thread.join(timeout=5)
                self.assertTrue(any("project_changed" in line for line in sse_lines))

                # Recent projects are persisted and list the new project first.
                saved = json.loads(recent_file.read_text(encoding="utf-8"))
                self.assertEqual(Path(saved["projects"][0]["path"]), repo_b)

                # Switching back reuses the cached hub: conversation history survives.
                status, back = _post("/api/projects/select", {"path": str(repo_a)})
                self.assertEqual(status, 200)
                self.assertEqual(back["state"]["repo_name"], "repo-a")
                contents = [msg["content"] for msg in back["state"]["team_messages"]]
                self.assertIn("Hola equipo A", contents)

                listing_after = _get("/api/projects")
                recent_paths = [Path(item["path"]) for item in listing_after["recent"]]
                self.assertEqual(recent_paths[0], repo_a)
                self.assertIn(repo_b, recent_paths)
            finally:
                server.shutdown()
                server.server_close()


    def test_run_selector_switches_runs_and_clears_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            hub = ChatHub(repo_root=repo, config=build_mock_config(), dry_run=True)

            parallel_run = hub.start_run(
                "Parallel goal", preset="lead-workers", dry_run=True, async_exec=False
            )
            self.assertEqual(parallel_run["status"], "completed")
            pipeline_run = hub.start_run(
                "Pipeline goal", preset="pipeline", dry_run=True, async_exec=False
            )
            self.assertEqual(pipeline_run["status"], "completed")
            self.assertNotEqual(parallel_run["run_id"], pipeline_run["run_id"])
            # Starting a new run already replaces the previous run's tasks in the roster.
            self.assertEqual(
                {aid for aid, ag in hub.agents.items() if ag.role == "task"},
                {"task:implement"},
            )

            server = create_web_server(
                hub,
                host="127.0.0.1",
                port=0,
                recent_projects_file=Path(tmp) / "recent.json",
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{port}"

            def _get_state() -> dict[str, Any]:
                with urllib.request.urlopen(f"{base_url}/api/state", timeout=5) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            def _select_run(run_id: str) -> tuple[int, dict[str, Any]]:
                req = urllib.request.Request(
                    f"{base_url}/api/runs/select",
                    data=json.dumps({"run_id": run_id}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))

            def _task_agents(snapshot: dict[str, Any]) -> set[str]:
                return {
                    aid for aid, agent in snapshot["agents"].items() if agent["role"] == "task"
                }

            try:
                # Select the first run: its tasks appear in the sidebar.
                status, payload = _select_run(parallel_run["run_id"])
                self.assertEqual(status, 200)
                self.assertEqual(payload["run"]["run_id"], parallel_run["run_id"])
                snapshot = _get_state()
                self.assertEqual(snapshot["active_run_id"], parallel_run["run_id"])
                self.assertEqual(
                    _task_agents(snapshot),
                    {"task:core-module", "task:helper-module", "task:integration-summary"},
                )

                # Switching runs drops the previous run's tasks and loads the new ones.
                status, payload = _select_run(pipeline_run["run_id"])
                self.assertEqual(status, 200)
                self.assertEqual(payload["run"]["run_id"], pipeline_run["run_id"])
                snapshot = _get_state()
                self.assertEqual(snapshot["active_run_id"], pipeline_run["run_id"])
                self.assertEqual(_task_agents(snapshot), {"task:implement"})
                self.assertIn("lead", snapshot["agents"])

                # Empty selection returns to chat-only mode and clears task agents.
                status, payload = _select_run("")
                self.assertEqual(status, 200)
                self.assertIsNone(payload["run"])
                snapshot = _get_state()
                self.assertEqual(snapshot["active_run_id"], "")
                self.assertIsNone(snapshot["active_run"])
                self.assertEqual(_task_agents(snapshot), set())
                self.assertIn("lead", snapshot["agents"])
            finally:
                server.shutdown()
                server.server_close()


    def test_run_actions_state_diff_merge_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            hub = ChatHub(repo_root=repo, config=build_mock_config(), dry_run=True)
            run = hub.start_run(
                "Run actions goal", preset="lead-workers", dry_run=True, async_exec=False
            )
            self.assertEqual(run["status"], "completed")
            run_id = run["run_id"]

            server = create_web_server(
                hub, host="127.0.0.1", port=0, recent_projects_file=Path(tmp) / "recent.json"
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{port}"

            try:
                snapshot = _get_json(base_url, "/api/state")
                git_status = snapshot["git_status"]
                self.assertEqual(git_status["branch"], "main")
                self.assertFalse(git_status["dirty"])
                self.assertEqual(git_status["changed_count"], 0)

                entry = next(r for r in snapshot["runs"] if r["run_id"] == run_id)
                self.assertTrue(entry["integration_exists"])
                self.assertGreaterEqual(entry["worktrees_count"], 4)

                # Full integrated diff plus per-file summary.
                diff = _get_json(base_url, f"/api/runs/{run_id}/diff")
                self.assertEqual(diff["integration_branch"], entry["integration_branch"])
                self.assertIn("agent_output_core-module.txt", diff["diff"])
                self.assertTrue(diff["stat"].strip())
                self.assertIn(
                    "agent_output_core-module.txt",
                    {item["path"] for item in diff["files"]},
                )

                # Dirty working tree blocks merges with a clear 400.
                dirty = repo / "dirty.txt"
                dirty.write_text("dirty\n", encoding="utf-8")
                status, payload = _post_json(base_url, f"/api/runs/{run_id}/merge", {})
                self.assertEqual(status, 400)
                self.assertIn("sin commitear", payload["error"])
                self.assertEqual(payload["changed_count"], 1)
                dirty.unlink()

                # Clean merge applies the integration branch to main.
                status, merged = _post_json(base_url, f"/api/runs/{run_id}/merge", {})
                self.assertEqual(status, 200)
                self.assertTrue(merged["ok"])
                self.assertEqual(merged["branch"], "main")
                self.assertTrue((repo / "agent_output_core-module.txt").is_file())
                self.assertFalse(git_ops.git_status(repo)["dirty"])

                # Cleanup removes worktrees and branches but preserves run.json.
                status, cleaned = _post_json(
                    base_url,
                    f"/api/runs/{run_id}/cleanup",
                    {"delete_branches": True},
                )
                self.assertEqual(status, 200)
                self.assertGreaterEqual(cleaned["removed_worktrees"], 4)
                self.assertFalse(cleaned["integration_exists"])
                self.assertEqual(cleaned["worktrees_count"], 0)
                self.assertTrue((repo / ".agent-team" / "runs" / run_id / "run.json").is_file())

                refreshed = _get_json(base_url, "/api/state")
                entry = next(r for r in refreshed["runs"] if r["run_id"] == run_id)
                self.assertFalse(entry["integration_exists"])
                self.assertEqual(entry["worktrees_count"], 0)
            finally:
                server.shutdown()
                server.server_close()

    def test_run_merge_conflict_aborts_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            hub = ChatHub(repo_root=repo, config=build_mock_config(), dry_run=True)
            run = hub.start_run(
                "Conflict goal", preset="lead-workers", dry_run=True, async_exec=False
            )
            self.assertEqual(run["status"], "completed")
            run_id = run["run_id"]

            # Create a conflicting commit on main for a file the integration branch adds.
            (repo / "agent_output_core-module.txt").write_text(
                "main version\n", encoding="utf-8"
            )
            subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True)
            subprocess.run(
                ["git", "commit", "-m", "conflicting main change"],
                cwd=str(repo),
                check=True,
                capture_output=True,
            )

            server = create_web_server(
                hub, host="127.0.0.1", port=0, recent_projects_file=Path(tmp) / "recent.json"
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{port}"

            try:
                status, payload = _post_json(base_url, f"/api/runs/{run_id}/merge", {})
                self.assertEqual(status, 409)
                self.assertIn("agent_output_core-module.txt", payload["conflicted_files"])

                # The aborted merge must leave the repo clean and out of merge state.
                self.assertFalse(git_ops.git_status(repo)["dirty"])
                merge_head = subprocess.run(
                    ["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"],
                    cwd=str(repo),
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(merge_head.returncode, 0)
                self.assertEqual(
                    (repo / "agent_output_core-module.txt").read_text(encoding="utf-8"),
                    "main version\n",
                )
            finally:
                server.shutdown()
                server.server_close()

    def test_run_squash_merge_and_pr_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            hub = ChatHub(repo_root=repo, config=build_mock_config(), dry_run=True)
            run = hub.start_run(
                "Squash goal", preset="lead-workers", dry_run=True, async_exec=False
            )
            self.assertEqual(run["status"], "completed")
            run_id = run["run_id"]
            state = hub.get_run(run_id)

            # Add a distinctive commit on the integration worktree so squash creates a commit.
            integration_wt = Path(state.integration_worktree)
            (integration_wt / "squash_marker.txt").write_text("squash\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=str(integration_wt), check=True)
            subprocess.run(
                ["git", "commit", "-m", "integration marker"],
                cwd=str(integration_wt),
                check=True,
                capture_output=True,
            )

            server = create_web_server(
                hub, host="127.0.0.1", port=0, recent_projects_file=Path(tmp) / "recent.json"
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{port}"

            try:
                status, merged = _post_json(
                    base_url, f"/api/runs/{run_id}/merge", {"squash": True}
                )
                self.assertEqual(status, 200)
                self.assertTrue(merged["squash"])
                self.assertTrue((repo / "squash_marker.txt").is_file())

                parents = subprocess.run(
                    ["git", "rev-list", "--parents", "-n", "1", "HEAD"],
                    cwd=str(repo),
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.split()
                self.assertEqual(len(parents) - 1, 1, "squash merge must create a single-parent commit")

                with mock.patch(
                    "agent_team.chat_hub.git_ops.create_github_pr",
                    return_value="https://example.test/pull/1",
                ) as create_pr:
                    status, payload = _post_json(
                        base_url, f"/api/runs/{run_id}/pr", {"draft": True}
                    )
                self.assertEqual(status, 200)
                self.assertEqual(payload["pr_url"], "https://example.test/pull/1")
                create_pr.assert_called_once()
                args, kwargs = create_pr.call_args
                self.assertEqual(args[1], state.integration_branch)
                self.assertTrue(kwargs["draft"])

                snapshot = _get_json(base_url, "/api/state")
                entry = next(r for r in snapshot["runs"] if r["run_id"] == run_id)
                self.assertEqual(entry["pr_url"], "https://example.test/pull/1")
            finally:
                server.shutdown()
                server.server_close()

    def test_web_models_selector_and_agy_auth_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp) / "repo")
            hub = ChatHub(repo_root=repo, config=build_mock_config(), dry_run=True)
            hub.send_direct_message("lead", "Mensaje previo que debe sobrevivir", async_exec=False)
            prev_direct_count = len(hub.agents["lead"].direct_messages)

            login_calls: list[dict[str, Any]] = []
            api_key_calls: list[dict[str, Any]] = []

            def _fake_discover(adapter: str, preset: str | None, **_kw: Any):
                if adapter == "cli" and preset == "antigravity":
                    return (
                        [
                            ModelOption("gemini-4-neon-xhigh", "Gemini 4 Neon (XHigh)"),
                            ModelOption("gemini-4-carbon-medium", "Gemini 4 Carbon (Medium)"),
                        ],
                        "agy models",
                    )
                if adapter == "cli" and preset == "opencode":
                    return (
                        [ModelOption("opencode/deepseek-v4.1-flash-free", "")],
                        "opencode models",
                    )
                return ([], "empty")

            def _fake_agy_status() -> dict[str, Any]:
                return {
                    "installed": True,
                    "binary": "/usr/bin/agy",
                    "authenticated": True,
                    "auth_mode": "oauth",
                    "quota": [
                        {"group": "Gemini Models", "window": "Weekly Limit Remaining", "remaining": "88%", "resets_at": ""}
                    ],
                    "models_count": 2,
                    "terminal_available": True,
                    "terminal": "ghostty",
                    "detail": "Sesión activa en Antigravity (2 modelos).",
                }

            def _fake_agy_login(*, switch_account: bool = False) -> dict[str, Any]:
                login_calls.append({"switch_account": switch_account})
                return {
                    "ok": True,
                    "launched": True,
                    "terminal": "ghostty",
                    "command": "agy",
                    "message": "Abierto agy en ghostty.",
                }

            def _fake_api_key(*, enabled: bool, api_key: str | None = None) -> dict[str, Any]:
                api_key_calls.append({"enabled": enabled, "has_key": bool(api_key)})
                return {"ok": True, "model_provider": "gemini" if enabled else ""}

            store = AccountStore(
                accounts_file=Path(tmp) / "accounts.json",
                profiles_dir=Path(tmp) / "profiles",
                runner=lambda argv, _env, _t: (0, "Logged in using ChatGPT\n", "") if "codex" in argv[0] else (0, "{}", ""),
                which_fn=lambda name: f"/usr/bin/{name}" if name in ("agy", "codex", "claude", "opencode", "ollama") else None,
                agy_status_fn=_fake_agy_status,
                agy_login_fn=_fake_agy_login,
                agy_api_key_fn=_fake_api_key,
                terminal_detector=lambda: ("ghostty", ["ghostty", "-e"]),
                popen_fn=lambda _argv, **_kw: object(),
            )
            server = create_web_server(
                hub,
                host="127.0.0.1",
                port=0,
                recent_projects_file=Path(tmp) / "recent.json",
                discover_models_fn=_fake_discover,
                agy_status_fn=_fake_agy_status,
                agy_login_fn=_fake_agy_login,
                agy_api_key_fn=_fake_api_key,
                account_store=store,
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{port}"

            try:
                # 1. Read active models config view
                cfg_view = _get_json(base_url, "/api/models/config")
                self.assertIn("tiers", cfg_view)
                self.assertIn("providers", cfg_view)
                self.assertTrue(any(p["key"] == "cli:antigravity" for p in cfg_view["providers"]))

                # 2. Discover models for agy (returns both raw models and OpenBot grouped_models)
                disc = _get_json(base_url, "/api/models/discover?adapter=cli&preset=antigravity")
                self.assertEqual(disc["source"], "agy models")
                self.assertEqual([m["id"] for m in disc["models"]], ["gemini-4-neon-xhigh", "gemini-4-carbon-medium"])
                self.assertEqual([g["label"] for g in disc["grouped_models"]], ["Gemini 4 Neon", "Gemini 4 Carbon"])

                # 2b. Accounts API (GET, POST add extra account, login, assign to lead, delete)
                accs_view = _get_json(base_url, "/api/accounts")
                self.assertTrue(any(a["id"] == "default:antigravity" and a["authenticated"] for a in accs_view["accounts"]))
                status, added = _post_json(
                    base_url,
                    "/api/accounts",
                    {"provider": "codex", "label": "Cuenta 2", "subtitle": "work@example.com"},
                )
                self.assertEqual(status, 201, added)
                cx2_id = added["account"]["id"]
                codex_items = [a for a in added["accounts_view"]["accounts"] if a["provider"] == "codex"]
                self.assertEqual([a["account_number"] for a in codex_items], [1, 2])

                status, cx_login = _post_json(
                    base_url,
                    f"/api/accounts/{urllib.parse.quote(cx2_id, safe='')}/login",
                    {"mode": "oauth"},
                )
                self.assertEqual(status, 200, cx_login)
                self.assertTrue(cx_login["launched"])
                self.assertIn("CODEX_HOME=", cx_login["command"])

                status, assigned_cx2 = _post_json(
                    base_url,
                    "/api/agents/lead/config",
                    {
                        "account_id": cx2_id,
                        "adapter": "cli",
                        "preset": "codex",
                        "model": "gpt-5.2-codex",
                        "reasoning_effort": "high",
                        "save_scope": "memory",
                    },
                )
                self.assertEqual(status, 200, assigned_cx2)
                self.assertEqual(hub.agents["lead"].account_id, cx2_id)
                self.assertIn("CODEX_HOME", hub.config.agent_for_role("lead").env)

                status, deleted = _post_json(
                    base_url,
                    f"/api/accounts/{urllib.parse.quote(cx2_id, safe='')}/delete",
                    {},
                )
                self.assertEqual(status, 200, deleted)
                self.assertEqual(deleted["deleted_id"], cx2_id)

                # 3. Apply 3-tier models live and save to project team.toml
                status, updated = _post_json(
                    base_url,
                    "/api/models/config",
                    {
                        "save_scope": "project",
                        "lead": {"adapter": "cli", "preset": "antigravity", "model": "gemini-4-neon-xhigh"},
                        "worker": {
                            "same_as_lead": False,
                            "adapter": "cli",
                            "preset": "opencode",
                            "model": "opencode/deepseek-v4.1-flash-free",
                        },
                        "reviewer": {
                            "mode": "custom",
                            "adapter": "cli",
                            "preset": "antigravity",
                            "model": "gemini-4-carbon-medium",
                        },
                        "policies": {
                            "max_parallel": 8,
                            "escalate_after": 4,
                            "review_mode": "final",
                            "review_enabled": True,
                            "scout_enabled": True,
                        },
                    },
                )
                self.assertEqual(status, 200, updated)
                self.assertTrue(updated["ok"])
                saved_file = repo / ".agent-team" / "team.toml"
                self.assertTrue(saved_file.is_file())
                # Live roster updated immediately and preserved chat history!
                self.assertEqual(hub.agents["lead"].model, "gemini-4-neon-xhigh")
                self.assertEqual(hub.agents["reviewer"].model, "gemini-4-carbon-medium")
                self.assertEqual(len(hub.agents["lead"].direct_messages), prev_direct_count)
                self.assertIn("gemini-4-neon-xhigh", hub.config.agent_for_role("lead").command)
                # Saved file round-trips cleanly
                reloaded = load_config(saved_file)
                self.assertEqual(reloaded.max_parallel, 8)
                self.assertEqual(reloaded.escalate_after, 4)
                self.assertEqual(reloaded.review_mode, "final")
                self.assertEqual(reloaded.agent_for_role("worker").model, "opencode/deepseek-v4.1-flash-free")

                # 3b. Per-member inline config (lead effort, worker_template BEFORE tasks, reviewer, individual task)
                status, lead_up = _post_json(
                    base_url,
                    "/api/agents/lead/config",
                    {
                        "adapter": "cli",
                        "preset": "antigravity",
                        "model": "gemini-4-neon-xhigh",
                        "reasoning_effort": "xhigh",
                        "save_scope": "project",
                    },
                )
                self.assertEqual(status, 200, lead_up)
                self.assertEqual(hub.agents["lead"].reasoning_effort, "xhigh")

                status, wt_up = _post_json(
                    base_url,
                    "/api/agents/worker_template/config",
                    {
                        "same_as_lead": False,
                        "adapter": "cli",
                        "preset": "opencode",
                        "model": "opencode/deepseek-v4.1-flash-free",
                        "reasoning_effort": "low",
                        "max_parallel": 9,
                        "escalate_after": 3,
                        "scout_enabled": True,
                        "save_scope": "project",
                    },
                )
                self.assertEqual(status, 200, wt_up)
                snap_wt = _get_json(base_url, "/api/state")["worker_template"]
                self.assertEqual(snap_wt["model"], "opencode/deepseek-v4.1-flash-free")
                self.assertEqual(snap_wt["reasoning_effort"], "low")
                self.assertEqual(snap_wt["max_parallel"], 9)

                # Individual dynamic worker override does NOT mutate the worker template
                hub.register_or_update_agent("task:api-demo", label="backend · api-demo", role="task")
                status, task_up = _post_json(
                    base_url,
                    "/api/agents/task%3Aapi-demo/config",
                    {
                        "adapter": "cli",
                        "preset": "antigravity",
                        "model": "gemini-4-carbon-medium",
                        "reasoning_effort": "high",
                    },
                )
                self.assertEqual(status, 200, task_up)
                self.assertEqual(hub.agents["task:api-demo"].model, "gemini-4-carbon-medium")
                self.assertEqual(hub.agents["task:api-demo"].reasoning_effort, "high")
                self.assertEqual(hub.config.agent_for_role("worker").model, "opencode/deepseek-v4.1-flash-free")

                # Persisted team.toml keeps lead & worker effort cleanly
                reloaded2 = load_config(saved_file)
                self.assertEqual(reloaded2.agent_for_role("lead").reasoning_effort, "xhigh")
                self.assertEqual(reloaded2.agent_for_role("worker").reasoning_effort, "low")
                self.assertEqual(reloaded2.max_parallel, 9)

                # 4. agy status & login endpoints
                agy_st = _get_json(base_url, "/api/agy/status")
                self.assertTrue(agy_st["authenticated"])
                self.assertEqual(agy_st["quota"][0]["remaining"], "88%")

                status, login_res = _post_json(base_url, "/api/agy/login", {"mode": "oauth", "switch_account": True})
                self.assertEqual(status, 200)
                self.assertTrue(login_res["launched"])
                self.assertEqual(login_calls, [{"switch_account": True}])

                status, key_res = _post_json(
                    base_url, "/api/agy/login", {"mode": "gemini_api_key", "api_key": "fake-key"}
                )
                self.assertEqual(status, 200)
                self.assertEqual(api_key_calls[-1], {"enabled": True, "has_key": True})
            finally:
                server.shutdown()
                server.server_close()

    def test_global_team_models_shared_across_projects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            xdg_dir = base / "xdg-config"
            repo_a = _init_git_repo(base / "repo-a")
            repo_b = _init_git_repo(base / "repo-b")
            # Give repo_b a stale local team.toml to prove global config wins across project switches
            _write_team_toml(repo_b, "stale local repo b")

            with mock.patch.dict("os.environ", {"XDG_CONFIG_HOME": str(xdg_dir)}):
                from agent_team.config import global_config_path, save_config

                gpath = global_config_path()
                save_config(build_mock_config(), gpath)
                hub_a = ChatHub(repo_root=repo_a, config=load_config(gpath), config_path=gpath)
                server = create_web_server(
                    hub_a,
                    host="127.0.0.1",
                    port=0,
                    recent_projects_file=base / "recent.json",
                )
                port = server.server_address[1]
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                base_url = f"http://127.0.0.1:{port}"
                try:
                    # 1. Configure lead & worker models in repo_a (saved globally)
                    status, res = _post_json(
                        base_url,
                        "/api/agents/lead/config",
                        {
                            "adapter": "cli",
                            "preset": "antigravity",
                            "model": "gemini-4-neon-xhigh",
                            "reasoning_effort": "xhigh",
                            "save_scope": "global",
                        },
                    )
                    self.assertEqual(status, 200, res)
                    self.assertEqual(Path(res["saved_path"]), gpath)

                    # 2. Switch to repo_b -> inherits exact same global lead model
                    status, sw_b = _post_json(base_url, "/api/projects/select", {"path": str(repo_b)})
                    self.assertEqual(status, 200, sw_b)
                    self.assertEqual(sw_b["state"]["agents"]["lead"]["model"], "gemini-4-neon-xhigh")

                    # 3. Change worker template model in repo_b -> propagates to cached repo_a too
                    status, wt_b = _post_json(
                        base_url,
                        "/api/agents/worker_template/config",
                        {
                            "adapter": "cli",
                            "preset": "opencode",
                            "model": "opencode/deepseek-v4.1-flash-free",
                            "reasoning_effort": "low",
                            "save_scope": "global",
                        },
                    )
                    self.assertEqual(status, 200, wt_b)

                    status, sw_a = _post_json(base_url, "/api/projects/select", {"path": str(repo_a)})
                    self.assertEqual(status, 200, sw_a)
                    self.assertEqual(
                        sw_a["state"]["worker_template"]["model"],
                        "opencode/deepseek-v4.1-flash-free",
                    )
                    self.assertEqual(sw_a["state"]["agents"]["lead"]["model"], "gemini-4-neon-xhigh")
                finally:
                    server.shutdown()
                    server.server_close()

    def test_web_server_open_github_project_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base_dir = Path(tmp).resolve()
            env = mock.patch.dict("os.environ", {"XDG_CONFIG_HOME": str(base_dir / "clean-config")})
            env.start()
            self.addCleanup(env.stop)
            self.assertFalse(global_config_path().exists())
            repo_a = _init_git_repo(base_dir / "repo-a")
            _write_team_toml(repo_a, "Hola desde A")

            hub_a = ChatHub(repo_root=repo_a, config=load_config(repo_a / "team.toml"))
            server = create_web_server(
                hub_a,
                host="127.0.0.1",
                port=0,
                recent_projects_file=base_dir / "recent-projects.json",
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{port}"

            real_run = subprocess.run
            clone_calls: list[list[str]] = []

            def _fake_clone(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                if len(cmd) >= 2 and cmd[0] == "git" and cmd[1] == "clone":
                    clone_calls.append(list(cmd))
                    dest = Path(cmd[-1])
                    dest.mkdir(parents=True, exist_ok=True)
                    real_run(["git", "init", "-b", "main"], cwd=str(dest), check=True, capture_output=True)
                    real_run(["git", "config", "user.name", "UI Test"], cwd=str(dest), check=True)
                    real_run(["git", "config", "user.email", "ui@example.com"], cwd=str(dest), check=True)
                    (dest / "README.md").write_text("# Cloned\n", encoding="utf-8")
                    real_run(["git", "add", "-A"], cwd=str(dest), check=True)
                    real_run(["git", "commit", "-m", "init"], cwd=str(dest), check=True, capture_output=True)
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                return real_run(cmd, **kwargs)

            try:
                # 1. Valid 'owner/repo' spec with optional branch clones offline and switches workspace.
                clone_calls.clear()
                with mock.patch("agent_team.web_server.subprocess.run", side_effect=_fake_clone):
                    status, payload = _post_json(
                        base_url,
                        "/api/projects/github",
                        {"repo": "acme/demo-repo", "branch": "main"},
                    )
                self.assertEqual(status, 201, payload)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["owner"], "acme")
                self.assertEqual(payload["repo"], "demo-repo")
                self.assertTrue(payload["cloned"])
                self.assertTrue(payload["switched"])
                expected_demo = base_dir / "demo-repo"
                self.assertEqual(Path(payload["path"]), expected_demo)
                self.assertEqual(Path(payload["state"]["repo_root"]), expected_demo)
                self.assertEqual(Path(_get_json(base_url, "/api/state")["repo_root"]), expected_demo)
                self.assertTrue(payload["state"]["config_required"])
                self.assertIsNone(server.hub.config_path)
                self.assertFalse((expected_demo / "team.toml").exists())
                self.assertFalse((expected_demo / ".agent-team" / "team.toml").exists())
                self.assertFalse(global_config_path().exists())

                # Preview is usable for browsing but cannot start mock or live work by accident.
                for path, body in (
                    ("/api/chat/team", {"content": "Hola"}),
                    ("/api/chat/agent/lead", {"content": "Hola"}),
                    ("/api/runs/start", {"goal": "Make changes", "dry_run": True}),
                    ("/api/runs/20261203-120000-abcdef/resume", {}),
                ):
                    status, rejected = _post_json(base_url, path, body)
                    self.assertEqual(status, 400, rejected)
                    self.assertIn("modelo del Líder", rejected["error"])
                self.assertFalse(server.hub.has_active_work())
                self.assertEqual(git_ops.git_status(expected_demo)["changed_count"], 0)

                self.assertEqual(len(clone_calls), 1)
                self.assertEqual(
                    clone_calls[0],
                    [
                        "git",
                        "clone",
                        "--depth",
                        "1",
                        "-b",
                        "main",
                        "--",
                        "https://github.com/acme/demo-repo.git",
                        str(expected_demo),
                    ],
                )

                # 2. Valid 'https://github.com/owner/repo.git' spec clones offline and switches workspace.
                clone_calls.clear()
                with mock.patch("agent_team.web_server.subprocess.run", side_effect=_fake_clone):
                    status, payload = _post_json(
                        base_url,
                        "/api/projects/github",
                        {"repo": "https://github.com/octocat/hello-world.git"},
                    )
                self.assertEqual(status, 201, payload)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["owner"], "octocat")
                self.assertEqual(payload["repo"], "hello-world")
                self.assertTrue(payload["cloned"])
                self.assertTrue(payload["switched"])
                expected_hello = base_dir / "hello-world"
                self.assertEqual(Path(payload["path"]), expected_hello)
                self.assertEqual(Path(payload["state"]["repo_root"]), expected_hello)
                self.assertEqual(Path(_get_json(base_url, "/api/state")["repo_root"]), expected_hello)
                self.assertEqual(len(clone_calls), 1)
                self.assertEqual(
                    clone_calls[0],
                    [
                        "git",
                        "clone",
                        "--depth",
                        "1",
                        "--",
                        "https://github.com/octocat/hello-world.git",
                        str(expected_hello),
                    ],
                )

                # 3. Invalid/unsafe inputs return 400 and never invoke subprocess.run.
                invalid_payloads: list[dict[str, Any]] = [
                    {"repo": "../evil/repo"},
                    {"repo": "owner/.."},
                    {"repo": "owner/foo..bar"},
                    {"repo": "-owner/repo"},
                    {"repo": "owner/-repo"},
                    {"repo": "acme/valid-repo", "branch": "--upload-pack=evil"},
                    {"repo": "https://gitlab.com/owner/repo.git"},
                    {"repo": "http://github.com/owner/repo"},
                    {"repo": "file:///etc/passwd"},
                    {"repo": "git@evil.com:owner/repo.git"},
                    {"repo": "owner/repo?token=1"},
                    {"repo": ""},
                ]
                clone_calls.clear()
                with mock.patch("agent_team.web_server.subprocess.run", side_effect=_fake_clone):
                    for bad_body in invalid_payloads:
                        with self.subTest(bad_body=bad_body):
                            status, err = _post_json(base_url, "/api/projects/github", bad_body)
                            self.assertEqual(status, 400, err)
                            self.assertIn("error", err)
                self.assertEqual(clone_calls, [])

                # 4. Existing non-git target directory returns 409 without invoking git clone.
                non_git_dir = base_dir / "plain-dir"
                non_git_dir.mkdir()
                clone_calls.clear()
                with mock.patch("agent_team.web_server.subprocess.run", side_effect=_fake_clone):
                    status, err = _post_json(
                        base_url,
                        "/api/projects/github",
                        {"repo": "acme/plain-dir"},
                    )
                self.assertEqual(status, 409, err)
                self.assertIn("error", err)
                self.assertEqual(clone_calls, [])

                # 5. Existing git clone is reused (cloned=False, HTTP 200) and switches workspace.
                existing_repo = _init_git_repo(base_dir / "existing-clone")
                clone_calls.clear()
                with mock.patch("agent_team.web_server.subprocess.run", side_effect=_fake_clone):
                    status, reused = _post_json(
                        base_url,
                        "/api/projects/github",
                        {"repo": "acme/existing-clone"},
                    )
                self.assertEqual(status, 200, reused)
                self.assertTrue(reused["ok"])
                self.assertFalse(reused["cloned"])
                self.assertTrue(reused["switched"])
                self.assertEqual(Path(reused["path"]), existing_repo)
                self.assertEqual(Path(reused["project"]["path"]), existing_repo)
                self.assertEqual(Path(reused["state"]["repo_root"]), existing_repo)
                self.assertEqual(Path(_get_json(base_url, "/api/state")["repo_root"]), existing_repo)
                self.assertTrue(reused["state"]["config_required"])

                # Opening a configured repo after a preview still loads its own team.
                status, back = _post_json(base_url, "/api/projects/select", {"path": str(repo_a)})
                self.assertEqual(status, 200, back)
                self.assertFalse(back["state"]["config_required"])
                self.assertEqual(server.hub.config.agent_for_role("lead").name, "lead_m")

                # A broken team file is not mistaken for a missing one.
                (existing_repo / "team.toml").write_text("[team", encoding="utf-8")
                with mock.patch("agent_team.web_server.subprocess.run", side_effect=_fake_clone):
                    status, invalid = _post_json(base_url, "/api/projects/github", {"repo": "acme/existing-clone"})
                self.assertEqual(status, 400, invalid)
                self.assertEqual(server.hub.repo_root, repo_a)

                # Reopening after manual setup loads the new config without restarting.
                _write_team_toml(existing_repo, "Hola desde la configuración nueva")
                status, configured = _post_json(base_url, "/api/projects/select", {"path": str(existing_repo)})
                self.assertEqual(status, 200, configured)
                self.assertFalse(configured["state"]["config_required"])
                self.assertEqual(server.hub.config_path, existing_repo / "team.toml")

                # The UI's initial model choice works in-place and saves only inside the new repo.
                status, preview = _post_json(base_url, "/api/projects/select", {"path": str(expected_demo)})
                self.assertEqual(status, 200, preview)
                self.assertTrue(preview["state"]["config_required"])
                model = {"adapter": "http", "preset": "ollama", "model": "offline-test", "save_scope": "project"}
                local_config = expected_demo / ".agent-team" / "team.toml"
                redirect = base_dir / "do-not-create.toml"
                local_config.symlink_to(redirect)
                try:
                    status, rejected = _post_json(base_url, "/api/agents/lead/config", model)
                    self.assertEqual(status, 400, rejected)
                    self.assertFalse(redirect.exists())
                    self.assertTrue(server.hub.config_required)
                finally:
                    local_config.unlink()
                status, updated = _post_json(base_url, "/api/agents/lead/config", model)
                self.assertEqual(status, 200, updated)
                self.assertFalse(updated["state"]["config_required"])
                self.assertEqual(Path(updated["saved_path"]), expected_demo / ".agent-team" / "team.toml")
                loaded = load_config(Path(updated["saved_path"]))
                self.assertEqual(loaded.agent_for_role("worker").model, "offline-test")
                self.assertFalse(loaded.auto_merge_target)
                self.assertFalse(global_config_path().exists())
                self.assertEqual(clone_calls, [])
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
