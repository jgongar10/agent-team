"""Deterministic mock adapter for offline testing, demos, live UI preview, and CI."""

from __future__ import annotations

import json
import time
from typing import Any

from agent_team.adapters.base import AgentAdapter, AgentRequest, AgentResponse


class MockAdapter(AgentAdapter):
    """Simulates every role and live streaming events cleanly without calling external LLMs."""

    def _emit(self, request: AgentRequest, event: dict[str, Any]) -> None:
        if request.on_event is not None:
            request.on_event(event)

    def invoke(self, request: AgentRequest) -> AgentResponse:
        started = time.monotonic()
        script: dict[str, Any] = self.spec.mock_script
        session_id = request.session_id or f"mock-sess-{self.spec.name}-{request.task_id or request.role}"

        # Cheap read-only scout explorer role
        if request.role == "scout":
            self._emit(request, {"type": "session", "session_id": session_id})
            reasoning = f"Explorando archivos del repositorio `{request.workdir.name}` con worker barato."
            self._emit(request, {"type": "reasoning_delta", "delta": reasoning})
            tool_entry = {
                "name": "read_files",
                "state": "DONE",
                "parameters": {"workdir": str(request.workdir)},
                "output": "Scanned repository files and extracted interfaces.",
            }
            self._emit(request, {"type": "tool", "tool": tool_entry})
            summary = str(
                script.get(
                    "scout_reply",
                    f"Resumen scout de `{request.workdir.name}`: estructura limpia, puntos de entrada identificados y sin bloqueos.",
                )
            )
            self._emit(request, {"type": "text_delta", "delta": summary})
            usage = {"input_tokens": 950, "output_tokens": 180, "thinking_tokens": 40}
            self._emit(request, {"type": "usage", "usage": usage})
            return AgentResponse(
                ok=True,
                output=summary,
                duration_seconds=round(time.monotonic() - started, 3),
                summary=summary[:160],
                session_id=session_id,
                reasoning=reasoning,
                tools=[tool_entry],
                usage=usage,
            )

        # Smart team chat router (decides chat vs cheap scout vs automatic parallel worktree execution)
        if request.role == "team_router":
            self._emit(request, {"type": "session", "session_id": session_id})
            custom_reply = script.get("chat_reply")
            has_scout_findings = "# Hallazgos del Scout" in request.prompt
            if custom_reply and script.get("router_mode") not in ("execute", "scout"):
                payload = {"mode": "chat", "reply": str(custom_reply)}
                return AgentResponse(
                    ok=True,
                    output=json.dumps(payload, ensure_ascii=False),
                    duration_seconds=round(time.monotonic() - started, 3),
                    summary=str(custom_reply)[:160],
                    session_id=session_id,
                    reasoning="Mensaje conversacional detectado; respondiendo en modo chat.",
                )

            if script.get("router_mode") == "scout" and not has_scout_findings:
                intent = str(script.get("scout_intent", "plan"))
                payload = {
                    "mode": "scout",
                    "intent": intent,
                    "reply": script.get(
                        "scout_intro",
                        "Lanzo un scout barato para inspeccionar el código antes de continuar.",
                    ),
                    "questions": list(script.get("scout_questions", ["Identificar archivos y contratos clave"])),
                    "paths": list(script.get("scout_paths", [])),
                }
                reasoning = "Delegando lectura pesada del código a un worker scout barato para ahorrar tokens del líder."
                self._emit(request, {"type": "reasoning_delta", "delta": reasoning})
                usage = {"input_tokens": 95, "output_tokens": 55, "thinking_tokens": 18}
                self._emit(request, {"type": "usage", "usage": usage})
                return AgentResponse(
                    ok=True,
                    output=json.dumps(payload, ensure_ascii=False),
                    duration_seconds=round(time.monotonic() - started, 3),
                    summary=str(payload["reply"])[:160],
                    session_id=session_id,
                    reasoning=reasoning,
                    usage=usage,
                )

            # Extract the user message section when present
            user_msg = ""
            marker = "# Mensaje actual del usuario\n"
            if marker in request.prompt:
                user_msg = request.prompt.split(marker, 1)[1].split("\n\n", 1)[0].strip()
            low = user_msg.lower()
            is_greeting_or_question = (
                low in ("hola", "hello", "hi", "buenas", "hey", "ok", "gracias")
                or low.startswith(("hola ", "buenas ", "¿", "que ", "qué ", "como ", "cómo ", "por que", "por qué"))
                or low.endswith("?")
            )
            force_execute = script.get("router_mode") == "execute" or has_scout_findings
            if force_execute or (user_msg and not is_greeting_or_question):
                tasks = script.get("tasks") or [
                    {
                        "id": "core-module",
                        "worker_role": "backend",
                        "title": "Implement core module",
                        "description": f"Implement core changes for: {user_msg or 'request'}",
                        "depends_on": [],
                        "scope_files": ["agent_output_core-module.txt"],
                        "acceptance_criteria": ["agent_output_core-module.txt exists"],
                    },
                    {
                        "id": "helper-module",
                        "worker_role": "utils",
                        "title": "Implement helper module",
                        "description": f"Implement helper changes for: {user_msg or 'request'}",
                        "depends_on": [],
                        "scope_files": ["agent_output_helper-module.txt"],
                        "acceptance_criteria": ["agent_output_helper-module.txt exists"],
                    },
                    {
                        "id": "integration-summary",
                        "worker_role": "integration",
                        "title": "Integrate core and helper outputs",
                        "description": "Combine upstream outputs cleanly.",
                        "depends_on": ["core-module", "helper-module"],
                        "scope_files": ["agent_output_integration-summary.txt"],
                        "acceptance_criteria": ["agent_output_integration-summary.txt exists"],
                    },
                ]
                payload = {
                    "mode": "execute",
                    "review_mode": script.get("review_mode", "final"),
                    "reply": script.get(
                        "execute_reply",
                        "En marcha: creo los workers dinámicos necesarios en worktrees paralelos.",
                    ),
                    "plan_summary": script.get("plan_summary", "Plan automático en worktrees paralelos."),
                    "tasks": tasks,
                }
                reasoning = "El usuario solicita cambios en el repositorio; activando workers dinámicos en worktrees paralelos."
            else:
                payload = {
                    "mode": "chat",
                    "reply": f"[{self.spec.name}] ¡Hola! Cuéntame qué quieres construir o cambiar en `{request.workdir.name}` y lanzo los workers en worktrees automáticamente.",
                }
                reasoning = "Consulta/saludo sin cambios de código requeridos; respondiendo en el chat."

            self._emit(request, {"type": "reasoning_delta", "delta": reasoning})
            usage = {"input_tokens": 110, "output_tokens": 85, "thinking_tokens": 24}
            self._emit(request, {"type": "usage", "usage": usage})
            return AgentResponse(
                ok=True,
                output=json.dumps(payload, ensure_ascii=False),
                duration_seconds=round(time.monotonic() - started, 3),
                summary=str(payload["reply"])[:160],
                session_id=session_id,
                reasoning=reasoning,
                usage=usage,
            )

        # Interactive chat role (1-on-1 or #equipo)
        if request.role == "chat":
            reasoning = (
                f"Analizando mensaje en {request.workdir.name} como {self.spec.name}. "
                "Revisando contexto reciente del proyecto y estado de la rama actual."
            )
            self._emit(request, {"type": "session", "session_id": session_id})
            self._emit(request, {"type": "reasoning_delta", "delta": reasoning})
            tool_entry = {
                "name": "inspect_workspace",
                "state": "DONE",
                "parameters": {"workdir": str(request.workdir)},
                "output": "Workspace checked cleanly.",
            }
            self._emit(request, {"type": "tool", "tool": tool_entry})

            custom_reply = script.get("chat_reply")
            if custom_reply:
                reply = str(custom_reply)
            else:
                last_line = ""
                for line in reversed(request.prompt.splitlines()):
                    if line.strip():
                        last_line = line.strip()
                        break
                reply = (
                    f"[{self.spec.name}] Recibido. He revisado el contexto en `{request.workdir.name}` "
                    f"sobre: \"{last_line[:140]}\". Listo para continuar."
                )

            self._emit(request, {"type": "text_delta", "delta": reply})
            usage = {"input_tokens": max(32, len(request.prompt) // 4), "output_tokens": max(16, len(reply) // 4), "thinking_tokens": 24}
            self._emit(request, {"type": "usage", "usage": usage})
            return AgentResponse(
                ok=True,
                output=reply,
                duration_seconds=round(time.monotonic() - started, 3),
                summary=reply[:160],
                session_id=session_id,
                reasoning=reasoning,
                tools=[tool_entry],
                usage=usage,
            )

        if request.role == "lead":
            self._emit(
                request,
                {
                    "type": "reasoning_delta",
                    "delta": "Descomponiendo el objetivo en tareas independientes para maximizar paralelismo sin conflictos de merge.",
                },
            )
            tasks = script.get("tasks") or [
                {
                    "id": "core-module",
                    "title": "Implement core module",
                    "description": "Create the primary module artifact for the goal.",
                    "depends_on": [],
                    "scope_files": ["agent_output_core-module.txt"],
                    "acceptance_criteria": ["agent_output_core-module.txt exists"],
                },
                {
                    "id": "helper-module",
                    "title": "Implement helper module",
                    "description": "Create an independent helper artifact in parallel.",
                    "depends_on": [],
                    "scope_files": ["agent_output_helper-module.txt"],
                    "acceptance_criteria": ["agent_output_helper-module.txt exists"],
                },
                {
                    "id": "integration-summary",
                    "title": "Integrate core and helper outputs",
                    "description": "Combine both upstream outputs into a final summary file.",
                    "depends_on": ["core-module", "helper-module"],
                    "scope_files": ["agent_output_integration-summary.txt"],
                    "acceptance_criteria": ["agent_output_integration-summary.txt references both modules"],
                },
            ]
            payload = {
                "plan_summary": script.get("plan_summary", "Mock parallel + integration DAG plan."),
                "tasks": tasks,
            }
            out = json.dumps(payload, indent=2)
            self._emit(request, {"type": "text_delta", "delta": payload["plan_summary"]})
            usage = {"input_tokens": 420, "output_tokens": 180, "thinking_tokens": 64}
            self._emit(request, {"type": "usage", "usage": usage})
            return AgentResponse(
                ok=True,
                output=out,
                duration_seconds=round(time.monotonic() - started, 3),
                summary=payload["plan_summary"],
                session_id=session_id,
                reasoning="Descomponiendo el objetivo en tareas independientes para maximizar paralelismo.",
                usage=usage,
            )

        if request.role == "spec":
            payload = {
                "spec_markdown": script.get(
                    "spec_markdown",
                    "## Mock Specification\n\nImplement the requested feature with deterministic output.",
                ),
                "scope_files": script.get("scope_files", ["agent_output_implement.txt"]),
                "acceptance_criteria": script.get(
                    "acceptance_criteria", ["agent_output_implement.txt exists and passes checks"]
                ),
                "verify_cmds": script.get("verify_cmds", []),
            }
            return AgentResponse(
                ok=True,
                output=json.dumps(payload, indent=2),
                duration_seconds=round(time.monotonic() - started, 3),
                summary="Generated mock technical specification",
                session_id=session_id,
            )

        if request.role == "reviewer":
            reject_attempts = set(script.get("reject_attempts", []))
            if request.task_id == "final-review":
                reject_attempts = set(script.get("reject_final_attempts", script.get("reject_attempts", [])))
            if request.attempt in reject_attempts:
                payload = {
                    "approved": False,
                    "summary": f"Mock review requested changes on attempt {request.attempt}.",
                    "issues": [f"Simulated blocking review issue on attempt {request.attempt}"],
                    "suggestions": [],
                    "affected_tasks": list(script.get("affected_tasks", [])),
                }
            else:
                payload = {
                    "approved": True,
                    "summary": "Mock reviewer approved changes.",
                    "issues": [],
                    "suggestions": [],
                    "affected_tasks": [],
                }
            usage = {"input_tokens": 220, "output_tokens": 45, "thinking_tokens": 20}
            self._emit(request, {"type": "reasoning_delta", "delta": "Verificando diff contra criterios de aceptación y seguridad."})
            self._emit(request, {"type": "text_delta", "delta": payload["summary"]})
            self._emit(request, {"type": "usage", "usage": usage})
            return AgentResponse(
                ok=True,
                output=json.dumps(payload, ensure_ascii=False),
                duration_seconds=round(time.monotonic() - started, 3),
                summary=payload["summary"],
                session_id=session_id,
                reasoning="Verificando diff contra criterios de aceptación y seguridad.",
                usage=usage,
            )

        if request.role == "judge":
            winner = script.get("winner_task_id")
            if not winner:
                for line in request.prompt.splitlines():
                    if line.startswith("## Candidate `"):
                        winner = line.split("`")[1]
                        break
            payload = {
                "winner_task_id": winner or "candidate-1",
                "rationale": script.get(
                    "rationale",
                    f"Selected '{winner or 'candidate-1'}' based on passing verification and clean diff.",
                ),
            }
            return AgentResponse(
                ok=True,
                output=json.dumps(payload, indent=2),
                duration_seconds=round(time.monotonic() - started, 3),
                summary=payload["rationale"],
                session_id=session_id,
            )

        # Worker / Escalator / Candidate code-editing roles
        if request.allow_file_edits:
            self._emit(
                request,
                {
                    "type": "reasoning_delta",
                    "delta": f"Ejecutando tarea '{request.task_id}' (intento {request.attempt}) dentro del worktree aislado.",
                },
            )
            fail_attempts = set(script.get("fail_attempts", []))
            if request.attempt in fail_attempts:
                broken_files: dict[str, str] = script.get("broken_files", {})
                for rel, content in broken_files.items():
                    target = request.workdir / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, encoding="utf-8")
                if script.get("return_error_on_fail", False):
                    return AgentResponse(
                        ok=False,
                        output="",
                        stderr=f"Mock adapter simulated failure on attempt {request.attempt}",
                        exit_code=1,
                        duration_seconds=round(time.monotonic() - started, 3),
                        summary=f"Simulated error on attempt {request.attempt}",
                        session_id=session_id,
                    )
                return AgentResponse(
                    ok=True,
                    output=f"Mock attempt {request.attempt} wrote intentionally incomplete output.",
                    duration_seconds=round(time.monotonic() - started, 3),
                    summary=f"Mock attempt {request.attempt} completed (expected to fail verify)",
                    session_id=session_id,
                )

            files_by_task: dict[str, dict[str, str]] = script.get("files_by_task", {})
            files_to_write = files_by_task.get(request.task_id) or script.get("files")
            if not files_to_write:
                safe_id = request.task_id or "task"
                files_to_write = {
                    f"agent_output_{safe_id}.txt": (
                        f"task={safe_id}\nrole={request.role}\n"
                        f"agent={self.spec.name}\nattempt={request.attempt}\n"
                    )
                }

            tools_used: list[dict[str, Any]] = []
            for rel, content in files_to_write.items():
                target = request.workdir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                t_info = {
                    "name": "write_file",
                    "state": "DONE",
                    "parameters": {"path": rel},
                    "output": f"Wrote {len(content)} bytes",
                }
                tools_used.append(t_info)
                self._emit(request, {"type": "tool", "tool": t_info})

            out_msg = f"Mock agent '{self.spec.name}' ({request.role}) updated {sorted(files_to_write)}."
            self._emit(request, {"type": "text_delta", "delta": out_msg})
            usage = {"input_tokens": 310, "output_tokens": 95, "thinking_tokens": 42}
            self._emit(request, {"type": "usage", "usage": usage})
            return AgentResponse(
                ok=True,
                output=out_msg,
                duration_seconds=round(time.monotonic() - started, 3),
                summary=f"Updated {', '.join(sorted(files_to_write))}",
                session_id=session_id,
                reasoning=f"Ejecutando tarea '{request.task_id}' (intento {request.attempt}) dentro del worktree aislado.",
                tools=tools_used,
                usage=usage,
            )

        return AgentResponse(
            ok=True,
            output=f"Mock response for role '{request.role}'",
            duration_seconds=round(time.monotonic() - started, 3),
            summary="Mock OK",
            session_id=session_id,
        )
