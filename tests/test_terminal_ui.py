from __future__ import annotations

import curses
from io import BytesIO
import queue
import unittest

from agent_team.terminal_interaction import Draft, PASTE_END, Paste, events, fit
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

    def test_multiline_edit_and_wide_chars(self):
        d = Draft("línea\n好x", 8)
        d.line_edge(False)
        d.insert("🙂")
        d.vertical(-1)
        d.line_edge(True)
        d.insert("\ntexto")
        self.assertEqual(d.text, "línea\ntexto\n🙂好x")
        d.vertical(1)
        d.line_edge(False)
        d.delete()
        self.assertEqual(d.text.splitlines()[-1], "好x")
        self.assertEqual(fit("a好b",3), "a好")
        d = Draft("é e\u0301",4)
        d.backspace()
        self.assertEqual(d.text,"é ")

    def test_paste_is_text_not_actions_and_strips_control_codes(self):
        pasted = Paste()
        for key in "hola\r\nsegunda\tlinea\x07":
            self.assertIsNone(pasted.feed(key))
        for key in PASTE_END[:-1]:
            self.assertIsNone(pasted.feed(key))
        d = Draft()
        d.insert(pasted.feed(PASTE_END[-1]))
        self.assertEqual(d.text, "hola\nsegunda    linea")

    def test_stream_delta_replaced_by_final_message_and_not_duplicated(self):
        self.event("stream", "/other", "agent_text", {"channel":"team","agent_id":"lead","delta":"Otro"})
        self.assertFalse(self.tui.live)
        self.event("stream", "/project", "agent_text", {"channel":"team","agent_id":"lead","delta":"Parte "})
        self.event("stream", "/project", "agent_text", {"channel":"team","agent_id":"lead","delta":"uno"})
        self.assertEqual(self.tui.live[("team","lead")],"Parte uno")
        self.event("stream", "/project", "agent_activity", {"agent_id":"lead","state":"working","detail":"Escribiendo"})
        self.assertEqual(self.tui.activity["lead"],"Escribiendo")
        final = {"id":"m1","channel":"team","sender_id":"lead","content":"Parte uno"}
        self.event("stream", "/project", "chat_message", final)
        self.assertFalse(self.tui.live)
        self.assertEqual(self.tui.chat(),[final])
        self.state["team_messages"].append(final)
        self.event("state",self.state)
        self.assertEqual(self.tui.chat(),[final])

    def test_sse_frames_only_include_supported_types(self):
        response = BytesIO(b': hi\n\nevent: agent_reasoning\ndata: {"payload":{"delta":"hidden"}}\n\n'
                           b'event: agent_text\ndata: {"payload":\ndata: {"delta":"hola"}}\n\n')
        self.assertEqual(list(events(response)),[("agent_text",{"delta":"hola"})])

    def test_queue_and_retry_are_explicit_and_never_clear_draft(self):
        self.tui.draft = "pendiente"
        self.state["pending_queue"] = [{"id":"q1","channel":"team","preview":"texto"}]
        self.state["runs"] = [{"run_id":"run-1","status":"failed","goal":"demo"}]
        self.event("state",self.state)
        self.tui.key(curses.KEY_F4)
        self.assertIn("texto",self.tui.panels()[0])
        self.tui.key(curses.KEY_DC)
        self.assertTrue(self.transport.actions.empty())
        self.tui.key("n")
        self.assertTrue(self.transport.actions.empty())
        self.tui.key(curses.KEY_DC)
        self.tui.key("s")
        action,_ = self.transport.actions.get_nowait()
        self.assertEqual((action.path,action.method),("/api/queue/q1","DELETE"))
        self.event("accepted",action,{"removed":True})
        self.assertEqual(self.tui.draft,"pendiente")
        self.tui.key(curses.KEY_F3)
        self.tui.key(curses.KEY_F6)
        self.tui.key("s")
        action,_ = self.transport.actions.get_nowait()
        self.assertEqual(action.path,"/api/runs/run-1/resume")
        self.assertEqual(action.body,{"require_failed":True,"auto_merge":False,"auto_push":False})
