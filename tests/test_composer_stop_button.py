"""Offline contract tests for the composer Send/Stop morph in the Web UI."""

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


class ComposerStopButtonContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html = _load_web_asset("index.html")
        cls.js = _load_web_asset("app.js")
        cls.css = _load_web_asset("styles.css")

    def test_send_button_contains_arrow_and_rounded_stop_icons(self) -> None:
        send_button = re.search(
            r'<button id="sendBtn"[^>]*>.*?</button>',
            self.html,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(send_button)
        tag = send_button.group(0)
        self.assertIn('class="send-icon-arrow"', tag)
        self.assertIn('class="send-icon-stop"', tag)
        self.assertIn(
            '<svg class="send-icon-stop" viewBox="0 0 16 16" width="15" height="15" aria-hidden="true">',
            tag,
        )
        self.assertIn(
            '<rect x="3.5" y="3.5" width="9" height="9" rx="2.2" fill="currentColor"/>',
            tag,
        )

        # The queue arrow stays available beside the primary button while a run is active.
        self.assertLess(self.html.index('id="queueSendBtn"'), self.html.index('id="sendBtn"'))

    def test_standalone_cancel_button_is_removed(self) -> None:
        self.assertNotIn('id="cancelActiveBtn"', self.html)
        self.assertNotIn("cancelActiveBtn", self.js)

    def test_styles_css_defines_dark_circular_stop_state(self) -> None:
        required_tokens = [
            ".send-btn .send-icon-stop { display: none; }",
            ".send-btn.is-stop .send-icon-arrow { display: none; }",
            ".send-btn.is-stop .send-icon-stop { display: block; }",
            ".send-btn.is-stop {",
            "width: 30px;",
            "height: 30px;",
            "border-radius: 999px;",
            "background: #1c1c1e;",
            "border: 1px solid rgba(255, 255, 255, 0.08);",
            "color: #b4b4b8;",
            ".send-btn.is-stop:hover:not(:disabled) { background: #2b2b30; color: #e4e4e7; }",
            ".send-btn.is-stop.is-cancelling { opacity: 0.65; cursor: wait; }",
        ]
        for token in required_tokens:
            with self.subTest(token=token):
                self.assertIn(token, self.css)

    def test_app_js_morphs_send_button_and_cancels_execution(self) -> None:
        required_tokens = [
            "cancelling: false,",
            "async function cancelActiveExecution()",
            'fetch("/api/cancel"',
            'body: "{}",',
            "state.cancelling = true;",
            '"Deteniendo…"',
            '"Detener ejecución"',
            'els.sendBtn.dataset.mode = "stop";',
            'els.sendBtn.type = "button";',
            "els.sendBtn.disabled = cancelling;",
            'els.sendBtn.dataset.mode = "send";',
            'els.sendBtn.type = "submit";',
            "els.sendBtn.disabled = busy;",
            'on(els.sendBtn, "click"',
            'els.sendBtn.dataset.mode !== "stop"',
            "event.preventDefault();",
            "event.stopPropagation();",
            "cancelActiveExecution();",
            "els.queueSendBtn.classList.toggle(\"hidden\", !showQueue)",
            "executionActive &&",
            "hasDraft &&",
            'if (refreshAfterSend) fetchState().catch(() => {});',
        ]
        for token in required_tokens:
            with self.subTest(token=token):
                self.assertIn(token, self.js)

        # run_status drives cancelling state and refreshes the composer immediately.
        run_status = re.search(r'handle\("run_status", \(p\) => \{.*?\n    \}\);', self.js, flags=re.DOTALL)
        self.assertIsNotNone(run_status)
        block = run_status.group(0)
        self.assertIn('if (status === "cancelling") state.cancelling = true;', block)
        self.assertIn(
            '["done", "completed", "cancelled", "failed", "error", "idle"].includes(status)',
            block,
        )
        self.assertIn("updateComposerControls();", block)


@unittest.skipUnless(NODE, "node is required to validate app.js syntax")
class ComposerStopButtonSyntaxTests(unittest.TestCase):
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
