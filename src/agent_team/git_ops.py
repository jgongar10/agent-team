"""Safe git worktree, branch, commit, merge, and PR operations."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


class GitError(RuntimeError):
    """Raised when a git or gh command fails."""


class MergeConflictError(GitError):
    """Raised when merging a task branch into the integration branch conflicts."""

    def __init__(self, message: str, conflicted_files: list[str]) -> None:
        super().__init__(message)
        self.conflicted_files = conflicted_files


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    return env


def run_git(
    cwd: Path,
    args: list[str],
    *,
    check: bool = True,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = _git_env()
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise GitError(f"git {' '.join(args)} failed (exit {proc.returncode}): {detail}")
    return proc


def resolve_repo_root(path: Path) -> Path:
    """Find the git repository root containing `path`."""
    proc = run_git(path, ["rev-parse", "--show-toplevel"])
    return Path(proc.stdout.strip()).resolve()


def resolve_commit_sha(repo_root: Path, ref: str = "HEAD") -> str:
    """Resolve a git ref to a full commit SHA (verifying the repo has commits)."""
    proc = run_git(repo_root, ["rev-parse", "--verify", f"{ref}^{{commit}}"])
    return proc.stdout.strip()


def ensure_local_git_excludes(repo_root: Path, patterns: tuple[str, ...]) -> None:
    """Add runtime patterns to `.git/info/exclude` without touching tracked `.gitignore`."""
    proc = run_git(repo_root, ["rev-parse", "--git-path", "info/exclude"])
    exclude_path = Path(proc.stdout.strip())
    if not exclude_path.is_absolute():
        exclude_path = (repo_root / exclude_path).resolve()
    exclude_path.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude_path.read_text(encoding="utf-8") if exclude_path.is_file() else ""
    existing_lines = {line.strip() for line in existing.splitlines()}
    missing = [pat for pat in patterns if pat not in existing_lines]
    if not missing:
        return
    prefix = "" if (not existing or existing.endswith("\n")) else "\n"
    exclude_path.write_text(
        existing + prefix + "# agent-team runtime artifacts\n" + "\n".join(missing) + "\n",
        encoding="utf-8",
    )


def branch_exists(repo_root: Path, branch: str) -> bool:
    proc = run_git(repo_root, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], check=False)
    return proc.returncode == 0


def create_worktree(
    repo_root: Path,
    worktree_path: Path,
    branch: str,
    start_point: str,
) -> Path:
    """Create (or reuse) an isolated git worktree checked out on `branch`."""
    worktree_path = worktree_path.resolve()
    worktree_path.parent.mkdir(parents=True, exist_ok=True)

    if worktree_path.exists() and (worktree_path / ".git").exists():
        return worktree_path

    if branch_exists(repo_root, branch):
        run_git(repo_root, ["worktree", "add", str(worktree_path), branch])
    else:
        run_git(repo_root, ["worktree", "add", "-b", branch, str(worktree_path), start_point])
    return worktree_path


def remove_worktree(repo_root: Path, worktree_path: Path) -> None:
    """Remove a worktree cleanly if present."""
    if not worktree_path.exists():
        return
    run_git(repo_root, ["worktree", "remove", "--force", str(worktree_path)], check=False)
    run_git(repo_root, ["worktree", "prune"], check=False)


def delete_branch(repo_root: Path, branch: str) -> None:
    """Force-delete a local branch if it exists."""
    if branch and branch_exists(repo_root, branch):
        run_git(repo_root, ["branch", "-D", branch], check=False)


def get_worktree_diff(worktree_path: Path, base_ref: str = "HEAD") -> str:
    """Return a full diff including untracked files without mutating tracked commits."""
    # Stage intent-to-add for untracked files in a clean inspection? Instead use status + diff
    diff_parts: list[str] = []
    tracked = run_git(worktree_path, ["diff", base_ref], check=False).stdout
    if tracked.strip():
        diff_parts.append(tracked.rstrip())

    untracked_proc = run_git(
        worktree_path,
        ["ls-files", "--others", "--exclude-standard"],
        check=False,
    )
    for rel in [line.strip() for line in untracked_proc.stdout.splitlines() if line.strip()]:
        fpath = worktree_path / rel
        if not fpath.is_file():
            continue
        raw = fpath.read_bytes()
        if b"\x00" in raw[:512]:
            diff_parts.append(f"diff --git a/{rel} b/{rel}\nnew binary file {rel}")
            continue
        content = raw.decode("utf-8", errors="replace")
        added = "\n".join(f"+{line}" for line in content.splitlines())
        diff_parts.append(
            f"diff --git a/{rel} b/{rel}\nnew file mode 100644\n--- /dev/null\n+++ b/{rel}\n{added}"
        )

    return "\n\n".join(diff_parts)


def has_uncommitted_changes(worktree_path: Path) -> bool:
    proc = run_git(worktree_path, ["status", "--porcelain"])
    return bool(proc.stdout.strip())


def commit_all(worktree_path: Path, message: str) -> str:
    """Stage all changes in `worktree_path`, commit if dirty, and return HEAD sha."""
    run_git(worktree_path, ["add", "-A"])
    if has_uncommitted_changes(worktree_path):
        # Provide fallback identity only if git config lacks user.name / user.email
        extra: dict[str, str] = {}
        name_check = run_git(worktree_path, ["config", "user.name"], check=False)
        email_check = run_git(worktree_path, ["config", "user.email"], check=False)
        if not name_check.stdout.strip():
            extra["GIT_AUTHOR_NAME"] = "agent-team"
            extra["GIT_COMMITTER_NAME"] = "agent-team"
        if not email_check.stdout.strip():
            extra["GIT_AUTHOR_EMAIL"] = "agent-team@local"
            extra["GIT_COMMITTER_EMAIL"] = "agent-team@local"
        run_git(worktree_path, ["commit", "-m", message], extra_env=extra)
    return resolve_commit_sha(worktree_path, "HEAD")


def merge_branch_into_worktree(
    integration_worktree: Path,
    source_branch: str,
    message: str,
) -> str:
    """Merge `source_branch` into the integration worktree cleanly, aborting on conflict."""
    extra: dict[str, str] = {}
    if not run_git(integration_worktree, ["config", "user.name"], check=False).stdout.strip():
        extra["GIT_AUTHOR_NAME"] = "agent-team"
        extra["GIT_COMMITTER_NAME"] = "agent-team"
    if not run_git(integration_worktree, ["config", "user.email"], check=False).stdout.strip():
        extra["GIT_AUTHOR_EMAIL"] = "agent-team@local"
        extra["GIT_COMMITTER_EMAIL"] = "agent-team@local"

    proc = run_git(
        integration_worktree,
        ["merge", "--no-ff", "-m", message, source_branch],
        check=False,
        extra_env=extra,
    )
    if proc.returncode != 0:
        conflict_proc = run_git(
            integration_worktree,
            ["diff", "--name-only", "--diff-filter=U"],
            check=False,
        )
        conflicted = [f.strip() for f in conflict_proc.stdout.splitlines() if f.strip()]
        run_git(integration_worktree, ["merge", "--abort"], check=False)
        raise MergeConflictError(
            f"Merge conflict merging '{source_branch}' into integration branch: "
            f"{', '.join(conflicted) or proc.stderr.strip()}",
            conflicted_files=conflicted,
        )
    return resolve_commit_sha(integration_worktree, "HEAD")


def reset_worktree_to_ref(worktree_path: Path, ref: str) -> None:
    """Hard-reset a task worktree to a newer integration commit before retrying."""
    run_git(worktree_path, ["reset", "--hard", ref])
    run_git(worktree_path, ["clean", "-fd"])


def create_github_pr(
    repo_root: Path,
    branch: str,
    title: str,
    body: str,
    *,
    draft: bool = True,
) -> str:
    """Push branch to origin and open a GitHub PR via `gh pr create`."""
    run_git(repo_root, ["push", "-u", "origin", branch])
    cmd = ["gh", "pr", "create", "--head", branch, "--title", title, "--body", body]
    if draft:
        cmd.append("--draft")
    proc = subprocess.run(
        cmd,
        cwd=str(repo_root),
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise GitError(f"gh pr create failed (exit {proc.returncode}): {detail}")
    return proc.stdout.strip()
