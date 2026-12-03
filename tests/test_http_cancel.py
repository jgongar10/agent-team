"""Stop closes a real loopback provider socket, not just its UI indicator."""

import socket
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from agent_team.adapters.base import AgentRequest
from agent_team.adapters.http import HTTPAdapter
from agent_team.models import AgentSpec


class HTTPCancelTests(unittest.TestCase):
    def test_stop_disconnects_before_headers_or_while_reading(self):
        for phase in ("headers", "json", "sse", "error"):
            with self.subTest(phase=phase):
                self._check_disconnect(phase)

    def _check_disconnect(self, phase):
        receiving = threading.Event()
        disconnected = threading.Event()
        seen = []
        chunks = []
        cancel = threading.Event()

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                seen.append(self.path)
                self.rfile.read(int(self.headers["Content-Length"]))
                if phase != "headers":
                    self.send_response(503 if phase == "error" else 200)
                    self.send_header("Content-Type", "text/event-stream" if phase == "sse" else "application/json")
                    self.send_header("Content-Length", "2000")
                    self.end_headers()
                if phase == "sse":
                    self.wfile.write(b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n')
                    self.wfile.flush()
                receiving.set()
                self.connection.settimeout(4)
                try:
                    if not self.connection.recv(1):
                        disconnected.set()
                except ConnectionResetError:
                    disconnected.set()
                except socket.timeout:
                    pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as provider, ThreadPoolExecutor() as pool:
            thread = threading.Thread(target=provider.serve_forever, daemon=True)
            thread.start()
            try:
                adapter = HTTPAdapter(AgentSpec(
                    "test", adapter="http", api_base=f"http://127.0.0.1:{provider.server_port}",
                    model="test", timeout_seconds=4,
                ))
                got_delta = threading.Event()

                def emit(event):
                    chunks.append(event)
                    got_delta.set()

                future = pool.submit(adapter.invoke, AgentRequest(
                    role="chat", prompt="Hi", prompt_file=Path("prompt"), workdir=Path("."),
                    task_id="test", attempt=1, cancel_event=cancel, on_event=emit if phase == "sse" else None,
                ))
                self.assertTrue(receiving.wait(2))
                if phase == "sse":
                    self.assertTrue(got_delta.wait(2))
                cancel.set()
                result = future.result(timeout=2)
                self.assertFalse(result.ok)
                self.assertEqual(result.exit_code, -2)
                self.assertEqual(result.output, "")
                self.assertTrue(disconnected.wait(1), "provider didn't see the connection close")
                self.assertEqual(len(seen), 1, "cancelled requests must not retry")
                self.assertEqual(chunks, [{"type": "text_delta", "delta": "first"}] if phase == "sse" else [])
            finally:
                cancel.set()
                provider.shutdown()
                thread.join()

    def test_pre_cancelled_request_does_not_open_network(self):
        cancel = threading.Event()
        cancel.set()
        adapter = HTTPAdapter(AgentSpec("test", adapter="http", api_base="http://127.0.0.1:1"))
        with patch("agent_team.adapters.http.urllib.request.build_opener") as opener:
            result = adapter.invoke(AgentRequest(
                role="chat", prompt="Hi", prompt_file=Path("prompt"), workdir=Path("."),
                task_id="test", attempt=1, cancel_event=cancel,
            ))
        self.assertEqual(result.exit_code, -2)
        opener.assert_not_called()
