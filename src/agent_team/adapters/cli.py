"""Headless CLI adapter supporting any local coding agent executable."""

from __future__ import annotations

import os
import subprocess
import time

from agent_team.adapters.base import AgentAdapter, AgentRequest, AgentResponse


class CLIAdapter(AgentAdapter):
    """Runs a local headless coding agent CLI inside a task worktree."""

    def _render_command(self, request: AgentRequest) -> list[str]:
        substitutions = {
            "prompt_file": str(request.prompt_file),
            "workdir": str(request.workdir),
            "model": self.spec.model or "",
            "role": request.role,
            "task_id": request.task_id,
        }
        rendered = [part.format(**substitutions) for part in self.spec.command]
        if self.spec.input_mode == "arg":
            rendered.append(request.prompt)
        return rendered

    def invoke(self, request: AgentRequest) -> AgentResponse:
        started = time.monotonic()
        argv = self._render_command(request)
        env = dict(os.environ)
        env.update(self.spec.env)
        env["AGENT_TEAM_ROLE"] = request.role
        env["AGENT_TEAM_TASK_ID"] = request.task_id
        env["AGENT_TEAM_ATTEMPT"] = str(request.attempt)
        env["AGENT_TEAM_PROMPT_FILE"] = str(request.prompt_file)

        stdin_payload = request.prompt if self.spec.input_mode == "stdin" else None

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
        summary = summary_lines[-1][:200] if summary_lines else (
            f"Completed with exit {proc.returncode}"
        )
        return AgentResponse(
            ok=ok,
            output=proc.stdout,
            stderr=proc.stderr,
            exit_code=proc.returncode,
            duration_seconds=elapsed,
            summary=summary,
            metadata={"argv": argv},
        )
