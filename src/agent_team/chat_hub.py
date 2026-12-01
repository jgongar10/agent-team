"""Live team chat (#equipo), 1-on-1 agent sessions, mention routing, and workspace state."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from agent_team import git_ops
from agent_team.adapters import AgentRequest, create_adapter
from agent_team.config import build_mock_config
from agent_team.events import EventBus
from agent_team.models import AgentSpec, RunState, TaskSpec, TeamConfig, utc_now_iso
from agent_team.prompts import (
    OutputParseError,
    collect_repo_snapshot,
    extract_json_object,
    load_role_prompt,
    parse_task_plan,
)
from agent_team.scheduler import DAGError, validate_dag
from agent_team.state import RunStore

MENTION_RE = re.compile(r"@([a-zA-Z0-9._-]+)")
BROADCAST_TOKENS = {"todos", "all", "equipo", "team"}


@dataclass
class LiveAgent:
    """Live runtime state, session metadata, reasoning log, and 1-on-1 chat for one agent."""

    agent_id: str
    label: str
    role: str
    spec_name: str
    adapter: str
    preset: str
    model: str
    status: str = "idle"  # idle|thinking|working|running_tool|verifying|reviewing|completed|failed
    status_detail: str = "Listo"
    branch: str = ""
    worktree: str = ""
    session_id: str = ""
    context_brief: str = ""
    scope_files: list[str] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    reasoning_log: list[dict[str, Any]] = field(default_factory=list)
    tool_log: list[dict[str, Any]] = field(default_factory=list)
    direct_messages: list[dict[str, Any]] = field(default_factory=list)
    http_history: list[dict[str, str]] = field(default_factory=list)

    def to_public_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("http_history", None)
        return data


def parse_team_mentions(
    content: str,
    agents: dict[str, LiveAgent],
    lead_id: str,
) -> tuple[str, list[str]]:
    """Resolve `#equipo` routing: @todos -> broadcast, @agent -> direct targets, none -> lead."""
    raw_mentions = [m.lower() for m in MENTION_RE.findall(content)]
    if any(tok in BROADCAST_TOKENS for tok in raw_mentions):
        return "broadcast", list(agents.keys())

    matched: list[str] = []
    for tok in raw_mentions:
        for aid, ag in agents.items():
            candidates = {
                aid.lower(),
                ag.role.lower(),
                ag.spec_name.lower(),
                aid.removeprefix("task:").lower(),
            }
            if tok in candidates and aid not in matched:
                matched.append(aid)

    if matched:
        return "mention", matched

    if lead_id in agents:
        return "lead", [lead_id]
    first = next(iter(agents), "")
    return "lead", ([first] if first else [])


class ChatHub:
    """Coordinates live agent statuses, 1-on-1 chats, `#equipo` chat, and orchestrated runs."""

    def __init__(
        self,
        *,
        repo_root: Path,
        config: TeamConfig,
        dry_run: bool = False,
    ) -> None:
        self.repo_root = git_ops.resolve_repo_root(repo_root)
        self.config = build_mock_config(preset=config.preset) if dry_run else config
        self.dry_run = dry_run
        self.store = RunStore(self.repo_root / self.config.runs_root)
        self._lock = threading.RLock()
        self._git_op_lock = threading.Lock()
        self._agent_locks: dict[str, threading.Lock] = {}
        self._pool = ThreadPoolExecutor(max_workers=max(4, self.config.max_parallel + 2))
        self.bus = EventBus(log_path=self.repo_root / ".agent-team" / "ui-events.jsonl")
        git_ops.ensure_local_git_excludes(
            self.repo_root,
            (
                f"{self.config.runs_root.rstrip('/')}/",
                f"{self.config.worktree_root.rstrip('/')}/",
                ".agent-team/ui-events.jsonl",
                ".agent-team/workspace-chat.json",
            ),
        )

        self.agents: dict[str, LiveAgent] = {}
        self.team_messages: list[dict[str, Any]] = []
        self.active_run_id: str = ""
        self.active_run: RunState | None = None
        self._run_in_progress = False

        self._init_base_roster()
        self._load_persisted_chat()

    def _chat_state_path(self) -> Path:
        return self.repo_root / ".agent-team" / "workspace-chat.json"

    def _lock_for_agent(self, agent_id: str) -> threading.Lock:
        with self._lock:
            if agent_id not in self._agent_locks:
                self._agent_locks[agent_id] = threading.Lock()
            return self._agent_locks[agent_id]

    def _init_base_roster(self) -> None:
        branch = git_ops.run_git(
            self.repo_root, ["rev-parse", "--abbrev-ref", "HEAD"], check=False
        ).stdout.strip() or "HEAD"

        primary_roles = ("lead", "worker", "reviewer", "escalator")
        seen_escalator_same = False
        for role in primary_roles:
            spec_name = self.config.roles.get(role)
            if not spec_name or spec_name not in self.config.agents:
                continue
            if role == "escalator" and spec_name == self.config.roles.get("lead"):
                seen_escalator_same = True
                continue
            spec = self.config.agents[spec_name]
            label_map = {
                "lead": "Líder" + (" / Escalador" if seen_escalator_same else ""),
                "worker": "Trabajador",
                "reviewer": "Revisor",
                "escalator": "Escalador",
            }
            self.agents[role] = LiveAgent(
                agent_id=role,
                label=label_map.get(role, role),
                role=role,
                spec_name=spec_name,
                adapter=spec.adapter,
                preset=spec.preset or spec.adapter,
                model=spec.model or "(default CLI)",
                branch=branch,
                worktree=str(self.repo_root),
            )

        if "lead" in self.agents and self.config.roles.get("escalator") == self.config.roles.get("lead"):
            self.agents["lead"].label = "Líder / Escalador"

        if not self.agents and self.config.agents:
            first_name, spec = next(iter(self.config.agents.items()))
            self.agents[first_name] = LiveAgent(
                agent_id=first_name,
                label=first_name,
                role="lead",
                spec_name=first_name,
                adapter=spec.adapter,
                preset=spec.preset or spec.adapter,
                model=spec.model or "(default CLI)",
                branch=branch,
                worktree=str(self.repo_root),
            )

    def _save_persisted_chat(self) -> None:
        with self._lock:
            path = self._chat_state_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "active_run_id": self.active_run_id,
                "team_messages": self.team_messages[-300:],
                "agents": {
                    aid: {
                        "session_id": ag.session_id,
                        "direct_messages": ag.direct_messages[-200:],
                        "reasoning_log": ag.reasoning_log[-80:],
                        "tool_log": ag.tool_log[-100:],
                        "usage": ag.usage,
                        "context_brief": ag.context_brief,
                        "scope_files": ag.scope_files,
                    }
                    for aid, ag in self.agents.items()
                },
            }
            tmp = path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, path)

    def _load_persisted_chat(self) -> None:
        path = self._chat_state_path()
        if not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        self.team_messages = list(data.get("team_messages", []))
        saved_agents = data.get("agents", {})
        for aid, saved in saved_agents.items():
            if aid in self.agents and isinstance(saved, dict):
                ag = self.agents[aid]
                ag.session_id = str(saved.get("session_id", ""))
                ag.direct_messages = list(saved.get("direct_messages", []))
                ag.reasoning_log = list(saved.get("reasoning_log", []))
                ag.tool_log = list(saved.get("tool_log", []))
                ag.usage = dict(saved.get("usage", {}))
                ag.context_brief = str(saved.get("context_brief", ""))
                ag.scope_files = list(saved.get("scope_files", []))

        saved_run_id = str(data.get("active_run_id", "")).strip()
        if saved_run_id:
            try:
                self.select_run(saved_run_id)
            except FileNotFoundError:
                pass

    def _resolve_spec(self, agent: LiveAgent) -> AgentSpec:
        if agent.spec_name in self.config.agents:
            return self.config.agents[agent.spec_name]
        if agent.role in self.config.roles:
            return self.config.agent_for_role(agent.role)
        return next(iter(self.config.agents.values()))

    def register_or_update_agent(
        self,
        agent_id: str,
        *,
        label: str | None = None,
        role: str = "task",
        spec_name: str | None = None,
        branch: str = "",
        worktree: str = "",
        context_brief: str = "",
        scope_files: list[str] | None = None,
        status: str | None = None,
        status_detail: str | None = None,
    ) -> LiveAgent:
        with self._lock:
            existing = self.agents.get(agent_id)
            if existing is None:
                sname = spec_name or self.config.roles.get("worker") or next(iter(self.config.agents))
                spec = self.config.agents.get(sname) or next(iter(self.config.agents.values()))
                existing = LiveAgent(
                    agent_id=agent_id,
                    label=label or agent_id,
                    role=role,
                    spec_name=spec.name,
                    adapter=spec.adapter,
                    preset=spec.preset or spec.adapter,
                    model=spec.model or "(default CLI)",
                    branch=branch,
                    worktree=worktree or str(self.repo_root),
                    context_brief=context_brief,
                    scope_files=list(scope_files or []),
                    status=status or "idle",
                    status_detail=status_detail or "Listo",
                )
                self.agents[agent_id] = existing
            else:
                if label:
                    existing.label = label
                if spec_name and spec_name in self.config.agents:
                    spec = self.config.agents[spec_name]
                    existing.spec_name = spec.name
                    existing.adapter = spec.adapter
                    existing.preset = spec.preset or spec.adapter
                    existing.model = spec.model or "(default CLI)"
                if branch:
                    existing.branch = branch
                if worktree:
                    existing.worktree = worktree
                if context_brief:
                    existing.context_brief = context_brief
                if scope_files is not None:
                    existing.scope_files = list(scope_files)
                if status is not None:
                    existing.status = status
                if status_detail is not None:
                    existing.status_detail = status_detail

            self.bus.emit("agent_registered", existing.to_public_dict())
            return existing

    def set_agent_status(self, agent_id: str, status: str, detail: str = "") -> None:
        with self._lock:
            ag = self.agents.get(agent_id)
            if ag is None:
                return
            ag.status = status
            if detail:
                ag.status_detail = detail
            self.bus.emit(
                "agent_status",
                {
                    "agent_id": agent_id,
                    "status": ag.status,
                    "status_detail": ag.status_detail,
                    "usage": ag.usage,
                },
            )

    def _append_message(
        self,
        *,
        channel: str,
        sender_id: str,
        sender_label: str,
        sender_role: str,
        content: str,
        reasoning: str = "",
        tools: list[dict[str, Any]] | None = None,
        usage: dict[str, Any] | None = None,
        mentions: list[str] | None = None,
    ) -> dict[str, Any]:
        msg = {
            "id": uuid.uuid4().hex[:12],
            "channel": channel,
            "sender_id": sender_id,
            "sender_label": sender_label,
            "sender_role": sender_role,
            "content": content,
            "reasoning": reasoning,
            "tools": list(tools or []),
            "usage": dict(usage or {}),
            "mentions": list(mentions or []),
            "timestamp": utc_now_iso(),
        }
        with self._lock:
            if channel == "team":
                self.team_messages.append(msg)
            elif channel.startswith("agent:"):
                aid = channel.split(":", 1)[1]
                if aid in self.agents:
                    self.agents[aid].direct_messages.append(msg)
        self.bus.emit("chat_message", msg)
        self._save_persisted_chat()
        return msg

    def _build_team_prompt(self, agent: LiveAgent, user_content: str, *, mode: str) -> str:
        roster_lines = [
            f"- @{aid} ({ag.label}, rol={ag.role}, estado={ag.status}, modelo={ag.model})"
            for aid, ag in self.agents.items()
        ]
        recent = self.team_messages[-12:]
        transcript = "\n".join(
            f"[{m['sender_label']} (@{m['sender_id']})]: {m['content']}" for m in recent
        )
        workdir = Path(agent.worktree) if agent.worktree else self.repo_root
        snapshot = collect_repo_snapshot(workdir, scope_files=agent.scope_files[:6], max_total_bytes=10_000)

        role_instruction = (
            "Eres el líder coordinador del equipo en el canal grupal #equipo. "
            "Responde al usuario de forma clara y práctica. Si consideras que un compañero concreto debe "
            "actuar o opinar, menciónalo explícitamente con @<id> (por ejemplo @worker) al final de tu respuesta."
            if (mode == "lead" and agent.role == "lead")
            else f"Eres @{agent.agent_id} ({agent.label}, rol={agent.role}) respondiendo en el canal grupal #equipo."
        )

        return (
            f"{role_instruction}\n\n"
            f"# Equipo activo en {self.repo_root.name}\n"
            + "\n".join(roster_lines)
            + f"\n\n# Historial reciente de #equipo\n{transcript}\n\n"
            f"# Mensaje actual a responder\n{user_content}\n\n"
            f"{snapshot}\n"
        )

    def _build_team_router_prompt(self, agent: LiveAgent, user_content: str) -> str:
        """Build a smart coordinator prompt deciding between chat reply vs parallel worktree DAG."""
        lead_rules = load_role_prompt("lead", self.repo_root, self.config.roles_dir)
        roster_lines = [
            f"- @{aid} ({ag.label}, rol={ag.role}, estado={ag.status}, modelo={ag.model})"
            for aid, ag in self.agents.items()
        ]
        recent = self.team_messages[-12:]
        transcript = "\n".join(
            f"[{m['sender_label']} (@{m['sender_id']})]: {m['content']}" for m in recent
        )
        snapshot = collect_repo_snapshot(self.repo_root, max_total_bytes=12_000)

        return (
            f"{lead_rules}\n\n"
            "# Modo Coordinador Automático en #equipo\n"
            "El usuario escribe en el canal principal `#equipo`. Decide automáticamente:\n"
            "- Usa `\"mode\": \"chat\"` SOLO si el usuario saluda, hace una pregunta informativa, "
            "pide una explicación o conversa sin pedir cambios en archivos del proyecto.\n"
            "- Usa `\"mode\": \"execute\"` SIEMPRE que el usuario pida crear, modificar, arreglar, "
            "mejorar, eliminar, refactorizar o implementar algo en el repositorio. "
            "En ese caso descompón el trabajo en tareas independientes para ejecutarlas "
            "automáticamente en paralelo con `git worktree` aislados.\n\n"
            f"# Equipo activo en {self.repo_root.name}\n"
            + "\n".join(roster_lines)
            + f"\n\n# Historial reciente de #equipo\n{transcript}\n\n"
            f"# Mensaje actual del usuario\n{user_content}\n\n"
            f"{snapshot}\n\n"
            "# Formato de salida obligatorio (devuelve SOLO un objeto JSON válido)\n"
            "Si es solo conversación/pregunta:\n"
            "```json\n"
            "{\n"
            '  "mode": "chat",\n'
            '  "reply": "Tu respuesta clara y directa en español (puedes mencionar @agente si procede)"\n'
            "}\n"
            "```\n"
            "Si requiere cambios de código en el repositorio:\n"
            "```json\n"
            "{\n"
            '  "mode": "execute",\n'
            '  "reply": "Resumen breve en español de cómo el equipo va a implementar esto en worktrees",\n'
            '  "plan_summary": "Short architectural summary",\n'
            '  "tasks": [\n'
            "    {\n"
            '      "id": "slug-task-id",\n'
            '      "title": "Short imperative task title",\n'
            '      "description": "Concrete self-contained implementation instructions",\n'
            '      "depends_on": [],\n'
            '      "scope_files": ["path/to/file"],\n'
            '      "acceptance_criteria": ["Observable requirement"],\n'
            '      "verify_cmds": []\n'
            "    }\n"
            "  ]\n"
            "}\n"
            "```\n"
        )

    def _build_direct_prompt(self, agent: LiveAgent, user_content: str) -> str:
        workdir = Path(agent.worktree) if agent.worktree else self.repo_root
        parts = [
            f"Eres el agente @{agent.agent_id} ({agent.label}, rol={agent.role}) trabajando en `{workdir}` (rama `{agent.branch or 'HEAD'}`).",
        ]
        if agent.context_brief:
            parts.append(f"# Contexto / tarea asignada\n{agent.context_brief[:4000]}")
        if not agent.session_id and len(agent.direct_messages) > 1:
            recent = agent.direct_messages[-10:]
            history_txt = "\n".join(f"[{m['sender_label']}]: {m['content']}" for m in recent)
            parts.append(f"# Conversación previa 1-a-1\n{history_txt}")
        parts.append(f"# Mensaje del usuario\n{user_content}")
        return "\n\n".join(parts) + "\n"

    def _invoke_agent_turn(
        self,
        agent_id: str,
        *,
        channel: str,
        prompt: str,
        user_content: str,
    ) -> dict[str, Any] | None:
        lock = self._lock_for_agent(agent_id)
        with lock:
            agent = self.agents.get(agent_id)
            if agent is None:
                return None

            spec = self._resolve_spec(agent)
            adapter = create_adapter(spec)
            workdir = Path(agent.worktree) if agent.worktree and Path(agent.worktree).is_dir() else self.repo_root
            turn_id = uuid.uuid4().hex[:10]

            prompt_dir = self.repo_root / ".agent-team" / "chat-prompts"
            prompt_dir.mkdir(parents=True, exist_ok=True)
            prompt_file = prompt_dir / f"{agent_id.replace(':', '_')}-{turn_id}.md"
            prompt_file.write_text(prompt, encoding="utf-8")

            with self._lock:
                agent.context_brief = prompt[:12_000]
            self.bus.emit(
                "agent_context",
                {
                    "agent_id": agent_id,
                    "context_brief": agent.context_brief,
                    "scope_files": agent.scope_files,
                    "branch": agent.branch,
                    "worktree": str(workdir),
                    "usage": agent.usage,
                },
            )
            self.set_agent_status(agent_id, "thinking", "Procesando mensaje...")

            stream_reasoning: list[str] = []
            stream_tools: list[dict[str, Any]] = []

            def _on_event(ev: dict[str, Any]) -> None:
                etype = ev.get("type")
                if etype == "session" and ev.get("session_id"):
                    with self._lock:
                        agent.session_id = str(ev["session_id"])
                elif etype == "reasoning_delta" and ev.get("delta"):
                    delta = str(ev["delta"])
                    stream_reasoning.append(delta)
                    self.set_agent_status(agent_id, "thinking", "Razonando...")
                    self.bus.emit(
                        "agent_reasoning",
                        {"agent_id": agent_id, "turn_id": turn_id, "delta": delta},
                    )
                elif etype == "tool" and isinstance(ev.get("tool"), dict):
                    tool_entry = {**ev["tool"], "timestamp": utc_now_iso()}
                    stream_tools.append(tool_entry)
                    with self._lock:
                        agent.tool_log.append(tool_entry)
                        agent.tool_log = agent.tool_log[-100:]
                    self.set_agent_status(
                        agent_id,
                        "running_tool",
                        f"Herramienta: {tool_entry.get('name', 'tool')}",
                    )
                    self.bus.emit("agent_tool", {"agent_id": agent_id, "turn_id": turn_id, **tool_entry})
                elif etype == "text_delta" and ev.get("delta"):
                    self.set_agent_status(agent_id, "working", "Escribiendo respuesta...")
                    self.bus.emit(
                        "agent_text",
                        {
                            "agent_id": agent_id,
                            "channel": channel,
                            "turn_id": turn_id,
                            "delta": str(ev["delta"]),
                        },
                    )
                elif etype == "usage" and isinstance(ev.get("usage"), dict):
                    with self._lock:
                        agent.usage = dict(ev["usage"])
                    self.bus.emit(
                        "agent_status",
                        {
                            "agent_id": agent_id,
                            "status": agent.status,
                            "status_detail": agent.status_detail,
                            "usage": agent.usage,
                        },
                    )

            http_messages: list[dict[str, str]] | None = None
            if spec.adapter == "http":
                with self._lock:
                    if not agent.http_history:
                        agent.http_history.append(
                            {
                                "role": "system",
                                "content": (
                                    f"Eres @{agent.agent_id} ({agent.label}, rol={agent.role}) "
                                    f"del equipo en el repositorio `{self.repo_root.name}`."
                                ),
                            }
                        )
                    agent.http_history.append({"role": "user", "content": prompt if channel == "team" else user_content})
                    http_messages = list(agent.http_history[-20:])

            req = AgentRequest(
                role="chat",
                prompt=prompt,
                prompt_file=prompt_file,
                workdir=workdir,
                task_id=agent_id,
                attempt=1,
                allow_file_edits=False,
                session_id=agent.session_id or None,
                messages=http_messages,
                on_event=_on_event,
            )
            resp = adapter.invoke(req)

            final_reasoning = resp.reasoning or "".join(stream_reasoning)
            final_tools = resp.tools or stream_tools
            if resp.session_id:
                with self._lock:
                    agent.session_id = resp.session_id
            if resp.usage:
                with self._lock:
                    agent.usage = dict(resp.usage)
            if final_reasoning:
                with self._lock:
                    agent.reasoning_log.append(
                        {"timestamp": utc_now_iso(), "turn_id": turn_id, "text": final_reasoning}
                    )
                    agent.reasoning_log = agent.reasoning_log[-80:]

            if resp.ok:
                reply_text = resp.output.strip() or "(Sin respuesta de texto)"
                if spec.adapter == "http":
                    with self._lock:
                        agent.http_history.append({"role": "assistant", "content": reply_text})
                self.set_agent_status(agent_id, "idle", "Listo")
            else:
                reply_text = f"⚠️ Error al ejecutar `{spec.name}`: {resp.stderr or resp.summary}"
                self.set_agent_status(agent_id, "failed", resp.summary or "Error")

            return self._append_message(
                channel=channel,
                sender_id=agent_id,
                sender_label=agent.label,
                sender_role=agent.role,
                content=reply_text,
                reasoning=final_reasoning,
                tools=final_tools,
                usage=agent.usage,
            )

    def send_direct_message(self, agent_id: str, content: str, *, async_exec: bool = True) -> dict[str, Any]:
        """Post a user message to an agent's 1-on-1 chat and trigger its reply."""
        content = content.strip()
        if not content:
            raise ValueError("El mensaje no puede estar vacío.")
        if agent_id not in self.agents:
            raise KeyError(f"Agente desconocido: {agent_id}")

        user_msg = self._append_message(
            channel=f"agent:{agent_id}",
            sender_id="user",
            sender_label="Tú",
            sender_role="user",
            content=content,
        )
        prompt = self._build_direct_prompt(self.agents[agent_id], content)

        def _work() -> None:
            self._invoke_agent_turn(
                agent_id,
                channel=f"agent:{agent_id}",
                prompt=prompt,
                user_content=content,
            )

        if async_exec:
            self._pool.submit(_work)
        else:
            _work()
        return user_msg

    def _run_team_router_turn(
        self,
        lead_id: str,
        user_content: str,
        *,
        allow_delegation: bool,
    ) -> None:
        """Let the lead decide seamlessly between chat reply vs automatic parallel worktree run."""
        lock = self._lock_for_agent(lead_id)
        plan_to_execute: tuple[str, list[TaskSpec]] | None = None
        chat_reply_msg: dict[str, Any] | None = None

        with lock:
            agent = self.agents.get(lead_id)
            if agent is None:
                return
            spec = self._resolve_spec(agent)
            adapter = create_adapter(spec)
            turn_id = uuid.uuid4().hex[:10]
            prompt = self._build_team_router_prompt(agent, user_content)

            prompt_dir = self.repo_root / ".agent-team" / "chat-prompts"
            prompt_dir.mkdir(parents=True, exist_ok=True)
            prompt_file = prompt_dir / f"{lead_id}-router-{turn_id}.md"
            prompt_file.write_text(prompt, encoding="utf-8")

            with self._lock:
                agent.context_brief = prompt[:12_000]
            self.set_agent_status(lead_id, "thinking", "Analizando petición y planificando...")

            stream_reasoning: list[str] = []
            stream_tools: list[dict[str, Any]] = []

            def _on_event(ev: dict[str, Any]) -> None:
                etype = ev.get("type")
                if etype == "reasoning_delta" and ev.get("delta"):
                    delta = str(ev["delta"])
                    stream_reasoning.append(delta)
                    self.bus.emit("agent_reasoning", {"agent_id": lead_id, "turn_id": turn_id, "delta": delta})
                elif etype == "tool" and isinstance(ev.get("tool"), dict):
                    entry = {**ev["tool"], "timestamp": utc_now_iso()}
                    stream_tools.append(entry)
                    with self._lock:
                        agent.tool_log.append(entry)
                        agent.tool_log = agent.tool_log[-100:]
                    self.set_agent_status(lead_id, "running_tool", f"Herramienta: {entry.get('name', 'tool')}")
                    self.bus.emit("agent_tool", {"agent_id": lead_id, "turn_id": turn_id, **entry})
                elif etype == "usage" and isinstance(ev.get("usage"), dict):
                    with self._lock:
                        agent.usage = dict(ev["usage"])
                    self.set_agent_status(lead_id, agent.status, agent.status_detail)

            req = AgentRequest(
                role="team_router",
                prompt=prompt,
                prompt_file=prompt_file,
                workdir=self.repo_root,
                task_id=lead_id,
                attempt=1,
                allow_file_edits=False,
                on_event=_on_event,
            )
            resp = adapter.invoke(req)

            final_reasoning = resp.reasoning or "".join(stream_reasoning)
            final_tools = resp.tools or stream_tools
            if resp.usage:
                with self._lock:
                    agent.usage = dict(resp.usage)
            if final_reasoning:
                with self._lock:
                    agent.reasoning_log.append(
                        {"timestamp": utc_now_iso(), "turn_id": turn_id, "text": final_reasoning}
                    )
                    agent.reasoning_log = agent.reasoning_log[-80:]

            if not resp.ok:
                self.set_agent_status(lead_id, "failed", resp.summary or "Error")
                self._append_message(
                    channel="team",
                    sender_id=lead_id,
                    sender_label=agent.label,
                    sender_role=agent.role,
                    content=f"⚠️ Error al consultar a `{spec.name}`: {resp.stderr or resp.summary}",
                )
                return

            self.set_agent_status(lead_id, "idle", "Listo")

            # Parse structured router decision with graceful fallback to plain chat
            raw_out = resp.output.strip()
            parsed: dict[str, Any] | None = None
            try:
                parsed = extract_json_object(raw_out)
            except OutputParseError:
                parsed = None

            if isinstance(parsed, dict) and str(parsed.get("mode", "")).lower() == "execute":
                try:
                    plan_summary, tasks = parse_task_plan(json.dumps(parsed, ensure_ascii=False))
                    validate_dag(tasks)
                    plan_to_execute = (plan_summary, tasks)
                    intro = str(parsed.get("reply") or plan_summary or "Lanzando tareas en worktrees paralelos.").strip()
                    task_lines = "\n".join(f"- `{t.id}`: {t.title}" for t in tasks)
                    self._append_message(
                        channel="team",
                        sender_id=lead_id,
                        sender_label=agent.label,
                        sender_role=agent.role,
                        content=f"{intro}\n\n{task_lines}",
                        reasoning=final_reasoning,
                        tools=final_tools,
                        usage=agent.usage,
                    )
                except (OutputParseError, DAGError):
                    plan_to_execute = None

            if plan_to_execute is None:
                if isinstance(parsed, dict) and parsed.get("reply"):
                    reply_text = str(parsed["reply"]).strip()
                else:
                    reply_text = raw_out or "(Sin respuesta de texto)"
                chat_reply_msg = self._append_message(
                    channel="team",
                    sender_id=lead_id,
                    sender_label=agent.label,
                    sender_role=agent.role,
                    content=reply_text,
                    reasoning=final_reasoning,
                    tools=final_tools,
                    usage=agent.usage,
                )

        # Outside the lead lock: launch parallel worktree execution or 1-hop delegation
        if plan_to_execute is not None:
            try:
                self.start_run(
                    user_content,
                    preset="lead-workers",
                    dry_run=self.dry_run,
                    async_exec=False,
                    preplanned_tasks=plan_to_execute,
                )
            except Exception as exc:
                self._append_message(
                    channel="team",
                    sender_id="system",
                    sender_label="Sistema",
                    sender_role="system",
                    content=f"⚠️ No se pudieron lanzar los worktrees: {exc}",
                )
            return

        if allow_delegation and chat_reply_msg and chat_reply_msg.get("content"):
            sub_mode, sub_targets = parse_team_mentions(
                str(chat_reply_msg["content"]), self.agents, lead_id
            )
            delegates = [t for t in sub_targets if t != lead_id]
            if sub_mode in ("mention", "broadcast") and delegates:
                futs = []
                for dt in delegates:
                    sub_prompt = self._build_team_prompt(
                        self.agents[dt],
                        f"El líder (@{lead_id}) te delegó en #equipo:\n{chat_reply_msg['content']}",
                        mode="mention",
                    )
                    futs.append(
                        self._pool.submit(
                            self._invoke_agent_turn,
                            dt,
                            channel="team",
                            prompt=sub_prompt,
                            user_content=str(chat_reply_msg["content"]),
                        )
                    )
                for f in futs:
                    f.result()

    def send_team_message(
        self,
        content: str,
        *,
        allow_delegation: bool = True,
        auto_execute: bool = True,
        async_exec: bool = True,
    ) -> dict[str, Any]:
        """Post a message to `#equipo`; auto-orchestrates worktrees when changes are requested."""
        content = content.strip()
        if not content:
            raise ValueError("El mensaje no puede estar vacío.")

        lead_id = "lead" if "lead" in self.agents else next(iter(self.agents), "")
        mode, targets = parse_team_mentions(content, self.agents, lead_id)

        user_msg = self._append_message(
            channel="team",
            sender_id="user",
            sender_label="Tú",
            sender_role="user",
            content=content,
            mentions=targets,
        )

        def _dispatch() -> None:
            if mode == "lead" and targets:
                lead_target = targets[0]
                if auto_execute and not self._run_in_progress:
                    self._run_team_router_turn(
                        lead_target,
                        content,
                        allow_delegation=allow_delegation,
                    )
                    return

                prompt = self._build_team_prompt(self.agents[lead_target], content, mode="lead")
                reply = self._invoke_agent_turn(
                    lead_target,
                    channel="team",
                    prompt=prompt,
                    user_content=content,
                )
                if allow_delegation and reply and reply.get("content"):
                    sub_mode, sub_targets = parse_team_mentions(
                        str(reply["content"]), self.agents, lead_id
                    )
                    delegates = [t for t in sub_targets if t != lead_target]
                    if sub_mode in ("mention", "broadcast") and delegates:
                        futs = []
                        for dt in delegates:
                            sub_prompt = self._build_team_prompt(
                                self.agents[dt],
                                f"El líder (@{lead_target}) te delegó en #equipo:\n{reply['content']}",
                                mode="mention",
                            )
                            futs.append(
                                self._pool.submit(
                                    self._invoke_agent_turn,
                                    dt,
                                    channel="team",
                                    prompt=sub_prompt,
                                    user_content=str(reply["content"]),
                                )
                            )
                        for f in futs:
                            f.result()
                return

            futs = []
            for tid in targets:
                prompt = self._build_team_prompt(self.agents[tid], content, mode=mode)
                futs.append(
                    self._pool.submit(
                        self._invoke_agent_turn,
                        tid,
                        channel="team",
                        prompt=prompt,
                        user_content=content,
                    )
                )
            for f in futs:
                f.result()

        if async_exec:
            self._pool.submit(_dispatch)
        else:
            _dispatch()
        return user_msg

    def handle_orchestrator_event(self, event_type: str, payload: dict[str, Any]) -> None:
        """Receive live lifecycle events emitted by Orchestrator/TaskExecutor."""
        if event_type == "run_initialized":
            with self._lock:
                self._clear_task_agents()
                self.active_run_id = str(payload.get("run_id", ""))
                self.active_run = None
            self._append_message(
                channel="team",
                sender_id="system",
                sender_label="Sistema",
                sender_role="system",
                content=f"Worktrees aislados preparados en `{payload.get('integration_branch')}` — arrancando tareas en paralelo.",
            )
            self.bus.emit("run_status", payload)
            return

        if event_type == "task_registered":
            tid = str(payload["task_id"])
            aid = f"task:{tid}"
            self.register_or_update_agent(
                aid,
                label=f"Tarea: {tid}",
                role="task",
                spec_name=payload.get("spec_name"),
                branch=str(payload.get("branch", "")),
                worktree=str(payload.get("worktree", "")),
                context_brief=str(payload.get("brief", "")),
                scope_files=list(payload.get("scope_files", [])),
                status=str(payload.get("status", "idle")),
                status_detail=str(payload.get("detail", "")),
            )
            return

        if event_type == "agent_status":
            aid = str(payload["agent_id"])
            if aid not in self.agents and aid.startswith("task:"):
                self.register_or_update_agent(aid, label=f"Tarea: {aid[5:]}", role="task")
            if payload.get("spec_name") and aid in self.agents:
                self.register_or_update_agent(aid, spec_name=str(payload["spec_name"]))
            if payload.get("brief") and aid in self.agents:
                with self._lock:
                    self.agents[aid].context_brief = str(payload["brief"])[:12_000]
                self.bus.emit(
                    "agent_context",
                    {
                        "agent_id": aid,
                        "context_brief": self.agents[aid].context_brief,
                        "scope_files": self.agents[aid].scope_files,
                        "branch": self.agents[aid].branch,
                        "worktree": self.agents[aid].worktree,
                        "usage": self.agents[aid].usage,
                    },
                )
            self.set_agent_status(aid, str(payload.get("status", "working")), str(payload.get("detail", "")))
            return

        if event_type == "agent_stream":
            aid = str(payload["agent_id"])
            ev = payload.get("event", {})
            etype = ev.get("type")
            ag = self.agents.get(aid)
            if ag is None:
                return
            if etype == "reasoning_delta" and ev.get("delta"):
                delta = str(ev["delta"])
                with self._lock:
                    ag.reasoning_log.append({"timestamp": utc_now_iso(), "turn_id": "run", "text": delta})
                    ag.reasoning_log = ag.reasoning_log[-80:]
                self.bus.emit("agent_reasoning", {"agent_id": aid, "turn_id": "run", "delta": delta})
            elif etype == "tool" and isinstance(ev.get("tool"), dict):
                entry = {**ev["tool"], "timestamp": utc_now_iso()}
                with self._lock:
                    ag.tool_log.append(entry)
                    ag.tool_log = ag.tool_log[-100:]
                self.set_agent_status(aid, "running_tool", f"Herramienta: {entry.get('name', 'tool')}")
                self.bus.emit("agent_tool", {"agent_id": aid, "turn_id": "run", **entry})
            elif etype == "usage" and isinstance(ev.get("usage"), dict):
                with self._lock:
                    ag.usage = dict(ev["usage"])
                self.set_agent_status(aid, ag.status, ag.status_detail)
            elif etype == "text_delta" and ev.get("delta"):
                self.bus.emit(
                    "agent_text",
                    {"agent_id": aid, "channel": f"agent:{aid}", "turn_id": "run", "delta": str(ev["delta"])},
                )
            return

        if event_type == "team_note":
            sender_id = str(payload.get("sender_id", "system"))
            ag = self.agents.get(sender_id)
            self._append_message(
                channel="team",
                sender_id=sender_id,
                sender_label=ag.label if ag else str(payload.get("sender_label", "Sistema")),
                sender_role=ag.role if ag else str(payload.get("sender_role", "system")),
                content=str(payload.get("content", "")),
                reasoning=str(payload.get("reasoning", "")),
                tools=payload.get("tools"),
                usage=payload.get("usage"),
            )
            return

        if event_type == "run_finished":
            self.active_run_id = str(payload.get("run_id", self.active_run_id))
            try:
                self.active_run = self.store.load_state(self.active_run_id)
            except FileNotFoundError:
                pass
            status_val = str(payload.get("status", ""))
            if status_val == "completed":
                note = (
                    f"Cambios listos en `{payload.get('integration_branch', '-')}` — "
                    "puedes revisar el diff, aplicar (merge) o crear PR desde la barra superior."
                )
            else:
                note = (
                    f"El trabajo en worktrees terminó con estado **`{status_val}`** "
                    f"(`{payload.get('integration_branch', '-')}`)."
                )
            self._append_message(
                channel="team",
                sender_id="system",
                sender_label="Sistema",
                sender_role="system",
                content=note,
            )
            self.bus.emit("run_status", payload)

    def start_run(
        self,
        goal: str,
        *,
        preset: str | None = None,
        dry_run: bool = False,
        async_exec: bool = True,
        preplanned_tasks: tuple[str, list[TaskSpec]] | None = None,
    ) -> dict[str, Any]:
        """Launch a full orchestrated run wired into the live EventBus and UI."""
        goal = goal.strip()
        if not goal:
            raise ValueError("El objetivo no puede estar vacío.")
        with self._lock:
            if self._run_in_progress:
                raise RuntimeError("Ya hay trabajo en curso en worktrees. Espera a que termine.")
            self._run_in_progress = True

        from agent_team.presets import Orchestrator  # local import avoids circular dependency

        cfg = build_mock_config(preset=preset or self.config.preset) if (dry_run or self.dry_run) else self.config
        orch = Orchestrator(
            repo_root=self.repo_root,
            config=cfg,
            log=lambda _msg: None,
            on_event=self.handle_orchestrator_event,
        )

        def _exec() -> RunState:
            try:
                state = orch.run(
                    goal,
                    preset_override=preset,
                    preplanned_tasks=preplanned_tasks,
                )
                with self._lock:
                    self.active_run_id = state.run_id
                    self.active_run = state
                self._save_persisted_chat()
                return state
            finally:
                with self._lock:
                    self._run_in_progress = False

        if async_exec:
            self._pool.submit(_exec)
            return {"started": True, "goal": goal, "preset": preset or cfg.preset}

        state = _exec()
        return {"started": True, "run_id": state.run_id, "status": state.status}

    def _clear_task_agents(self) -> None:
        """Drop sidebar task agents belonging to the previously selected run."""
        for agent_id in [aid for aid, ag in self.agents.items() if ag.role == "task"]:
            self.agents.pop(agent_id, None)
            self._agent_locks.pop(agent_id, None)

    def select_run(self, run_id: str) -> RunState | None:
        """Load a recorded run into the sidebar roster, or clear it when `run_id` is empty."""
        run_id = run_id.strip()
        if not run_id:
            with self._lock:
                self._clear_task_agents()
                self.active_run_id = ""
                self.active_run = None
            self.bus.emit("run_status", {"run_id": "", "status": "idle"})
            return None

        state = self.store.load_state(run_id)
        with self._lock:
            self._clear_task_agents()
            self.active_run_id = state.run_id
            self.active_run = state
            for tid, ts in state.tasks.items():
                aid = f"task:{tid}"
                last_agent = ts.attempts[-1].agent_name if ts.attempts else self.config.roles.get("worker")
                self.register_or_update_agent(
                    aid,
                    label=f"Tarea: {tid}",
                    role="task",
                    spec_name=last_agent,
                    branch=ts.branch,
                    worktree=ts.worktree_path,
                    context_brief=ts.spec.description,
                    scope_files=ts.spec.scope_files,
                    status=ts.status,
                    status_detail=ts.last_error[:120] if ts.last_error else ts.status,
                )
        self.bus.emit("run_status", {"run_id": state.run_id, "status": state.status})
        return state

    def get_agent_diff(self, agent_id: str) -> str:
        """Return live git diff (uncommitted + branch commits vs base_sha) for an agent."""
        ag = self.agents.get(agent_id)
        if ag is None:
            raise KeyError(f"Agente desconocido: {agent_id}")
        wt = Path(ag.worktree) if ag.worktree else self.repo_root
        if not wt.is_dir():
            if self.active_run and ag.branch:
                return git_ops.run_git(
                    self.repo_root,
                    ["diff", f"{self.active_run.base_sha}..{ag.branch}"],
                    check=False,
                ).stdout
            return ""

        uncommitted = git_ops.get_worktree_diff(wt, base_ref="HEAD")
        committed = ""
        if self.active_run and self.active_run.base_sha and ag.role == "task":
            committed = git_ops.run_git(
                wt, ["diff", f"{self.active_run.base_sha}..HEAD"], check=False
            ).stdout
        parts = [p for p in (committed.strip(), uncommitted.strip()) if p]
        return "\n\n".join(parts)

    # ------------------------------------------------------------- run actions

    @staticmethod
    def _validate_run_id(run_id: str) -> str:
        run_id = (run_id or "").strip()
        if not run_id or run_id in (".", "..") or "/" in run_id or "\\" in run_id:
            raise ValueError("Identificador de ejecución inválido.")
        return run_id

    def get_run(self, run_id: str) -> RunState:
        """Load a recorded run, rejecting path-like or empty identifiers."""
        return self.store.load_state(self._validate_run_id(run_id))

    def _ensure_run_idle(self, run_id: str) -> None:
        if self._run_in_progress:
            raise RuntimeError(
                "Hay una ejecución en curso. Espera a que termine antes de modificar el repositorio."
            )

    @staticmethod
    def _run_worktrees_count(state: RunState) -> int:
        count = 0
        for ts in state.tasks.values():
            if ts.worktree_path and Path(ts.worktree_path).is_dir():
                count += 1
        if state.integration_worktree and Path(state.integration_worktree).is_dir():
            count += 1
        return count

    def _run_summary(self, state: RunState, branches: set[str]) -> dict[str, Any]:
        return {
            "run_id": state.run_id,
            "preset": state.preset,
            "status": state.status,
            "goal": state.goal,
            "created_at": state.created_at,
            "base_sha": state.base_sha,
            "integration_branch": state.integration_branch,
            "integration_exists": state.integration_branch in branches,
            "worktrees_count": self._run_worktrees_count(state),
            "pr_url": state.pr_url,
            "tasks_done": sum(1 for t in state.tasks.values() if t.status == "completed"),
            "tasks_total": len(state.tasks),
        }

    def run_integrated_diff(self, run_id: str) -> dict[str, Any]:
        """Return the complete diff produced by a run's integration branch."""
        state = self.get_run(run_id)
        payload = git_ops.branch_diff(self.repo_root, state.base_sha, state.integration_branch)
        payload.update(
            {
                "run_id": state.run_id,
                "base_sha": state.base_sha,
                "integration_branch": state.integration_branch,
                "status": state.status,
            }
        )
        return payload

    def merge_run(self, run_id: str, *, squash: bool = False) -> dict[str, Any]:
        """Merge a finished run's integration branch into the current branch."""
        with self._git_op_lock:
            state = self.get_run(run_id)
            self._ensure_run_idle(state.run_id)
            message = f"Merge agent-team run {state.run_id}: {state.goal[:72]}"
            commit = git_ops.merge_branch(
                self.repo_root, state.integration_branch, squash=squash, message=message
            )
            status = git_ops.git_status(self.repo_root)
            self.bus.emit(
                "run_status",
                {"run_id": state.run_id, "status": state.status, "action": "merged"},
            )
            return {
                "ok": True,
                "run_id": state.run_id,
                "integration_branch": state.integration_branch,
                "branch": status["branch"],
                "commit": commit,
                "squash": squash,
            }

    def _run_pr_body(self, state: RunState) -> str:
        lines = [
            f"## agent-team run `{state.run_id}`",
            "",
            f"**Objetivo:** {state.goal}",
            "",
            f"- Base: `{state.base_sha[:10]}`",
            f"- Rama de integración: `{state.integration_branch}`",
            f"- Preset: `{state.preset}`",
            "",
            "### Tareas",
        ]
        for tid, ts in state.tasks.items():
            lines.append(f"- `{tid}` — {ts.status}")
        return "\n".join(lines)

    def open_run_pr(self, run_id: str, *, draft: bool = True) -> dict[str, Any]:
        """Push a run's integration branch and open a GitHub PR via `gh`."""
        state = self.get_run(run_id)
        self._ensure_run_idle(state.run_id)
        title = f"[agent-team] {state.goal[:72]}"
        url = git_ops.create_github_pr(
            self.repo_root,
            state.integration_branch,
            title,
            self._run_pr_body(state),
            draft=draft,
        )
        state.pr_url = url
        self.store.save_state(state)
        self.bus.emit(
            "run_status",
            {"run_id": state.run_id, "status": state.status, "action": "pr"},
        )
        return {"ok": True, "run_id": state.run_id, "pr_url": url, "draft": draft}

    def cleanup_run(self, run_id: str, *, delete_branches: bool = False) -> dict[str, Any]:
        """Remove a run's worktrees (and optionally branches), keeping its run.json."""
        with self._git_op_lock:
            state = self.get_run(run_id)
            self._ensure_run_idle(state.run_id)

            removed = 0
            deleted: list[str] = []
            for ts in state.tasks.values():
                if ts.worktree_path and Path(ts.worktree_path).exists():
                    git_ops.remove_worktree(self.repo_root, Path(ts.worktree_path))
                    removed += 1
                if delete_branches and ts.branch and git_ops.branch_exists(self.repo_root, ts.branch):
                    git_ops.delete_branch(self.repo_root, ts.branch)
                    deleted.append(ts.branch)

            if state.integration_worktree and Path(state.integration_worktree).exists():
                git_ops.remove_worktree(self.repo_root, Path(state.integration_worktree))
                removed += 1
            if (
                delete_branches
                and state.integration_branch
                and git_ops.branch_exists(self.repo_root, state.integration_branch)
            ):
                git_ops.delete_branch(self.repo_root, state.integration_branch)
                deleted.append(state.integration_branch)

            git_ops.run_git(self.repo_root, ["worktree", "prune"], check=False)
            run_wt_dir = (self.repo_root / self.config.worktree_root / state.run_id).resolve()
            if run_wt_dir.is_dir():
                try:
                    run_wt_dir.rmdir()
                except OSError:
                    pass

            branches = git_ops.list_local_branches(self.repo_root)
            if delete_branches:
                with self._lock:
                    if self.active_run_id == state.run_id:
                        self._clear_task_agents()
                        self.active_run_id = ""
                        self.active_run = None
            self.bus.emit(
                "run_status",
                {"run_id": state.run_id, "status": state.status, "action": "cleaned"},
            )
            return {
                "ok": True,
                "run_id": state.run_id,
                "removed_worktrees": removed,
                "deleted_branches": deleted,
                "integration_exists": state.integration_branch in branches,
                "worktrees_count": self._run_worktrees_count(state),
            }

    def snapshot(self) -> dict[str, Any]:
        """Return full serializable state for initial UI load (`GET /api/state`)."""
        with self._lock:
            branches = git_ops.list_local_branches(self.repo_root)
            runs = [
                self._run_summary(r, branches)
                for r in self.store.list_runs()[:25]
            ]
            return {
                "repo_name": self.repo_root.name,
                "repo_root": str(self.repo_root),
                "preset": self.config.preset,
                "dry_run": self.dry_run,
                "run_in_progress": self._run_in_progress,
                "git_status": git_ops.git_status(self.repo_root),
                "active_run_id": self.active_run_id,
                "active_run": self.active_run.to_dict() if self.active_run else None,
                "runs": runs,
                "agents": {aid: ag.to_public_dict() for aid, ag in self.agents.items()},
                "team_messages": list(self.team_messages[-200:]),
            }
