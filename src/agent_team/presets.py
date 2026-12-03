"""Orchestration presets: lead-workers, pipeline, and tournament."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from agent_team import git_ops
from agent_team.adapters import AgentRequest, create_adapter
from agent_team.models import AgentSpec, RunState, TaskSpec, TaskState, TeamConfig, VerifyResult
from agent_team.prompts import (
    OutputParseError,
    build_final_reviewer_brief,
    build_incremental_reviewer_brief,
    build_judge_brief,
    build_lead_brief,
    build_spec_brief,
    build_worker_brief,
    collect_compact_tree,
    collect_repo_snapshot,
    extract_json_object,
    load_role_prompt,
    parse_plan_metadata,
    parse_review_result,
    parse_task_plan,
)
from agent_team.scheduler import DAGError, DAGScheduler, TaskExecutor, validate_dag
from agent_team.state import RunStore, generate_run_id
from agent_team.verifier import run_verification

LogCallback = Callable[[str], None]
OrchestratorEventCallback = Callable[[str, dict[str, Any]], None]


class OrchestrationError(RuntimeError):
    """Raised when an orchestration run fails at planning or setup."""


class Orchestrator:
    """High-level controller executing configurable multi-agent presets."""

    def __init__(
        self,
        *,
        repo_root: Path,
        config: TeamConfig,
        log: LogCallback | None = None,
        on_event: OrchestratorEventCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self.repo_root = git_ops.resolve_repo_root(repo_root)
        self.config = config
        self.store = RunStore(self.repo_root / config.runs_root)
        self.log: LogCallback = log or (lambda msg: print(msg, flush=True))
        self.on_event = on_event
        self.cancel_event = cancel_event
        self.git_lock = threading.Lock()

    def _is_cancelled(self) -> bool:
        return self.cancel_event is not None and self.cancel_event.is_set()

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.on_event is not None:
            self.on_event(event_type, payload)

    def _init_run_state(self, goal: str, preset: str) -> RunState:
        run_id = generate_run_id()
        git_ops.ensure_local_git_excludes(
            self.repo_root,
            (
                f"{self.config.runs_root.rstrip('/')}/",
                f"{self.config.worktree_root.rstrip('/')}/",
            ),
        )
        base_sha = git_ops.resolve_commit_sha(self.repo_root, self.config.base_ref)
        integration_branch = f"agent-team/{run_id}/integration"
        integration_worktree = (
            self.repo_root / self.config.worktree_root / run_id / "_integration"
        ).resolve()

        git_ops.create_worktree(
            self.repo_root,
            integration_worktree,
            integration_branch,
            base_sha,
        )

        state = RunState(
            run_id=run_id,
            preset=preset,
            goal=goal,
            repo_root=str(self.repo_root),
            base_ref=self.config.base_ref,
            base_sha=base_sha,
            integration_branch=integration_branch,
            integration_worktree=str(integration_worktree),
            status="initialized",
        )
        self.store.save_state(state)
        self.log(
            f"[run:{run_id}] Initialized preset '{preset}' on base {base_sha[:8]} "
            f"-> integration branch '{integration_branch}'"
        )
        self._emit(
            "run_initialized",
            {
                "run_id": run_id,
                "preset": preset,
                "goal": goal,
                "base_sha": base_sha,
                "integration_branch": integration_branch,
            },
        )
        return state

    def run(
        self,
        goal: str,
        *,
        preset_override: str | None = None,
        open_pr: bool = False,
        draft_pr: bool = True,
        cleanup_override: bool | None = None,
        preplanned_tasks: tuple[str, list[TaskSpec]] | None = None,
        review_mode_override: str | None = None,
        scout_brief: str = "",
        lead_usage: dict[str, Any] | None = None,
        auto_merge: bool | None = None,
        auto_push: bool | None = None,
    ) -> RunState:
        """Start a brand-new orchestration run."""
        preset = (preset_override or self.config.preset).lower()
        state = self._init_run_state(goal, preset)
        if lead_usage:
            state.record_usage("lead", lead_usage)
        return self._execute_state(
            state,
            open_pr=open_pr,
            draft_pr=draft_pr,
            cleanup_override=cleanup_override,
            preplanned_tasks=preplanned_tasks,
            review_mode_override=review_mode_override,
            scout_brief=scout_brief,
            auto_merge=auto_merge,
            auto_push=auto_push,
        )

    def resume(
        self,
        run_id: str,
        *,
        open_pr: bool = False,
        draft_pr: bool = True,
        cleanup_override: bool | None = None,
        auto_merge: bool | None = None,
        auto_push: bool | None = None,
    ) -> RunState:
        """Resume a previously interrupted or partially completed run."""
        state = self.store.load_state(run_id)
        self.log(f"[run:{run_id}] Resuming preset '{state.preset}' (previous status: {state.status})")
        # Reset interrupted/blocked/cancelled tasks (and failed tasks that still have remaining budget)
        state.error = ""
        state.status = "running"
        for ts in state.tasks.values():
            if ts.status in ("running", "blocked", "cancelled"):
                ts.status = "pending"
                ts.last_error = ""
            elif ts.status == "failed" and len(ts.attempts) < self.config.max_attempts:
                ts.status = "pending"
                ts.last_error = ""
        self.store.save_state(state)
        # Ensure integration worktree exists
        git_ops.create_worktree(
            self.repo_root,
            Path(state.integration_worktree),
            state.integration_branch,
            state.base_sha,
        )
        return self._execute_state(
            state,
            open_pr=open_pr,
            draft_pr=draft_pr,
            cleanup_override=cleanup_override,
            auto_merge=auto_merge,
            auto_push=auto_push,
        )

    def cleanup(self, run_id: str, *, delete_branches: bool = False) -> None:
        """Remove all worktrees (and optionally git branches) created for `run_id`."""
        state = self.store.load_state(run_id)
        for ts in state.tasks.values():
            if ts.worktree_path:
                git_ops.remove_worktree(self.repo_root, Path(ts.worktree_path))
            if delete_branches and ts.branch:
                git_ops.delete_branch(self.repo_root, ts.branch)

        if state.integration_worktree:
            git_ops.remove_worktree(self.repo_root, Path(state.integration_worktree))
        if delete_branches and state.integration_branch:
            git_ops.delete_branch(self.repo_root, state.integration_branch)

        run_wt_dir = (self.repo_root / self.config.worktree_root / run_id).resolve()
        if run_wt_dir.is_dir():
            try:
                run_wt_dir.rmdir()
            except OSError:
                pass
        self.log(f"[run:{run_id}] Cleaned up worktrees (delete_branches={delete_branches}).")

    def _execute_state(
        self,
        state: RunState,
        *,
        open_pr: bool,
        draft_pr: bool,
        cleanup_override: bool | None,
        preplanned_tasks: tuple[str, list[TaskSpec]] | None = None,
        review_mode_override: str | None = None,
        scout_brief: str = "",
        auto_merge: bool | None = None,
        auto_push: bool | None = None,
    ) -> RunState:
        delivery_ok = True
        state.integration_verification = None
        try:
            if state.preset == "lead-workers":
                ok = self._run_lead_workers(
                    state,
                    preplanned_tasks=preplanned_tasks,
                    review_mode_override=review_mode_override,
                    scout_brief=scout_brief,
                )
            elif state.preset == "pipeline":
                ok = self._run_pipeline(state)
            elif state.preset == "tournament":
                ok = self._run_tournament(state)
            else:
                raise OrchestrationError(f"Unsupported preset: {state.preset!r}")

            if self._is_cancelled():
                state.status = "cancelled"
                state.error = "Cancelled by user."
                self.store.save_state(state)
                self._emit_run_finished(state)
                return state

            state.status = "completed" if ok else "failed"
            self.store.save_state(state)

            if ok and open_pr:
                pr_body = self._render_pr_body(state)
                pr_title = f"[agent-team] {state.goal[:72]}"
                state.pr_url = git_ops.create_github_pr(
                    self.repo_root,
                    state.integration_branch,
                    pr_title,
                    pr_body,
                    draft=draft_pr,
                )
                self.store.save_state(state)
                self.log(f"[run:{state.run_id}] Opened PR: {state.pr_url}")

            if state.status == "completed" and state.integration_branch:
                delivery_ok = self._maybe_auto_merge_and_push(
                    state,
                    auto_merge=auto_merge,
                    auto_push=auto_push,
                )
        except Exception as exc:
            state.status = "failed"
            state.error = str(exc)
            self.store.save_state(state)
            self.log(f"[run:{state.run_id}] Run failed: {exc}")

        should_cleanup = (
            self.config.cleanup_worktrees if cleanup_override is None else cleanup_override
        )
        if should_cleanup:
            if delivery_ok:
                self.cleanup(state.run_id, delete_branches=False)
            else:
                self.log(
                    f"[run:{state.run_id}] Cleanup skipped to preserve the integration "
                    f"branch after a delivery failure."
                )

        self._emit_run_finished(state)
        return state

    def _emit_run_finished(self, state: RunState) -> None:
        self._emit(
            "run_finished",
            {
                "run_id": state.run_id,
                "status": state.status,
                "integration_branch": state.integration_branch,
                "review_mode": state.review_mode,
                "final_review": state.final_review,
                "token_usage": state.token_usage,
                "merged_to_branch": state.merged_to_branch,
                "merge_commit_sha": state.merge_commit_sha,
                "pushed_remote": state.pushed_remote,
                "pushed_branch": state.pushed_branch,
                "error": state.error,
            },
        )

    def _maybe_auto_merge_and_push(
        self,
        state: RunState,
        *,
        auto_merge: bool | None,
        auto_push: bool | None,
    ) -> bool:
        """Apply a completed run to the current branch and optionally push it.

        Delivery failures are reported through events and logs; they never
        downgrade an otherwise completed run. Returns ``False`` when a delivery
        step failed so callers can preserve the integration branch.
        """
        # TeamConfig stores delivery settings flat; also tolerate a nested
        # ``team`` section if a caller supplies one.
        team_cfg = getattr(self.config, "team", None) or self.config
        effective_auto_merge = (
            bool(getattr(team_cfg, "auto_merge_target", False))
            if auto_merge is None
            else auto_merge
        )
        effective_auto_push = (
            bool(getattr(team_cfg, "auto_push", False))
            if auto_push is None
            else auto_push
        )
        if not effective_auto_merge or not state.integration_branch:
            return True

        try:
            target_branch = git_ops.current_branch(self.repo_root)
        except git_ops.GitError as exc:
            self.log(f"[run:{state.run_id}] Auto-merge failed: {exc}")
            self._emit(
                "run_auto_merge_failed",
                {
                    "run_id": state.run_id,
                    "integration_branch": state.integration_branch,
                    "error": str(exc),
                },
            )
            return False

        self.log(
            f"[run:{state.run_id}] Auto-merging integration branch "
            f"'{state.integration_branch}' into '{target_branch}'..."
        )
        try:
            with self.git_lock:
                sha = git_ops.merge_branch(
                    self.repo_root,
                    state.integration_branch,
                    squash=bool(getattr(team_cfg, "auto_merge_squash", False)),
                    message=f"agent-team: merge {state.run_id}",
                    allow_untracked=True,
                )
        except (git_ops.WorkingTreeDirtyError, git_ops.GitError, FileNotFoundError) as exc:
            self.log(
                f"[run:{state.run_id}] Auto-merge failed: {exc}. "
                f"Integration branch '{state.integration_branch}' was preserved."
            )
            self._emit(
                "run_auto_merge_failed",
                {
                    "run_id": state.run_id,
                    "integration_branch": state.integration_branch,
                    "error": str(exc),
                },
            )
            return False

        state.merged_to_branch = target_branch
        state.merge_commit_sha = sha
        self.store.save_state(state)
        self.log(
            f"[run:{state.run_id}] Auto-merged integration branch "
            f"'{state.integration_branch}' into '{target_branch}' ({sha[:8]})."
        )
        self._emit(
            "run_auto_merged",
            {
                "run_id": state.run_id,
                "integration_branch": state.integration_branch,
                "target_branch": target_branch,
                "commit_sha": sha,
            },
        )

        if not effective_auto_push:
            return True

        remote = str(getattr(team_cfg, "push_remote", "origin") or "origin")
        try:
            with self.git_lock:
                git_ops.push_branch(self.repo_root, target_branch, remote=remote)
        except git_ops.GitError as exc:
            self.log(
                f"[run:{state.run_id}] Auto-push failed: {exc}. "
                f"Branch '{target_branch}' was preserved locally."
            )
            self._emit(
                "run_auto_push_failed",
                {
                    "run_id": state.run_id,
                    "remote": remote,
                    "branch": target_branch,
                    "error": str(exc),
                },
            )
            return False

        state.pushed_remote = remote
        state.pushed_branch = target_branch
        self.store.save_state(state)
        self.log(
            f"[run:{state.run_id}] Auto-pushed branch '{target_branch}' to remote '{remote}'."
        )
        self._emit(
            "run_auto_pushed",
            {
                "run_id": state.run_id,
                "remote": remote,
                "branch": target_branch,
                "commit_sha": sha,
            },
        )
        return True

    def _resolve_review_mode(
        self,
        state: RunState,
        *,
        requested_mode: str | None = None,
    ) -> str:
        if not self.config.review_enabled or "reviewer" not in self.config.roles:
            return "none"
        raw = (requested_mode or self.config.review_mode or "auto").strip().lower()
        if raw == "none":
            return "none"
        if raw == "auto":
            return "per_task" if len(state.tasks) <= 1 else "final"
        if raw in ("final", "per_task"):
            return raw
        return "final"

    def _emit_run_plan(self, state: RunState) -> None:
        self._emit(
            "run_plan",
            {
                "run_id": state.run_id,
                "goal": state.goal,
                "preset": state.preset,
                "review_mode": state.review_mode,
                "max_parallel": self.config.max_parallel,
                "started_at": state.created_at,
                "tasks": [
                    {
                        "task_id": tid,
                        "title": ts.spec.title,
                        "worker_role": ts.spec.worker_role,
                        "depends_on": list(ts.spec.depends_on),
                        "effort": ts.spec.effort,
                        "status": ts.status,
                        "has_verify": bool(self.config.verify_cmds or ts.spec.verify_cmds),
                    }
                    for tid, ts in state.tasks.items()
                ],
            },
        )

    def _collect_integrated_verify_cmds(self, state: RunState) -> list[str]:
        """Deduplicate global + per-task verification commands for integrated branch checks."""
        seen: set[str] = set()
        cmds: list[str] = []
        for raw in list(self.config.verify_cmds) + [
            cmd for ts in state.tasks.values() for cmd in ts.spec.verify_cmds
        ]:
            cmd = str(raw).strip()
            if cmd and cmd not in seen:
                seen.add(cmd)
                cmds.append(cmd)
        return cmds

    @staticmethod
    def _record_integrated_verification(state: RunState, result: VerifyResult) -> None:
        state.integration_verification = {
            "passed": result.passed,
            "checks": [
                {"command": check.command, "passed": check.passed, "timed_out": check.timed_out}
                for check in result.commands
            ],
        }

    def _run_final_review_loop(self, state: RunState) -> bool:
        """Run integrated verification + 1-turn tool-less review + bounded cheap-worker fixups."""
        if "reviewer" not in self.config.roles:
            return True
        self._emit("run_phase", {"run_id": state.run_id, "phase": "final_review"})
        integration_wt = Path(state.integration_worktree)
        full_diff = git_ops.run_git(
            integration_wt, ["diff", f"{state.base_sha}..HEAD"], check=False
        ).stdout
        integrated_verify_cmds = self._collect_integrated_verify_cmds(state)
        verify_summary = "All task verifications passed."
        verify_needs_check = bool(integrated_verify_cmds)

        reviewer_spec = self.config.agent_for_role("reviewer")
        reviewer_adapter = create_adapter(reviewer_spec)
        reviewer_prompt = load_role_prompt("reviewer", self.repo_root, self.config.roles_dir)
        task_specs = [ts.spec for ts in state.tasks.values()]

        max_rounds = 3
        last_issues: list[str] = []
        last_fixup_diff = ""
        reviewer_called = False

        for round_idx in range(1, max_rounds + 1):
            if self._is_cancelled():
                return False

            fix_feedback = ""
            fix_intro = ""
            fix_sender = "reviewer"
            fix_usage: dict[str, Any] | None = None

            # Gate 1 (0 LLM tokens): verify the integrated branch before spending Reviewer tokens.
            if verify_needs_check and integrated_verify_cmds:
                vres = run_verification(
                    integration_wt,
                    integrated_verify_cmds,
                    timeout_seconds=self.config.verify_timeout_seconds,
                    cancel_event=self.cancel_event,
                )
                self._record_integrated_verification(state, vres)
                verify_summary = vres.summary
                verify_needs_check = False
                if self._is_cancelled():
                    return False
                if not vres.passed:
                    failure_txt = f"Integrated verification failed:\n{vres.failure_report(3000)}"
                    last_issues = [failure_txt]
                    if round_idx >= max_rounds:
                        state.final_review = {
                            "approved": False,
                            "summary": vres.summary,
                            "issues": last_issues,
                            "affected_tasks": [],
                            "round": round_idx,
                        }
                        state.error = failure_txt
                        self.store.save_state(state)
                        self._emit(
                            "team_note",
                            {
                                "sender_id": "system",
                                "content": f"Verificación integrada falló tras {max_rounds} rondas:\n{vres.summary}",
                            },
                        )
                        return False
                    fix_feedback = failure_txt
                    fix_sender = "system"
                    fix_intro = (
                        f"Verificación integrada falló (ronda {round_idx}, 0 tokens de Revisor) — "
                        "lanzando ajuste con worker barato:"
                    )

            # Gate 2: invoke tool-less Reviewer only after integrated verification is green.
            if not fix_feedback:
                if not full_diff.strip():
                    state.final_review = {
                        "approved": True,
                        "summary": "Sin cambios en diff; revisión omitida (0 tokens).",
                        "issues": [],
                        "affected_tasks": [],
                        "round": 0,
                    }
                    self.store.save_state(state)
                    self.log(f"[run:{state.run_id}] Final review skipped (empty diff).")
                    return True
                if not reviewer_called:
                    review_brief = build_final_reviewer_brief(
                        role_prompt=reviewer_prompt,
                        goal=state.goal,
                        tasks=task_specs,
                        diff_text=full_diff,
                        verify_summary=verify_summary,
                    )
                else:
                    review_brief = build_incremental_reviewer_brief(
                        role_prompt=reviewer_prompt,
                        goal=state.goal,
                        previous_issues=last_issues,
                        fixup_diff=last_fixup_diff,
                        verify_summary=verify_summary,
                    )

                rev_key = f"final-review-round-{round_idx}"
                rev_prompt_file = self.store.write_prompt(state.run_id, rev_key, review_brief)
                self._emit(
                    "agent_status",
                    {
                        "agent_id": "reviewer",
                        "status": "reviewing",
                        "detail": (
                            f"Revisión final integrada ({len(task_specs)} tareas)"
                            if not reviewer_called
                            else f"Re-revisión incremental (ronda {round_idx})"
                        ),
                        "brief": review_brief,
                    },
                )
                rev_resp = reviewer_adapter.invoke(
                    AgentRequest(
                        role="reviewer",
                        prompt=review_brief,
                        prompt_file=rev_prompt_file,
                        workdir=integration_wt,
                        task_id="final-review",
                        attempt=round_idx,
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
                reviewer_called = True
                if self._is_cancelled():
                    return False
                with self.git_lock:
                    state.record_usage("reviewer", rev_resp.usage)
                self._emit("agent_status", {"agent_id": "reviewer", "status": "idle", "detail": "Listo"})
                self.store.write_output(
                    state.run_id,
                    rev_key,
                    f"=== STDOUT ===\n{rev_resp.output}\n\n=== STDERR ===\n{rev_resp.stderr}\n",
                )

                if not rev_resp.ok:
                    state.final_review = {
                        "approved": False,
                        "summary": f"Reviewer error: {rev_resp.stderr or rev_resp.summary}",
                        "issues": [rev_resp.stderr or rev_resp.summary],
                        "affected_tasks": [],
                        "round": round_idx,
                    }
                    state.error = state.final_review["summary"]
                    self.store.save_state(state)
                    return False

                try:
                    parsed_review = parse_review_result(rev_resp.output)
                except OutputParseError as exc:
                    state.final_review = {
                        "approved": False,
                        "summary": f"Reviewer returned malformed JSON: {exc}",
                        "issues": [str(exc)],
                        "affected_tasks": [],
                        "round": round_idx,
                    }
                    state.error = state.final_review["summary"]
                    self.store.save_state(state)
                    return False

                state.final_review = {**parsed_review.to_dict(), "round": round_idx}
                self.store.save_state(state)

                if parsed_review.approved:
                    self._emit(
                        "team_note",
                        {
                            "sender_id": "reviewer",
                            "content": f"Revisión final aprobada: {parsed_review.summary}",
                            "reasoning": rev_resp.reasoning,
                            "usage": rev_resp.usage,
                        },
                    )
                    self.log(f"[run:{state.run_id}] Final integrated review approved (round {round_idx}).")
                    return True

                last_issues = list(parsed_review.issues) or [parsed_review.summary]
                if round_idx >= max_rounds:
                    state.error = parsed_review.feedback_text()
                    self.store.save_state(state)
                    self._emit(
                        "team_note",
                        {
                            "sender_id": "reviewer",
                            "content": f"Revisión final bloqueada tras {max_rounds} rondas:\n{parsed_review.feedback_text()}",
                            "usage": rev_resp.usage,
                        },
                    )
                    return False

                fix_feedback = parsed_review.feedback_text()
                fix_sender = "reviewer"
                fix_usage = rev_resp.usage
                fix_intro = f"Revisión final pidió ajustes (ronda {round_idx}) — lanzando"

            # Run a targeted fixup commit (round 1 -> cheap worker; round 2 -> escalator)
            fix_role = (
                "escalator"
                if (round_idx >= 2 and "escalator" in self.config.roles)
                else "worker"
            )
            fix_spec = self.config.agent_for_role(fix_role)
            fix_adapter = create_adapter(fix_spec)
            fix_id = f"review-fix-{round_idx}"
            fix_aid = f"task:{fix_id}"
            fix_branch = f"agent-team/{state.run_id}/{fix_id}"
            fix_wt = (self.repo_root / self.config.worktree_root / state.run_id / fix_id).resolve()

            with self.git_lock:
                pre_fix_sha = git_ops.resolve_commit_sha(integration_wt, "HEAD")
                git_ops.create_worktree(self.repo_root, fix_wt, fix_branch, pre_fix_sha)

            note_payload: dict[str, Any] = {
                "sender_id": fix_sender,
                "content": (
                    f"{fix_intro} `{fix_id}` con `{fix_spec.name}`:\n"
                    + "\n".join(f"- {iss[:300]}" for iss in last_issues[:6])
                ),
            }
            if fix_usage is not None:
                note_payload["usage"] = fix_usage
            self._emit("team_note", note_payload)
            self._emit(
                "task_registered",
                {
                    "task_id": fix_id,
                    "worker_role": "fixup",
                    "spec_name": fix_spec.name,
                    "branch": fix_branch,
                    "worktree": str(fix_wt),
                    "brief": fix_feedback,
                    "scope_files": [],
                    "status": "working",
                    "detail": f"Corrigiendo integración ({fix_spec.name})",
                },
            )

            fix_task = TaskSpec(
                id=fix_id,
                title=f"Address integration feedback (round {round_idx})",
                description=(
                    "Fix every blocking issue raised below cleanly without unrelated edits:\n"
                    + fix_feedback
                ),
                worker_role="fixup",
            )
            role_prompt = load_role_prompt(fix_role, self.repo_root, self.config.roles_dir)
            snapshot = (
                collect_repo_snapshot(fix_wt)
                if fix_adapter.uses_http_file_protocol
                else ""
            )
            fix_brief = build_worker_brief(
                role_prompt=role_prompt,
                goal=state.goal,
                task=fix_task,
                verify_cmds=integrated_verify_cmds,
                previous_feedback=fix_feedback,
                include_http_file_protocol=fix_adapter.uses_http_file_protocol,
                repo_snapshot=snapshot,
            )
            fix_prompt_file = self.store.write_prompt(state.run_id, fix_id, fix_brief)
            fix_resp = fix_adapter.invoke(
                AgentRequest(
                    role=fix_role,
                    prompt=fix_brief,
                    prompt_file=fix_prompt_file,
                    workdir=fix_wt,
                    task_id=fix_id,
                    attempt=round_idx,
                    allow_file_edits=True,
                    on_event=(
                        (lambda ev: self._emit("agent_stream", {"agent_id": fix_aid, "event": ev}))
                        if self.on_event is not None
                        else None
                    ),
                    cancel_event=self.cancel_event,
                )
            )
            if self._is_cancelled():
                self._emit("agent_status", {"agent_id": fix_aid, "status": "cancelled", "detail": "Cancelado"})
                return False
            with self.git_lock:
                state.record_usage(fix_role, fix_resp.usage)
            self.store.write_output(
                state.run_id,
                fix_id,
                f"=== STDOUT ===\n{fix_resp.output}\n\n=== STDERR ===\n{fix_resp.stderr}\n",
            )
            if not fix_resp.ok:
                self._emit("agent_status", {"agent_id": fix_aid, "status": "failed", "detail": fix_resp.summary})
                state.error = f"Fixup '{fix_id}' failed: {fix_resp.stderr or fix_resp.summary}"
                self.store.save_state(state)
                return False

            if integrated_verify_cmds:
                fix_vres = run_verification(
                    fix_wt,
                    integrated_verify_cmds,
                    timeout_seconds=self.config.verify_timeout_seconds,
                    cancel_event=self.cancel_event,
                )
                verify_summary = fix_vres.summary
                if not fix_vres.passed:
                    last_issues = [f"Verification failed after fixup:\n{fix_vres.failure_report(2000)}"]
                    last_fixup_diff = git_ops.get_worktree_diff(fix_wt, base_ref="HEAD")
                    verify_needs_check = True
                    self._emit("agent_status", {"agent_id": fix_aid, "status": "failed", "detail": fix_vres.summary})
                    continue

            fix_sha = git_ops.commit_all(fix_wt, f"agent-team({fix_id}): Address integration feedback")
            with self.git_lock:
                git_ops.merge_branch_into_worktree(
                    integration_wt,
                    fix_branch,
                    f"Merge agent-team fixup '{fix_id}'",
                )
                last_fixup_diff = git_ops.run_git(
                    integration_wt, ["diff", f"{pre_fix_sha}..HEAD"], check=False
                ).stdout
                full_diff = git_ops.run_git(
                    integration_wt, ["diff", f"{state.base_sha}..HEAD"], check=False
                ).stdout

            # The fixup's own result cannot certify the merged branch.
            state.integration_verification = None
            verify_needs_check = bool(integrated_verify_cmds)
            self._emit("agent_status", {"agent_id": fix_aid, "status": "completed", "detail": f"Corregido ({fix_sha[:8]})"})
            self._emit(
                "team_note",
                {
                    "sender_id": fix_aid,
                    "content": f"Ajuste `{fix_id}` integrado (`{fix_sha[:8]}`): {fix_resp.summary}",
                    "usage": fix_resp.usage,
                },
            )

        return False

    def _run_lead_workers(
        self,
        state: RunState,
        *,
        preplanned_tasks: tuple[str, list[TaskSpec]] | None = None,
        review_mode_override: str | None = None,
        scout_brief: str = "",
    ) -> bool:
        plan_meta: dict[str, Any] = {}
        if not state.tasks:
            if preplanned_tasks is not None:
                plan_summary, tasks = preplanned_tasks
                topo_order = validate_dag(tasks)
                self.store.write_json_artifact(
                    state.run_id,
                    "plan.json",
                    {
                        "plan_summary": plan_summary,
                        "topological_order": topo_order,
                        "tasks": [t.to_dict() for t in tasks],
                    },
                )
                for task in tasks:
                    state.tasks[task.id] = TaskState(spec=task)
                    waiting_detail = (
                        f"Esperando: {', '.join(task.depends_on)}"
                        if task.depends_on
                        else "En cola"
                    )
                    self._emit(
                        "task_registered",
                        {
                            "task_id": task.id,
                            "title": task.title,
                            "worker_role": task.worker_role,
                            "depends_on": list(task.depends_on),
                            "acceptance_criteria": list(task.acceptance_criteria),
                            "effort": task.effort,
                            "brief": task.description,
                            "scope_files": task.scope_files,
                            "has_verify": bool(self.config.verify_cmds or task.verify_cmds),
                            "max_attempts": self.config.max_attempts,
                            "status": "idle",
                            "phase": "pending",
                            "detail": waiting_detail,
                        },
                    )
                self.log(
                    f"[run:{state.run_id}] Using preplanned DAG with {len(tasks)} task(s): {', '.join(topo_order)}"
                )
            else:
                state.status = "planning"
                self.store.save_state(state)
                lead_spec = self.config.agent_for_role("lead")
                lead_adapter = create_adapter(lead_spec)
                role_prompt = load_role_prompt("lead", self.repo_root, self.config.roles_dir)
                compact_tree = collect_compact_tree(Path(state.integration_worktree))
                brief = build_lead_brief(role_prompt, state.goal, compact_tree, scout_brief=scout_brief)

                prompt_file = self.store.write_prompt(state.run_id, "lead-plan", brief)
                self.log(f"[run:{state.run_id}] Planning task DAG with lead agent '{lead_spec.name}'...")
                self._emit(
                    "agent_status",
                    {
                        "agent_id": "lead",
                        "status": "thinking",
                        "detail": f"Planificando DAG con {lead_spec.name}...",
                        "brief": brief,
                    },
                )
                resp = lead_adapter.invoke(
                    AgentRequest(
                        role="lead",
                        prompt=brief,
                        prompt_file=prompt_file,
                        workdir=Path(state.integration_worktree),
                        allow_file_edits=False,
                        allow_tools=False,
                        on_event=(
                            (lambda ev: self._emit("agent_stream", {"agent_id": "lead", "event": ev}))
                            if self.on_event is not None
                            else None
                        ),
                        cancel_event=self.cancel_event,
                    )
                )
                with self.git_lock:
                    state.record_usage("lead", resp.usage)
                self._emit("agent_status", {"agent_id": "lead", "status": "idle", "detail": "Plan generado"})
                self.store.write_output(
                    state.run_id,
                    "lead-plan",
                    f"=== STDOUT ===\n{resp.output}\n\n=== STDERR ===\n{resp.stderr}\n",
                )
                if not resp.ok:
                    raise OrchestrationError(f"Lead planner failed: {resp.stderr or resp.summary}")

                try:
                    plan_summary, tasks = parse_task_plan(resp.output)
                    plan_meta = parse_plan_metadata(resp.output)
                    topo_order = validate_dag(tasks)
                except (OutputParseError, DAGError) as exc:
                    raise OrchestrationError(f"Invalid plan from lead agent: {exc}") from exc

                self.store.write_json_artifact(
                    state.run_id,
                    "plan.json",
                    {
                        "plan_summary": plan_summary,
                        "review_mode": plan_meta.get("review_mode", ""),
                        "topological_order": topo_order,
                        "tasks": [t.to_dict() for t in tasks],
                    },
                )
                for task in tasks:
                    state.tasks[task.id] = TaskState(spec=task)
                    waiting_detail = (
                        f"Esperando: {', '.join(task.depends_on)}"
                        if task.depends_on
                        else "En cola"
                    )
                    self._emit(
                        "task_registered",
                        {
                            "task_id": task.id,
                            "title": task.title,
                            "worker_role": task.worker_role,
                            "depends_on": list(task.depends_on),
                            "acceptance_criteria": list(task.acceptance_criteria),
                            "effort": task.effort,
                            "brief": task.description,
                            "scope_files": task.scope_files,
                            "has_verify": bool(self.config.verify_cmds or task.verify_cmds),
                            "max_attempts": self.config.max_attempts,
                            "status": "idle",
                            "phase": "pending",
                            "detail": waiting_detail,
                        },
                    )
                self._emit(
                    "team_note",
                    {
                        "sender_id": "lead",
                        "content": (
                            f"Plan diseñado ({len(tasks)} tareas): {plan_summary}\n"
                            + "\n".join(f"- `{t.id}`: {t.title}" for t in tasks)
                        ),
                        "reasoning": resp.reasoning,
                        "usage": resp.usage,
                    },
                )
                self.log(
                    f"[run:{state.run_id}] Planned {len(tasks)} task(s): {', '.join(topo_order)}"
                )

        effective_review_mode = self._resolve_review_mode(
            state,
            requested_mode=review_mode_override or plan_meta.get("review_mode"),
        )
        state.review_mode = effective_review_mode
        state.status = "running"
        self.store.save_state(state)
        self._emit_run_plan(state)

        executor = TaskExecutor(
            repo_root=self.repo_root,
            config=self.config,
            store=self.store,
            state=state,
            git_lock=self.git_lock,
            log=self.log,
            on_event=self.on_event,
            cancel_event=self.cancel_event,
        )
        scheduler = DAGScheduler(
            executor=executor,
            config=self.config,
            store=self.store,
            state=state,
            git_lock=self.git_lock,
            log=self.log,
            per_task_review=(effective_review_mode == "per_task"),
            cancel_event=self.cancel_event,
        )
        ok = scheduler.run_all()
        if ok and not self._is_cancelled():
            if effective_review_mode == "final":
                ok = self._run_final_review_loop(state)
            elif effective_review_mode == "none" and len(state.tasks) > 1:
                integrated_verify_cmds = self._collect_integrated_verify_cmds(state)
                if integrated_verify_cmds:
                    vres = run_verification(
                        Path(state.integration_worktree),
                        integrated_verify_cmds,
                        timeout_seconds=self.config.verify_timeout_seconds,
                        cancel_event=self.cancel_event,
                    )
                    self._record_integrated_verification(state, vres)
                    if not vres.passed:
                        state.error = f"Integrated verification failed:\n{vres.failure_report(3000)}"
                        self.store.save_state(state)
                        ok = False
        return ok and not self._is_cancelled()

    def _run_pipeline(self, state: RunState) -> bool:
        if not state.tasks:
            state.status = "planning"
            self.store.save_state(state)
            spec_role = "spec" if "spec" in self.config.roles else "lead"
            spec_agent = self.config.agent_for_role(spec_role)
            adapter = create_adapter(spec_agent)
            role_prompt = load_role_prompt("spec", self.repo_root, self.config.roles_dir)
            snapshot = collect_compact_tree(Path(state.integration_worktree))
            brief = build_spec_brief(role_prompt, state.goal, snapshot)

            prompt_file = self.store.write_prompt(state.run_id, "pipeline-spec", brief)
            self.log(f"[run:{state.run_id}] Stage 1/3 (spec) via agent '{spec_agent.name}'...")
            resp = adapter.invoke(
                AgentRequest(
                    role="spec",
                    prompt=brief,
                    prompt_file=prompt_file,
                    workdir=Path(state.integration_worktree),
                    allow_file_edits=False,
                )
            )
            self.store.write_output(
                state.run_id,
                "pipeline-spec",
                f"=== STDOUT ===\n{resp.output}\n\n=== STDERR ===\n{resp.stderr}\n",
            )
            if not resp.ok:
                raise OrchestrationError(f"Spec stage failed: {resp.stderr or resp.summary}")

            parsed = extract_json_object(resp.output)
            state.spec_markdown = str(parsed.get("spec_markdown", state.goal))
            self.store.write_json_artifact(state.run_id, "spec.json", parsed)

            impl_task = TaskSpec(
                id="implement",
                title="Implement approved specification",
                description=state.goal,
                scope_files=[str(f) for f in parsed.get("scope_files", [])],
                acceptance_criteria=[str(c) for c in parsed.get("acceptance_criteria", [])],
                verify_cmds=[str(v) for v in parsed.get("verify_cmds", [])],
            )
            state.tasks[impl_task.id] = TaskState(spec=impl_task)

        state.status = "running"
        self.store.save_state(state)
        self._emit_run_plan(state)
        self.log(f"[run:{state.run_id}] Stage 2-3/3 (implement -> verify -> review)...")

        executor = TaskExecutor(
            repo_root=self.repo_root,
            config=self.config,
            store=self.store,
            state=state,
            git_lock=self.git_lock,
            log=self.log,
            on_event=self.on_event,
            cancel_event=self.cancel_event,
        )
        ts = state.tasks["implement"]
        if ts.status == "completed":
            return True
        result = executor.execute_task(
            "implement",
            start_ref=state.base_sha,
            merge_into_integration=True,
        )
        return result.status == "completed"

    def _resolve_tournament_candidates(self) -> list[AgentSpec]:
        if self.config.tournament_candidates:
            return [self.config.agents[name] for name in self.config.tournament_candidates]

        seen: set[str] = set()
        resolved: list[AgentSpec] = []
        for role in ("worker", "escalator"):
            if role in self.config.roles:
                name = self.config.roles[role]
                if name not in seen:
                    seen.add(name)
                    resolved.append(self.config.agents[name])
        if not resolved:
            raise OrchestrationError(
                "Tournament preset requires [tournament].candidates or worker/escalator roles."
            )
        return resolved

    def _run_tournament(self, state: RunState) -> bool:
        candidates = self._resolve_tournament_candidates()
        if not state.tasks:
            for idx, agent_spec in enumerate(candidates, start=1):
                tid = f"candidate-{idx}-{agent_spec.name}"
                state.tasks[tid] = TaskState(
                    spec=TaskSpec(
                        id=tid,
                        title=f"Candidate {idx} ({agent_spec.name})",
                        description=state.goal,
                    )
                )

        state.status = "running"
        self.store.save_state(state)
        self._emit_run_plan(state)
        self.log(
            f"[run:{state.run_id}] Running tournament with {len(candidates)} candidate(s) in parallel..."
        )

        executor = TaskExecutor(
            repo_root=self.repo_root,
            config=self.config,
            store=self.store,
            state=state,
            git_lock=self.git_lock,
            log=self.log,
            on_event=self.on_event,
            cancel_event=self.cancel_event,
        )

        agent_by_tid = {
            f"candidate-{idx}-{spec.name}": spec
            for idx, spec in enumerate(candidates, start=1)
        }

        with ThreadPoolExecutor(max_workers=max(1, min(self.config.max_parallel, len(candidates)))) as pool:
            futs = {}
            for tid, ts in state.tasks.items():
                if ts.status == "completed":
                    continue
                futs[
                    pool.submit(
                        executor.execute_task,
                        tid,
                        start_ref=state.base_sha,
                        merge_into_integration=False,
                        forced_agent=agent_by_tid[tid],
                        review_override=False,
                    )
                ] = tid
            for fut in as_completed(futs):
                fut.result()

        passing = [tid for tid, ts in state.tasks.items() if ts.status == "completed"]
        if not passing:
            self.log(f"[run:{state.run_id}] No tournament candidate passed verification.")
            return False

        # Collect candidate summaries & diffs for the independent Judge
        judge_candidates: list[dict[str, Any]] = []
        for tid in passing:
            ts = state.tasks[tid]
            diff = git_ops.run_git(
                Path(ts.worktree_path),
                ["diff", f"{state.base_sha}..{ts.commit_sha}"],
                check=False,
            ).stdout
            judge_candidates.append(
                {
                    "task_id": tid,
                    "agent_name": ts.attempts[-1].agent_name if ts.attempts else tid,
                    "verify_passed": True,
                    "verify_summary": "Passed verification",
                    "diff": diff,
                }
            )

        if len(passing) == 1:
            winner_id = passing[0]
            rationale = f"Only passing candidate: {winner_id}."
        else:
            judge_role = (
                "judge"
                if "judge" in self.config.roles
                else ("reviewer" if "reviewer" in self.config.roles else "lead")
            )
            judge_spec = self.config.agent_for_role(judge_role)
            judge_adapter = create_adapter(judge_spec)
            role_prompt = load_role_prompt("judge", self.repo_root, self.config.roles_dir)
            brief = build_judge_brief(role_prompt, state.goal, judge_candidates)
            prompt_file = self.store.write_prompt(state.run_id, "tournament-judge", brief)
            self.log(f"[run:{state.run_id}] Evaluating {len(passing)} passing candidates via '{judge_spec.name}'...")
            resp = judge_adapter.invoke(
                AgentRequest(
                    role="judge",
                    prompt=brief,
                    prompt_file=prompt_file,
                    workdir=Path(state.integration_worktree),
                    allow_file_edits=False,
                    allow_tools=False,
                    cancel_event=self.cancel_event,
                )
            )
            self.store.write_output(
                state.run_id,
                "tournament-judge",
                f"=== STDOUT ===\n{resp.output}\n\n=== STDERR ===\n{resp.stderr}\n",
            )
            if not resp.ok:
                raise OrchestrationError(f"Judge failed: {resp.stderr or resp.summary}")
            parsed = extract_json_object(resp.output)
            winner_id = str(parsed.get("winner_task_id", "")).strip()
            if winner_id not in passing:
                winner_id = passing[0]
            rationale = str(parsed.get("rationale", "Selected by judge."))

        state.winner_task_id = winner_id
        state.judge_rationale = rationale
        winner_ts = state.tasks[winner_id]

        if self.config.auto_merge_integration and not winner_ts.merged:
            git_ops.merge_branch_into_worktree(
                Path(state.integration_worktree),
                winner_ts.branch,
                f"Merge tournament winner '{winner_id}'",
            )
            winner_ts.merged = True

        self.store.save_state(state)
        self.log(f"[run:{state.run_id}] Tournament winner: {winner_id} — {rationale}")
        return True

    def _render_pr_body(self, state: RunState) -> str:
        lines = [
            f"## Agent Team Run `{state.run_id}`",
            "",
            f"- **Preset:** `{state.preset}`",
            f"- **Goal:** {state.goal}",
            f"- **Base commit:** `{state.base_sha[:10]}`",
            f"- **Integration branch:** `{state.integration_branch}`",
            "",
            "### Tasks",
            "| Task | Status | Attempts | Agents Used | Commit |",
            "| :--- | :--- | :---: | :--- | :--- |",
        ]
        for tid, ts in state.tasks.items():
            agents = ", ".join(dict.fromkeys(a.agent_name for a in ts.attempts)) or "-"
            commit = f"`{ts.commit_sha[:8]}`" if ts.commit_sha else "-"
            lines.append(f"| `{tid}` | {ts.status} | {len(ts.attempts)} | {agents} | {commit} |")

        if state.winner_task_id:
            lines.extend(
                [
                    "",
                    "### Tournament Verdict",
                    f"- **Winner:** `{state.winner_task_id}`",
                    f"- **Rationale:** {state.judge_rationale}",
                ]
            )
        return "\n".join(lines) + "\n"
