"""Tests for Web UI security hardening, EventBus rotation, chat compaction, cancel & resume."""

from __future__ import annotations

import http.client
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from agent_team import chat_storage
from agent_team.adapters.base import AgentRequest
from agent_team.adapters.cli import CLIAdapter
from agent_team.chat_hub import ChatHub, LiveAgent
from agent_team.config import build_mock_config
from agent_team.events import EventBus
from agent_team.models import AgentSpec, TaskSpec, TaskState
from agent_team.presets import Orchestrator
from agent_team.state import RunStore, validate_run_id
from agent_team.web_server import create_web_server


def _init_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(root), check=True)
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)
    return root


class HardeningAndLifecycleTests(unittest.TestCase):
    def test_validate_run_id_rejects_traversal(self) -> None:
        self.assertEqual(validate_run_id("20261202-195002-9f1389"), "20261202-195002-9f1389")
        for bad in ("", ".", "..", "../etc", "a/b", "a\\b", "foo..bar", "x\x00y"):
            with self.assertRaises(ValueError, msg=f"should reject {bad!r}"):
                validate_run_id(bad)

        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(Path(tmp) / "runs")
            with self.assertRaises(ValueError):
                store.run_dir("../outside")

    def test_event_bus_rotates_log_and_keeps_subscribers_alive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "ui-events.jsonl"
            bus = EventBus(log_path=log_path, max_log_bytes=512)
            sub = bus.subscribe(maxsize=2)
            for idx in range(25):
                bus.emit("agent_status", {"agent_id": "lead", "idx": idx, "pad": "x" * 40})
            backup = log_path.with_name("ui-events.jsonl.1")
            self.assertTrue(backup.is_file(), "log should have rotated to .1")
            self.assertTrue(log_path.is_file())
            self.assertLess(log_path.stat().st_size, 2000)

            # Subscriber remained registered and holds the latest 2 events
            evs = [sub.get_nowait(), sub.get_nowait()]
            self.assertEqual([e.payload["idx"] for e in evs], [23, 24])
            bus.unsubscribe(sub)

    def test_chat_storage_compacts_large_messages_and_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workspace-chat.json"
            ag = LiveAgent(
                agent_id="lead",
                label="Líder",
                role="lead",
                spec_name="lead",
                adapter="mock",
                preset="mock",
                model="mock",
            )
            ag.context_brief = "B" * 25_000
            ag.reasoning_log = [{"text": "R" * 10_000} for _ in range(80)]
            ag.tool_log = [{"name": "read", "output": "O" * 5_000, "parameters": {"p": "P" * 2_000}} for _ in range(100)]
            team_msgs = [
                {
                    "id": f"m{i}",
                    "content": "C" * 30_000,
                    "reasoning": "X" * 12_000,
                    "tools": [{"name": "shell", "output": "T" * 4_000} for _ in range(30)],
                }
                for i in range(250)
            ]

            chat_storage.save_workspace_chat(
                path,
                active_run_id="run-1",
                team_messages=team_msgs,
                agents={"lead": ag},
            )
            loaded = chat_storage.load_workspace_chat(path)
            assert loaded is not None
            self.assertEqual(len(loaded["team_messages"]), chat_storage.MAX_TEAM_MESSAGES)
            self.assertLessEqual(len(loaded["team_messages"][-1]["content"]), chat_storage.MAX_MESSAGE_CONTENT_CHARS + 1)
            self.assertEqual(len(loaded["team_messages"][-1]["tools"]), chat_storage.MAX_MESSAGE_TOOLS)
            lead_saved = loaded["agents"]["lead"]
            self.assertEqual(len(lead_saved["reasoning_log"]), chat_storage.MAX_REASONING_ENTRIES)
            self.assertEqual(len(lead_saved["tool_log"]), chat_storage.MAX_TOOL_ENTRIES)
            self.assertLessEqual(len(lead_saved["tool_log"][-1]["output"]), chat_storage.MAX_TOOL_OUTPUT_CHARS + 1)
            self.assertLessEqual(len(lead_saved["context_brief"]), chat_storage.MAX_CONTEXT_BRIEF_CHARS + 1)

    def test_cli_adapter_cancels_active_process_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "sleeper.py"
            script.write_text(f"#!{sys.executable}\nimport time\nprint('started', flush=True)\ntime.sleep(15)\n", encoding="utf-8")
            script.chmod(script.stat().st_mode | stat.S_IXUSR)

            cancel_ev = threading.Event()
            spec = AgentSpec(
                name="slow",
                adapter="cli",
                command=[str(script)],
                input_mode="arg",
                timeout_seconds=0,
                idle_timeout_seconds=30,
            )
            adapter = CLIAdapter(spec)

            def _trigger_cancel() -> None:
                time.sleep(0.25)
                cancel_ev.set()

            t = threading.Thread(target=_trigger_cancel, daemon=True)
            t.start()
            started = time.monotonic()
            resp = adapter.invoke(
                AgentRequest(
                    role="worker",
                    task_id="t-cancel",
                    attempt=1,
                    prompt="go",
                    prompt_file=root / "p.md",
                    workdir=root,
                    cancel_event=cancel_ev,
                )
            )
            elapsed = time.monotonic() - started
            t.join(timeout=2.0)

            self.assertFalse(resp.ok)
            self.assertEqual(resp.exit_code, -2)
            self.assertIn("Cancelled", resp.stderr)
            self.assertLess(elapsed, 4.0)

    def test_web_server_security_headers_csrf_host_limits_and_relay_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            allowed_dir = base / "workspace"
            repo = _init_repo(allowed_dir / "repo-a")
            outside = base / "outside"
            outside.mkdir()

            hub = ChatHub(repo_root=repo, config=build_mock_config(), dry_run=True)
            server = create_web_server(
                hub,
                host="127.0.0.1",
                port=0,
                recent_projects_file=base / "recent.json",
                allowed_roots=[allowed_dir],
                relay_status_fn=lambda: {
                    "installed": True,
                    "active": True,
                    "proxy_ok": True,
                    "block": "2a01:7e01:e002:cc7c::/64",
                    "free_blocks": 250,
                    "capacity": 256,
                    "requests": 42,
                },
            )
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                # 1. Security headers + /ui_helpers.js static asset
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/ui_helpers.js", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
                    self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")
                    self.assertIn("script-src 'self'", resp.headers.get("Content-Security-Policy", ""))
                    self.assertIn("AgentTeamUI", resp.read().decode("utf-8"))

                # 2. /api/relay-status
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/relay-status", timeout=5) as resp:
                    relay_data = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(relay_data["active"])
                    self.assertEqual(relay_data["free_blocks"], 250)

                # 3. Invalid Host (DNS rebinding) -> 403
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/state", headers={"Host": "evil.example:8765"})
                r_host = conn.getresponse()
                r_host.read()
                conn.close()
                self.assertEqual(r_host.status, 403)

                # 4. Cross-origin Origin & Sec-Fetch-Site -> 403
                for bad_headers in (
                    {"Content-Type": "application/json", "Origin": "https://evil.example"},
                    {"Content-Type": "application/json", "Origin": "null"},
                    {"Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"},
                ):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn.request("POST", "/api/cancel", body=b"{}", headers=bad_headers)
                    r = conn.getresponse()
                    r.read()
                    conn.close()
                    self.assertEqual(r.status, 403, f"expected 403 for {bad_headers}")

                # 5. Forbidden Content-Type -> 415
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("POST", "/api/cancel", body=b"{}", headers={"Content-Type": "text/plain"})
                r_415 = conn.getresponse()
                r_415.read()
                conn.close()
                self.assertEqual(r_415.status, 415)

                # 6. Oversized Content-Length -> 413
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.putrequest("POST", "/api/cancel")
                conn.putheader("Content-Type", "application/json")
                conn.putheader("Content-Length", str(3_000_000))
                conn.endheaders()
                r_413 = conn.getresponse()
                r_413.read()
                conn.close()
                self.assertEqual(r_413.status, 413)

                # 7. Browse outside allowed_roots -> 403
                try:
                    urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/api/projects/browse?path={outside}",
                        timeout=5,
                    )
                    self.fail("expected 403 for outside browse path")
                except urllib.error.HTTPError as exc:
                    self.assertEqual(exc.code, 403)
                    exc.close()

                # 8. Valid /api/cancel and /api/runs/<id>/resume endpoints
                req_cancel = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/cancel",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_cancel, timeout=5) as resp:
                    cancel_payload = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(cancel_payload["ok"])
                    self.assertFalse(cancel_payload["cancelled"])

                # Create a failed mock run with 1 completed task + 1 pending/cancelled task and resume via API
                orch = Orchestrator(repo_root=repo, config=build_mock_config(), log=lambda _m: None)
                st = orch._init_run_state("Resume demo", "lead-workers")
                st.tasks["t1"] = TaskState(spec=TaskSpec(id="t1", title="T1", description="Done"), status="completed")
                st.tasks["t2"] = TaskState(spec=TaskSpec(id="t2", title="T2", description="Finish"), status="cancelled")
                st.status = "cancelled"
                orch.store.save_state(st)

                req_resume = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/runs/{st.run_id}/resume",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_resume, timeout=5) as resp:
                    self.assertEqual(resp.status, 202)
                    res_payload = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(res_payload["resumed"])

                # Wait for resumed mock run to complete
                deadline = time.monotonic() + 8.0
                final_status = ""
                while time.monotonic() < deadline:
                    reloaded = orch.store.load_state(st.run_id)
                    final_status = reloaded.status
                    if final_status in ("completed", "failed"):
                        break
                    time.sleep(0.1)
                self.assertEqual(final_status, "completed")
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
