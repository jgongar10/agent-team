"""Public web composer cancellation-state regression."""
import shutil
import subprocess
import unittest
from pathlib import Path


APP = Path(__file__).resolve().parents[1] / "src/agent_team/assets/web/app.js"
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node is required for JavaScript behavior tests")
class StopComposerTests(unittest.TestCase):
    def test_late_snapshot_cannot_lock_the_send_button_again(self):
        script = """
const assert = require("node:assert/strict");
const code = require("node:fs").readFileSync(process.argv[1], "utf8");
const start = code.indexOf("  function applyChatExecution(");
const end = code.indexOf("  async function stopActiveChat(", start);
assert.ok(start >= 0 && end > start);
const state = {
  activeChannel: "team", chatExecution: {}, chatExecutionVersion: -1,
  stoppingChats: new Set(), sendingChats: new Set(),
};
const sendBtn = {dataset: {}, classList: {toggle() {}}, setAttribute() {}};
const controls = new Function("state", "els",
  code.slice(start, end) + "return {applyChatExecution, updateComposerControls};"
)(state, {sendBtn});
function apply(version, value) {
  controls.applyChatExecution({chat_execution_version: version, chat_execution: value});
  controls.updateComposerControls();
}
apply(1, {team: {cancelling: false}});
assert.equal(sendBtn.dataset.mode, "stop");
assert.equal(sendBtn.disabled, false);
state.activeChannel = "agent:lead";
controls.updateComposerControls();
assert.equal(sendBtn.dataset.mode, "send");
state.activeChannel = "team";
apply(2, {team: {cancelling: true}});
assert.equal(sendBtn.disabled, true);
apply(3, {});
assert.equal(sendBtn.dataset.mode, "send");
assert.equal(sendBtn.disabled, false);
apply(2, {team: {cancelling: true}});
assert.equal(sendBtn.dataset.mode, "send");
assert.equal(sendBtn.disabled, false);
"""
        proc = subprocess.run([NODE, "-e", script, str(APP)], capture_output=True, text=True, timeout=5)
        self.assertEqual(proc.returncode, 0, proc.stderr)
