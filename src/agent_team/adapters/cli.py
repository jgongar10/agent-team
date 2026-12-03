"""Headless CLI adapter with live streaming (stream-json / json) and session continuation."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from contextlib import suppress
from typing import Any

from agent_team.adapters.base import AgentAdapter, AgentRequest, AgentResponse


def _parse_antigravity_event(
    obj: dict[str, Any],
    *,
    state: dict[str, Any],
    emit: Any,
) -> None:
    """Parse one NDJSON line from `agy --output-format stream-json`."""
    ev_type = str(obj.get("event", ""))
    conv_id = str(obj.get("conversation_id", "")).strip()
    if conv_id and not state["session_id"]:
        state["session_id"] = conv_id
        emit({"type": "session", "session_id": conv_id})

    if ev_type == "step_update":
        su = obj.get("step_update", {})
        if not isinstance(su, dict):
            return
        step_type = str(su.get("step_type", ""))
        usage = su.get("usage")
        if isinstance(usage, dict) and usage:
            state["usage"] = usage
            emit({"type": "usage", "usage": usage})

        if step_type in ("thinking", "thought", "reasoning"):
            delta = str(su.get("text_delta") or su.get("text") or "")
            if delta:
                state["reasoning_parts"].append(delta)
                emit({"type": "reasoning_delta", "delta": delta})
        elif step_type == "tool":
            tinfo = su.get("tool_info") or {}
            tool_entry = {
                "name": str(su.get("tool_name") or tinfo.get("name") or "tool"),
                "state": str(su.get("state") or "DONE"),
                "parameters": tinfo.get("parameters", {}),
                "output": str(tinfo.get("output", ""))[:2000],
                "error": tinfo.get("error"),
            }
            state["tools"].append(tool_entry)
            emit({"type": "tool", "tool": tool_entry})
        elif step_type == "agent_response":
            delta = str(su.get("text_delta", ""))
            if delta:
                state["text_parts"].append(delta)
                emit({"type": "text_delta", "delta": delta})
    elif ev_type == "result":
        res = obj.get("result", {})
        if not isinstance(res, dict):
            return
        cid = str(res.get("conversation_id", "")).strip()
        if cid:
            state["session_id"] = cid
            emit({"type": "session", "session_id": cid})
        usage = res.get("usage")
        if isinstance(usage, dict) and usage:
            state["usage"] = usage
            emit({"type": "usage", "usage": usage})
        final_resp = res.get("response")
        if isinstance(final_resp, str) and final_resp:
            state["final_response"] = final_resp
            if not state["text_parts"]:
                emit({"type": "text_delta", "delta": final_resp})
        if str(res.get("status", "")).upper() == "ERROR" and res.get("error"):
            state["error_msg"] = str(res["error"])


def _parse_opencode_event(
    obj: dict[str, Any],
    *,
    state: dict[str, Any],
    emit: Any,
) -> None:
    """Parse one NDJSON line from `opencode run --format json --thinking`."""
    sid = str(obj.get("sessionID") or obj.get("session_id") or "").strip()
    if sid and not state["session_id"]:
        state["session_id"] = sid
        emit({"type": "session", "session_id": sid})

    ev_type = str(obj.get("type", "")).lower()
    part = obj.get("part") if isinstance(obj.get("part"), dict) else {}

    if ev_type in ("reasoning", "thinking"):
        delta = str(part.get("text") or obj.get("text") or obj.get("delta") or "")
        if delta:
            state["reasoning_parts"].append(delta)
            emit({"type": "reasoning_delta", "delta": delta})
    elif ev_type in ("tool_use", "tool"):
        tstate = part.get("state") if isinstance(part.get("state"), dict) else {}
        tool_entry = {
            "name": str(part.get("tool") or part.get("name") or obj.get("tool") or "tool"),
            "state": str(tstate.get("status") or "DONE").upper(),
            "parameters": tstate.get("input") or part.get("input") or {},
            "output": str(tstate.get("output") or "")[:2000],
            "error": tstate.get("error"),
        }
        state["tools"].append(tool_entry)
        emit({"type": "tool", "tool": tool_entry})
    elif ev_type == "text":
        delta = str(part.get("text") or obj.get("text") or "")
        if delta:
            state["text_parts"].append(delta)
            emit({"type": "text_delta", "delta": delta})
    elif ev_type == "step_finish":
        tokens = part.get("tokens")
        if isinstance(tokens, dict):
            usage = {
                "input_tokens": int(tokens.get("input", 0)),
                "output_tokens": int(tokens.get("output", 0)),
                "thinking_tokens": int(tokens.get("reasoning", 0)),
            }
            state["usage"] = usage
            emit({"type": "usage", "usage": usage})


def _parse_claude_event(
    obj: dict[str, Any],
    *,
    state: dict[str, Any],
    emit: Any,
) -> None:
    """Parse one NDJSON line from `claude -p --output-format stream-json --verbose`."""
    sid = str(obj.get("session_id", "")).strip()
    if sid and not state["session_id"]:
        state["session_id"] = sid
        emit({"type": "session", "session_id": sid})

    ev_type = str(obj.get("type", ""))
    if ev_type == "assistant":
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        usage = msg.get("usage")
        if isinstance(usage, dict) and usage:
            state["usage"] = usage
            emit({"type": "usage", "usage": usage})
        for block in msg.get("content", []):
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "thinking":
                delta = str(block.get("thinking") or block.get("text") or "")
                if delta:
                    state["reasoning_parts"].append(delta)
                    emit({"type": "reasoning_delta", "delta": delta})
            elif btype == "tool_use":
                tool_entry = {
                    "name": str(block.get("name", "tool")),
                    "state": "DONE",
                    "parameters": block.get("input", {}),
                    "output": "",
                }
                state["tools"].append(tool_entry)
                emit({"type": "tool", "tool": tool_entry})
            elif btype == "text":
                delta = str(block.get("text", ""))
                if delta:
                    state["text_parts"].append(delta)
                    emit({"type": "text_delta", "delta": delta})
    elif ev_type == "result":
        final_resp = obj.get("result")
        if isinstance(final_resp, str) and final_resp:
            state["final_response"] = final_resp
            if not state["text_parts"]:
                emit({"type": "text_delta", "delta": final_resp})
        usage = obj.get("usage")
        if isinstance(usage, dict) and usage:
            state["usage"] = usage
            emit({"type": "usage", "usage": usage})


class CLIAdapter(AgentAdapter):
    """Runs a local headless coding agent CLI with optional live NDJSON streaming & sessions."""

    def _supports_streaming_preset(self) -> bool:
        return self.spec.preset in ("antigravity", "opencode", "claude")

    def _render_command(self, request: AgentRequest, *, streaming: bool) -> list[str]:
        substitutions = {
            "prompt_file": str(request.prompt_file),
            "workdir": str(request.workdir),
            "model": self.spec.model or "",
            "role": request.role,
            "task_id": request.task_id,
        }
        rendered = [part.format(**substitutions) for part in self.spec.command]

        # Upgrade known presets for reasoning effort, structured streaming & conversation resume
        effort = (self.spec.reasoning_effort or "").strip().lower()
        if self.spec.preset == "antigravity":
            if (
                self.spec.env.get("AGENT_TEAM_AGY_MODEL_PROVIDER") == "gemini"
                and "--settings" not in rendered
            ):
                rendered[1:1] = ["--settings", '{"modelProvider":"gemini"}']
            if effort and "--effort" not in rendered:
                rendered[1:1] = ["--effort", effort]
            if streaming:
                if "--output-format" in rendered:
                    idx = rendered.index("--output-format")
                    if idx + 1 < len(rendered):
                        rendered[idx + 1] = "stream-json"
                else:
                    rendered[1:1] = ["--output-format", "stream-json"]
            if request.session_id and "--conversation" not in rendered:
                rendered[1:1] = ["--conversation", request.session_id]
        elif self.spec.preset == "opencode":
            if self.spec.env.get("XDG_CONFIG_HOME") and "--standalone" not in rendered:
                rendered[1:1] = ["--standalone"]
            run_insert_idx = rendered.index("run") + 1 if "run" in rendered else 1
            if request.allow_file_edits and "--auto" not in rendered:
                rendered[run_insert_idx:run_insert_idx] = ["--auto"]
            if effort and "-m" in rendered:
                idx = rendered.index("-m")
                if idx + 1 < len(rendered) and "#" not in rendered[idx + 1]:
                    rendered[idx + 1] = f"{rendered[idx + 1]}#{effort}"
            if streaming:
                if "--format" not in rendered:
                    rendered[run_insert_idx:run_insert_idx] = ["--format", "json", "--thinking"]
            if request.session_id and "--session" not in rendered:
                rendered[run_insert_idx:run_insert_idx] = ["--session", request.session_id]
        elif self.spec.preset == "claude":
            if effort and "--effort" not in rendered:
                mapped = "max" if effort == "xhigh" else effort
                rendered[1:1] = ["--effort", mapped]
            if streaming:
                if "--output-format" in rendered:
                    idx = rendered.index("--output-format")
                    if idx + 1 < len(rendered):
                        rendered[idx + 1] = "stream-json"
                if "--verbose" not in rendered:
                    rendered.append("--verbose")
            if request.session_id and "--resume" not in rendered:
                rendered[1:1] = ["--resume", request.session_id]
        elif self.spec.preset == "codex":
            if effort and not any("model_reasoning_effort" in part for part in rendered):
                insert_idx = 2 if len(rendered) > 1 and rendered[1] == "exec" else 1
                codex_effort = "high" if effort == "max" else effort
                rendered[insert_idx:insert_idx] = ["-c", f'model_reasoning_effort="{codex_effort}"']

        if self.spec.input_mode == "arg":
            rendered.append(request.prompt)
        return rendered

    def invoke(self, request: AgentRequest) -> AgentResponse:
        started = time.monotonic()
        cancel_event = request.cancel_event
        if cancel_event is not None and cancel_event.is_set():
            return AgentResponse(ok=False, output="", stderr="Cancelled by user.",
                                 exit_code=-2, summary="Cancelled by user")
        streaming = bool(request.on_event is not None and not self.spec.shell) or cancel_event is not None
        structured_stream = streaming and not self.spec.shell and self._supports_streaming_preset()
        argv = self._render_command(request, streaming=structured_stream)

        env = dict(os.environ)
        env.update(self.spec.env)
        if (
            self.spec.preset == "antigravity"
            and self.spec.env.get("AGENT_TEAM_AGY_MODEL_PROVIDER") == "gemini"
            and self.spec.api_key_env
        ):
            resolved_key = os.environ.get(self.spec.api_key_env, "").strip()
            if resolved_key:
                env["GEMINI_API_KEY"] = resolved_key
        env["AGENT_TEAM_ROLE"] = request.role
        env["AGENT_TEAM_TASK_ID"] = request.task_id
        env["AGENT_TEAM_ATTEMPT"] = str(request.attempt)
        env["AGENT_TEAM_PROMPT_FILE"] = str(request.prompt_file)

        stdin_payload = request.prompt if self.spec.input_mode == "stdin" else None

        if streaming:
            return self._invoke_streaming(
                request,
                argv=argv,
                env=env,
                stdin_payload=stdin_payload,
                structured=structured_stream,
                started=started,
            )

        try:
            if self.spec.shell:
                cmd_str = " ".join(argv)
                proc = subprocess.run(
                    cmd_str,
                    cwd=str(request.workdir),
                    input=stdin_payload,
                    text=True,
                    capture_output=True,
                    timeout=self.spec.timeout_seconds,
                    env=env,
                    shell=True,
                    check=False,
                )
            else:
                proc = subprocess.run(
                    argv,
                    cwd=str(request.workdir),
                    input=stdin_payload,
                    text=True,
                    capture_output=True,
                    timeout=self.spec.timeout_seconds,
                    env=env,
                    shell=False,
                    check=False,
                )
        except FileNotFoundError:
            elapsed = round(time.monotonic() - started, 3)
            binary = argv[0] if argv else "(empty)"
            return AgentResponse(
                ok=False,
                output="",
                stderr=(
                    f"CLI binary '{binary}' not found in PATH for agent '{self.spec.name}'. "
                    "Install the tool, update `command`, or switch to an HTTP adapter."
                ),
                exit_code=127,
                duration_seconds=elapsed,
                summary=f"Missing CLI binary '{binary}'",
            )
        except subprocess.TimeoutExpired as exc:
            elapsed = round(time.monotonic() - started, 3)
            return AgentResponse(
                ok=False,
                output=(exc.stdout or "") if isinstance(exc.stdout, str) else "",
                stderr=f"Agent '{self.spec.name}' timed out after {self.spec.timeout_seconds}s.",
                exit_code=-1,
                duration_seconds=elapsed,
                summary=f"Timed out after {self.spec.timeout_seconds}s",
            )

        elapsed = round(time.monotonic() - started, 3)
        ok = proc.returncode == 0
        summary_lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        summary = summary_lines[-1][:200] if summary_lines else f"Completed with exit {proc.returncode}"
        return AgentResponse(
            ok=ok,
            output=proc.stdout,
            stderr=proc.stderr,
            exit_code=proc.returncode,
            duration_seconds=elapsed,
            summary=summary,
            metadata={"argv": argv},
        )

    def _invoke_streaming(
        self,
        request: AgentRequest,
        *,
        argv: list[str],
        env: dict[str, str],
        stdin_payload: str | None,
        structured: bool,
        started: float,
    ) -> AgentResponse:
        emit = request.on_event or (lambda _ev: None)
        try:
            proc = subprocess.Popen(
                " ".join(argv) if self.spec.shell else argv,
                cwd=str(request.workdir),
                stdin=subprocess.PIPE if stdin_payload is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                bufsize=1,
                shell=self.spec.shell,
                start_new_session=os.name == "posix",
            )
        except FileNotFoundError:
            elapsed = round(time.monotonic() - started, 3)
            binary = argv[0] if argv else "(empty)"
            return AgentResponse(
                ok=False,
                output="",
                stderr=(
                    f"CLI binary '{binary}' not found in PATH for agent '{self.spec.name}'. "
                    "Install the tool, update `command`, or switch to an HTTP adapter."
                ),
                exit_code=127,
                duration_seconds=elapsed,
                summary=f"Missing CLI binary '{binary}'",
            )

        def _write_input() -> None:
            if stdin_payload is not None and proc.stdin is not None:
                with suppress(OSError):
                    proc.stdin.write(stdin_payload)
                    proc.stdin.close()

        stdin_thread = threading.Thread(target=_write_input, daemon=True)
        stdin_thread.start()

        stderr_chunks: list[str] = []

        def _drain_stderr() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                stderr_chunks.append(line)

        err_thread = threading.Thread(target=_drain_stderr, daemon=True)
        err_thread.start()

        state: dict[str, Any] = {
            "session_id": request.session_id or "",
            "text_parts": [],
            "reasoning_parts": [],
            "tools": [],
            "usage": {},
            "final_response": "",
            "error_msg": "",
        }
        raw_lines: list[str] = []

        finished = threading.Event()
        stop_reason = ""
        stop_lock = threading.Lock()

        def _terminate(reason: str) -> None:
            nonlocal stop_reason
            with stop_lock:
                if finished.is_set() or stop_reason:
                    return
                stop_reason = reason
                with suppress(OSError):
                    if os.name == "posix":
                        # Only the process group created for this invocation.
                        os.killpg(proc.pid, signal.SIGKILL)
                    elif proc.poll() is None:
                        proc.kill()

        timer = None
        if self.spec.timeout_seconds > 0:
            timer = threading.Timer(self.spec.timeout_seconds, _terminate, args=("timeout",))
            timer.daemon = True
            timer.start()

        def _watch_cancel() -> None:
            while not finished.wait(0.05):
                if request.cancel_event is not None and request.cancel_event.is_set():
                    _terminate("cancelled")
                    return

        watcher = None
        if request.cancel_event is not None:
            watcher = threading.Thread(target=_watch_cancel, daemon=True)
            watcher.start()

        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                raw_lines.append(line)
                stripped = line.strip()
                if not stripped:
                    continue
                if structured and stripped.startswith("{"):
                    try:
                        obj = json.loads(stripped)
                        if isinstance(obj, dict):
                            if self.spec.preset == "antigravity":
                                _parse_antigravity_event(obj, state=state, emit=emit)
                            elif self.spec.preset == "opencode":
                                _parse_opencode_event(obj, state=state, emit=emit)
                            elif self.spec.preset == "claude":
                                _parse_claude_event(obj, state=state, emit=emit)
                            continue
                    except json.JSONDecodeError:
                        pass
                state["text_parts"].append(line)
                emit({"type": "text_delta", "delta": line})
            proc.wait()
        finally:
            finished.set()
            if timer is not None:
                timer.cancel()
            if watcher is not None:
                watcher.join(timeout=1.0)
            stdin_thread.join(timeout=1.0)
            err_thread.join(timeout=2.0)
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    with suppress(OSError):
                        stream.close()

        elapsed = round(time.monotonic() - started, 3)
        stderr_text = "".join(stderr_chunks)
        if stop_reason == "cancelled":
            return AgentResponse(
                ok=False, output=state["final_response"] or "".join(state["text_parts"]),
                stderr="Cancelled by user.", exit_code=-2, duration_seconds=elapsed,
                summary="Cancelled by user", session_id=state["session_id"],
            )
        if stop_reason == "timeout":
            return AgentResponse(
                ok=False,
                output=state["final_response"] or "".join(state["text_parts"]),
                stderr=f"Agent '{self.spec.name}' timed out after {self.spec.timeout_seconds}s.",
                exit_code=-1,
                duration_seconds=elapsed,
                summary=f"Timed out after {self.spec.timeout_seconds}s",
                session_id=state["session_id"],
                reasoning="".join(state["reasoning_parts"]),
                tools=state["tools"],
                usage=state["usage"],
            )

        output_text = (
            state["final_response"]
            if state["final_response"]
            else ("".join(state["text_parts"]) or "".join(raw_lines))
        )
        ok = proc.returncode == 0 and not state["error_msg"]
        if state["error_msg"]:
            stderr_text = (stderr_text + "\n" + state["error_msg"]).strip()
        summary_lines = [ln.strip() for ln in output_text.splitlines() if ln.strip()]
        summary = summary_lines[-1][:200] if summary_lines else f"Completed with exit {proc.returncode}"
        return AgentResponse(
            ok=ok,
            output=output_text,
            stderr=stderr_text,
            exit_code=proc.returncode or 0,
            duration_seconds=elapsed,
            summary=summary,
            metadata={"argv": argv},
            session_id=state["session_id"],
            reasoning="".join(state["reasoning_parts"]),
            tools=state["tools"],
            usage=state["usage"],
        )
