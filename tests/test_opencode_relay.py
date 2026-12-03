"""Offline unit tests for opencode-relay integration in agent-team."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest

from agent_team.adapters.base import AgentRequest
from agent_team.adapters.cli import CLIAdapter, _parse_opencode_event
from agent_team.config import load_config, save_config
from agent_team.models import AgentSpec
from agent_team.opencode_relay import OpenCodeRelayClient, OpenCodeRelaySettings


def _make_executable(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _create_fake_relay(root: Path, *, max_retries: int = 3, rebind_after: int = 2) -> Path:
    """Create a self-contained offline opencode-relay directory with stub modules."""
    client_dir = root / "client"
    client_dir.mkdir(parents=True, exist_ok=True)
    (root / "config.json").write_text(
        json.dumps(
            {
                "local_proxy_host": "127.0.0.1",
                "local_proxy_port": 41987,
                "acp_max_retries": max_retries,
                "acp_rebind_after": rebind_after,
                "acp_rebind_tag": "auto",
                "acp_rotate_dedup_secs": 5,
                "acp_retry_backoff_secs": 0.0,
                "acp_retry_backoff_max_secs": 0.0,
            }
        ),
        encoding="utf-8",
    )
    (client_dir / "relay_api.py").write_text(
        """
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "test_calls.jsonl"

def _record(kind, **kwargs):
    with STATE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"kind": kind, **kwargs}) + "\\n")

def is_quota_text(text):
    low = (text or "").lower()
    if "insufficient balance" in low or "api.openai.com" in low:
        return False
    return any(tok in low for tok in ("freeusagelimit", "free usage limit", "status=429", "quotaexceeded", "rate_limit"))

def rotate():
    _record("rotate")
    return True, "cc01 -> cc02 (exit 2a01::1)", {"ok": True}

def coordinated_rotate(owner, dedup_secs, rotate_fn):
    _record("coordinated_rotate", owner=owner, dedup_secs=dedup_secs)
    ok, detail = rotate_fn()
    return ok, detail, False
""".lstrip(),
        encoding="utf-8",
    )
    (client_dir / "projctl.py").write_text(
        """
from __future__ import annotations
from dataclasses import dataclass
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "test_calls.jsonl"
DB_PATH = ROOT / "opencode.db"

@dataclass(frozen=True, slots=True)
class _RebindResult:
    old_project_id: str
    new_project_id: str
    new_session_key: str
    worktree: str

def rebind_session(session_id, tag="auto"):
    with STATE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"kind": "rebind", "session_id": session_id, "tag": tag, "db": str(DB_PATH)}) + "\\n")
    res = _RebindResult("old_proj_111111", "new_proj_222222", "ses_newforkkey123456", "/tmp")
    return (res.old_project_id, res.new_project_id, res.new_session_key, res.worktree)
""".lstrip(),
        encoding="utf-8",
    )
    _make_executable(client_dir / "opencode-shim.sh", "#!/usr/bin/env bash\nexit 0\n")
    return root


class OpenCodeRelayTests(unittest.TestCase):
    def test_parse_opencode_error_event(self) -> None:
        state: dict[str, object] = {
            "session_id": "",
            "text_parts": [],
            "reasoning_parts": [],
            "tools": [],
            "usage": {},
            "final_response": "",
            "error_msg": "",
        }
        events: list[dict[str, object]] = []
        _parse_opencode_event(
            {
                "type": "error",
                "sessionID": "ses_abc123",
                "error": {
                    "name": "APIError",
                    "data": {
                        "message": "Free usage limit exceeded",
                        "statusCode": 429,
                    },
                },
            },
            state=state,
            emit=events.append,
        )
        self.assertEqual(state["session_id"], "ses_abc123")
        self.assertIn("Free usage limit exceeded", str(state["error_msg"]))
        self.assertIn("429", str(state["error_msg"]))

    def test_config_round_trip_opencode_relay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "team.toml"
            cfg_path.write_text(
                """
[team]
preset = "lead-workers"

[roles]
lead = "agy_lead"
worker = "oc_worker"

[opencode_relay]
enabled = true
dir = "/tmp/fake-opencode-relay"
max_retries = 4
rebind_after = 2
rebind_tag = "auto"

[agents.agy_lead]
adapter = "cli"
preset = "antigravity"
model = "gemini-4-neon-xhigh"

[agents.oc_worker]
adapter = "cli"
preset = "opencode"
model = "opencode/deepseek-v4.1-flash-free"
""".lstrip(),
                encoding="utf-8",
            )
            loaded = load_config(cfg_path)
            self.assertEqual(loaded.opencode_relay["enabled"], True)
            self.assertEqual(loaded.opencode_relay["dir"], "/tmp/fake-opencode-relay")
            self.assertEqual(loaded.opencode_relay["max_retries"], 4)
            self.assertEqual(loaded.agents["oc_worker"].opencode_relay["dir"], "/tmp/fake-opencode-relay")
            self.assertEqual(loaded.agents["agy_lead"].opencode_relay, {})

            out_path = Path(tmp) / "saved.toml"
            save_config(loaded, out_path)
            reloaded = load_config(out_path)
            self.assertEqual(reloaded.opencode_relay, loaded.opencode_relay)
            self.assertEqual(reloaded.agents["oc_worker"].opencode_relay, loaded.opencode_relay)

    def test_prepare_env_and_argv_enforces_shim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            relay_dir = _create_fake_relay(root / "relay")
            bin_dir = root / "shim-bin"
            _make_executable(bin_dir / "opencode", "#!/usr/bin/env bash\nexit 0\n")

            client = OpenCodeRelayClient(
                OpenCodeRelaySettings(enabled=True, relay_dir=relay_dir),
                shim_bin_dir=bin_dir,
            )
            argv, env = client.prepare_env_and_argv(["opencode", "run", "hi"], {"PATH": "/usr/bin"})
            self.assertEqual(argv, ["opencode", "run", "hi"])
            self.assertTrue(env["PATH"].startswith(str(bin_dir) + os.pathsep))

            # Fallback to direct opencode-shim.sh when shim_bin_dir has no opencode
            client_direct = OpenCodeRelayClient(
                OpenCodeRelaySettings(enabled=True, relay_dir=relay_dir),
                shim_bin_dir=root / "nonexistent-bin",
            )
            argv2, _env2 = client_direct.prepare_env_and_argv(["opencode", "run", "hi"], {"PATH": "/usr/bin"})
            self.assertEqual(argv2[0], str(relay_dir / "client" / "opencode-shim.sh"))

            # Disabled client leaves argv and PATH untouched
            disabled = OpenCodeRelayClient(
                OpenCodeRelaySettings(enabled=False, relay_dir=relay_dir),
                shim_bin_dir=bin_dir,
            )
            argv3, env3 = disabled.prepare_env_and_argv(["opencode", "run", "hi"], {"PATH": "/usr/bin"})
            self.assertEqual(argv3, ["opencode", "run", "hi"])
            self.assertEqual(env3["PATH"], "/usr/bin")

    def test_quota_text_detection_filters_non_rotatable(self) -> None:
        client = OpenCodeRelayClient(
            OpenCodeRelaySettings(enabled=False, relay_dir=Path("/nonexistent"))
        )
        self.assertTrue(client.is_quota_text("FreeUsageLimitError: status=429"))
        self.assertTrue(client.is_quota_text("QuotaExceeded on opencode.ai"))
        self.assertFalse(client.is_quota_text("Insufficient balance: check your plan and billing"))
        self.assertFalse(client.is_quota_text("429 from api.openai.com"))
        self.assertFalse(client.is_quota_text("SyntaxError: invalid syntax"))

    def test_cli_adapter_rotates_rebinds_and_retries_with_continue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            relay_dir = _create_fake_relay(root / "relay", max_retries=3, rebind_after=2)
            counter_file = root / "attempts.txt"
            argv_log = root / "argv_log.jsonl"

            fake_opencode = _make_executable(
                root / "fake_opencode.py",
                f"""#!{sys.executable}
import json, sys
from pathlib import Path

counter_path = Path({str(counter_file)!r})
log_path = Path({str(argv_log)!r})
count = int(counter_path.read_text()) if counter_path.exists() else 0
count += 1
counter_path.write_text(str(count))
with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")

if count <= 2:
    print(json.dumps({{
        "type": "error",
        "sessionID": "ses_test_123",
        "error": {{"name": "FreeUsageLimitError", "data": {{"message": "Free usage limit reached", "statusCode": 429}}}},
    }}), flush=True)
    sys.exit(1)

print(json.dumps({{"type": "text", "sessionID": "ses_test_123", "part": {{"text": "Hecho tras rotar"}}}}), flush=True)
sys.exit(0)
""",
            )

            spec = AgentSpec(
                name="opencode_worker",
                adapter="cli",
                preset="opencode",
                command=[str(fake_opencode), "run"],
                input_mode="arg",
            )
            relay = OpenCodeRelayClient(
                OpenCodeRelaySettings(enabled=True, relay_dir=relay_dir),
                shim_bin_dir=root / "no-bin",
            )
            sleeps: list[float] = []
            adapter = CLIAdapter(spec, relay=relay, sleep_fn=sleeps.append)

            events: list[dict[str, object]] = []
            req = AgentRequest(
                role="worker",
                task_id="t1",
                attempt=1,
                prompt="Implementa la función X",
                prompt_file=root / "prompt.md",
                workdir=root,
                on_event=events.append,
            )
            resp = adapter.invoke(req)

            self.assertTrue(resp.ok)
            self.assertEqual(resp.output.strip(), "Hecho tras rotar")
            self.assertEqual(resp.session_id, "ses_test_123")
            self.assertEqual(resp.metadata.get("relay_rotations"), 2)
            self.assertEqual(resp.metadata.get("relay_rebound"), True)

            # Verify retries passed --session ses_test_123 and minimal "continue" prompt
            logged_argvs = [
                json.loads(line) for line in argv_log.read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(len(logged_argvs), 3)
            self.assertEqual(logged_argvs[0][-1], "Implementa la función X")
            self.assertIn("--session", logged_argvs[1])
            self.assertIn("ses_test_123", logged_argvs[1])
            self.assertEqual(logged_argvs[1][-1], "continue")
            self.assertEqual(logged_argvs[2][-1], "continue")

            # Verify relay_api and projctl calls (rebind runs before the 2nd rotate)
            calls = [
                json.loads(line)
                for line in (relay_dir / "test_calls.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            rotate_calls = [c for c in calls if c["kind"] == "coordinated_rotate"]
            rebind_calls = [c for c in calls if c["kind"] == "rebind"]
            self.assertEqual(len(rotate_calls), 2)
            self.assertEqual(len(rebind_calls), 1)
            self.assertEqual(rebind_calls[0]["session_id"], "ses_test_123")
            kinds = [c["kind"] for c in calls if c["kind"] in ("coordinated_rotate", "rebind")]
            self.assertEqual(kinds, ["coordinated_rotate", "rebind", "coordinated_rotate"])
            self.assertTrue(
                any(ev.get("type") == "reasoning_delta" and "[opencode-relay]" in str(ev.get("delta", "")) for ev in events)
            )

    def test_cli_adapter_cleanup_rotation_when_retries_exhausted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            relay_dir = _create_fake_relay(root / "relay", max_retries=2, rebind_after=1)
            fake_opencode = _make_executable(
                root / "fake_opencode.py",
                f"""#!{sys.executable}
import sys
sys.stderr.write("429 FreeUsageLimitError\\n")
sys.exit(1)
""",
            )
            spec = AgentSpec(
                name="opencode_worker",
                adapter="cli",
                preset="opencode",
                command=[str(fake_opencode), "run"],
                input_mode="arg",
            )
            relay = OpenCodeRelayClient(
                OpenCodeRelaySettings(enabled=True, relay_dir=relay_dir),
                shim_bin_dir=root / "no-bin",
            )
            adapter = CLIAdapter(spec, relay=relay, sleep_fn=lambda _d: None)
            req = AgentRequest(
                role="worker",
                task_id="t2",
                attempt=1,
                prompt="hola",
                prompt_file=root / "prompt.md",
                workdir=root,
            )
            resp = adapter.invoke(req)

            self.assertFalse(resp.ok)
            # 2 retry rotations + 1 cleanup rotation
            self.assertEqual(resp.metadata.get("relay_rotations"), 3)
            calls = [
                json.loads(line)
                for line in (relay_dir / "test_calls.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            owners = [c["owner"] for c in calls if c["kind"] == "coordinated_rotate"]
            self.assertEqual(len(owners), 3)
            # Same per-invocation owner across retries + cleanup so this worker rotates off its own block
            self.assertEqual(len(set(owners)), 1)
            self.assertTrue(owners[0].startswith("agent-team:worker:t2:"))

    def test_cli_adapter_uses_distinct_owners_for_different_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            relay_dir = _create_fake_relay(root / "relay", max_retries=1, rebind_after=0)
            fake_opencode = _make_executable(
                root / "fake_opencode.py",
                f"""#!{sys.executable}
import sys
sys.stderr.write("429 FreeUsageLimitError\\n")
sys.exit(1)
""",
            )
            spec = AgentSpec(
                name="opencode_worker",
                adapter="cli",
                preset="opencode",
                command=[str(fake_opencode), "run"],
                input_mode="arg",
            )
            relay = OpenCodeRelayClient(
                OpenCodeRelaySettings(enabled=True, relay_dir=relay_dir),
                shim_bin_dir=root / "no-bin",
            )
            adapter = CLIAdapter(spec, relay=relay, sleep_fn=lambda _d: None)
            for tid in ("task-a", "task-b"):
                adapter.invoke(
                    AgentRequest(
                        role="worker",
                        task_id=tid,
                        attempt=1,
                        prompt="hola",
                        prompt_file=root / "prompt.md",
                        workdir=root,
                    )
                )
            calls = [
                json.loads(line)
                for line in (relay_dir / "test_calls.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            owners = {c["owner"] for c in calls if c["kind"] == "coordinated_rotate"}
            self.assertEqual(len(owners), 2)

    def test_cli_adapter_aborts_retries_when_relay_rotation_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            relay_dir = _create_fake_relay(root / "relay", max_retries=3, rebind_after=0)
            (relay_dir / "client" / "relay_api.py").write_text(
                """
def is_quota_text(text):
    return "429" in (text or "")

def rotate():
    return False, "relay unreachable", {}

def coordinated_rotate(owner, dedup_secs, rotate_fn):
    ok, detail = rotate_fn()
    return ok, detail, False
""".lstrip(),
                encoding="utf-8",
            )
            counter_file = root / "count.txt"
            fake_opencode = _make_executable(
                root / "fake_opencode.py",
                f"""#!{sys.executable}
import sys
from pathlib import Path
p = Path({str(counter_file)!r})
n = int(p.read_text()) if p.exists() else 0
p.write_text(str(n + 1))
sys.stderr.write("status=429\\n")
sys.exit(1)
""",
            )
            spec = AgentSpec(
                name="opencode_worker",
                adapter="cli",
                preset="opencode",
                command=[str(fake_opencode), "run"],
                input_mode="arg",
            )
            relay = OpenCodeRelayClient(
                OpenCodeRelaySettings(enabled=True, relay_dir=relay_dir),
                shim_bin_dir=root / "no-bin",
            )
            adapter = CLIAdapter(spec, relay=relay, sleep_fn=lambda _d: None)
            resp = adapter.invoke(
                AgentRequest(
                    role="worker",
                    task_id="t-fail",
                    attempt=1,
                    prompt="hola",
                    prompt_file=root / "prompt.md",
                    workdir=root,
                )
            )
            self.assertFalse(resp.ok)
            self.assertEqual(resp.metadata.get("relay_rotations"), 0)
            # Only the initial attempt ran — no blind retry loop after failed rotation
            self.assertEqual(int(counter_file.read_text()), 1)

    def test_cli_adapter_delegates_to_shim_run_retry_without_double_retrying(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            relay_dir = _create_fake_relay(root / "relay", max_retries=3, rebind_after=2)
            # Present client/run_retry.py so shim_handles_run_retry() returns True
            (relay_dir / "client" / "run_retry.py").write_text("# stub\n", encoding="utf-8")
            counter_file = root / "shim_count.txt"
            env_log = root / "shim_env.json"
            _make_executable(
                relay_dir / "client" / "opencode-shim.sh",
                f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
p = Path({str(counter_file)!r})
n = int(p.read_text()) if p.exists() else 0
p.write_text(str(n + 1))
Path({str(env_log)!r}).write_text(json.dumps({{
    "OUC_RUN_MAX_RETRIES": os.environ.get("OUC_RUN_MAX_RETRIES"),
    "OUC_RUN_REBIND_AFTER": os.environ.get("OUC_RUN_REBIND_AFTER"),
}}))
sys.stderr.write("429 FreeUsageLimitError\\n")
sys.exit(1)
""",
            )
            spec = AgentSpec(
                name="opencode_worker",
                adapter="cli",
                preset="opencode",
                command=["opencode", "run"],
                input_mode="arg",
            )
            relay = OpenCodeRelayClient(
                OpenCodeRelaySettings(enabled=True, relay_dir=relay_dir, max_retries=5, rebind_after=2),
                shim_bin_dir=root / "no-bin",
            )
            adapter = CLIAdapter(spec, relay=relay, sleep_fn=lambda _d: None)
            resp = adapter.invoke(
                AgentRequest(
                    role="worker",
                    task_id="t-shim",
                    attempt=1,
                    prompt="hola",
                    prompt_file=root / "prompt.md",
                    workdir=root,
                )
            )
            self.assertFalse(resp.ok)
            # Executed exactly once (no double retry on top of run_retry.py)
            self.assertEqual(int(counter_file.read_text()), 1)
            self.assertFalse((relay_dir / "test_calls.jsonl").exists())
            forwarded = json.loads(env_log.read_text(encoding="utf-8"))
            self.assertEqual(forwarded["OUC_RUN_MAX_RETRIES"], "5")
            self.assertEqual(forwarded["OUC_RUN_REBIND_AFTER"], "2")

    def test_cli_adapter_timeout_zero_means_unlimited_and_positive_kills_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok_script = _make_executable(
                root / "ok_cli.py",
                f"#!{sys.executable}\nimport time\ntime.sleep(0.05)\nprint('done')\n",
            )
            # timeout_seconds=0 -> sin límite (tanto streaming como no streaming)
            spec_unlimited = AgentSpec(
                name="unlimited_cli",
                adapter="cli",
                command=[str(ok_script)],
                input_mode="arg",
                timeout_seconds=0,
            )
            adapter_unlimited = CLIAdapter(spec_unlimited)
            req = AgentRequest(
                role="worker",
                task_id="t-unlim",
                attempt=1,
                prompt="hi",
                prompt_file=root / "prompt.md",
                workdir=root,
            )
            resp_sync = adapter_unlimited.invoke(req)
            self.assertTrue(resp_sync.ok)
            self.assertEqual(resp_sync.output.strip(), "done")

            events: list[dict[str, object]] = []
            resp_stream = adapter_unlimited.invoke(
                AgentRequest(
                    role="worker",
                    task_id="t-unlim-s",
                    attempt=1,
                    prompt="hi",
                    prompt_file=root / "prompt.md",
                    workdir=root,
                    on_event=events.append,
                )
            )
            self.assertTrue(resp_stream.ok)
            self.assertEqual(resp_stream.output.strip(), "done")

            # timeout_seconds > 0 -> corta limpiamente el árbol de procesos
            slow_script = _make_executable(
                root / "slow_cli.py",
                f"#!{sys.executable}\nimport time\ntime.sleep(10)\n",
            )
            spec_limited = AgentSpec(
                name="limited_cli",
                adapter="cli",
                command=[str(slow_script)],
                input_mode="arg",
                timeout_seconds=1,
            )
            resp_to = CLIAdapter(spec_limited).invoke(
                AgentRequest(
                    role="worker",
                    task_id="t-lim",
                    attempt=1,
                    prompt="hi",
                    prompt_file=root / "prompt.md",
                    workdir=root,
                    on_event=lambda _ev: None,
                )
            )
            self.assertFalse(resp_to.ok)
            self.assertEqual(resp_to.exit_code, -1)
            self.assertIn("timed out after 1s", resp_to.stderr)

    def test_cli_adapter_idle_watchdog_allows_active_work_and_kills_stalled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Agente activo: emite una línea cada 0.25s durante ~1.25s con idle_timeout=1s -> NO debe cortarse
            active_script = _make_executable(
                root / "active_cli.py",
                f"#!{sys.executable}\nimport time\nfor i in range(5):\n    print(f'step {{i}}', flush=True)\n    time.sleep(0.25)\nprint('finished', flush=True)\n",
            )
            spec_active = AgentSpec(
                name="active_cli",
                adapter="cli",
                command=[str(active_script)],
                input_mode="arg",
                timeout_seconds=0,
                idle_timeout_seconds=1,
            )
            resp_ok = CLIAdapter(spec_active).invoke(
                AgentRequest(
                    role="worker",
                    task_id="t-active",
                    attempt=1,
                    prompt="go",
                    prompt_file=root / "prompt.md",
                    workdir=root,
                )
            )
            self.assertTrue(resp_ok.ok, resp_ok.stderr)
            self.assertIn("finished", resp_ok.output)

            # Agente colgado: silencio total tras 1 línea -> debe cortarse por idle_timeout=1s
            hung_script = _make_executable(
                root / "hung_cli.py",
                f"#!{sys.executable}\nimport time\nprint('starting', flush=True)\ntime.sleep(10)\n",
            )
            spec_hung = AgentSpec(
                name="hung_cli",
                adapter="cli",
                command=[str(hung_script)],
                input_mode="arg",
                timeout_seconds=0,
                idle_timeout_seconds=1,
            )
            resp_hung = CLIAdapter(spec_hung).invoke(
                AgentRequest(
                    role="worker",
                    task_id="t-hung",
                    attempt=1,
                    prompt="go",
                    prompt_file=root / "prompt.md",
                    workdir=root,
                )
            )
            self.assertFalse(resp_hung.ok)
            self.assertEqual(resp_hung.exit_code, -1)
            self.assertIn("idle timeout", resp_hung.stderr)

    def test_cli_adapter_does_not_rotate_on_non_quota_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            relay_dir = _create_fake_relay(root / "relay", max_retries=3, rebind_after=2)
            fake_opencode = _make_executable(
                root / "fake_opencode.py",
                f"""#!{sys.executable}
import sys
sys.stderr.write("Insufficient balance on account\\n")
sys.exit(1)
""",
            )
            spec = AgentSpec(
                name="opencode_worker",
                adapter="cli",
                preset="opencode",
                command=[str(fake_opencode), "run"],
                input_mode="arg",
            )
            relay = OpenCodeRelayClient(
                OpenCodeRelaySettings(enabled=True, relay_dir=relay_dir),
                shim_bin_dir=root / "no-bin",
            )
            adapter = CLIAdapter(spec, relay=relay, sleep_fn=lambda _d: None)
            req = AgentRequest(
                role="worker",
                task_id="t3",
                attempt=1,
                prompt="hola",
                prompt_file=root / "prompt.md",
                workdir=root,
            )
            resp = adapter.invoke(req)

            self.assertFalse(resp.ok)
            self.assertFalse((relay_dir / "test_calls.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
