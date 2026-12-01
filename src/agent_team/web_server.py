"""Zero-dependency local Web UI server (`agent-team ui`) with REST + SSE streaming."""

from __future__ import annotations

import http.server
import json
import queue
import socketserver
import urllib.parse
import webbrowser
from importlib import resources
from typing import Any

from agent_team.chat_hub import ChatHub

STATIC_MIME: dict[str, str] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


def _read_web_asset(filename: str) -> bytes:
    return resources.files("agent_team").joinpath("assets", "web", filename).read_bytes()


class AgentTeamHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Multi-threaded HTTP server supporting concurrent SSE streams and API calls."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], hub: ChatHub) -> None:
        self.hub = hub
        super().__init__(server_address, _RequestHandler)


class _RequestHandler(http.server.BaseHTTPRequestHandler):
    server: AgentTeamHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(min(length, 2_000_000))
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object.")
        return data

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        # Static web UI assets
        if path in STATIC_MIME:
            filename, mime = STATIC_MIME[path]
            content = _read_web_asset(filename)
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)
            return

        if path == "/api/state":
            self._send_json(200, self.server.hub.snapshot())
            return

        if path == "/api/events":
            self._handle_sse(parsed.query)
            return

        if path.startswith("/api/agents/") and path.endswith("/diff"):
            encoded_id = path[len("/api/agents/") : -len("/diff")]
            agent_id = urllib.parse.unquote(encoded_id)
            try:
                diff = self.server.hub.get_agent_diff(agent_id)
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
                return
            self._send_json(200, {"agent_id": agent_id, "diff": diff})
            return

        self._send_json(404, {"error": f"Not found: {path}"})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json_body()
        except (json.JSONDecodeError, ValueError) as exc:
            self._send_json(400, {"error": f"Invalid JSON: {exc}"})
            return

        try:
            if path == "/api/chat/team":
                msg = self.server.hub.send_team_message(
                    str(body.get("content", "")),
                    allow_delegation=bool(body.get("allow_delegation", True)),
                    async_exec=True,
                )
                self._send_json(202, {"ok": True, "message": msg})
                return

            if path.startswith("/api/chat/agent/"):
                agent_id = urllib.parse.unquote(path[len("/api/chat/agent/") :])
                msg = self.server.hub.send_direct_message(
                    agent_id,
                    str(body.get("content", "")),
                    async_exec=True,
                )
                self._send_json(202, {"ok": True, "message": msg})
                return

            if path == "/api/runs/start":
                res = self.server.hub.start_run(
                    str(body.get("goal", "")),
                    preset=str(body["preset"]) if body.get("preset") else None,
                    dry_run=bool(body.get("dry_run", False)),
                    async_exec=True,
                )
                self._send_json(202, res)
                return

            if path == "/api/runs/select":
                run_id = str(body.get("run_id", "")).strip()
                state = self.server.hub.select_run(run_id)
                self._send_json(200, {"ok": True, "run": state.to_dict()})
                return
        except KeyError as exc:
            self._send_json(404, {"error": str(exc)})
            return
        except FileNotFoundError as exc:
            self._send_json(404, {"error": str(exc)})
            return
        except (ValueError, RuntimeError) as exc:
            self._send_json(400, {"error": str(exc)})
            return

        self._send_json(404, {"error": f"Not found: {path}"})

    def _handle_sse(self, query: str) -> None:
        qs = urllib.parse.parse_qs(query)
        since_raw = self.headers.get("Last-Event-ID") or (qs.get("since", ["0"])[0])
        try:
            since_seq = int(since_raw)
        except ValueError:
            since_seq = 0

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        bus = self.server.hub.bus
        sub = bus.subscribe()
        try:
            # Replay missed events if client reconnected with Last-Event-ID
            if since_seq > 0:
                for ev in bus.history(since_seq=since_seq):
                    self.wfile.write(ev.to_sse().encode("utf-8"))
                self.wfile.flush()
            else:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()

            while True:
                try:
                    ev = sub.get(timeout=15.0)
                    self.wfile.write(ev.to_sse().encode("utf-8"))
                    self.wfile.flush()
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            bus.unsubscribe(sub)


def create_web_server(
    hub: ChatHub,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> AgentTeamHTTPServer:
    """Create a bound AgentTeamHTTPServer ready to serve."""
    return AgentTeamHTTPServer((host, port), hub)


def serve_web_ui(
    hub: ChatHub,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> int:
    """Start the local Web UI server and block until Ctrl+C."""
    server = create_web_server(hub, host=host, port=port)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}"
    print(f"agent-team UI activa en {url}  (repo: {hub.repo_root})", flush=True)
    print("Pulsa Ctrl+C para detener el servidor.", flush=True)

    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor detenido.", flush=True)
    finally:
        server.shutdown()
        server.server_close()
    return 0
