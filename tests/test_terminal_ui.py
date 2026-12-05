from __future__ import annotations

import queue
import unittest

from agent_team.terminal_ui import Terminal, cancel_action, channels, plain, send_action


class TerminalTests(unittest.TestCase):
    def setUp(self):
        class FakeTransport:
            actions = queue.Queue()
            events = queue.Queue()

        self.transport = FakeTransport()
        self.tui = Terminal(self.transport, None)
        self.state = {
            "repo_root": "/project",
            "team_names": {"team": "Mi equipo", "agents": {"lead": "Capitán"}},
            "agents": {"lead": {"status": "thinking", "direct_messages": []}},
            "team_messages": [],
            "execution_channels": {"team": {"cancellable": True}},
            "running_run_id": "test-run",
        }
        self.event("state", self.state)

    def event(self, *args):
        self.transport.events.put(args)
        self.tui.pull()

    def test_terminal_sanitizes_text_and_uses_config_names(self):
        self.assertEqual(plain("a\x1b[2J\x07\u202ebi"), "a[2Jbi")
        self.assertEqual(channels(self.state), [("team", "Mi equipo", ""), ("agent:lead", "Capitán", "pensando")])
        self.state["team_names"] = {"team": "Mi equipo", "lead": "buja"}
        self.assertEqual(channels(self.state)[1], ("agent:lead", "buja", "pensando"))

    def test_team_chat_does_not_execute_without_explicit_run(self):
        chat = send_action("team", "Hola")
        self.assertFalse(chat.body["auto_execute"])
        self.assertFalse(chat.body["allow_delegation"])
        self.assertEqual(chat.body["client_message_id"], chat.timestamp_id)
        run = send_action("team", "/run  Una tarea")
        self.assertEqual(run.path, "/api/runs/start")
        self.assertEqual(run.body, {"goal": "Una tarea", "auto_merge": False, "auto_push": False})
        with self.assertRaises(ValueError):
            send_action("agent:lead", "/run tarea")
        with self.assertRaises(ValueError):
            send_action("team", "/run")

    def test_detener_has_exact_run_and_keeps_queue(self):
        team = cancel_action(self.state, "team")
        self.assertEqual(team.path, "/api/runs/test-run/cancel")
        self.assertFalse(team.body["clear_queue"])
        self.assertIsNone(cancel_action(self.state, "agent:lead"))
        self.state["execution_channels"]["agent:lead"] = {"cancellable": True}
        direct = cancel_action(self.state, "agent:lead")
        self.assertEqual(direct.path, "/api/cancel")
        self.assertEqual(direct.body, {"channel": "agent:lead", "clear_queue": False})

    def test_unconfirmed_message_stays_in_draft_and_never_replays(self):
        self.tui.key("\t")
        self.tui.draft = "mensaje original"
        self.tui.key("\n")
        action, root = self.transport.actions.get_nowait()
        self.assertEqual(root, "/project")
        self.assertEqual(action.path, "/api/chat/agent/lead")
        self.event("uncertain", action)
        self.event("offline")
        self.assertEqual(self.tui.draft, "mensaje original")
        self.tui.key("\n")
        self.event("state", self.state)
        self.tui.key("\n")
        self.assertTrue(self.transport.actions.empty())
        self.state["agents"]["lead"]["direct_messages"] = [{"meta":{"client_message_id":action.timestamp_id}}]
        self.event("state", self.state)
        self.assertEqual(self.tui.draft, "")
        self.assertIsNone(self.tui.uncertain)

    def test_project_change_blocks_mutations_and_preserves_per_channel_drafts(self):
        self.tui.draft = "borrador del equipo"
        self.tui.key("\t")
        self.tui.draft = "borrador directo"
        self.tui.key("\t")
        self.assertEqual(self.tui.draft, "borrador del equipo")
        self.event("state", {**self.state, "repo_root":"/other"})
        self.tui.key("\n")
        self.assertTrue(self.transport.actions.empty())
        self.assertEqual(self.tui.draft, "borrador del equipo")
