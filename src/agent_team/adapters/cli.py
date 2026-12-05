"""Headless CLI adapter with live streaming (stream-json / json) and session continuation."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import replace
import json
import os
from pathlib import Path
import signal
import subprocess
import threading
import time
from typing import Any, Callable

from agent_team.adapters.base import AgentAdapter, AgentRequest, AgentResponse
from agent_team.models import AgentSpec
from agent_team.opencode_relay import OpenCodeRelayClient
from agent_team.progress import extract_plan_steps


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
            plan_steps = extract_plan_steps(tool_entry)
            if plan_steps:
                emit({"type": "plan", "steps": plan_steps})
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
        plan_steps = extract_plan_steps(tool_entry)
        if plan_steps:
            emit({"type": "plan", "steps": plan_steps})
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
    elif ev_type == "error":
        err = obj.get("error")
        err_msg = ""
        if isinstance(err, dict):
            data = err.get("data") if isinstance(err.get("data"), dict) else {}
            name = str(err.get("name") or "").strip()
            msg = str(data.get("message") or err.get("message") or "").strip()
            status_code = data.get("statusCode") or err.get("statusCode") or data.get("status")
            parts = [p for p in (name, msg) if p]
            err_msg = ": ".join(parts) if parts else json.dumps(err, ensure_ascii=False)
            if status_code and str(status_code) not in err_msg:
                err_msg = f"{err_msg} (status={status_code})"
        elif err:
            err_msg = str(err)
        elif obj.get("message"):
            err_msg = str(obj["message"])
        if err_msg:
            state["error_msg"] = err_msg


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
                plan_steps = extract_plan_steps(tool_entry)
                if plan_steps:
                    emit({"type": "plan", "steps": plan_steps})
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

    def __init__(
        self,
        spec: AgentSpec,
        *,
        relay: OpenCodeRelayClient | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        super().__init__(spec)
        self._relay = (
            relay
            if relay is not None
            else (
                OpenCodeRelayClient.from_config_dict(spec.opencode_relay)
                if spec.preset == "opencode"
                else None
            )
        )
        self._sleep = sleep_fn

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
        raw_effort = (self.spec.reasoning_effort or "").strip()
        effort = raw_effort if self.spec.preset == "opencode" else raw_effort.lower()
        if self.spec.preset == "antigravity":
            agy_settings: dict[str, Any] = {}
            if self.spec.env.get("AGENT_TEAM_AGY_MODEL_PROVIDER") == "gemini":
                agy_settings["modelProvider"] = "gemini"
            if not request.allow_tools:
                agy_settings["permissions"] = {
                    "deny": ["command(*)", "read_file(*)", "write_file(*)", "mcp(*)"]
                }
                if "--mode" in rendered:
                    mode_idx = rendered.index("--mode")
                    if mode_idx + 1 < len(rendered) and rendered[mode_idx + 1] == "auto":
                        rendered[mode_idx + 1] = "plan"
            if agy_settings and "--settings" not in rendered:
                rendered[1:1] = ["--settings", json.dumps(agy_settings, separators=(",", ":"))]
            # agy models lists a selectable ID for every advertised tier.
            # Do not let a stale global tier override a model-specific ID.
            model_id = (self.spec.model or "").strip().lower()
            model_has_variant = model_id.endswith(("-low", "-medium", "-high", "-xhigh", "-max"))
            if effort and not model_id and "--effort" not in rendered:
                rendered[1:1] = ["--effort", effort]
            if model_has_variant and "--effort" in rendered:
                i = rendered.index("--effort")
                del rendered[i:i+2]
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
            if not request.allow_tools and "--tools" not in rendered:
                rendered[1:1] = ["--tools", ""]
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

    def _build_env(self, request: AgentRequest) -> dict[str, str]:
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
        return env

    def _invoke_once(
        self,
        request: AgentRequest,
        *,
        streaming: bool,
        structured_stream: bool,
        env: dict[str, str],
        started: float,
    ) -> AgentResponse:
        argv = self._render_command(request, streaming=structured_stream)
        run_env = dict(env)
        if self.spec.preset == "opencode" and self._relay is not None:
            argv, run_env = self._relay.prepare_env_and_argv(argv, run_env)

        stdin_payload = request.prompt if self.spec.input_mode == "stdin" else None

        if not self.spec.shell:
            return self._invoke_streaming(
                request,
                argv=argv,
                env=run_env,
                stdin_payload=stdin_payload,
                structured=structured_stream,
                started=started,
            )

        sub_timeout = self.spec.timeout_seconds if self.spec.timeout_seconds > 0 else None
        try:
            if self.spec.shell:
                cmd_str = " ".join(argv)
                proc = subprocess.run(
                    cmd_str,
                    cwd=str(request.workdir),
                    input=stdin_payload,
                    text=True,
                    capture_output=True,
                    timeout=sub_timeout,
                    env=run_env,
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
                    timeout=sub_timeout,
                    env=run_env,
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

    def invoke(self, request: AgentRequest) -> AgentResponse:
        started = time.monotonic()
        if request.cancel_event is not None and request.cancel_event.is_set():
            return AgentResponse(
                ok=False,
                output="",
                stderr="Cancelled by user.",
                exit_code=-2,
                duration_seconds=0.0,
                summary="Cancelled by user",
                session_id=request.session_id or "",
            )
        streaming = bool(request.on_event is not None and not self.spec.shell)
        structured_stream = streaming and self._supports_streaming_preset()
        env = self._build_env(request)

        resp = self._invoke_once(
            request,
            streaming=streaming,
            structured_stream=structured_stream,
            env=env,
            started=started,
        )

        if (
            resp.ok
            or resp.exit_code == -2
            or (request.cancel_event is not None and request.cancel_event.is_set())
            or self.spec.preset != "opencode"
            or self._relay is None
            or not self._relay.is_active()
        ):
            return resp

        # When opencode executes through opencode-shim.sh with client/run_retry.py,
        # the relay shim itself already performed rotation, session rebind, retries,
        # and cleanup rotation universally — do not stack a second retry loop on top.
        executed_argv = resp.metadata.get("argv") if isinstance(resp.metadata, dict) else None
        if isinstance(executed_argv, list) and self._relay.shim_handles_run_retry(executed_argv, env):
            return resp

        if not self._relay.is_quota_text(f"{resp.stderr}\n{resp.output}"):
            return resp

        max_retries = self._relay.max_retries()
        if max_retries <= 0:
            return resp

        rebind_after = self._relay.rebind_after()
        emit = request.on_event or (lambda _ev: None)
        session_id = resp.session_id or request.session_id
        acc_tools = list(resp.tools)
        acc_reasoning = [resp.reasoning] if resp.reasoning else []
        last_usage = dict(resp.usage)
        rotations = 0
        rebound = False
        consecutive_failures = 0

        xdg_data = env.get("XDG_DATA_HOME", "").strip()
        standalone_db = (Path(xdg_data) / "opencode" / "opencode.db") if xdg_data else None
        # Per-invocation owner so parallel workers deduplicate with each other
        # (`last["owner"] != owner`), while repeated retries by this same worker
        # still rotate off its own failed /64 block.
        owner = f"agent-team:{request.role}:{request.task_id}:{os.getpid()}:{threading.get_ident()}"
        aborted_on_rotate_fail = False

        for attempt in range(1, max_retries + 1):
            consecutive_failures += 1

            rebind_note = ""
            if (
                rebind_after > 0
                and consecutive_failures >= rebind_after
                and not rebound
                and session_id
            ):
                ok_rb, rb_detail = self._relay.rebind_session(session_id, db_path=standalone_db)
                rebound = True
                rebind_note = f" | rebind: {'ok' if ok_rb else 'fail'} ({rb_detail})"
                self._relay.log(
                    f"quota task={request.task_id}; rebind session={session_id} "
                    f"ok={ok_rb}: {rb_detail} (attempt {attempt}/{max_retries})"
                )

            ok_rot, rot_detail, reused = self._relay.coordinated_rotate(owner=owner)
            if ok_rot:
                rotations += 1
            self._relay.log(
                f"quota task={request.task_id}; rotate ok={ok_rot} reused={reused}: "
                f"{rot_detail} (attempt {attempt}/{max_retries})"
            )

            rot_status = "reused" if reused else ("ok" if ok_rot else "fail")
            notice = (
                f"\n[opencode-relay] cuota alcanzada; rotación /64 {rot_status} "
                f"({rot_detail}){rebind_note} — "
                + (
                    f"reintentando ({attempt}/{max_retries})...\n"
                    if ok_rot
                    else "abortando reintentos (relay inaccesible).\n"
                )
            )
            acc_reasoning.append(notice)
            if streaming:
                emit({"type": "reasoning_delta", "delta": notice})

            if not ok_rot:
                aborted_on_rotate_fail = True
                break

            delay = self._relay.retry_delay(attempt)
            if delay > 0:
                self._sleep(delay)

            retry_req = (
                replace(request, session_id=session_id, prompt="continue")
                if session_id
                else request
            )
            resp = self._invoke_once(
                retry_req,
                streaming=streaming,
                structured_stream=structured_stream,
                env=env,
                started=started,
            )
            if resp.session_id:
                session_id = resp.session_id
            if resp.tools:
                acc_tools.extend(resp.tools)
            if resp.reasoning:
                acc_reasoning.append(resp.reasoning)
            if resp.usage:
                last_usage = dict(resp.usage)

            if resp.ok or not self._relay.is_quota_text(f"{resp.stderr}\n{resp.output}"):
                break
        else:
            if not aborted_on_rotate_fail:
                # Exhausted retries on quota errors: perform a cleanup rotation so the
                # contaminated /64 block is not left active for subsequent runs.
                ok_clean, clean_detail, clean_reused = self._relay.coordinated_rotate(owner=owner)
                if ok_clean:
                    rotations += 1
                self._relay.log(
                    f"quota task={request.task_id}; retries exhausted; cleanup rotate "
                    f"ok={ok_clean} reused={clean_reused}: {clean_detail}"
                )

        meta = dict(resp.metadata)
        meta["relay_rotations"] = rotations
        meta["relay_rebound"] = rebound
        return replace(
            resp,
            duration_seconds=round(time.monotonic() - started, 3),
            session_id=session_id,
            reasoning="".join(acc_reasoning),
            tools=acc_tools,
            usage=last_usage,
            metadata=meta,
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
                argv,
                cwd=str(request.workdir),
                stdin=subprocess.PIPE if stdin_payload is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                bufsize=1,
                start_new_session=(os.name == "posix"),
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

        stdin_thread: threading.Thread | None = None
        if stdin_payload is not None and proc.stdin is not None:
            pipe = proc.stdin
            payload = stdin_payload

            def _feed_stdin() -> None:
                with suppress(BrokenPipeError, OSError):
                    pipe.write(payload)
                    pipe.close()

            stdin_thread = threading.Thread(target=_feed_stdin, daemon=True)
            stdin_thread.start()

        last_activity = [time.monotonic()]
        stderr_chunks: list[str] = []

        def _drain_stderr() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                last_activity[0] = time.monotonic()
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

        timeout_lock = threading.Lock()
        timeout_reason = [""]

        def _terminate_proc_tree(reason: str) -> None:
            with timeout_lock:
                if proc.poll() is not None:
                    return
                if not timeout_reason[0]:
                    timeout_reason[0] = reason
            if os.name == "posix":
                with suppress(OSError):
                    os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=1.5)
                    return
                except subprocess.TimeoutExpired:
                    pass
                with suppress(OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
            else:
                with suppress(OSError):
                    proc.kill()

        wall_timer: threading.Timer | None = None
        if self.spec.timeout_seconds > 0:
            wall_timer = threading.Timer(
                self.spec.timeout_seconds,
                _terminate_proc_tree,
                args=("wall",),
            )
            wall_timer.daemon = True
            wall_timer.start()

        stop_watchdog = threading.Event()
        watchdog_thread: threading.Thread | None = None
        cancel_ev = request.cancel_event
        if self.spec.idle_timeout_seconds > 0 or cancel_ev is not None:
            idle_limit = float(self.spec.idle_timeout_seconds) if self.spec.idle_timeout_seconds > 0 else 0.0
            poll_secs = 0.1 if cancel_ev is not None else min(1.0, max(0.05, idle_limit / 4.0))

            def _watch_idle() -> None:
                while not stop_watchdog.wait(poll_secs):
                    if proc.poll() is not None:
                        return
                    if cancel_ev is not None and cancel_ev.is_set():
                        _terminate_proc_tree("cancelled")
                        return
                    if idle_limit > 0.0 and (time.monotonic() - last_activity[0]) >= idle_limit:
                        _terminate_proc_tree("idle")
                        return

            watchdog_thread = threading.Thread(target=_watch_idle, daemon=True)
            watchdog_thread.start()

        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                last_activity[0] = time.monotonic()
                raw_lines.append(line)
                stripped = line.strip()
                if not stripped:
                    if not structured:
                        state["text_parts"].append(line)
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
            stop_watchdog.set()
            if wall_timer is not None:
                wall_timer.cancel()
            if watchdog_thread is not None:
                watchdog_thread.join(timeout=2.0)
            if stdin_thread is not None:
                stdin_thread.join(timeout=1.0)
            err_thread.join(timeout=2.0)
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    with suppress(OSError):
                        stream.close()

        elapsed = round(time.monotonic() - started, 3)
        stderr_text = "".join(stderr_chunks)
        if timeout_reason[0] == "cancelled":
            return AgentResponse(
                ok=False,
                output=state["final_response"] or "".join(state["text_parts"]),
                stderr="Cancelled by user.",
                exit_code=-2,
                duration_seconds=elapsed,
                summary="Cancelled by user",
                session_id=state["session_id"],
                reasoning="".join(state["reasoning_parts"]),
                tools=state["tools"],
                usage=state["usage"],
            )
        if timeout_reason[0] == "idle":
            return AgentResponse(
                ok=False,
                output=state["final_response"] or "".join(state["text_parts"]),
                stderr=(
                    f"Agent '{self.spec.name}' stalled with no output for "
                    f"{self.spec.idle_timeout_seconds}s (idle timeout)."
                ),
                exit_code=-1,
                duration_seconds=elapsed,
                summary=f"Idle timeout after {self.spec.idle_timeout_seconds}s without output",
                session_id=state["session_id"],
                reasoning="".join(state["reasoning_parts"]),
                tools=state["tools"],
                usage=state["usage"],
            )
        if timeout_reason[0] == "wall":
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
