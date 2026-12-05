"""Offline contract tests for the live 'En espera' queue tray in the Web UI."""

from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "src" / "agent_team" / "assets" / "web"
NODE = shutil.which("node")


def _load_web_asset(name: str) -> str:
    return (WEB_DIR / name).read_text(encoding="utf-8")


class ChatQueueUiContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html = _load_web_asset("index.html")
        cls.js = _load_web_asset("app.js")
        cls.css = _load_web_asset("styles.css")

    def test_index_html_exposes_queue_tray_and_enqueue_button(self) -> None:
        self.assertIn(
            '<div id="queueTray" class="queue-tray hidden" aria-live="polite"></div>',
            self.html,
        )
        self.assertLess(
            self.html.index('id="queueTray"'),
            self.html.index('id="composerForm"'),
            "the queue tray must sit directly above the composer form",
        )

        queue_button = re.search(
            r'<button id="queueSendBtn"[^>]*>.*?</button>',
            self.html,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(queue_button)
        tag = queue_button.group(0)
        self.assertIn('class="queue-send-btn hidden"', tag)
        self.assertIn('type="button"', tag)
        self.assertIn('title="Enviar a la cola de espera"', tag)
        self.assertIn('aria-label="Enviar a la cola de espera"', tag)
        self.assertIn('width="15" height="15"', tag)

        # The primary send button keeps its original submit contract and arrow.
        self.assertIn(
            '<button id="sendBtn" class="send-btn" type="submit" aria-label="Enviar" title="Enviar">',
            self.html,
        )
        self.assertIn('<polyline points="4 7.5 8 3.5 12 7.5"/>', self.html)

    def test_app_js_tracks_pending_queue_and_wires_queue_actions(self) -> None:
        required_tokens = [
            "pendingQueue: []",
            "queueTray: document.getElementById(\"queueTray\")",
            "queueSendBtn: document.getElementById(\"queueSendBtn\")",
            "state.pendingQueue = Array.isArray(data.pending_queue) ? data.pending_queue : [];",
            "state.pendingQueue = Array.isArray(payload.queue) ? payload.queue : [];",
            'handle("queue_update"',
            "function renderQueueTray()",
            'class="queue-tray-head"',
            'class="queue-tray-title">En espera (${items.length})',
            'class="queue-clear-btn"',
            "Vaciar",
            'class="queue-tray-list"',
            'class="queue-item"',
            'class="queue-item-pos"',
            'class="queue-item-text"',
            'class="queue-item-att">📎',
            'class="queue-item-remove"',
            "×",
            "`/api/queue/${encodeURIComponent(id)}`",
            "`/api/queue?channel=${encodeURIComponent(channel)}`",
            "function composerExecution(channel = state.activeChannel)",
            "executionActive &&",
            "hasDraft &&",
            'els.queueSendBtn.classList.toggle("hidden", !showQueue)',
            "Escribe otra tarea para dejarla en espera…",
            "els.composerForm.requestSubmit()",
            'data.queued === true',
            "Tarea añadida a la cola de espera",
        ]
        for token in required_tokens:
            with self.subTest(token=token):
                self.assertIn(token, self.js)

        # Active-channel filtering and 1-based positions are what the tray renders.
        self.assertIn(
            "allItems.filter((item) => item && item.channel === channel)",
            self.js,
        )
        self.assertIn("<span class=\"queue-item-pos\">${index + 1}</span>", self.js)

        # The input stays enabled during reconnect and in-flight requests.
        self.assertNotIn("composerInput.disabled", self.js)
        self.assertIn('state.connection !== "ready" || state.sending || state.uncertainSend', self.js)

    def test_styles_css_defines_queue_tray_and_enqueue_button(self) -> None:
        required_tokens = [
            ".queue-tray",
            ".queue-tray.hidden",
            ".queue-tray-head",
            ".queue-tray-title",
            ".queue-clear-btn",
            ".queue-tray-list",
            ".queue-item",
            ".queue-item-pos",
            ".queue-item-text",
            ".queue-item-att",
            ".queue-item-remove",
            ".queue-send-btn",
            ".queue-send-btn.hidden",
        ]
        for token in required_tokens:
            with self.subTest(token=token):
                self.assertIn(token, self.css)


@unittest.skipUnless(NODE, "node is required to validate app.js syntax")
class ChatQueueUiSyntaxTests(unittest.TestCase):
    def test_app_js_has_valid_syntax(self) -> None:
        proc = subprocess.run(
            [NODE, "--check", str(WEB_DIR / "app.js")],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


if __name__ == "__main__":
    unittest.main()
