"""Domain models for agent-team orchestration and state persistence."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class AgentSpec:
    """Configuration for a single executable agent (CLI, HTTP API, or mock)."""

    name: str
    adapter: str = "cli"  # "cli" | "http" | "mock"
    preset: str | None = None
    account_id: str | None = None
    command: list[str] = field(default_factory=list)
    input_mode: str = "stdin"  # "stdin" | "arg" | "file"
    shell: bool = False
    model: str | None = None
    reasoning_effort: str | None = None  # "low" | "medium" | "high" | "xhigh" | "max"
    api_base: str | None = None
    api_key_env: str | None = None
    api_style: str = "openai"  # "openai" | "anthropic"
    temperature: float | None = None
    max_tokens: int = 4096
    timeout_seconds: int = 0  # 0 = sin límite total de reloj
    idle_timeout_seconds: int = 300  # corta solo si no emite salida durante N s (0 = desactivado)
    env: dict[str, str] = field(default_factory=dict)
    extra_headers: dict[str, str] = field(default_factory=dict)
    mock_script: dict[str, Any] = field(default_factory=dict)
    opencode_relay: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AgentSpec:
        return cls(**data)


@dataclass
class TeamConfig:
    """Top-level configuration loaded from team.toml."""

    preset: str = "lead-workers"  # "lead-workers" | "pipeline" | "tournament"
    # User-facing display names (team.toml: [names]).
    team_name: str = "equipo"
    lead_name: str = "Líder"
    escalator_name: str = "Escalador"
    # Per-agent display overrides (team.toml: [names.agents], agent_id = name).
    agent_names: dict[str, str] = field(default_factory=dict)
    base_ref: str = "HEAD"
    max_parallel: int = 6
    max_attempts: int = 5
    escalate_after: int = 3
    review_enabled: bool = True
    review_mode: str = "auto"  # "auto" | "final" | "per_task" | "none"
    scout_enabled: bool = True
    auto_merge_integration: bool = True
    auto_merge_target: bool = True
    # Canonical auto-apply switch. Attribute path: config.auto_apply
    # (team.toml: [team].auto_apply). Legacy alias of auto_merge_target; both
    # attributes always mirror each other for backwards compatibility.
    auto_apply: bool = True
    auto_push: bool = False
    push_remote: str = "origin"
    auto_merge_squash: bool = False
    enforce_scope: bool = True
    cleanup_worktrees: bool = False
    fail_fast: bool = False
    verify_cmds: list[str] = field(default_factory=list)
    verify_timeout_seconds: int = 300
    worktree_root: str = ".agent-team/worktrees"
    runs_root: str = ".agent-team/runs"
    roles_dir: str = ".agent-team/roles"
    roles: dict[str, str] = field(default_factory=dict)
    tournament_candidates: list[str] = field(default_factory=list)
    agents: dict[str, AgentSpec] = field(default_factory=dict)
    opencode_relay: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Reconcile auto_apply with the legacy auto_merge_target name. If a
        # caller only sets one of them (e.g. TeamConfig(auto_merge_target=False)),
        # the safe "disabled" value wins so opt-outs are never silently lost.
        if self.auto_apply != self.auto_merge_target:
            flag = bool(self.auto_apply and self.auto_merge_target)
            object.__setattr__(self, "auto_apply", flag)
            object.__setattr__(self, "auto_merge_target", flag)
        object.__setattr__(self, "_auto_apply_alias_ready", True)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("auto_apply", "auto_merge_target"):
            value = bool(value)
        object.__setattr__(self, name, value)
        if not getattr(self, "_auto_apply_alias_ready", False):
            return
        # Keep the canonical setting and its legacy alias in sync at runtime.
        if name == "auto_apply":
            object.__setattr__(self, "auto_merge_target", value)
        elif name == "auto_merge_target":
            object.__setattr__(self, "auto_apply", value)

    def agent_for_role(self, role: str) -> AgentSpec:
        """Resolve the AgentSpec bound to a logical role."""
        agent_name = self.roles.get(role)
        if not agent_name:
            raise ValueError(f"No agent assigned to role '{role}' in team configuration.")
        if agent_name not in self.agents:
            raise ValueError(
                f"Role '{role}' references unknown agent '{agent_name}'. "
                f"Configured agents: {', '.join(sorted(self.agents)) or '(none)'}."
            )
        return self.agents[agent_name]


@dataclass
class TaskSpec:
    """An atomic unit of work inside a run DAG."""

    id: str
    title: str
    description: str
    depends_on: list[str] = field(default_factory=list)
    scope_files: list[str] = field(default_factory=list)
    acceptance_criteria: list[str] = field(default_factory=list)
    verify_cmds: list[str] = field(default_factory=list)
    worker_role: str = ""
    effort: str = ""  # Optional Lead size hint: "S" | "M" | "L"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskSpec:
        raw_effort = str(data.get("effort", "")).strip().upper()
        if raw_effort not in ("S", "M", "L"):
            raw_effort = {"SMALL": "S", "MEDIUM": "M", "LARGE": "L"}.get(raw_effort, "")
        return cls(
            id=str(data["id"]),
            title=str(data.get("title", data["id"])),
            description=str(data.get("description", "")),
            depends_on=[str(d) for d in data.get("depends_on", [])],
            scope_files=[str(f) for f in data.get("scope_files", [])],
            acceptance_criteria=[str(c) for c in data.get("acceptance_criteria", [])],
            verify_cmds=[str(v) for v in data.get("verify_cmds", [])],
            worker_role=str(data.get("worker_role", "")),
            effort=raw_effort,
        )


@dataclass
class VerifyCommandResult:
    """Outcome of one verification command."""

    command: str
    exit_code: int
    stdout: str
    stderr: str
    duration_seconds: float
    timed_out: bool = False

    @property
    def passed(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VerifyCommandResult:
        return cls(**data)


@dataclass
class VerifyResult:
    """Aggregate result of running all verification commands for a task."""

    passed: bool
    commands: list[VerifyCommandResult] = field(default_factory=list)
    summary: str = ""

    def failure_report(self, max_chars: int = 8000) -> str:
        """Render concise verification failure details for feedback/escalation."""
        parts: list[str] = []
        for cmd in self.commands:
            if cmd.passed:
                continue
            status = "TIMED OUT" if cmd.timed_out else f"EXIT {cmd.exit_code}"
            parts.append(f"$ {cmd.command}  [{status}]")
            if cmd.stdout.strip():
                parts.append(f"--- stdout ---\n{cmd.stdout.strip()}")
            if cmd.stderr.strip():
                parts.append(f"--- stderr ---\n{cmd.stderr.strip()}")
        report = "\n\n".join(parts) if parts else self.summary
        if len(report) > max_chars:
            report = report[:max_chars] + "\n... [truncated]"
        return report

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "commands": [c.to_dict() for c in self.commands],
            "summary": self.summary,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VerifyResult:
        return cls(
            passed=bool(data["passed"]),
            commands=[VerifyCommandResult.from_dict(c) for c in data.get("commands", [])],
            summary=str(data.get("summary", "")),
        )


@dataclass
class ReviewResult:
    """Structured outcome from an independent reviewer agent."""

    approved: bool
    summary: str
    issues: list[str] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    affected_tasks: list[str] = field(default_factory=list)
    raw_output: str = ""

    def feedback_text(self) -> str:
        lines = [f"Review summary: {self.summary}"]
        if self.issues:
            lines.append("Blocking issues:")
            lines.extend(f"- {issue}" for issue in self.issues)
        if self.suggestions:
            lines.append("Suggestions:")
            lines.extend(f"- {sug}" for sug in self.suggestions)
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ReviewResult:
        return cls(
            approved=bool(data.get("approved", False)),
            summary=str(data.get("summary", "")),
            issues=[str(i) for i in data.get("issues", [])],
            suggestions=[str(s) for s in data.get("suggestions", [])],
            affected_tasks=[str(t) for t in data.get("affected_tasks", [])],
            raw_output=str(data.get("raw_output", "")),
        )


@dataclass
class AttemptRecord:
    """Audit record of a single execution attempt for a task."""

    attempt: int
    role: str
    agent_name: str
    status: str  # "passed" | "verify_failed" | "review_rejected" | "adapter_error" | "merge_conflict"
    started_at: str
    finished_at: str
    duration_seconds: float
    summary: str
    verify_passed: bool
    review_approved: bool | None = None
    feedback: str = ""
    prompt_file: str = ""
    output_file: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AttemptRecord:
        return cls(**data)


@dataclass
class TaskState:
    """Mutable runtime state for a task within a run."""

    spec: TaskSpec
    status: str = "pending"  # "pending" | "running" | "completed" | "failed" | "blocked"
    branch: str = ""
    worktree_path: str = ""
    commit_sha: str = ""
    merged: bool = False
    attempts: list[AttemptRecord] = field(default_factory=list)
    last_error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "spec": self.spec.to_dict(),
            "status": self.status,
            "branch": self.branch,
            "worktree_path": self.worktree_path,
            "commit_sha": self.commit_sha,
            "merged": self.merged,
            "attempts": [a.to_dict() for a in self.attempts],
            "last_error": self.last_error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskState:
        return cls(
            spec=TaskSpec.from_dict(data["spec"]),
            status=str(data.get("status", "pending")),
            branch=str(data.get("branch", "")),
            worktree_path=str(data.get("worktree_path", "")),
            commit_sha=str(data.get("commit_sha", "")),
            merged=bool(data.get("merged", False)),
            attempts=[AttemptRecord.from_dict(a) for a in data.get("attempts", [])],
            last_error=str(data.get("last_error", "")),
        )


@dataclass
class RunState:
    """Persistent state of an entire orchestration run."""

    run_id: str
    preset: str
    goal: str
    repo_root: str
    base_ref: str
    base_sha: str
    integration_branch: str
    integration_worktree: str
    status: str = "initialized"  # "initialized" | "planning" | "running" | "completed" | "failed"
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    spec_markdown: str = ""
    tasks: dict[str, TaskState] = field(default_factory=dict)
    winner_task_id: str = ""
    judge_rationale: str = ""
    review_mode: str = ""
    final_review: dict[str, Any] | None = None
    integration_verification: dict[str, Any] | None = None
    token_usage: dict[str, dict[str, int]] = field(default_factory=dict)
    pr_url: str = ""
    merged_to_branch: str | None = None
    merge_commit_sha: str | None = None
    pushed_remote: str | None = None
    pushed_branch: str | None = None
    error: str = ""

    def record_usage(self, tier: str, usage: dict[str, Any] | None) -> None:
        """Accumulate token counts for a logical tier (lead, scout, worker, escalator, reviewer)."""
        bucket = self.token_usage.setdefault(
            tier, {"input": 0, "output": 0, "thinking": 0, "calls": 0}
        )
        bucket["calls"] += 1
        if not usage or not isinstance(usage, dict):
            return
        bucket["input"] += int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
        bucket["output"] += int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
        bucket["thinking"] += int(usage.get("thinking_tokens") or usage.get("reasoning_tokens") or 0)

    def touch(self) -> None:
        self.updated_at = utc_now_iso()

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "preset": self.preset,
            "goal": self.goal,
            "repo_root": self.repo_root,
            "base_ref": self.base_ref,
            "base_sha": self.base_sha,
            "integration_branch": self.integration_branch,
            "integration_worktree": self.integration_worktree,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "spec_markdown": self.spec_markdown,
            "tasks": {tid: ts.to_dict() for tid, ts in self.tasks.items()},
            "winner_task_id": self.winner_task_id,
            "judge_rationale": self.judge_rationale,
            "review_mode": self.review_mode,
            "final_review": self.final_review,
            "integration_verification": self.integration_verification,
            "token_usage": self.token_usage,
            "pr_url": self.pr_url,
            "merged_to_branch": self.merged_to_branch,
            "merge_commit_sha": self.merge_commit_sha,
            "pushed_remote": self.pushed_remote,
            "pushed_branch": self.pushed_branch,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunState:
        return cls(
            run_id=str(data["run_id"]),
            preset=str(data["preset"]),
            goal=str(data["goal"]),
            repo_root=str(data["repo_root"]),
            base_ref=str(data["base_ref"]),
            base_sha=str(data["base_sha"]),
            integration_branch=str(data.get("integration_branch", "")),
            integration_worktree=str(data.get("integration_worktree", "")),
            status=str(data.get("status", "initialized")),
            created_at=str(data.get("created_at", utc_now_iso())),
            updated_at=str(data.get("updated_at", utc_now_iso())),
            spec_markdown=str(data.get("spec_markdown", "")),
            tasks={
                tid: TaskState.from_dict(ts)
                for tid, ts in data.get("tasks", {}).items()
            },
            winner_task_id=str(data.get("winner_task_id", "")),
            judge_rationale=str(data.get("judge_rationale", "")),
            review_mode=str(data.get("review_mode", "")),
            final_review=data.get("final_review"),
            integration_verification=data.get("integration_verification"),
            token_usage=dict(data.get("token_usage", {})),
            pr_url=str(data.get("pr_url", "")),
            merged_to_branch=data.get("merged_to_branch"),
            merge_commit_sha=data.get("merge_commit_sha"),
            pushed_remote=data.get("pushed_remote"),
            pushed_branch=data.get("pushed_branch"),
            error=str(data.get("error", "")),
        )
