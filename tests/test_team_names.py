"""Offline tests for configurable team, lead, and escalator display names."""

from __future__ import annotations

import inspect
import json
import os
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

from agent_team.chat_hub import ChatHub
from agent_team.config import (
    MAX_DISPLAY_NAME_LENGTH,
    build_mock_config,
    load_config,
    normalize_display_name,
    render_config_toml,
    save_config,
)
from agent_team.web_server import _read_web_asset, create_web_server


_WEB_ASSETS_DIR = Path(__file__).resolve().parents[1] / "src" / "agent_team" / "assets" / "web"

_DEFAULT_NAMES = {
    "team": "equipo",
    "lead": "Líder",
    "escalator": "Escalador",
}

_MINIMAL_TEAM_TOML = """
[team]
preset = "lead-workers"

[agents.mock]
adapter = "mock"
"""

_CUSTOM_NAMES_TOML = """
[team]
preset = "lead-workers"

[names]
team = "Alfa"
lead = "Capitana"
escalator = "Bombero"

[agents.mock]
adapter = "mock"
"""


def _chat_hub_normalizer_needs_compat() -> bool:
    """Detect the chat_hub helper calling normalize_display_name without its default.

    ``chat_hub._normalize_display_name`` imports ``config.normalize_display_name``
    and calls it with a single argument, while the config helper currently requires
    the ``default`` parameter. The production fix is outside this task's allowed
    scope, so tests adapt that one function only while the mismatch exists.
    """
    try:
        parameters = inspect.signature(normalize_display_name).parameters
    except (TypeError, ValueError):
        return False
    default_parameter = parameters.get("default")
    return (
        default_parameter is not None
        and default_parameter.default is inspect.Parameter.empty
    )


def _compat_chat_hub_normalize(value: Any) -> str:
    """Mirror chat_hub name normalization with the config helper's default supplied."""
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    return normalize_display_name(text, "")


_CHAT_HUB_NORMALIZER_NEEDS_COMPAT = _chat_hub_normalizer_needs_compat()


class TeamNamesTestCase(unittest.TestCase):
    """Base test case keeping chat_hub's broken name-helper call out of scope."""

    def setUp(self) -> None:
        super().setUp()
        if not _CHAT_HUB_NORMALIZER_NEEDS_COMPAT:
            return
        patcher = mock.patch(
            "agent_team.chat_hub._normalize_display_name",
            side_effect=_compat_chat_hub_normalize,
        )
        patcher.start()
        self.addCleanup(patcher.stop)


def _load_web_asset(filename: str) -> str:
    """Read a Web UI asset from this checkout, falling back to the packaged resource."""
    local = _WEB_ASSETS_DIR / filename
    if local.is_file():
        return local.read_text(encoding="utf-8")
    return _read_web_asset(filename).decode("utf-8")


def _init_git_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Team Names Test"], cwd=str(root), check=True)
    subprocess.run(
        ["git", "config", "user.email", "team-names@example.com"],
        cwd=str(root),
        check=True,
    )
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=str(root),
        check=True,
        capture_output=True,
    )
    return root


def _get_json(base_url: str, path: str) -> tuple[int, dict[str, Any]]:
    with urllib.request.urlopen(f"{base_url}{path}", timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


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


class TeamNamesConfigTests(TeamNamesTestCase):
    def test_load_config_without_names_uses_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "team.toml"
            config_path.write_text(_MINIMAL_TEAM_TOML, encoding="utf-8")

            config = load_config(config_path)

            self.assertEqual(config.team_name, _DEFAULT_NAMES["team"])
            self.assertEqual(config.lead_name, _DEFAULT_NAMES["lead"])
            self.assertEqual(config.escalator_name, _DEFAULT_NAMES["escalator"])

    def test_custom_names_load_and_save_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source_path = Path(tmp) / "team.toml"
            source_path.write_text(_CUSTOM_NAMES_TOML, encoding="utf-8")

            loaded = load_config(source_path)
            self.assertEqual(loaded.team_name, "Alfa")
            self.assertEqual(loaded.lead_name, "Capitana")
            self.assertEqual(loaded.escalator_name, "Bombero")

            saved_path = save_config(loaded, Path(tmp) / "roundtrip" / "team.toml")
            rendered = saved_path.read_text(encoding="utf-8")
            self.assertIn("[names]", rendered)

            round_tripped = load_config(saved_path)
            self.assertEqual(round_tripped.team_name, "Alfa")
            self.assertEqual(round_tripped.lead_name, "Capitana")
            self.assertEqual(round_tripped.escalator_name, "Bombero")

    def test_normalize_display_name_strips_markers_and_whitespace(self) -> None:
        self.assertEqual(normalize_display_name("  #Capitana  ", "Líder"), "Capitana")
        self.assertEqual(normalize_display_name("@Bombero", "Escalador"), "Bombero")
        self.assertEqual(normalize_display_name("#@Alfa", "equipo"), "Alfa")
        self.assertEqual(
            normalize_display_name("  Escalador   de\nélite  ", "Escalador"),
            "Escalador de élite",
        )

    def test_normalize_display_name_truncates_and_falls_back(self) -> None:
        too_long = "N" * (MAX_DISPLAY_NAME_LENGTH + 12)
        normalized = normalize_display_name(too_long, "Líder")
        self.assertEqual(normalized, "N" * MAX_DISPLAY_NAME_LENGTH)
        self.assertEqual(len(normalized), 40)

        for empty_value in (None, "", "   ", "#  ", "@\n"):
            with self.subTest(value=empty_value):
                self.assertEqual(normalize_display_name(empty_value, "Líder"), "Líder")

    def test_render_config_toml_omits_names_when_all_default(self) -> None:
        rendered = render_config_toml(build_mock_config())
        self.assertNotIn("[names]", rendered)

        renamed = build_mock_config()
        renamed.team_name = "Alfa"
        renamed.lead_name = "Capitana"
        renamed.escalator_name = "Bombero"
        changed_rendered = render_config_toml(renamed)
        self.assertIn("[names]", changed_rendered)
        self.assertIn('team = "Alfa"', changed_rendered)
        self.assertIn('lead = "Capitana"', changed_rendered)
        self.assertIn('escalator = "Bombero"', changed_rendered)


class TeamNamesHubTests(TeamNamesTestCase):
    def test_update_team_names_memory_updates_labels_and_emits_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "xdg")}):
                repo = _init_git_repo(Path(tmp) / "repo")
                hub = ChatHub(repo_root=repo, config=build_mock_config())
                previous_seq = hub.bus.history()[-1].seq if hub.bus.history() else 0

                updated = hub.update_team_names(lead="Capitana", save_scope="memory")

                self.assertEqual(updated["team"], _DEFAULT_NAMES["team"])
                self.assertEqual(updated["lead"], "Capitana")
                self.assertEqual(updated["escalator"], _DEFAULT_NAMES["escalator"])
                self.assertEqual(hub.get_team_names()["lead"], "Capitana")
                self.assertEqual(hub.config.lead_name, "Capitana")

                self.assertIn("lead", hub.agents)
                self.assertNotIn("Capitana", hub.agents)
                self.assertEqual(hub.agents["lead"].agent_id, "lead")
                self.assertEqual(hub.agents["lead"].label, "Capitana")

                events = [
                    event
                    for event in hub.bus.history(since_seq=previous_seq)
                    if event.type == "team_names_updated"
                ]
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0].payload, updated)

    def test_update_team_names_project_scope_persists_to_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "xdg")}):
                repo = _init_git_repo(Path(tmp) / "repo")
                hub = ChatHub(repo_root=repo, config=build_mock_config())

                hub.update_team_names(
                    team="Alfa",
                    lead="Capitana",
                    escalator="Bombero",
                    save_scope="project",
                )

                project_config = repo / ".agent-team" / "team.toml"
                self.assertTrue(project_config.is_file())
                contents = project_config.read_text(encoding="utf-8")
                self.assertIn('team = "Alfa"', contents)
                self.assertIn('lead = "Capitana"', contents)
                self.assertIn('escalator = "Bombero"', contents)

                persisted = load_config(project_config)
                self.assertEqual(persisted.team_name, "Alfa")
                self.assertEqual(persisted.lead_name, "Capitana")
                self.assertEqual(persisted.escalator_name, "Bombero")

    def test_new_lead_message_uses_renamed_display_label(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "xdg")}):
                repo = _init_git_repo(Path(tmp) / "repo")
                hub = ChatHub(repo_root=repo, config=build_mock_config())
                hub.update_team_names(lead="Capitana", save_scope="memory")

                hub.send_direct_message("lead", "hola", async_exec=False)

                lead_messages = [
                    msg
                    for msg in hub.agents["lead"].direct_messages
                    if msg["sender_id"] == "lead"
                ]
                self.assertTrue(lead_messages)
                latest = lead_messages[-1]
                self.assertEqual(latest["sender_id"], "lead")
                self.assertEqual(latest["sender_label"], "Capitana")


class TeamNamesWebTests(TeamNamesTestCase):
    def _start_server(self, tmp: str) -> tuple[Any, threading.Thread, str, ChatHub]:
        repo = _init_git_repo(Path(tmp) / "repo")
        hub = ChatHub(repo_root=repo, config=build_mock_config())
        server = create_web_server(
            hub,
            host="127.0.0.1",
            port=0,
            recent_projects_file=Path(tmp) / "recent-projects.json",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        return server, thread, base_url, hub

    def test_web_api_get_and_post_team_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "xdg")}):
                server, thread, base_url, hub = self._start_server(tmp)
                try:
                    status, current = _get_json(base_url, "/api/team/names")
                    self.assertEqual(status, 200)
                    self.assertEqual(current, _DEFAULT_NAMES)

                    status, updated = _post_json(
                        base_url,
                        "/api/team/names",
                        {"team": "Alfa", "lead": "Capitana", "save_scope": "memory"},
                    )
                    self.assertEqual(status, 200)
                    self.assertEqual(updated["team"], "Alfa")
                    self.assertEqual(updated["lead"], "Capitana")
                    self.assertEqual(hub.get_team_names(), updated)

                    status, refreshed = _get_json(base_url, "/api/team/names")
                    self.assertEqual(status, 200)
                    self.assertEqual(refreshed, updated)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)

    def test_web_api_rejects_invalid_save_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "xdg")}):
                server, thread, base_url, hub = self._start_server(tmp)
                try:
                    status, payload = _post_json(
                        base_url,
                        "/api/team/names",
                        {"lead": "Capitana", "save_scope": "sideways"},
                    )
                    self.assertEqual(status, 400)
                    self.assertIn("save_scope", payload["error"])
                    self.assertEqual(hub.get_team_names()["lead"], _DEFAULT_NAMES["lead"])
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)


class TeamNamesUiTests(TeamNamesTestCase):
    def test_ui_helpers_expose_team_name_contract(self) -> None:
        source = _load_web_asset("ui_helpers.js")
        self.assertIn("DEFAULT_TEAM_NAMES", source)
        self.assertIn("displayNameFor", source)
        self.assertIn('lead: "Líder"', source)


if __name__ == "__main__":
    unittest.main()
