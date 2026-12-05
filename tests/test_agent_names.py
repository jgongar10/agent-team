"""Offline tests for per-agent display names and the rename context menu."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from agent_team.chat_hub import ChatHub
from agent_team.config import (
    MAX_DISPLAY_NAME_LENGTH,
    TeamConfig,
    build_mock_config,
    load_config,
    normalize_display_name,
    render_config_toml,
    save_config,
)
from agent_team.web_server import _RequestHandler, _read_web_asset


_WEB_ASSETS_DIR = Path(__file__).resolve().parents[1] / "src" / "agent_team" / "assets" / "web"

_MINIMAL_TEAM_TOML = """
[team]
preset = "lead-workers"

[agents.mock]
adapter = "mock"
"""

_AGENT_NAMES_TOML = """
[team]
preset = "lead-workers"

[names]
team = "Equipo"

[names.agents]
mock = "  #Mock   Maestro  "
escalador = "@Bombero de élite"

[agents.mock]
adapter = "mock"
"""


def _load_web_asset(filename: str) -> str:
    """Read a Web UI asset from this checkout, falling back to the packaged resource."""
    local = _WEB_ASSETS_DIR / filename
    if local.is_file():
        return local.read_text(encoding="utf-8")
    return _read_web_asset(filename).decode("utf-8")


def _init_git_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Agent Names Test"], cwd=str(root), check=True)
    subprocess.run(
        ["git", "config", "user.email", "agent-names@example.com"],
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


def _invoke_post_team(hub: ChatHub, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Call the POST handler directly so tests never open a socket."""
    responses: list[tuple[int, dict[str, Any]]] = []
    fake_server = SimpleNamespace(
        hub=hub,
        _sync_global_config_across_hubs=lambda _source: None,
    )
    handler = _RequestHandler.__new__(_RequestHandler)
    handler.server = fake_server
    handler._send_json = lambda status, payload: responses.append((status, payload))

    handled = handler._post_team("/api/team/names", body)

    if not handled:
        raise AssertionError("POST /api/team/names was not handled")
    if not responses:
        raise AssertionError("POST /api/team/names did not send a response")
    return responses[-1]


class AgentNamesConfigTests(unittest.TestCase):
    def test_team_config_defaults_agent_names_to_empty_mapping(self) -> None:
        self.assertEqual(TeamConfig().agent_names, {})
        self.assertEqual(build_mock_config().agent_names, {})

    def test_load_config_normalizes_per_agent_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "team.toml"
            config_path.write_text(_AGENT_NAMES_TOML, encoding="utf-8")

            loaded = load_config(config_path)

        self.assertEqual(loaded.agent_names["mock"], "Mock Maestro")
        self.assertEqual(loaded.agent_names["escalador"], "Bombero de élite")

    def test_load_config_without_agent_names_keeps_mapping_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "team.toml"
            config_path.write_text(_MINIMAL_TEAM_TOML, encoding="utf-8")

            loaded = load_config(config_path)

        self.assertEqual(loaded.agent_names, {})

    def test_agent_names_round_trip_through_names_agents_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = build_mock_config()
            config.agent_names = {
                "mock": "  #Mock   Maestro  ",
                "reviewer": "@Revisora",
            }

            saved_path = save_config(config, Path(tmp) / "team.toml")
            rendered = saved_path.read_text(encoding="utf-8")
            round_tripped = load_config(saved_path)

        self.assertIn("[names.agents]", rendered)
        self.assertIn('mock = "Mock Maestro"', rendered)
        self.assertIn('reviewer = "Revisora"', rendered)
        self.assertEqual(
            round_tripped.agent_names,
            {"mock": "Mock Maestro", "reviewer": "Revisora"},
        )

    def test_render_config_toml_omits_empty_agent_names_table(self) -> None:
        rendered = render_config_toml(build_mock_config())
        self.assertNotIn("[names]", rendered)
        self.assertNotIn("[names.agents]", rendered)

        renamed = build_mock_config()
        renamed.agent_names = {"mock": "Mock Maestro"}
        changed = render_config_toml(renamed)
        self.assertIn("[names.agents]", changed)
        self.assertIn('mock = "Mock Maestro"', changed)


class AgentNamesHubTests(unittest.TestCase):
    def _make_hub(self, tmp: str) -> tuple[ChatHub, Path]:
        repo = _init_git_repo(Path(tmp) / "repo")
        return ChatHub(repo_root=repo, config=build_mock_config()), repo

    def test_update_agent_names_renames_live_label_and_emits_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "xdg")}):
                hub, _repo = self._make_hub(tmp)
                previous_seq = hub.bus.history()[-1].seq if hub.bus.history() else 0

                result = hub.update_agent_names({"lead": "  #Capitana  "}, save_scope="memory")

                self.assertEqual(result["agents"], {"lead": "Capitana"})
                self.assertEqual(hub.config.agent_names, {"lead": "Capitana"})
                self.assertEqual(hub.agents["lead"].label, "Capitana")
                self.assertEqual(hub.get_team_names()["agents"], {"lead": "Capitana"})

                events = [
                    event
                    for event in hub.bus.history(since_seq=previous_seq)
                    if event.type == "team_names_updated"
                ]
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0].payload["agents"], {"lead": "Capitana"})

    def test_update_agent_names_memory_scope_does_not_write_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "xdg")}):
                hub, repo = self._make_hub(tmp)

                hub.update_agent_names({"lead": "Capitana"}, save_scope="memory")

                self.assertFalse((repo / ".agent-team" / "team.toml").exists())
                self.assertEqual(hub.agents["lead"].label, "Capitana")

    def test_update_agent_names_project_scope_persists_names_agents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "xdg")}):
                hub, repo = self._make_hub(tmp)

                result = hub.update_agent_names(
                    {"lead": "Capitana", "reviewer": "Revisora"},
                    save_scope="project",
                )

                config_path = repo / ".agent-team" / "team.toml"
                self.assertTrue(config_path.is_file())
                contents = config_path.read_text(encoding="utf-8")
                self.assertIn("[names.agents]", contents)
                self.assertIn('lead = "Capitana"', contents)
                self.assertIn('reviewer = "Revisora"', contents)
                self.assertEqual(
                    load_config(config_path).agent_names,
                    {"lead": "Capitana", "reviewer": "Revisora"},
                )
                self.assertEqual(result["agents"]["reviewer"], "Revisora")

    def test_update_agent_names_rejects_empty_ids_and_empty_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "xdg")}):
                hub, _repo = self._make_hub(tmp)

                with self.assertRaises(ValueError):
                    hub.update_agent_names({"": "Capitana"}, save_scope="memory")

                hub.update_agent_names({"lead": "   "}, save_scope="memory")
                self.assertNotIn("lead", hub.config.agent_names)
                self.assertNotEqual(hub.agents["lead"].label, "   ")

    def test_update_agent_names_truncates_and_normalizes_long_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "xdg")}):
                hub, _repo = self._make_hub(tmp)
                too_long = "  #" + "N" * (MAX_DISPLAY_NAME_LENGTH + 15) + "  "

                result = hub.update_agent_names({"lead": too_long}, save_scope="memory")

                expected = "N" * MAX_DISPLAY_NAME_LENGTH
                self.assertEqual(result["agents"]["lead"], expected)
                self.assertEqual(hub.agents["lead"].label, expected)
                self.assertEqual(normalize_display_name(too_long, ""), expected)


class TeamNamesEndpointTests(unittest.TestCase):
    def _make_hub(self, tmp: str) -> ChatHub:
        repo = _init_git_repo(Path(tmp) / "repo")
        return ChatHub(repo_root=repo, config=build_mock_config())

    def test_post_agents_renames_agent_and_returns_updated_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "xdg")}):
                hub = self._make_hub(tmp)

                status, payload = _invoke_post_team(
                    hub,
                    {"agents": {"lead": "  #Capitana  "}, "save_scope": "memory"},
                )

                self.assertEqual(status, 200)
                self.assertEqual(payload["agents"], {"lead": "Capitana"})
                self.assertEqual(hub.agents["lead"].label, "Capitana")
                self.assertEqual(hub.config.agent_names, {"lead": "Capitana"})

    def test_post_agents_validation_returns_400(self) -> None:
        invalid_bodies = [
            {"agents": {"": "Capitana"}},
            {"agents": {"lead": 123}},
            {"agents": {"lead": "   "}},
            {"agents": {"lead": "N" * (MAX_DISPLAY_NAME_LENGTH + 1)}},
            {"agents": ["lead"]},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "xdg")}):
                hub = self._make_hub(tmp)

                for body in invalid_bodies:
                    with self.subTest(body=body):
                        status, payload = _invoke_post_team(hub, body)
                        self.assertEqual(status, 400)
                        self.assertIn("error", payload)

                self.assertEqual(hub.config.agent_names, {})

    def test_post_legacy_team_lead_escalator_request_still_works(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "xdg")}):
                hub = self._make_hub(tmp)

                status, payload = _invoke_post_team(
                    hub,
                    {
                        "team": "Alfa",
                        "lead": "Capitana",
                        "escalator": "Bombero",
                        "save_scope": "memory",
                    },
                )

                self.assertEqual(status, 200)
                self.assertEqual(payload["team"], "Alfa")
                self.assertEqual(payload["lead"], "Capitana")
                self.assertEqual(payload["escalator"], "Bombero")
                self.assertEqual(
                    hub.get_team_names(),
                    {"team": "Alfa", "lead": "Capitana", "escalator": "Bombero"},
                )


class RenameContextMenuAssetTests(unittest.TestCase):
    def test_index_exposes_context_menu_and_rename_dialog_only(self) -> None:
        html = _load_web_asset("index.html")

        for token in ("agentContextMenu", "renameOverlay", "renameForm", "renameInput"):
            with self.subTest(token=token):
                self.assertIn(token, html)

        self.assertNotIn("teamNamesBtn", html)
        self.assertNotIn("teamNamesPane", html)

    def test_app_js_wires_context_menu_and_names_endpoint(self) -> None:
        script = _load_web_asset("app.js")

        for token in ("contextmenu", "agentContextMenu", "renameOverlay", "/api/team/names"):
            with self.subTest(token=token):
                self.assertIn(token, script)

    def test_styles_define_context_menu_and_rename_overlay(self) -> None:
        styles = _load_web_asset("styles.css")

        self.assertIn(".context-menu", styles)
        self.assertIn(".rename-overlay", styles)


if __name__ == "__main__":
    unittest.main()
