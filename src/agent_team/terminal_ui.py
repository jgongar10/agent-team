"""Interactive terminal client for the local Agent Team server."""
from __future__ import annotations

import curses
import http.client
import json
import queue
import textwrap
import threading
import sys
import uuid
from dataclasses import dataclass
from os.path import basename
from urllib.parse import quote

from agent_team.terminal_interaction import Draft, PASTE_START, Paste, clean_text, events, fit

MAX_BODY = 24 * 1024 * 1024
STATUS = {"thinking": "pensando", "working": "trabajando", "running_tool": "herramienta",
          "running": "en curso", "reviewing": "revisando", "verifying": "verificando",
          "done": "terminado", "failed": "falló", "cancelled": "cancelado", "idle": "listo"}


class Rejected(Exception):
    """The local server explicitly rejected an action."""


def plain(value: object) -> str:
    """Never allow remote messages to write terminal escape or bidi controls."""
    return clean_text(value)


def api(port: int, path: str, body: dict | None = None, *, method: str | None = None) -> dict:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        method = method or ("POST" if body is not None else "GET")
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
    method: str = "POST"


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
        threading.Thread(target=self.stream, daemon=True).start()

    def stream(self) -> None:
        while not self.closed.is_set():
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
            root = ""
            try:
                root = snapshot(self.port)["repo_root"]
                conn.request("GET", "/api/events", headers={"Accept": "text/event-stream"})
                with conn.getresponse() as res:
                    if res.status != 200 or not res.headers.get("Content-Type", "").startswith("text/event-stream"):
                        raise OSError("Flujo no disponible")
                    self.events.put(("stream_reset", root))
                    for kind, body in events(res):
                        if self.closed.is_set() or kind == "project_changed":
                            break
                        self.events.put(("stream", root, kind, body))
            except (OSError, ValueError, Rejected, http.client.HTTPException):
                pass
            finally:
                conn.close()
                if root:
                    self.events.put(("stream_reset", root))
            self.closed.wait(1.0)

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
                result = api(self.port, action.path, action.body if action.method == "POST" else None,
                             method=action.method)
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
        self.drafts: dict[str, Draft] = {}
        self.live: dict[tuple[str, str], str] = {}
        self.fresh: dict[str, dict] = {}
        self.activity: dict[str, str] = {}
        self.view = "chat"
        self.row = 0
        self.confirm: Action | None = None
        self.filter = ""
        self.saved_diff = ""
        self.paste: Paste | None = None
        self.escape: str | None = None
        self.palette: dict[str, int] = {}
        self.hit_rows: dict[int, str] = {}
        self.side_width = 0
        self.chat_cache: tuple[object, list[tuple[str, int]]] | None = None
        self.chat_epoch = 0
        self.offset = 0
        self.notice = ""
        self.pending: Action | None = None
        self.uncertain: Action | None = None

    @property
    def draft(self) -> str:
        return self.editor.text

    @draft.setter
    def draft(self, value: str) -> None:
        self.drafts[self.channel] = Draft(value, len(value))

    @property
    def editor(self) -> Draft:
        return self.drafts.setdefault(self.channel, Draft())

    def chat(self) -> list[dict]:
        history = messages(self.data, self.channel)
        known = {m.get("id") for m in history}
        return history + [m for m in self.fresh.values() if m.get("channel") == self.channel and m.get("id") not in known]

    def stream_event(self, kind: str, payload: dict) -> None:
        self.chat_epoch += 1
        channel, agent = payload.get("channel", "team"), payload.get("agent_id", "")
        if kind == "agent_text" and isinstance(channel, str) and isinstance(agent, str):
            key = (channel, agent)
            self.live[key] = (self.live.get(key, "") + plain(payload.get("delta")))[-16_000:]
        elif kind == "chat_message":
            self.live.pop((channel, payload.get("sender_id")), None)
            if isinstance(payload.get("id"), str):
                self.fresh[payload["id"]] = payload
                if len(self.fresh) > 250:
                    del self.fresh[next(iter(self.fresh))]
        elif kind == "agent_activity":
            agent = payload.get("agent_id") or payload.get("agent")
            if isinstance(agent, str) and agent:
                if payload.get("state") in ("thinking", "working"):
                    self.activity[agent] = plain(payload.get("detail") or payload["state"])
                elif payload.get("state") in ("done", "error"):
                    self.activity.pop(agent, None)

    def accepted_text(self, action: Action) -> None:
        if action.label in ("Mensaje", "Ejecución"):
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
                if self.fresh:
                    fresh_channels = {m.get("channel", "team") for m in self.fresh.values()}
                    for ch in fresh_channels:
                        if isinstance(ch, str):
                            for m in messages(data, ch):
                                self.fresh.pop(m.get("id"), None)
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
                self.live.clear()
                self.activity.clear()
                self.chat_epoch += 1
            elif kind in ("stream", "stream_reset"):
                if not self.root or self.root != args[0] or self.connection.startswith("Proyecto"):
                    continue
                if kind == "stream_reset":
                    self.live.clear()
                    self.activity.clear()
                    self.chat_epoch += 1
                else:
                    self.stream_event(args[1], args[2])
            else:
                action = args[0]
                self.pending = None
                if kind == "accepted":
                    self.accepted_text(action)
                    result = args[1]
                    if action.label == "Detención":
                        self.notice = "Detención solicitada." if result.get("cancelled") else "No había una ejecución activa."
                    elif action.label == "Diff":
                        self.saved_diff = plain(result.get("diff")) or "No hay cambios para mostrar."
                        self.view, self.row = "diff", 0
                        self.notice = ""
                    elif action.label == "Quitar de cola":
                        self.notice = "Mensaje retirado de la cola."
                    elif action.label == "Reintento":
                        self.notice = "Reintento solicitado, sin fusionar ni publicar."
                    else:
                        self.notice = "Mensaje en cola." if result.get("queued") else action.label + " enviada." if action.label == "Ejecución" else "Mensaje enviado."
                elif kind == "rejected":
                    self.notice = plain(args[1]).replace("\n", " ") or "No se pudo enviar."
                else:
                    if action.label in ("Mensaje", "Ejecución"):
                        self.uncertain = action
                    self.notice = "Sin confirmación. Revisa el chat o las ejecuciones; no se reenvió nada."

    def select(self, direction: int) -> None:
        ids = [ch for ch, _, _ in channels(self.data)]
        self.channel = ids[(ids.index(self.channel) + direction) % len(ids)]
        self.offset = 0

    def panels(self) -> list[str]:
        if self.view == "queue":
            labels = {key: label for key, label, _ in channels(self.data)}
            return [f"{i+1:>2}. {labels.get(item.get('channel'), item.get('channel', ''))} · "
                    f"{plain(item.get('preview') or item.get('content'))}"
                    for i, item in enumerate(self.data.get("pending_queue") or [])]
        if self.view == "runs":
            lines = []
            for run in self.data.get("runs") or []:
                state = run.get("status", "")
                lines.append(f"{STATUS.get(state, state)} · {run.get('run_id', '')} · {plain(run.get('goal'))}")
            return lines
        if self.view == "diff":
            return self.saved_diff.splitlines()
        return [
            "Enter envía. Ctrl+O añade una línea sin enviar.",
            "Flechas, Inicio, Fin, Supr: edita el borrador. Pega texto multilínea sin enviarlo.",
            "Tab / Mayús+Tab cambia de canal. También puedes pulsar un canal con el ratón.",
            "F2 detiene el canal actual y conserva la cola.",
            "F3 ejecuciones · F4 cola · F5 diff · F6 reintentar un fallo (en Ejecuciones).",
            "En Cola: ↑/↓ elige un mensaje y Supr pide confirmación para retirarlo.",
            "En Ejecuciones: F5 muestra el diff de la fila seleccionada.",
            "Escribe /find texto para filtrar este chat; /find sin texto limpia el filtro.",
            "En el equipo: /run descripción lanza una tarea sin fusionar ni publicar.",
            "F1 ayuda · Esc vuelve al chat · F10 o Ctrl+C cierran la terminal.",
        ]

    def toggle_view(self, view: str) -> None:
        self.view = "chat" if self.view == view else view
        self.row = 0
        self.confirm = None

    def request(self, action: Action) -> None:
        if self.pending or self.connection != "Listo":
            self.notice = "Espera a que la conexión esté lista."
            return
        self.pending = action
        self.transport.actions.put((action, self.root))

    def action_panel(self, key: str | int) -> bool:
        if key == "\x1b":
            self.toggle_view(self.view)
        elif key in (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_PPAGE, curses.KEY_NPAGE):
            movement = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, curses.KEY_PPAGE: -10, curses.KEY_NPAGE: 10}[key]
            self.row = max(0, min(len(self.panels()) - 1, self.row + movement))
        elif self.view == "queue" and key in (curses.KEY_DC, curses.KEY_BACKSPACE, "\x7f"):
            items = self.data.get("pending_queue") or []
            if self.row < len(items):
                item = items[self.row]
                self.confirm = Action("Quitar de cola", "/api/queue/" + quote(item["id"], safe=""),
                                      {}, item["channel"], method="DELETE")
        elif self.view == "runs" and key in (curses.KEY_F5, curses.KEY_F6):
            runs = self.data.get("runs") or []
            if self.row >= len(runs):
                return True
            run = runs[self.row]
            path = "/api/runs/" + quote(run["run_id"], safe="")
            if key == curses.KEY_F5:
                self.request(Action("Diff", path + "/diff", {}, "team", method="GET"))
            elif run.get("status") == "failed" and not self.data.get("run_in_progress"):
                self.confirm = Action("Reintento", path + "/resume",
                                      {"require_failed": True, "auto_merge": False, "auto_push": False}, "team")
            else:
                self.notice = "Solo puedes reintentar una ejecución fallida si no hay otra activa."
        return True

    def key(self, key: str | int) -> bool:
        if key in (curses.KEY_F10, "\x03"):
            return False
        if self.confirm:
            action, self.confirm = self.confirm, None
            if key in ("s", "S", "y", "Y"):
                self.request(action)
            else:
                self.notice = "No se hizo ningún cambio."
            return True
        if key in (curses.KEY_F1, curses.KEY_F3, curses.KEY_F4):
            self.toggle_view({curses.KEY_F1: "help", curses.KEY_F3: "runs", curses.KEY_F4: "queue"}[key])
            return True
        if key == curses.KEY_MOUSE:
            try:
                _, x, y, _, event = curses.getmouse()
            except curses.error:
                return True
            if event & curses.BUTTON1_CLICKED and x < self.side_width and y in self.hit_rows:
                self.channel = self.hit_rows[y]
                self.offset = 0
            elif event & getattr(curses, "BUTTON4_PRESSED", 0):
                return self.key(curses.KEY_PPAGE)
            elif event & getattr(curses, "BUTTON5_PRESSED", 0):
                return self.key(curses.KEY_NPAGE)
            return True
        if self.view != "chat":
            return self.action_panel(key)
        if key == "\x1b":
            return False
        if key == curses.KEY_F5:
            run = self.data.get("active_run_id")
            if self.channel != "team":
                path = "/api/agents/" + quote(self.channel.removeprefix("agent:"), safe="") + "/diff"
            elif run:
                path = "/api/runs/" + quote(run, safe="") + "/diff"
            else:
                self.notice = "No hay ejecución para mostrar un diff."
                return True
            self.request(Action("Diff", path, {}, self.channel, method="GET"))
        elif key in ("\t", curses.KEY_BTAB):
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
            if key in (curses.KEY_F2, "\x04"):
                action = cancel_action(self.data, self.channel)
                if action is None:
                    self.notice = "No hay una ejecución detenible en este canal."
                    return True
            else:
                content = self.draft.strip()
                if self.pending or self.uncertain or not content:
                    return True
                if content == "/find" or content.startswith("/find "):
                    self.filter = content[5:].strip()
                    self.draft = ""
                    self.offset = 0
                    return True
                if self.data.get("config_required"):
                    return True
                try:
                    action = send_action(self.channel, content)
                except ValueError as exc:
                    self.notice = str(exc)
                    return True
            self.request(action)
        elif not self.pending and not self.uncertain:
            if key in (curses.KEY_BACKSPACE, "\b", "\x7f"):
                self.editor.backspace()
            elif key == curses.KEY_DC:
                self.editor.delete()
            elif key in (curses.KEY_LEFT, curses.KEY_RIGHT):
                self.editor.move(-1 if key == curses.KEY_LEFT else 1)
            elif key in (curses.KEY_UP, curses.KEY_DOWN):
                self.editor.vertical(-1 if key == curses.KEY_UP else 1)
            elif key in (curses.KEY_HOME, curses.KEY_END):
                self.editor.line_edge(key == curses.KEY_END)
            elif key == "\x0f":
                self.editor.insert("\n")
            elif isinstance(key, str) and key.isprintable():
                self.editor.insert(key)
        return True

    def draw(self, screen) -> None:
        height, width = screen.getmaxyx()
        screen.erase()
        color = self.palette.get
        def put(y: int, x: int, val: str, attr: int = 0, cap: int | None = None) -> None:
            n = min(width-x-1, cap if cap is not None else width)
            if 0 <= y < height and n > 0:
                try:
                    screen.addstr(y, x, fit(plain(val).replace("\n", " "), n), attr)
                except curses.error:
                    pass

        if height < 12 or width < 38:
            put(0, 0, "Amplía la terminal · Ctrl+C para salir")
            screen.refresh()
            return

        rows = channels(self.data)
        name = next((name for ch, name, _ in rows if ch == self.channel), self.channel)
        panel = min(32, width // 3) if width >= 76 else 0
        self.side_width = panel
        self.hit_rows.clear()
        text_x = panel + 3 if panel else 2
        content_width = width - text_x - 2
        draft_height = 3 if height >= 19 else 2
        draft_top = height - draft_height - 2
        body_bottom = draft_top - 2
        active = (self.data.get("execution_channels") or {}).get(self.channel) or {}
        prog = self.data.get("run_progress") or {}
        total_queue = len(self.data.get("pending_queue") or [])
        accent, muted = color("accent", 0), color("muted", 0) | curses.A_DIM
        selected = color("selected", curses.A_REVERSE) | curses.A_BOLD
        title = f"  AGENT TEAM   /   {basename(self.root or '')}   ·   {self.connection}"
        put(0, 0, fit(title,width-1).ljust(width-1), curses.A_REVERSE | curses.A_BOLD)
        if panel:
            put(2, 1, "CANALES Y AGENTES", accent | curses.A_BOLD)
            for y in range(2, draft_top - 1):
                put(y, panel, "│", muted)
            selected_id = next((i for i, row in enumerate(rows) if row[0] == self.channel), 0)
            count = max(1, body_bottom - 4)
            start = max(0, selected_id - count + 1)
            for y, (ch, label, status) in enumerate(rows[start:start+count], 4):
                busy = bool((self.data.get("execution_channels") or {}).get(ch))
                name_width = panel - 7
                prefix = "› " if ch == self.channel else ("● " if busy else "  ")
                line = prefix + fit(label, name_width)
                detail = self.activity.get(ch.removeprefix("agent:"), status)
                if detail and len(line) < panel - 6:
                    line += " · " + detail
                put(y, 1, line, selected if ch == self.channel else accent if busy else 0, panel - 2)
                if self.view == "chat":
                    self.hit_rows[y] = ch
        frame = {"chat": name, "queue": "Cola de espera", "runs": "Ejecuciones", "diff": "Diff", "help": "Atajos"}
        progress = f" · {prog.get('completed_tasks', 0)}/{prog.get('total_tasks', 0)} tareas" if prog and self.channel == "team" else ""
        filter_text = f" · buscando: {self.filter}" if self.filter and self.view == "chat" else ""
        put(2, text_x, f"{frame[self.view]}   /   {total_queue} en cola{progress}{filter_text}", accent | curses.A_BOLD)
        put(3, text_x, "─" * content_width, muted)
        visible = max(1, body_bottom - 4)
        if self.view == "chat":
            key = (id(self.data), self.chat_epoch, self.channel, self.filter, content_width)
            if self.chat_cache is not None and self.chat_cache[0] == key:
                lines = self.chat_cache[1]
            else:
                lines: list[tuple[str,int]] = []
                for m in self.chat():
                    sender = "Tú" if m.get("sender_role") == "user" else plain(m.get("sender") or m.get("sender_id") or name)
                    suffix = " · en cola" if (m.get("meta") or {}).get("queue_status") == "queued" else ""
                    content = plain(m.get("content"))[-16000:]
                    if self.filter and self.filter.casefold() not in (sender + " " + content).casefold():
                        continue
                    lines.append((sender + suffix, (color("user",0) if sender == "Tú" else accent) | curses.A_BOLD))
                    for line in content.split("\n"):
                        lines.extend((s, 0) for s in (textwrap.wrap(line, width=content_width) or [""]))
                    lines.append(("", 0))
                if not self.filter:
                    for (ch, who), partial in self.live.items():
                        if ch == self.channel and partial:
                            stream_name = next((label for aid, label, _ in rows if aid == f"agent:{who}"), who)
                            lines.append((f"{stream_name} · escribiendo…", accent | curses.A_BOLD))
                            for paragraph in partial.split("\n"):
                                lines.extend((part,0) for part in textwrap.wrap(paragraph, width=content_width) or [""])
                if not lines:
                    lines = [("Sin resultados." if self.filter else "Todavía no hay mensajes. Escribe abajo para empezar.", muted)]
                self.chat_cache = (key, lines)
            self.offset = min(self.offset, max(0,len(lines)-visible))
            end = len(lines)-self.offset
            for y, (line, attr) in enumerate(lines[max(0,end-visible):end],4):
                put(y, text_x, line, attr)
        else:
            lines = self.panels()
            self.row = min(self.row,max(0,len(lines)-1))
            start = max(0,self.row-visible+1)
            for i, line in enumerate(lines[start:start+visible] or ["No hay elementos."],start):
                tone = color("ok",0) if line.startswith("+") else color("warn",0) if line.startswith("-") else 0
                put(4+i-start,text_x,line,selected if i == self.row and self.view in ("runs","queue") else tone)
        current = ("Deteniendo…" if active.get("cancelling") else "En curso" if active.get("cancellable") else
                   "Configura el equipo en la web." if self.data.get("config_required") else self.connection)
        notice = ("Consultando…" if self.pending else self.notice)
        if self.confirm:
            notice = self.confirm.label + " · ¿Confirmar? S / N"
        if self.paste is not None:
            notice = "Pegando texto sin enviar…"
        put(draft_top - 2, 1, f"{current}   {notice}", color("warn",0) if self.confirm else accent)
        put(draft_top - 1, 0, "─" * (width-1), muted)
        draft, cy, cx = self.editor.visible(width - 6, draft_height)
        for y, line in enumerate(draft):
            put(draft_top + y, 1, ("❯ " if y == 0 else "  ") + line, accent if y == 0 else 0)
        if self.view == "queue":
            footer = " ↑↓ elegir · Supr retirar · Esc volver"
        elif self.view == "runs":
            footer = " ↑↓ elegir · F5 diff · F6 reintentar fallo · Esc volver"
        elif self.view in ("diff","help"):
            footer = " ↑↓ / RePág AvPág: recorrer · Esc volver"
        else:
            footer = " Enter enviar · Ctrl+O nueva línea · Tab canal · F2 detener"
        put(height-2,0,footer.ljust(width-1),curses.A_REVERSE)
        put(height-1,0," F1 ayuda   F3 ejecuciones   F4 cola   F5 diff   F10 salir",muted)
        if self.view == "chat":
            try:
                screen.move(draft_top+cy,min(width-2,3+cx))
            except curses.error:
                pass
        screen.refresh()

    def loop(self, screen) -> None:
        screen.timeout(160)
        curses.set_escdelay(30)
        try:
            curses.mousemask(curses.ALL_MOUSE_EVENTS)
            if curses.has_colors():
                curses.use_default_colors()
                for i, (name, fg) in enumerate([
                    ("accent", curses.COLOR_CYAN), ("user", curses.COLOR_GREEN), ("ok", curses.COLOR_GREEN),
                    ("warn", curses.COLOR_YELLOW), ("muted", curses.COLOR_WHITE),
                ],1):
                    curses.init_pair(i,fg,-1)
                    self.palette[name] = curses.color_pair(i)
                self.palette["selected"] = self.palette["accent"] | curses.A_REVERSE
        except curses.error:
            pass
        sys.stdout.write("\x1b[?2004h")
        sys.stdout.flush()
        try:
            while True:
                self.pull()
                self.draw(screen)
                try:
                    key = screen.get_wch()
                except curses.error:
                    if self.escape is not None:
                        bare = not self.escape
                        self.escape = None
                        if bare and not self.key("\x1b"):
                            return
                    continue
                if self.paste is not None:
                    text = self.paste.feed(key)
                    if text is not None:
                        self.paste = None
                        if self.view == "chat" and not self.pending and not self.uncertain:
                            self.editor.insert(text)
                    continue
                if self.escape is not None:
                    if isinstance(key, str):
                        self.escape += key
                        if self.escape == PASTE_START:
                            self.paste = Paste()
                            self.escape = None
                        elif self.escape in ("\r", "\n"):
                            if self.view == "chat" and not self.pending and not self.uncertain:
                                self.editor.insert("\n")
                            self.escape = None
                        elif not PASTE_START.startswith(self.escape):
                            self.escape = None
                    else:
                        self.escape = None
                    continue
                if key == "\x1b":
                    self.escape = ""
                    continue
                if not self.key(key):
                    return
        finally:
            sys.stdout.write("\x1b[?2004l")
            sys.stdout.flush()


def run_terminal(port: int, root: str | None = None, *, check: bool = False) -> int:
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
