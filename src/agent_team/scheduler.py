"""DAG validation, isolated worktree task execution, escalation, and parallel scheduling."""

from __future__ import annotations

import threading
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from agent_team import git_ops
from agent_team.adapters import AgentRequest, create_adapter
from agent_team.models import (
    AgentSpec,
    AttemptRecord,
    RunState,
    TaskSpec,
    TaskState,
    TeamConfig,
    utc_now_iso,
)
from agent_team.prompts import (
    OutputParseError,
    build_reviewer_brief,
    collect_repo_snapshot,
    load_role_prompt,
    parse_review_result,
)
from agent_team.progress import collect_worktree_file_stats, format_file_stats_brief
from agent_team.state import RunStore
from agent_team.verifier import run_verification, validate_worktree_changes

LogCallback = Callable[[str], None]
OrchestratorEventCallback = Callable[[str, dict[str, Any]], None]


class DAGError(ValueError):
    """Raised when a task plan contains cycles or invalid dependencies."""


def validate_dag(tasks: list[TaskSpec]) -> list[str]:
    """Validate task dependencies and return a topological task ID ordering."""
    by_id = {t.id: t for t in tasks}
    in_degree: dict[str, int] = {t.id: 0 for t in tasks}
    dependents: dict[str, list[str]] = {t.id: [] for t in tasks}

    for task in tasks:
        for dep in task.depends_on:
            if dep == task.id:
                raise DAGError(f"Task '{task.id}' cannot depend on itself.")
            if dep not in by_id:
                raise DAGError(f"Task '{task.id}' depends on unknown task '{dep}'.")
            in_degree[task.id] += 1
            dependents[dep].append(task.id)

    queue: deque[str] = deque(tid for tid, deg in in_degree.items() if deg == 0)
    order: list[str] = []
    while queue:
        current = queue.popleft()
        order.append(current)
        for nxt in dependents[current]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if len(order) != len(tasks):
        cyclic = sorted(tid for tid, deg in in_degree.items() if deg > 0)
        raise DAGError(f"Cycle detected in task DAG involving: {', '.join(cyclic)}.")

    return order


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _string_items(value: Any) -> list[str]:
    """Normalize an optional list-like task field into a list of non-empty strings."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    items: list[str] = []
    try:
        iterator = iter(value)
    except TypeError:
        iterator = iter([value])
    for item in iterator:
        if item is None:
            continue
        text = str(item).strip()
        if text:
            items.append(text)
    return items


def _first_meaningful_line(text: Any, max_chars: int = 200) -> str:
    """Return the first non-empty, non-decorative line of `text`, capped at `max_chars`."""
    limit = max(0, int(max_chars))
    if limit == 0:
        return ""
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line or not any(char.isalnum() for char in line):
            continue
        return line[:limit]
    return ""


def _files_from_diff(diff_text: str) -> list[str]:
    """Extract unique relative paths from an already-computed unified diff."""
    paths: list[str] = []
    seen: set[str] = set()
    for raw_line in str(diff_text or "").splitlines():
        line = raw_line.rstrip()
        candidate = ""
        if line.startswith("+++ b/"):
            candidate = line[len("+++ b/") :]
        elif line.startswith("diff --git "):
            payload = line[len("diff --git ") :]
            marker = payload.rfind(" b/")
            if marker >= 0:
                candidate = payload[marker + len(" b/") :]
        candidate = candidate.strip()
        if not candidate or candidate == "/dev/null" or candidate in seen:
            continue
        seen.add(candidate)
        paths.append(candidate)
    return paths


def _task_note_fields(
    *,
    task_id: str,
    task_title: str,
    worker_role: str,
    outcome: str,
    attempt: int,
    sha: str = "",
    summary: str = "",
    files_changed: list[str] | None = None,
    verify_passed: bool | None = None,
) -> dict[str, Any]:
    """Build the structured identity/outcome fields shared by scheduler team notes."""
    return {
        "task_id": str(task_id),
        "task_title": str(task_title or ""),
        "worker_role": str(worker_role or ""),
        "outcome": str(outcome),
        "attempt": int(attempt),
        "sha": str(sha or ""),
        "summary": _first_meaningful_line(summary),
        "files_changed": list(files_changed or []),
        "verify_passed": verify_passed,
    }


def render_task_prompt(
    role_text: str,
    task,
    *,
    feedback: str = "",
    escalation_context: str = "",
) -> str:
    """Render a role prompt and the complete task contract for a worker/escalator attempt."""
    task_id = str(getattr(task, "id", "") or "").strip()
    title = str(getattr(task, "title", "") or "").strip()
    worker_role = str(getattr(task, "worker_role", "") or "").strip()
    effort = str(getattr(task, "effort", "") or "").strip()
    description = str(getattr(task, "description", "") or "").strip()
    depends_on = _string_items(getattr(task, "depends_on", None))
    scope_files = _string_items(getattr(task, "scope_files", None))
    acceptance_criteria = _string_items(getattr(task, "acceptance_criteria", None))
    verify_cmds = _string_items(getattr(task, "verify_cmds", None))

    contract: list[str] = []
    if task_id:
        contract.append(f"- id: {task_id}")
    if title:
        contract.append(f"- title: {title}")
    if worker_role:
        contract.append(f"- worker_role: {worker_role}")
    if effort:
        contract.append(f"- effort: {effort}")
    if description:
        contract.append(f"- description: {description}")
    if depends_on:
        contract.append(f"- depends_on: {', '.join(depends_on)}")
    if scope_files:
        contract.append("- scope_files:")
        contract.extend(f"  - {path}" for path in scope_files)
    if acceptance_criteria:
        contract.append("- acceptance_criteria:")
        contract.extend(f"  - {criterion}" for criterion in acceptance_criteria)
    if verify_cmds:
        contract.append("- verify_cmds:")
        contract.extend(f"  - `{cmd}`" for cmd in verify_cmds)

    parts: list[str] = []
    role = str(role_text or "")
    if role.strip():
        parts.append(role)
    contract_section = "## Task contract"
    if contract:
        contract_section += "\n" + "\n".join(contract)
    parts.append(contract_section)
    feedback_text = str(feedback or "").strip()
    if feedback_text:
        parts.append(f"## Feedback\n{feedback_text}")
    escalation_text = str(escalation_context or "")
    if escalation_text.strip():
        parts.append(escalation_text)
    return "\n\n".join(parts)


def _truncate_keep_tail(text: str, max_chars: int) -> str:
    limit = max(0, int(max_chars))
    if len(text) <= limit:
        return text
    dropped = len(text) - limit
    tail = text[-limit:] if limit else ""
    marker = f"[... truncated {dropped} chars ...]"
    return f"{marker}\n{tail}" if tail else marker


def render_escalation_context(
    verifier_output: str,
    diff: str,
    max_chars: int = 8000,
) -> str:
    """Render a failed attempt's verifier output and diff for an escalating agent."""
    verifier = str(verifier_output or "")
    diff_text = str(diff or "")
    if not verifier.strip() and not diff_text.strip():
        return ""

    sections: list[str] = []
    if verifier.strip():
        sections.append(
            "## Previous attempt: verifier output\n"
            f"```\n{_truncate_keep_tail(verifier, max_chars)}\n```"
        )
    if diff_text.strip():
        sections.append(
            "## Previous attempt: diff\n"
            f"```diff\n{_truncate_keep_tail(diff_text, max_chars)}\n```"
        )
    return "\n\n".join(sections)


def _render_attempt_prompt(
    *,
    role_prompt: str,
    goal: str,
    task: TaskSpec,
    verify_cmds: list[str],
    spec_markdown: str = "",
    feedback: str = "",
    previous_diff: str = "",
    escalation_context: str = "",
    include_http_file_protocol: bool = False,
    repo_snapshot: str = "",
) -> str:
    """Assemble the full worker/escalator brief around the shared task contract."""
    prompt_task = task
    if list(verify_cmds) != list(task.verify_cmds):
        prompt_task = replace(task, verify_cmds=list(verify_cmds))

    parts = [
        render_task_prompt(
            role_prompt,
            prompt_task,
            feedback=feedback,
            escalation_context=escalation_context,
        )
    ]
    if goal.strip():
        parts.append(f"# Overall Goal\n{goal}")
    if spec_markdown.strip():
        parts.append(f"# Technical Specification\n{spec_markdown.strip()}")
    if previous_diff.strip() and not escalation_context.strip():
        parts.append(f"# Current Worktree Diff\n```diff\n{previous_diff[:8000]}\n```")
    if repo_snapshot.strip():
        parts.append(repo_snapshot)

    if include_http_file_protocol:
        parts.append(
            "# Required File Edit Output Format (HTTP Mode)\n"
            "You cannot invoke local shell tools directly in this mode. Return ONLY a JSON object "
            "describing the exact file mutations to apply inside the worktree:\n"
            "```json\n"
            "{\n"
            '  "summary": "Brief description of changes made",\n'
            '  "files": [\n'
            "    {\n"
            '      "path": "relative/path/to/file.py",\n'
            '      "action": "write",\n'
            '      "content": "complete new file contents"\n'
            "    }\n"
            "  ]\n"
            "}\n"
            "```\n"
            "Valid actions are `write` (create/overwrite file) and `delete` (remove file). "
            "All paths MUST be relative to the repository root."
        )
    else:
        parts.append(
            "# Execution Instructions\n"
            "Apply the required code changes directly in the current working directory. "
            "Do not modify unrelated files or push git branches. At the end, provide a brief summary of what changed."
        )

    return "\n\n".join(parts) + "\n"


class TaskExecutor:
    """Executes a single task in an isolated git worktree with verification, escalation, and review."""

    def __init__(
        self,
        *,
        repo_root: Path,
        config: TeamConfig,
        store: RunStore,
        state: RunState,
        git_lock: threading.Lock,
        log: LogCallback,
        on_event: OrchestratorEventCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self.repo_root = repo_root
        self.config = config
        self.store = store
        self.state = state
        self.git_lock = git_lock
        self.log = log
        self.on_event = on_event
        self.cancel_event = cancel_event

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.on_event is not None:
            self.on_event(event_type, payload)

    def _resolve_agent_for_attempt(
        self,
        attempt: int,
        forced_agent: AgentSpec | None = None,
    ) -> tuple[str, AgentSpec]:
        if forced_agent is not None:
            return "worker", forced_agent

        if attempt > self.config.escalate_after and "escalator" in self.config.roles:
            return "escalator", self.config.agent_for_role("escalator")
        return "worker", self.config.agent_for_role("worker")

    def execute_task(
        self,
        task_id: str,
        *,
        start_ref: str,
        merge_into_integration: bool = True,
        forced_agent: AgentSpec | None = None,
        review_override: bool | None = None,
    ) -> TaskState:
        """Run attempts for `task_id` until it passes verify + review or hits max_attempts."""
        task_state = self.state.tasks[task_id]
        task_spec = task_state.spec
        branch = task_state.branch or f"agent-team/{self.state.run_id}/{task_id}"
        worktree_path = (
            Path(task_state.worktree_path)
            if task_state.worktree_path
            else (self.repo_root / self.config.worktree_root / self.state.run_id / task_id).resolve()
        )

        with self.git_lock:
            git_ops.create_worktree(self.repo_root, worktree_path, branch, start_ref)
            task_state.branch = branch
            task_state.worktree_path = str(worktree_path)
            task_state.status = "running"
            self.store.save_state(self.state)

        task_aid = f"task:{task_id}"
        verify_cmds = _dedupe_preserve_order(self.config.verify_cmds + task_spec.verify_cmds)
        review_enabled = (
            self.config.review_enabled if review_override is None else review_override
        )
        per_task_review = bool(review_enabled and "reviewer" in self.config.roles)
        task_started_iso = utc_now_iso()
        self._emit(
            "task_registered",
            {
                "task_id": task_id,
                "title": task_spec.title,
                "worker_role": task_spec.worker_role,
                "depends_on": list(task_spec.depends_on),
                "acceptance_criteria": list(task_spec.acceptance_criteria),
                "effort": task_spec.effort,
                "branch": branch,
                "worktree": str(worktree_path),
                "base_ref": start_ref,
                "brief": task_spec.description,
                "scope_files": task_spec.scope_files,
                "has_verify": bool(verify_cmds),
                "per_task_review": per_task_review,
                "max_attempts": self.config.max_attempts,
                "started_at": task_started_iso,
                "status": "working",
                "phase": "implementing",
                "detail": "Preparando worktree…",
            },
        )

        previous_feedback = task_state.attempts[-1].feedback if task_state.attempts else ""
        previous_verifier_output = ""
        if task_state.attempts and task_state.attempts[-1].status == "verify_failed":
            previous_verifier_output = task_state.attempts[-1].feedback.removeprefix(
                "Verification failed:\n"
            )
        start_attempt = len(task_state.attempts) + 1

        for attempt in range(start_attempt, self.config.max_attempts + 1):
            if self.cancel_event is not None and self.cancel_event.is_set():
                task_state.status = "cancelled"
                task_state.last_error = "Cancelled by user."
                with self.git_lock:
                    self.store.save_state(self.state)
                self._emit(
                    "agent_status",
                    {
                        "agent_id": task_aid,
                        "status": "cancelled",
                        "phase": "cancelled",
                        "detail": "Cancelado",
                        "finished_at": utc_now_iso(),
                    },
                )
                return task_state
            role, agent_spec = self._resolve_agent_for_attempt(attempt, forced_agent=forced_agent)
            adapter = create_adapter(agent_spec)
            started_iso = utc_now_iso()
            started_mono = time.monotonic()

            if role == "escalator" and attempt == self.config.escalate_after + 1:
                self.log(
                    f"[{task_id}] Escalating after {self.config.escalate_after} failed attempt(s) "
                    f"-> agent '{agent_spec.name}' (attempt {attempt}/{self.config.max_attempts})"
                )
            else:
                self.log(
                    f"[{task_id}] Running role '{role}' via agent '{agent_spec.name}' "
                    f"(attempt {attempt}/{self.config.max_attempts})"
                )

            role_prompt = load_role_prompt(role, self.repo_root, self.config.roles_dir)
            prev_diff = git_ops.get_worktree_diff(worktree_path, base_ref="HEAD") if attempt > 1 else ""
            snapshot = (
                collect_repo_snapshot(worktree_path, scope_files=task_spec.scope_files)
                if adapter.uses_http_file_protocol
                else ""
            )
            escalation_context = (
                render_escalation_context(previous_verifier_output, prev_diff)
                if role == "escalator"
                else ""
            )
            brief = _render_attempt_prompt(
                role_prompt=role_prompt,
                goal=self.state.goal,
                task=task_spec,
                verify_cmds=verify_cmds,
                spec_markdown=self.state.spec_markdown,
                feedback=previous_feedback,
                previous_diff=prev_diff,
                escalation_context=escalation_context,
                include_http_file_protocol=adapter.uses_http_file_protocol,
                repo_snapshot=snapshot,
            )

            prompt_key = f"{task_id}-attempt-{attempt}-{role}"
            prompt_file = self.store.write_prompt(self.state.run_id, prompt_key, brief)
            self._emit(
                "agent_status",
                {
                    "agent_id": task_aid,
                    "spec_name": agent_spec.name,
                    "status": "working",
                    "phase": "implementing",
                    "attempt": attempt,
                    "max_attempts": self.config.max_attempts,
                    "started_at": started_iso,
                    "has_verify": bool(verify_cmds),
                    "per_task_review": per_task_review,
                    "detail": (
                        f"Escalado a {agent_spec.name} · intento {attempt}/{self.config.max_attempts}"
                        if role == "escalator"
                        else f"Implementando · intento {attempt}/{self.config.max_attempts}"
                    ),
                    "brief": brief,
                },
            )
            self._emit(
                "team_note",
                {
                    "sender_id": task_aid,
                    "kind": "task_started",
                    "content": "",
                    **_task_note_fields(
                        task_id=task_id,
                        task_title=task_spec.title,
                        worker_role=task_spec.worker_role,
                        outcome="started",
                        attempt=attempt,
                    ),
                },
            )
            if role == "escalator" and attempt == self.config.escalate_after + 1:
                last_attempt = task_state.attempts[-1] if task_state.attempts else None
                self._emit(
                    "team_note",
                    {
                        "sender_id": task_aid,
                        "content": f"Escalando `{task_id}` a `{agent_spec.name}` tras {self.config.escalate_after} intento(s) fallido(s).",
                        **_task_note_fields(
                            task_id=task_id,
                            task_title=task_spec.title,
                            worker_role=task_spec.worker_role,
                            outcome="escalated",
                            attempt=attempt,
                            sha=task_state.commit_sha,
                            summary=last_attempt.summary if last_attempt else "",
                            files_changed=_files_from_diff(prev_diff),
                            verify_passed=last_attempt.verify_passed if last_attempt else None,
                        ),
                    },
                )
            req = AgentRequest(
                role=role,
                prompt=brief,
                prompt_file=prompt_file,
                workdir=worktree_path,
                task_id=task_id,
                attempt=attempt,
                allow_file_edits=True,
                on_event=(
                    (lambda ev: self._emit("agent_stream", {"agent_id": task_aid, "event": ev}))
                    if self.on_event is not None
                    else None
                ),
                cancel_event=self.cancel_event,
            )
            resp = adapter.invoke(req)
            if self.cancel_event is not None and self.cancel_event.is_set():
                task_state.status = "cancelled"
                task_state.last_error = "Cancelled by user."
                with self.git_lock:
                    self.store.save_state(self.state)
                self._emit(
                    "agent_status",
                    {
                        "agent_id": task_aid,
                        "status": "cancelled",
                        "phase": "cancelled",
                        "detail": "Cancelado",
                        "finished_at": utc_now_iso(),
                    },
                )
                return task_state
            with self.git_lock:
                self.state.record_usage(role, resp.usage)
            output_file = self.store.write_output(
                self.state.run_id,
                prompt_key,
                f"=== STDOUT ===\n{resp.output}\n\n=== STDERR ===\n{resp.stderr}\n",
            )

            if not resp.ok:
                feedback = f"Agent execution error ({agent_spec.name}): {resp.stderr or resp.summary}"
                record = AttemptRecord(
                    attempt=attempt,
                    role=role,
                    agent_name=agent_spec.name,
                    status="adapter_error",
                    started_at=started_iso,
                    finished_at=utc_now_iso(),
                    duration_seconds=round(time.monotonic() - started_mono, 3),
                    summary=resp.summary,
                    verify_passed=False,
                    review_approved=None,
                    feedback=feedback,
                    prompt_file=str(prompt_file),
                    output_file=str(output_file),
                )
                task_state.attempts.append(record)
                task_state.last_error = feedback
                previous_feedback = feedback
                previous_verifier_output = ""
                self.store.save_state(self.state)
                self._emit(
                    "task_attempt",
                    {
                        "task_id": task_id,
                        "agent_id": task_aid,
                        "attempt": record.to_dict(),
                        "file_stats": collect_worktree_file_stats(worktree_path, base_ref=start_ref),
                    },
                )
                self.log(f"[{task_id}] Attempt {attempt} adapter error: {resp.summary}")
                continue

            # Deterministic 0-token guardrail: verify non-empty changes & scope_files boundary
            if self.config.enforce_scope and task_spec.scope_files:
                changed_files = git_ops.list_changed_files(worktree_path, base_ref="HEAD")
                scope_ok, scope_feedback = validate_worktree_changes(
                    changed_files,
                    task_spec.scope_files,
                    require_changes=True,
                    enforce_scope=True,
                )
                if not scope_ok:
                    record = AttemptRecord(
                        attempt=attempt,
                        role=role,
                        agent_name=agent_spec.name,
                        status="scope_failed",
                        started_at=started_iso,
                        finished_at=utc_now_iso(),
                        duration_seconds=round(time.monotonic() - started_mono, 3),
                        summary=scope_feedback[:200],
                        verify_passed=False,
                        review_approved=None,
                        feedback=scope_feedback,
                        prompt_file=str(prompt_file),
                        output_file=str(output_file),
                    )
                    task_state.attempts.append(record)
                    task_state.last_error = scope_feedback
                    previous_feedback = scope_feedback
                    previous_verifier_output = ""
                    self.store.save_state(self.state)
                    self._emit(
                        "task_attempt",
                        {
                            "task_id": task_id,
                            "agent_id": task_aid,
                            "attempt": record.to_dict(),
                            "file_stats": collect_worktree_file_stats(worktree_path, base_ref=start_ref),
                        },
                    )
                    self.log(f"[{task_id}] Attempt {attempt} failed scope check: {scope_feedback[:160]}")
                    continue

            # Objective verification harness
            self._emit(
                "agent_status",
                {
                    "agent_id": task_aid,
                    "status": "verifying",
                    "phase": "verifying",
                    "attempt": attempt,
                    "max_attempts": self.config.max_attempts,
                    "detail": (
                        f"Verificando ({len(verify_cmds)} cmd)…"
                        if verify_cmds
                        else "Sin verificaciones"
                    ),
                },
            )

            def _on_verify_progress(vev: dict[str, Any]) -> None:
                vtype = vev.get("type")
                idx = int(vev.get("index", 1))
                tot = int(vev.get("total", 1))
                cmd_raw = " ".join(str(vev.get("command", "")).split())
                short_cmd = (cmd_raw[:36].rstrip() + "…") if len(cmd_raw) > 36 else cmd_raw
                if vtype == "verify_cmd_start":
                    self._emit(
                        "agent_status",
                        {
                            "agent_id": task_aid,
                            "status": "verifying",
                            "phase": "verifying",
                            "detail": f"Verificando {idx}/{tot}: {short_cmd}",
                        },
                    )
                elif vtype == "verify_output":
                    self._emit(
                        "agent_heartbeat",
                        {
                            "agent_id": task_aid,
                            "detail": str(vev.get("line", ""))[:120],
                        },
                    )
                elif vtype == "verify_cmd_done":
                    passed_cmd = bool(vev.get("passed"))
                    dur_cmd = float(vev.get("duration_seconds", 0.0))
                    self._emit(
                        "agent_activity",
                        {
                            "agent_id": task_aid,
                            "kind": "verify",
                            "summary": (
                                f"Verificación OK: {short_cmd} ({dur_cmd:.1f}s)"
                                if passed_cmd
                                else f"Verificación falló: {short_cmd} (exit {vev.get('exit_code')})"
                            ),
                            "ok": passed_cmd,
                            "target": cmd_raw,
                        },
                    )

            verify_res = run_verification(
                worktree_path,
                verify_cmds,
                timeout_seconds=self.config.verify_timeout_seconds,
                on_progress=_on_verify_progress if self.on_event is not None else None,
                cancel_event=self.cancel_event,
            )
            self.store.write_output(
                self.state.run_id,
                f"{task_id}-attempt-{attempt}-verify",
                verify_res.summary + "\n\n" + verify_res.failure_report(),
            )
            if verify_res.passed:
                previous_verifier_output = verify_res.summary
            else:
                previous_verifier_output = (
                    f"{verify_res.summary}\n\n{verify_res.failure_report()}".strip()
                )

            if not verify_res.passed:
                feedback = f"Verification failed:\n{verify_res.failure_report()}"
                record = AttemptRecord(
                    attempt=attempt,
                    role=role,
                    agent_name=agent_spec.name,
                    status="verify_failed",
                    started_at=started_iso,
                    finished_at=utc_now_iso(),
                    duration_seconds=round(time.monotonic() - started_mono, 3),
                    summary=verify_res.summary,
                    verify_passed=False,
                    review_approved=None,
                    feedback=feedback,
                    prompt_file=str(prompt_file),
                    output_file=str(output_file),
                )
                task_state.attempts.append(record)
                task_state.last_error = verify_res.summary
                previous_feedback = feedback
                self.store.save_state(self.state)
                self._emit(
                    "task_attempt",
                    {
                        "task_id": task_id,
                        "agent_id": task_aid,
                        "attempt": record.to_dict(),
                        "file_stats": collect_worktree_file_stats(worktree_path, base_ref=start_ref),
                    },
                )
                self.log(f"[{task_id}] Attempt {attempt} failed verification: {verify_res.summary}")
                continue

            # Capture full diff for audit and fresh-context review
            diff_text = git_ops.get_worktree_diff(worktree_path, base_ref="HEAD")
            self.store.write_diff(self.state.run_id, f"{task_id}-attempt-{attempt}", diff_text)

            review_approved: bool | None = None
            if review_enabled and "reviewer" in self.config.roles:
                if not diff_text.strip():
                    review_approved = True
                    self.log(f"[{task_id}] Skipped per-task review (empty diff).")
                else:
                    reviewer_spec = self.config.agent_for_role("reviewer")
                    reviewer_adapter = create_adapter(reviewer_spec)
                    reviewer_prompt = load_role_prompt("reviewer", self.repo_root, self.config.roles_dir)
                    review_brief = build_reviewer_brief(
                        role_prompt=reviewer_prompt,
                        goal=self.state.goal,
                        task=task_spec,
                        diff_text=diff_text,
                        verify_summary=verify_res.summary,
                    )
                    rev_key = f"{task_id}-attempt-{attempt}-reviewer"
                    rev_prompt_file = self.store.write_prompt(self.state.run_id, rev_key, review_brief)
                    self._emit(
                        "agent_status",
                        {
                            "agent_id": task_aid,
                            "status": "reviewing",
                            "phase": "reviewing",
                            "detail": f"En revisión por {reviewer_spec.name}…",
                        },
                    )
                    self._emit(
                        "agent_status",
                        {
                            "agent_id": "reviewer",
                            "status": "reviewing",
                            "detail": f"Revisando `{task_id}` (intento {attempt})...",
                            "brief": review_brief,
                        },
                    )
                    rev_resp = reviewer_adapter.invoke(
                        AgentRequest(
                            role="reviewer",
                            prompt=review_brief,
                            prompt_file=rev_prompt_file,
                            workdir=worktree_path,
                            task_id=task_id,
                            attempt=attempt,
                            allow_file_edits=False,
                            allow_tools=False,
                            on_event=(
                                (lambda ev: self._emit("agent_stream", {"agent_id": "reviewer", "event": ev}))
                                if self.on_event is not None
                                else None
                            ),
                            cancel_event=self.cancel_event,
                        )
                    )
                    with self.git_lock:
                        self.state.record_usage("reviewer", rev_resp.usage)
                    self._emit("agent_status", {"agent_id": "reviewer", "status": "idle", "detail": "Listo"})
                    self.store.write_output(
                        self.state.run_id,
                        rev_key,
                        f"=== STDOUT ===\n{rev_resp.output}\n\n=== STDERR ===\n{rev_resp.stderr}\n",
                    )

                    if not rev_resp.ok:
                        feedback = f"Reviewer invocation failed: {rev_resp.stderr or rev_resp.summary}"
                        review_approved = False
                    else:
                        try:
                            parsed_review = parse_review_result(rev_resp.output)
                            review_approved = parsed_review.approved
                            feedback = parsed_review.feedback_text()
                        except OutputParseError as exc:
                            review_approved = False
                            feedback = f"Reviewer returned malformed JSON: {exc}"

                    if not review_approved:
                        record = AttemptRecord(
                            attempt=attempt,
                            role=role,
                            agent_name=agent_spec.name,
                            status="review_rejected",
                            started_at=started_iso,
                            finished_at=utc_now_iso(),
                            duration_seconds=round(time.monotonic() - started_mono, 3),
                            summary=f"Review rejected attempt {attempt}",
                            verify_passed=True,
                            review_approved=False,
                            feedback=feedback,
                            prompt_file=str(prompt_file),
                            output_file=str(output_file),
                        )
                        task_state.attempts.append(record)
                        task_state.last_error = feedback
                        previous_feedback = feedback
                        self.store.save_state(self.state)
                        self._emit(
                            "task_attempt",
                            {
                                "task_id": task_id,
                                "agent_id": task_aid,
                                "attempt": record.to_dict(),
                                "file_stats": collect_worktree_file_stats(worktree_path, base_ref=start_ref),
                            },
                        )
                        self.log(f"[{task_id}] Attempt {attempt} rejected by reviewer.")
                        continue

            # Passed verification and review -> commit & optionally merge into integration branch
            self._emit(
                "agent_status",
                {
                    "agent_id": task_aid,
                    "status": "working",
                    "phase": "merging",
                    "detail": "Integrando cambios…",
                },
            )
            commit_sha = git_ops.commit_all(
                worktree_path,
                f"agent-team({task_id}): {task_spec.title}",
            )
            task_state.commit_sha = commit_sha

            if merge_into_integration and self.config.auto_merge_integration:
                try:
                    with self.git_lock:
                        git_ops.merge_branch_into_worktree(
                            Path(self.state.integration_worktree),
                            branch,
                            f"Merge agent-team task '{task_id}': {task_spec.title}",
                        )
                    task_state.merged = True
                except git_ops.MergeConflictError as exc:
                    # Rebase/reset task worktree onto latest integration HEAD and escalate/retry
                    with self.git_lock:
                        latest_int_sha = git_ops.resolve_commit_sha(
                            Path(self.state.integration_worktree), "HEAD"
                        )
                        git_ops.reset_worktree_to_ref(worktree_path, latest_int_sha)
                    feedback = (
                        f"Merge conflict with updated integration branch on files: "
                        f"{', '.join(exc.conflicted_files) or 'unknown'}. "
                        "Your worktree has been reset to the latest integration commit. "
                        "Re-apply your task changes cleanly on top of the updated codebase."
                    )
                    record = AttemptRecord(
                        attempt=attempt,
                        role=role,
                        agent_name=agent_spec.name,
                        status="merge_conflict",
                        started_at=started_iso,
                        finished_at=utc_now_iso(),
                        duration_seconds=round(time.monotonic() - started_mono, 3),
                        summary="Merge conflict with integration branch",
                        verify_passed=True,
                        review_approved=review_approved,
                        feedback=feedback,
                        prompt_file=str(prompt_file),
                        output_file=str(output_file),
                    )
                    task_state.attempts.append(record)
                    task_state.last_error = feedback
                    previous_feedback = feedback
                    self.store.save_state(self.state)
                    self._emit(
                        "task_attempt",
                        {
                            "task_id": task_id,
                            "agent_id": task_aid,
                            "attempt": record.to_dict(),
                            "file_stats": collect_worktree_file_stats(worktree_path, base_ref=start_ref),
                        },
                    )
                    self.log(f"[{task_id}] Merge conflict on attempt {attempt}; resetting onto integration.")
                    continue

            finished_iso = utc_now_iso()
            record = AttemptRecord(
                attempt=attempt,
                role=role,
                agent_name=agent_spec.name,
                status="passed",
                started_at=started_iso,
                finished_at=finished_iso,
                duration_seconds=round(time.monotonic() - started_mono, 3),
                summary=resp.summary,
                verify_passed=True,
                review_approved=review_approved,
                feedback="",
                prompt_file=str(prompt_file),
                output_file=str(output_file),
            )
            task_state.attempts.append(record)
            task_state.status = "completed"
            task_state.last_error = ""
            self.store.save_state(self.state)
            file_stats = collect_worktree_file_stats(worktree_path, base_ref=start_ref)
            total_dur = round(sum(float(a.duration_seconds or 0.0) for a in task_state.attempts), 3)
            stats_brief = format_file_stats_brief(file_stats)
            self._emit(
                "task_attempt",
                {
                    "task_id": task_id,
                    "agent_id": task_aid,
                    "attempt": record.to_dict(),
                    "file_stats": file_stats,
                },
            )
            self._emit(
                "agent_status",
                {
                    "agent_id": task_aid,
                    "status": "completed",
                    "phase": "completed",
                    "detail": stats_brief or f"Completada ({commit_sha[:8]})",
                    "finished_at": finished_iso,
                    "duration_seconds": total_dur,
                    "file_stats": file_stats,
                },
            )
            self._emit(
                "team_note",
                {
                    "sender_id": task_aid,
                    "content": f"Tarea `{task_id}` completada en intento {attempt} (`{commit_sha[:8]}`): {resp.summary}",
                    "reasoning": resp.reasoning,
                    "tools": resp.tools,
                    "usage": resp.usage,
                    **_task_note_fields(
                        task_id=task_id,
                        task_title=task_spec.title,
                        worker_role=task_spec.worker_role,
                        outcome="done",
                        attempt=attempt,
                        sha=commit_sha,
                        summary=resp.summary,
                        files_changed=_files_from_diff(diff_text),
                        verify_passed=True,
                    ),
                },
            )
            self.log(f"[{task_id}] Completed on attempt {attempt} ({commit_sha[:8]}).")
            return task_state

        task_state.status = "failed"
        self.store.save_state(self.state)
        total_dur = round(sum(float(a.duration_seconds or 0.0) for a in task_state.attempts), 3)
        self._emit(
            "agent_status",
            {
                "agent_id": task_aid,
                "status": "failed",
                "phase": "failed",
                "detail": task_state.last_error[:120] or "Falló tras agotar intentos",
                "finished_at": utc_now_iso(),
                "duration_seconds": total_dur,
            },
        )
        last_attempt = task_state.attempts[-1] if task_state.attempts else None
        self._emit(
            "team_note",
            {
                "sender_id": task_aid,
                "content": f"Tarea `{task_id}` falló tras {self.config.max_attempts} intento(s): {task_state.last_error[:240]}",
                **_task_note_fields(
                    task_id=task_id,
                    task_title=task_spec.title,
                    worker_role=task_spec.worker_role,
                    outcome="failed",
                    attempt=last_attempt.attempt if last_attempt else self.config.max_attempts,
                    sha=task_state.commit_sha,
                    summary=last_attempt.summary if last_attempt else task_state.last_error,
                    files_changed=[],
                    verify_passed=last_attempt.verify_passed if last_attempt else None,
                ),
            },
        )
        self.log(f"[{task_id}] Exhausted {self.config.max_attempts} attempt(s) -> FAILED.")
        return task_state


class DAGScheduler:
    """Schedules ready tasks across isolated worktrees respecting DAG dependencies and max_parallel."""

    def __init__(
        self,
        *,
        executor: TaskExecutor,
        config: TeamConfig,
        store: RunStore,
        state: RunState,
        git_lock: threading.Lock,
        log: LogCallback,
        per_task_review: bool | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self.executor = executor
        self.config = config
        self.store = store
        self.state = state
        self.git_lock = git_lock
        self.log = log
        self.per_task_review = per_task_review
        self.cancel_event = cancel_event

    def run_all(self) -> bool:
        """Run all pending tasks in dependency order. Return True iff every task completed."""
        specs = [ts.spec for ts in self.state.tasks.values()]
        validate_dag(specs)

        # Reset any interrupted 'running' tasks back to 'pending' for resumability
        for ts in self.state.tasks.values():
            if ts.status == "running":
                ts.status = "pending"
        self.store.save_state(self.state)

        in_flight: dict[Future[TaskState], str] = {}
        any_failed = False

        with ThreadPoolExecutor(max_workers=self.config.max_parallel) as pool:
            while True:
                # 1. Mark tasks whose dependencies failed/blocked as blocked
                for tid, ts in self.state.tasks.items():
                    if ts.status != "pending":
                        continue
                    failed_deps = [
                        dep
                        for dep in ts.spec.depends_on
                        if self.state.tasks[dep].status in ("failed", "blocked")
                    ]
                    if failed_deps:
                        ts.status = "blocked"
                        ts.last_error = f"Blocked by failed dependency: {', '.join(failed_deps)}"
                        self.store.save_state(self.state)
                        self.executor._emit(
                            "agent_status",
                            {
                                "agent_id": f"task:{tid}",
                                "status": "blocked",
                                "phase": "blocked",
                                "detail": f"Bloqueada por {', '.join(failed_deps)}",
                                "finished_at": utc_now_iso(),
                            },
                        )
                        self.log(f"[{tid}] Marked blocked (deps failed: {', '.join(failed_deps)}).")

                # 2. Dispatch ready tasks up to max_parallel
                cancelled = self.cancel_event is not None and self.cancel_event.is_set()
                if not cancelled and not (self.config.fail_fast and any_failed):
                    for tid, ts in self.state.tasks.items():
                        if len(in_flight) >= self.config.max_parallel:
                            break
                        if ts.status != "pending":
                            continue
                        if all(self.state.tasks[dep].status == "completed" for dep in ts.spec.depends_on):
                            ts.status = "running"
                            with self.git_lock:
                                start_ref = git_ops.resolve_commit_sha(
                                    Path(self.state.integration_worktree), "HEAD"
                                )
                            fut = pool.submit(
                                self.executor.execute_task,
                                tid,
                                start_ref=start_ref,
                                merge_into_integration=True,
                                review_override=self.per_task_review,
                            )
                            in_flight[fut] = tid

                if not in_flight:
                    break

                done, _ = wait(in_flight.keys(), return_when=FIRST_COMPLETED)
                for fut in done:
                    tid = in_flight.pop(fut)
                    try:
                        result_ts = fut.result()
                        if result_ts.status != "completed":
                            any_failed = True
                    except Exception as exc:  # pragma: no cover - defensive guard
                        any_failed = True
                        ts = self.state.tasks[tid]
                        ts.status = "failed"
                        ts.last_error = f"Unhandled executor exception: {exc}"
                        self.store.save_state(self.state)
                        self.log(f"[{tid}] Unhandled error: {exc}")

        return all(ts.status == "completed" for ts in self.state.tasks.values())
