"""Zero-dependency local Web UI server (`agent-team ui`) with REST + SSE streaming."""

from __future__ import annotations

import http.server
import json
import os
import queue
import socketserver
import threading
import urllib.parse
import webbrowser
from importlib import resources
from pathlib import Path
from typing import Any, Callable

from agent_team import git_ops
from agent_team.chat_hub import ChatHub
from agent_team.config import build_mock_config, find_config_path, load_config
from agent_team.models import utc_now_iso

RECENT_PROJECTS_LIMIT = 12
SIBLING_PROJECTS_LIMIT = 50
BROWSE_MAX_ENTRIES = 500

STATIC_MIME: dict[str, str] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


def _read_web_asset(filename: str) -> bytes:
    return resources.files("agent_team").joinpath("assets", "web", filename).read_bytes()


def recent_projects_path() -> Path:
    """Return the user-wide recent projects file (~/.config/agent-team/recent-projects.json)."""
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".config")
    return (base / "agent-team" / "recent-projects.json").resolve()


def _is_git_repo(path: Path) -> bool:
    try:
        return (path / ".git").exists()
    except OSError:
        return False


def _has_team_config(path: Path) -> bool:
    try:
        return (path / "team.toml").is_file() or (path / ".agent-team" / "team.toml").is_file()
    except OSError:
        return False


def _describe_project(path: Path) -> dict[str, Any]:
    """Summarize a directory for the project picker (git / team.toml badges)."""
    return {
        "path": str(path),
        "name": path.name or str(path),
        "is_git": _is_git_repo(path),
        "has_team_config": _has_team_config(path),
        "exists": True,
    }


_RUN_ACTIONS = ("diff", "merge", "pr", "cleanup")


def _parse_run_action(path: str) -> tuple[str, str] | None:
    """Split `/api/runs/<run_id>/<action>` into `(run_id, action)` when it matches."""
    if not path.startswith("/api/runs/"):
        return None
    for action in _RUN_ACTIONS:
        suffix = f"/{action}"
        if path.endswith(suffix):
            run_id = urllib.parse.unquote(path[len("/api/runs/") : -len(suffix)]).strip()
            if run_id:
                return run_id, action
    return None


class AgentTeamHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Multi-threaded HTTP server supporting concurrent SSE streams and API calls."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        hub: ChatHub,
        *,
        recent_projects_file: Path | str | None = None,
        hub_factory: Callable[[Path], ChatHub] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.hub = hub
        self._hubs: dict[Path, ChatHub] = {hub.repo_root: hub}
        self.recent_projects_file = (
            Path(recent_projects_file).expanduser()
            if recent_projects_file is not None
            else recent_projects_path()
        )
        self._hub_factory = hub_factory
        super().__init__(server_address, _RequestHandler)

    # ------------------------------------------------------------------ projects

    def _make_hub(self, repo_root: Path) -> ChatHub:
        """Build (and cache) a ChatHub for another repository, keeping chats and runs alive."""
        if self._hub_factory is not None:
            return self._hub_factory(repo_root)
        template = self.hub
        if template.dry_run:
            config = build_mock_config(preset=template.config.preset)
        else:
            config = load_config(find_config_path(repo_root))
        return ChatHub(repo_root=repo_root, config=config, dry_run=template.dry_run)

    def list_projects(self) -> dict[str, Any]:
        """Return the active project, recent projects, and sibling git repos."""
        active_root = self.hub.repo_root
        recent: list[dict[str, Any]] = []
        for entry in self._load_recent():
            candidate = Path(entry["path"])
            if not candidate.is_dir():
                continue
            described = _describe_project(candidate)
            described["last_used"] = entry.get("last_used", "")
            recent.append(described)

        siblings: list[dict[str, Any]] = []
        try:
            children = sorted(active_root.parent.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            children = []
        for child in children:
            if len(siblings) >= SIBLING_PROJECTS_LIMIT:
                break
            if child.name.startswith("."):
                continue
            try:
                if not child.is_dir():
                    continue
                resolved = child.resolve()
            except OSError:
                continue
            if resolved == active_root or not _is_git_repo(resolved):
                continue
            siblings.append(_describe_project(resolved))

        return {
            "active": _describe_project(active_root),
            "recent": recent,
            "siblings": siblings,
        }

    def browse_projects(self, raw_path: str | None = None) -> dict[str, Any]:
        """Read-only directory explorer highlighting git repos and team.toml folders."""
        target = (raw_path or "").strip() or str(self.hub.repo_root)
        path = Path(target).expanduser()
        if not path.exists():
            raise FileNotFoundError(f"La ruta no existe: {path}")
        if not path.is_dir():
            raise ValueError(f"La ruta no es una carpeta: {path}")

        resolved = path.resolve()
        try:
            children = sorted(resolved.iterdir(), key=lambda p: p.name.lower())
        except OSError as exc:
            raise ValueError(f"No se pudo leer la carpeta {resolved}: {exc}") from exc

        entries: list[dict[str, Any]] = []
        truncated = False
        for child in children:
            if child.name.startswith("."):
                continue
            try:
                if not child.is_dir():
                    continue
                child_path = child.resolve()
            except OSError:
                continue
            if len(entries) >= BROWSE_MAX_ENTRIES:
                truncated = True
                break
            entries.append(_describe_project(child_path))

        payload = _describe_project(resolved)
        payload.update(
            {
                "parent": str(resolved.parent),
                "entries": entries,
                "truncated": truncated,
            }
        )
        return payload

    def select_project(self, raw_path: str) -> dict[str, Any]:
        """Switch the active project, reusing a cached hub when it was already visited."""
        target = (raw_path or "").strip()
        if not target:
            raise ValueError("Indica la ruta del proyecto que quieres abrir.")
        path = Path(target).expanduser()
        if not path.exists():
            raise FileNotFoundError(f"La ruta no existe: {path}")
        if not path.is_dir():
            raise ValueError(f"La ruta no es una carpeta: {path}")
        try:
            repo_root = git_ops.resolve_repo_root(path.resolve())
        except git_ops.GitError as exc:
            raise ValueError(f"La carpeta no es un repositorio git: {path}") from exc

        with self._lock:
            hub = self._hubs.get(repo_root)
            if hub is None:
                hub = self._make_hub(repo_root)
                self._hubs[repo_root] = hub
            previous = self.hub
            self.hub = hub
            if previous is not hub:
                # Notify SSE clients still attached to the previous bus so every tab reconnects.
                previous.bus.emit(
                    "project_changed",
                    {
                        "repo_root": str(repo_root),
                        "repo_name": repo_root.name,
                        "previous_repo_root": str(previous.repo_root),
                    },
                )
            self._record_recent(repo_root)
            return {
                "ok": True,
                "project": _describe_project(repo_root),
                "state": hub.snapshot(),
            }

    def _load_recent(self) -> list[dict[str, str]]:
        path = self.recent_projects_file
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []
        raw = data.get("projects") if isinstance(data, dict) else data
        if not isinstance(raw, list):
            return []
        entries: list[dict[str, str]] = []
        for item in raw:
            if isinstance(item, str) and item.strip():
                entries.append({"path": item.strip(), "last_used": ""})
            elif isinstance(item, dict) and item.get("path"):
                entries.append(
                    {"path": str(item["path"]), "last_used": str(item.get("last_used", ""))}
                )
        return entries[:RECENT_PROJECTS_LIMIT]

    def _record_recent(self, repo_root: Path) -> None:
        with self._lock:
            entries = [
                entry for entry in self._load_recent() if Path(entry["path"]) != repo_root
            ]
            entries.insert(0, {"path": str(repo_root), "last_used": utc_now_iso()})
            entries = entries[:RECENT_PROJECTS_LIMIT]
            path = self.recent_projects_file
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
                tmp.write_text(
                    json.dumps({"version": 1, "projects": entries}, indent=2, ensure_ascii=False)
                    + "\n",
                    encoding="utf-8",
                )
                os.replace(tmp, path)
            except OSError:
                # Recent projects are a convenience: never fail a switch because of disk errors.
                pass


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

        if path == "/api/projects":
            self._send_json(200, self.server.list_projects())
            return

        if path == "/api/projects/browse":
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                payload = self.server.browse_projects(qs.get("path", [""])[0])
            except FileNotFoundError as exc:
                self._send_json(404, {"error": str(exc)})
                return
            except (ValueError, OSError) as exc:
                self._send_json(400, {"error": str(exc)})
                return
            self._send_json(200, payload)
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

        run_action = _parse_run_action(path)
        if run_action is not None and run_action[1] == "diff":
            try:
                payload = self.server.hub.run_integrated_diff(run_action[0])
            except FileNotFoundError as exc:
                self._send_json(404, {"error": str(exc)})
                return
            except (ValueError, RuntimeError) as exc:
                self._send_json(400, {"error": str(exc)})
                return
            self._send_json(200, payload)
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
                    auto_execute=bool(body.get("auto_execute", True)),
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
                self._send_json(
                    200,
                    {"ok": True, "run": state.to_dict() if state is not None else None},
                )
                return

            run_action = _parse_run_action(path)
            if run_action is not None:
                run_id, action = run_action
                if action == "merge":
                    result = self.server.hub.merge_run(
                        run_id, squash=bool(body.get("squash", False))
                    )
                    self._send_json(200, result)
                    return
                if action == "pr":
                    result = self.server.hub.open_run_pr(
                        run_id, draft=bool(body.get("draft", True))
                    )
                    self._send_json(200, result)
                    return
                if action == "cleanup":
                    result = self.server.hub.cleanup_run(
                        run_id, delete_branches=bool(body.get("delete_branches", False))
                    )
                    self._send_json(200, result)
                    return

            if path == "/api/projects/select":
                result = self.server.select_project(str(body.get("path", "")))
                self._send_json(200, result)
                return
        except git_ops.MergeConflictError as exc:
            self._send_json(
                409, {"error": str(exc), "conflicted_files": exc.conflicted_files}
            )
            return
        except git_ops.WorkingTreeDirtyError as exc:
            self._send_json(
                400,
                {
                    "error": str(exc),
                    "changed_count": exc.changed_count,
                    "branch": exc.branch,
                },
            )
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

    def _write_project_changed(self, repo_root: Path) -> None:
        """Tell a still-connected SSE client that the active project (and bus) changed."""
        data = json.dumps(
            {
                "seq": 0,
                "event_id": "",
                "type": "project_changed",
                "timestamp": utc_now_iso(),
                "payload": {"repo_root": str(repo_root), "repo_name": repo_root.name},
            },
            ensure_ascii=False,
        )
        self.wfile.write(f"event: project_changed\ndata: {data}\n\n".encode("utf-8"))
        self.wfile.flush()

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
                if self.server.hub.bus is not bus:
                    # Project switched: close so the client reconnects to the new hub's bus.
                    self._write_project_changed(self.server.hub.repo_root)
                    return
                try:
                    ev = sub.get(timeout=15.0)
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                self.wfile.write(ev.to_sse().encode("utf-8"))
                self.wfile.flush()
                if self.server.hub.bus is not bus:
                    # A queued event was delivered before noticing the switch: still tell the
                    # client to rebind, otherwise another tab would miss /api/state reload.
                    if ev.type != "project_changed":
                        self._write_project_changed(self.server.hub.repo_root)
                    return
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            bus.unsubscribe(sub)


def create_web_server(
    hub: ChatHub,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    recent_projects_file: Path | str | None = None,
    hub_factory: Callable[[Path], ChatHub] | None = None,
) -> AgentTeamHTTPServer:
    """Create a bound AgentTeamHTTPServer ready to serve."""
    return AgentTeamHTTPServer(
        (host, port),
        hub,
        recent_projects_file=recent_projects_file,
        hub_factory=hub_factory,
    )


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
