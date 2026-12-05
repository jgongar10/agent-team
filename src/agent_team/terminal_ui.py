"""Interactive terminal client for the local Agent Team server."""
from __future__ import annotations

import curses
import http.client
import json
import queue
import textwrap
import threading
import unicodedata
import uuid
from dataclasses import dataclass
from os.path import basename
from urllib.parse import quote

MAX_BODY = 24 * 1024 * 1024
STATUS = {"thinking": "pensando", "working": "trabajando", "running_tool": "herramienta",
          "running": "en curso", "reviewing": "revisando", "verifying": "verificando",
          "done": "terminado", "failed": "falló", "cancelled": "cancelado", "idle": "listo"}


class Rejected(Exception):
    """The local server explicitly rejected an action."""


def plain(value: object) -> str:
    """Never allow remote messages to write terminal escape or bidi controls."""
    return "".join(ch for ch in str(value or "") if ch == "\n" or not unicodedata.category(ch).startswith("C"))


def api(port: int, path: str, body: dict | None = None) -> dict:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        method = "POST" if body is not None else "GET"
        headers = {"Content-Type": "application/json"} if body is not None else {}
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=headers)
        with conn.getresponse() as res:
            raw = res.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                raise ValueError("Respuesta demasiado grande")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("Respuesta inesperada")
            if 400 <= res.status < 500 and res.status != 408:
                raise Rejected(plain(data.get("error")) or f"HTTP {res.status}")
            if not 200 <= res.status < 300:
                raise OSError(f"HTTP {res.status}")
            return data
    finally:
        conn.close()


def snapshot(port: int) -> dict:
    data = api(port, "/api/state")
    if not isinstance(data.get("repo_root"), str) or not data["repo_root"] or not isinstance(data.get("agents"), dict):
        raise ValueError("El puerto no sirve una instancia de Agent Team")
    return data


def channels(data: dict) -> list[tuple[str, str, str]]:
    configured = data.get("team_names") or {}
    team = plain(configured.get("team") or "Equipo")
    names = configured.get("agents") or {}
    result = [("team", team, "")]
    for aid, ag in data.get("agents", {}).items():
        role_name = configured.get(aid) if aid in ("lead", "escalator") else ""
        name = (names.get(aid) or role_name or ag.get("display_name") or ag.get("label")
                or {"lead": "Líder", "escalator": "Escalador"}.get(aid) or aid)
        status = ag.get("status", "")
        result.append((f"agent:{aid}", plain(name), plain(STATUS.get(status, status))))
    return result


def messages(data: dict, channel: str) -> list[dict]:
    if channel == "team":
        return data.get("team_messages") or []
    return ((data.get("agents") or {}).get(channel.removeprefix("agent:")) or {}).get("direct_messages") or []


@dataclass(frozen=True)
class Action:
    label: str
    path: str
    body: dict
    channel: str
    timestamp_id: str = ""


def send_action(channel: str, text: str) -> Action:
    request_id = uuid.uuid4().hex
    if text == "/run" or text.startswith("/run "):
        if not text[4:].strip():
            raise ValueError("Escribe /run seguido de la tarea.")
        if channel != "team":
            raise ValueError("Usa /run desde el canal de equipo.")
        return Action("Ejecución", "/api/runs/start",
                      {"goal": text[5:].strip(), "auto_merge": False, "auto_push": False}, channel)
    direct = "/api/chat/agent/" + quote(channel.removeprefix("agent:"), safe="")
    body = {"content": text, "client_message_id": request_id}
    if channel == "team":
        body.update(allow_delegation=False, auto_execute=False)
    return Action("Mensaje", "/api/chat/team" if channel == "team" else direct, body, channel, request_id)


def cancel_action(data: dict, channel: str) -> Action | None:
    execution = (data.get("execution_channels") or {}).get(channel) or {}
    if not execution.get("cancellable") or execution.get("cancelling"):
        return None
    run = data.get("running_run_id")
    path = "/api/runs/" + quote(run, safe="") + "/cancel" if run and channel == "team" else "/api/cancel"
    return Action("Detención", path, {"channel": channel, "clear_queue": False}, channel)


class Transport:
    """Poll without blocking keyboard input; never retry a mutation."""
    def __init__(self, port: int):
        self.port = port
        self.actions: queue.Queue = queue.Queue()
        self.events: queue.Queue = queue.Queue()
        self.closed = threading.Event()
        threading.Thread(target=self.worker, daemon=True).start()

    def worker(self) -> None:
        while not self.closed.is_set():
            busy = False
            try:
                data = snapshot(self.port)
                busy = bool(data.get("cancellable") or data.get("run_in_progress"))
                self.events.put(("state", data))
            except (OSError, ValueError, Rejected, http.client.HTTPException):
                self.events.put(("offline",))
            try:
                action, root = self.actions.get(timeout=0.65 if busy else 1.5)
            except queue.Empty:
                continue
            if self.closed.is_set():
                break
            try:
                current = snapshot(self.port)
                if current["repo_root"] != root:
                    raise Rejected("El proyecto cambió en la web. No se envió nada.")
                if action.label == "Detención":
                    live = cancel_action(current, action.channel)
                    if live != action:
                        raise Rejected("Esa ejecución ya no está activa.")
            except (OSError, ValueError, Rejected, http.client.HTTPException) as exc:
                self.events.put(("rejected", action, str(exc)))
                continue
            if self.closed.is_set():
                break
            try:
                result = api(self.port, action.path, action.body)
                self.events.put(("accepted", action, result))
            except Rejected as exc:
                self.events.put(("rejected", action, str(exc)))
            except (OSError, ValueError, http.client.HTTPException):
                self.events.put(("uncertain", action))


class Terminal:
    def __init__(self, transport: Transport, root: str | None):
        self.transport, self.root = transport, root
        self.data: dict = {}
        self.connection = "Conectando"
        self.channel = "team"
        self.drafts: dict[str, str] = {}
        self.offset = 0
        self.notice = ""
        self.pending: Action | None = None
        self.uncertain: Action | None = None

    @property
    def draft(self) -> str:
        return self.drafts.get(self.channel, "")

    @draft.setter
    def draft(self, value: str) -> None:
        self.drafts[self.channel] = value

    def accepted_text(self, action: Action) -> None:
        if action.label != "Detención":
            self.drafts.pop(action.channel, None)
            self.offset = 0

    def pull(self) -> None:
        while True:
            try:
                event = self.transport.events.get_nowait()
            except queue.Empty:
                break
            kind, *args = event
            if kind == "state":
                data, = args
                if self.root is None:
                    self.root = data["repo_root"]
                if self.root != data["repo_root"]:
                    self.connection = "Proyecto cambiado: vuelve a abrir la terminal"
                    continue
                self.data = data
                self.connection = "Listo"
                if self.channel not in {ch for ch, _, _ in channels(data)}:
                    self.channel = "team"
                    self.offset = 0
                action = self.uncertain
                if action and action.timestamp_id and any(
                    (m.get("meta") or {}).get("client_message_id") == action.timestamp_id
                    for m in messages(data, action.channel)
                ):
                    self.accepted_text(action)
                    self.uncertain = None
                    self.notice = "Envío confirmado después de reconectar."
            elif kind == "offline":
                self.connection = "Reconectando · borrador conservado"
            else:
                action = args[0]
                self.pending = None
                if kind == "accepted":
                    self.accepted_text(action)
                    result = args[1]
                    if action.label == "Detención":
                        self.notice = "Detención solicitada." if result.get("cancelled") else "No había una ejecución activa."
                    else:
                        self.notice = "Mensaje en cola." if result.get("queued") else action.label + " enviada." if action.label == "Ejecución" else "Mensaje enviado."
                elif kind == "rejected":
                    self.notice = plain(args[1]).replace("\n", " ") or "No se pudo enviar."
                else:
                    if action.label != "Detención":
                        self.uncertain = action
                    self.notice = "Sin confirmación. Revisa el chat o las ejecuciones; no se reenvió nada."

    def select(self, direction: int) -> None:
        ids = [ch for ch, _, _ in channels(self.data)]
        self.channel = ids[(ids.index(self.channel) + direction) % len(ids)]
        self.offset = 0

    def key(self, key: str | int) -> bool:
        if key in (curses.KEY_F10, "\x03", "\x1b"):
            return False
        if key in ("\t", curses.KEY_BTAB):
            self.select(-1 if key == curses.KEY_BTAB else 1)
        elif key in (curses.KEY_PPAGE, curses.KEY_NPAGE):
            self.offset = max(0, self.offset + (8 if key == curses.KEY_PPAGE else -8))
        elif key == "\x15":
            if self.uncertain:
                self.uncertain = None
                self.notice = "Envía de nuevo solo si comprobaste que no se recibió."
            elif not self.pending:
                self.draft = ""
        elif key in (curses.KEY_F2, "\x04", "\n", "\r", curses.KEY_ENTER):
            if self.pending or self.connection != "Listo":
                return True
            if key in (curses.KEY_F2, "\x04"):
                action = cancel_action(self.data, self.channel)
                if action is None:
                    self.notice = "No hay una ejecución detenible en este canal."
                    return True
            else:
                if self.uncertain or not self.draft.strip() or self.data.get("config_required"):
                    return True
                try:
                    action = send_action(self.channel, self.draft.strip())
                except ValueError as exc:
                    self.notice = str(exc)
                    return True
            self.pending = action
            self.transport.actions.put((action, self.root))
        elif not self.pending and not self.uncertain and key in (curses.KEY_BACKSPACE, "\b", "\x7f"):
            self.draft = self.draft[:-1]
        elif not self.pending and not self.uncertain and isinstance(key, str) and key.isprintable():
            self.draft = (self.draft + key)[:12000]
        return True

    def draw(self, screen) -> None:
        height, width = screen.getmaxyx()
        screen.erase()

        def put(y: int, x: int, val: str, attr: int = 0, cap: int | None = None) -> None:
            n = min(width - x - 1, cap if cap is not None else width)
            if 0 <= y < height and n > 0:
                try:
                    screen.addnstr(y, x, plain(val).replace("\n", " "), n, attr)
                except curses.error:
                    pass

        if height < 9 or width < 38:
            put(0, 0, "Amplía la terminal · Ctrl+C para salir")
            screen.refresh()
            return

        rows = channels(self.data)
        name = next((name for ch, name, _ in rows if ch == self.channel), self.channel)
        panel = min(28, width // 3) if width >= 68 else 0
        text_x = panel + 2 if panel else 0
        body_w = width - text_x - 2
        total_queue = len(self.data.get("pending_queue") or [])
        header = f" AGENT TEAM / TERMINAL  ·  {basename(self.root or '')}  ·  {self.connection}"
        put(0, 0, header.ljust(width - 1), curses.A_REVERSE | curses.A_BOLD)
        put(1, text_x, f"{name}   |   Cola: {total_queue}", curses.A_BOLD)
        if panel:
            put(1, 0, " CANALES / AGENTES", curses.A_BOLD)
            for y in range(2, height - 4):
                put(y, panel, "│", curses.A_DIM)
            selected = next((i for i, row in enumerate(rows) if row[0] == self.channel), 0)
            start = max(0, selected - (height - 8))
            for y, (ch, label, status) in enumerate(rows[start:start + height - 6], 2):
                suffix = f" · {status}" if status else ""
                put(y, 0, ("› " if ch == self.channel else "  ") + label + suffix,
                    curses.A_REVERSE if ch == self.channel else 0, panel - 1)
        lines = []
        for m in messages(self.data, self.channel):
            sender = "Tú" if m.get("sender_role") == "user" else plain(m.get("sender") or m.get("sender_id") or name)
            queue_tag = (m.get("meta") or {}).get("queue_status")
            suffix = " [en cola]" if queue_tag == "queued" else ""
            content = plain(m.get("content"))[-16000:]
            lines.append((sender + suffix, curses.A_BOLD))
            for line in content.split("\n"):
                lines.extend((s, 0) for s in (textwrap.wrap(line, width=body_w) or [""]))
            lines.append(("", 0))
        visible = height - 6
        self.offset = min(self.offset, max(0, len(lines) - visible))
        end = len(lines) - self.offset
        tail = lines[max(0, end - visible):end]
        for y, (line, attr) in enumerate(tail, 2):
            put(y, text_x, line, attr)
        active = (self.data.get("execution_channels") or {}).get(self.channel) or {}
        run = self.data.get("run_progress") or {}
        progress = f" · {run.get('completed_tasks', 0)}/{run.get('total_tasks', 0)} tareas" if run and self.channel == "team" else ""
        current = ("Deteniendo…" if active.get("cancelling") else "En curso" if active.get("cancellable")
                   else "Falta configurar el equipo en la web." if self.data.get("config_required") else self.connection)
        notice = ("Enviando…" if self.pending else self.notice)
        put(height - 4, 0, f" {current}{progress}   {notice}", curses.A_DIM)
        shown = self.draft[-max(1, width - 5):]
        put(height - 3, 0, " ❯ " + shown, curses.A_BOLD)
        put(height - 2, 0, " Enter enviar · Tab canal · ^D/F2 detener · PgUp/PgDn historial")
        put(height - 1, 0, " /run tarea en equipo · Ctrl+U limpiar · Esc/F10 salir", curses.A_DIM)
        try:
            screen.move(height - 3, min(width - 2, 3 + sum(
                0 if unicodedata.combining(ch) else 2 if unicodedata.east_asian_width(ch) in "WF" else 1
                for ch in shown)))
        except curses.error:
            pass
        screen.refresh()

    def loop(self, screen) -> None:
        screen.timeout(160)
        while True:
            self.pull()
            self.draw(screen)
            try:
                key = screen.get_wch()
            except curses.error:
                continue
            if not self.key(key):
                return


def run_terminal(port: int, root: str | None = None, *, check: bool = False) -> int:
    import sys
    if not 1 <= port <= 65535:
        print("El puerto debe estar entre 1 y 65535.", file=sys.stderr)
        return 2
    if check:
        try:
            data = snapshot(port)
            if root is not None and data["repo_root"] != root:
                raise ValueError("El servidor tiene abierto otro proyecto.")
        except (OSError, ValueError, Rejected, http.client.HTTPException) as exc:
            print(f"No se pudo conectar con Agent Team: {plain(exc)}. Inícialo con agent-team ui --no-open.", file=sys.stderr)
            return 1
        print(f"Agent Team disponible en 127.0.0.1:{port} · {plain(data['repo_root'])} · {len(data['agents'])} agentes")
        return 0
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("Ejecuta agent-team tui desde una terminal interactiva.", file=sys.stderr)
        return 2
    transport = Transport(port)
    try:
        curses.wrapper(Terminal(transport, root).loop)
    except KeyboardInterrupt:
        pass
    except curses.error as exc:
        print(f"No se pudo abrir la terminal: {plain(exc)}", file=sys.stderr)
        return 1
    finally:
        transport.closed.set()
    return 0
