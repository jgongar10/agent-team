"""Safe git worktree, branch, commit, merge, and PR operations."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class GitError(RuntimeError):
    """Raised when a git or gh command fails."""


class MergeConflictError(GitError):
    """Raised when merging a task branch into the integration branch conflicts."""

    def __init__(self, message: str, conflicted_files: list[str]) -> None:
        super().__init__(message)
        self.conflicted_files = conflicted_files


class WorkingTreeDirtyError(GitError):
    """Raised when an operation requires a clean working tree but local changes exist."""

    def __init__(self, changed_count: int, branch: str = "") -> None:
        where = f" en la rama '{branch}'" if branch else ""
        super().__init__(
            f"Hay {changed_count} archivo(s) sin commitear{where}. "
            "Haz commit o stash de tus cambios antes de continuar."
        )
        self.changed_count = changed_count
        self.branch = branch


@dataclass
class ApplyResult:
    """Outcome of applying an integration branch onto the user's checkout."""

    ok: bool
    method: str
    message: str
    files: list[str] = field(default_factory=list)
    target_branch: str = ""


def _fallback_identity_env(worktree: Path) -> dict[str, str]:
    """Provide a deterministic commit identity only when git config is missing."""
    extra: dict[str, str] = {}
    if not run_git(worktree, ["config", "user.name"], check=False).stdout.strip():
        extra["GIT_AUTHOR_NAME"] = "agent-team"
        extra["GIT_COMMITTER_NAME"] = "agent-team"
    if not run_git(worktree, ["config", "user.email"], check=False).stdout.strip():
        extra["GIT_AUTHOR_EMAIL"] = "agent-team@local"
        extra["GIT_COMMITTER_EMAIL"] = "agent-team@local"
    return extra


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


def current_branch(repo_root: Path) -> str:
    """Return the active branch name, raising `GitError` when HEAD is detached."""
    proc = run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"], check=False)
    branch = proc.stdout.strip()
    if proc.returncode != 0 or not branch or branch == "HEAD":
        detail = (proc.stderr or proc.stdout).strip()
        suffix = f": {detail}" if detail else ""
        raise GitError(
            f"HEAD is detached or has no active branch in '{repo_root}'; "
            f"unable to determine the current branch{suffix}"
        )
    return branch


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


def list_changed_files(worktree_path: Path, base_ref: str = "HEAD") -> list[str]:
    """Return sorted POSIX relative paths of tracked edits and untracked files in `worktree_path`."""
    ignored_prefixes = (".git/", ".agent-team/")
    changed: set[str] = set()

    tracked = run_git(worktree_path, ["diff", "--name-only", base_ref], check=False)
    for raw in tracked.stdout.splitlines():
        rel = raw.strip().replace("\\", "/").lstrip("./")
        if not rel or rel.startswith(ignored_prefixes):
            continue
        if "/__pycache__/" in f"/{rel}" or rel.endswith((".pyc", ".pyo")):
            continue
        changed.add(rel)

    untracked = run_git(
        worktree_path,
        ["ls-files", "--others", "--exclude-standard"],
        check=False,
    )
    for raw in untracked.stdout.splitlines():
        rel = raw.strip().replace("\\", "/").lstrip("./")
        if not rel or rel.startswith(ignored_prefixes):
            continue
        if "/__pycache__/" in f"/{rel}" or rel.endswith((".pyc", ".pyo")):
            continue
        changed.add(rel)

    return sorted(changed)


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


def git_status(repo_root: Path, *, include_untracked: bool = True) -> dict[str, Any]:
    """Return the current branch plus a compact dirty/changed summary.

    When `include_untracked` is false, untracked files are ignored so runtime
    artifacts (logs, caches) do not make the tree look dirty.
    """
    branch_proc = run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"], check=False)
    branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else ""
    if branch == "HEAD":  # detached HEAD
        branch = ""
    args = ["status", "--porcelain"]
    if not include_untracked:
        args.append("--untracked-files=no")
    status_proc = run_git(repo_root, args, check=False)
    changed = [line for line in status_proc.stdout.splitlines() if line.strip()]
    return {
        "branch": branch,
        "dirty": bool(changed),
        "changed_count": len(changed),
    }


def list_local_branches(repo_root: Path) -> set[str]:
    """Return every local branch name in one git call (used to annotate run history)."""
    proc = run_git(
        repo_root,
        ["for-each-ref", "--format=%(refname:short)", "refs/heads"],
        check=False,
    )
    return {line.strip() for line in proc.stdout.splitlines() if line.strip()}


def branch_diff(repo_root: Path, base_sha: str, branch: str) -> dict[str, Any]:
    """Return the full diff and per-file summary between `base_sha` and `branch`."""
    if not branch_exists(repo_root, branch):
        raise FileNotFoundError(f"La rama de integración '{branch}' no existe.")
    diff = run_git(repo_root, ["diff", f"{base_sha}..{branch}"]).stdout
    stat = run_git(repo_root, ["diff", "--stat", f"{base_sha}..{branch}"]).stdout
    numstat = run_git(repo_root, ["diff", "--numstat", f"{base_sha}..{branch}"]).stdout

    files: list[dict[str, Any]] = []
    for line in numstat.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        added, deleted, path = parts[0], parts[1], parts[2]
        files.append(
            {
                "path": path,
                "additions": int(added) if added.isdigit() else None,
                "deletions": int(deleted) if deleted.isdigit() else None,
            }
        )
    return {"diff": diff, "stat": stat, "files": files}


def merge_branch(
    repo_root: Path,
    branch: str,
    *,
    squash: bool = False,
    message: str | None = None,
    allow_untracked: bool = True,
) -> str:
    """Merge `branch` into the current branch, aborting cleanly on conflict.

    Only tracked changes make the tree dirty when `allow_untracked` is true, so
    runtime artifacts left in the repository do not block the merge. Raises
    `WorkingTreeDirtyError` before touching git, and `MergeConflictError` after
    aborting the merge and restoring a clean tree.
    """
    status = git_status(repo_root, include_untracked=not allow_untracked)
    if status["dirty"]:
        raise WorkingTreeDirtyError(status["changed_count"], status["branch"])
    if not branch_exists(repo_root, branch):
        raise FileNotFoundError(f"La rama de integración '{branch}' no existe.")

    commit_message = message or "Merge agent-team run"
    extra = _fallback_identity_env(repo_root)
    if squash:
        args = ["merge", "--squash", branch]
    else:
        args = ["merge", "--no-ff", "-m", commit_message, branch]

    proc = run_git(repo_root, args, check=False, extra_env=extra)
    if proc.returncode != 0:
        conflict_proc = run_git(
            repo_root, ["diff", "--name-only", "--diff-filter=U"], check=False
        )
        conflicted = [f.strip() for f in conflict_proc.stdout.splitlines() if f.strip()]
        run_git(repo_root, ["merge", "--abort"], check=False)
        # `git merge --squash` does not create MERGE_HEAD, so `--abort` may not clean it.
        if git_status(repo_root, include_untracked=False)["dirty"]:
            run_git(repo_root, ["reset", "--hard", "HEAD"], check=False)
        raise MergeConflictError(
            f"Conflicto al fusionar '{branch}' en la rama actual: "
            f"{', '.join(conflicted) or proc.stderr.strip()}",
            conflicted_files=conflicted,
        )

    if squash:
        staged = run_git(repo_root, ["diff", "--cached", "--quiet"], check=False)
        if staged.returncode != 0:  # staged changes exist -> create the squash commit
            run_git(repo_root, ["commit", "-m", commit_message], extra_env=extra)
    return resolve_commit_sha(repo_root, "HEAD")


def _git_output_path(raw: str) -> str:
    """Normalize a path printed by git, unquoting the C-style representation."""
    path = raw.strip()
    if len(path) >= 2 and path.startswith('"') and path.endswith('"'):
        inner = path[1:-1]
        try:
            path = bytes(inner, "utf-8").decode("unicode_escape")
        except UnicodeDecodeError:
            path = inner
    return path


def _working_tree_paths(repo_root: Path) -> set[str]:
    """Return every tracked-dirty and untracked path reported by `git status`."""
    proc = run_git(
        repo_root,
        ["status", "--porcelain", "--untracked-files=all"],
        check=False,
    )
    paths: set[str] = set()
    for line in proc.stdout.splitlines():
        if len(line) < 4 or not line.strip():
            continue
        payload = line[3:]
        candidates = payload.split(" -> ", 1) if " -> " in payload else [payload]
        for candidate in candidates:
            path = _git_output_path(candidate)
            if path:
                paths.add(path)
    return paths


def _diff_against_integration(repo_root: Path, integration_branch: str) -> tuple[list[str], str]:
    """Return the integration diff paths plus an error message when git fails."""
    proc = run_git(
        repo_root,
        ["diff", "--name-only", f"HEAD...{integration_branch}"],
        check=False,
    )
    if proc.returncode != 0:
        return [], (proc.stderr or proc.stdout).strip()
    files = [_git_output_path(line) for line in proc.stdout.splitlines() if line.strip()]
    return files, ""


def _path_overlaps(path: str, candidates: set[str]) -> bool:
    """True when `path` equals or shares a directory prefix with any candidate."""
    for candidate in candidates:
        if path == candidate:
            return True
        if candidate.endswith("/") and path.startswith(candidate):
            return True
        if path.startswith(f"{candidate}/"):
            return True
    return False


def _count_archivos(count: int) -> str:
    return f"{count} archivo" if count == 1 else f"{count} archivos"


def _format_conflict_paths(paths: list[str]) -> str:
    shown = paths[:5]
    listing = ", ".join(f"`{path}`" for path in shown)
    remaining = len(paths) - len(shown)
    if remaining > 0:
        listing += f" y {remaining} más"
    return listing


def apply_integration_branch(
    repo_root: Path,
    integration_branch: str,
    base_branch: str | None = None,
) -> ApplyResult:
    """Safely merge `integration_branch` into the user's current checkout.

    Only fast-forwards or regular merges are attempted, and only when local
    modifications do not overlap the integration diff. Local work is never
    discarded and no remote is contacted.
    """
    repo_root = Path(repo_root)
    branch_proc = run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"], check=False)
    current = branch_proc.stdout.strip()
    if branch_proc.returncode != 0 or not current or current == "HEAD":
        return ApplyResult(
            ok=False,
            method="skipped",
            message="No se aplicó: HEAD está en estado detached, sin una rama activa.",
        )
    if base_branch and base_branch != current:
        return ApplyResult(
            ok=False,
            method="skipped",
            message=(
                f"No se aplicó: tu checkout está en la rama '{current}', "
                f"no en '{base_branch}'."
            ),
            target_branch=current,
        )
    if not branch_exists(repo_root, integration_branch):
        return ApplyResult(
            ok=False,
            method="skipped",
            message=(
                f"No se aplicó: la rama de integración '{integration_branch}' no existe."
            ),
            target_branch=current,
        )

    files, diff_error = _diff_against_integration(repo_root, integration_branch)
    if diff_error:
        return ApplyResult(
            ok=False,
            method="skipped",
            message=(
                f"No se pudo calcular el diff de '{integration_branch}': {diff_error}"
            ),
            target_branch=current,
        )
    if not files:
        return ApplyResult(
            ok=True,
            method="noop",
            message=f"No hay cambios pendientes de aplicar en `{current}`.",
            target_branch=current,
        )

    dirty_paths = _working_tree_paths(repo_root)
    conflicting = list(
        dict.fromkeys(path for path in files if _path_overlaps(path, dirty_paths))
    )
    if conflicting:
        return ApplyResult(
            ok=False,
            method="blocked",
            message=(
                "No se aplicó: hay cambios locales sin commitear en archivos que "
                f"la integración modifica: {_format_conflict_paths(conflicting)}. "
                "Haz commit o mueve esos cambios antes de reintentar."
            ),
            files=files,
            target_branch=current,
        )

    extra = _fallback_identity_env(repo_root)
    fast_forward = run_git(
        repo_root,
        ["merge", "--ff-only", integration_branch],
        check=False,
        extra_env=extra,
    )
    if fast_forward.returncode == 0:
        return ApplyResult(
            ok=True,
            method="fast-forward",
            message=(
                f"Cambios aplicados en `{current}` "
                f"(fast-forward, {_count_archivos(len(files))})."
            ),
            files=files,
            target_branch=current,
        )

    merge = run_git(
        repo_root,
        ["merge", "--no-edit", integration_branch],
        check=False,
        extra_env=extra,
    )
    if merge.returncode == 0:
        return ApplyResult(
            ok=True,
            method="merge",
            message=(
                f"Cambios aplicados en `{current}` "
                f"(merge, {_count_archivos(len(files))})."
            ),
            files=files,
            target_branch=current,
        )

    conflict_proc = run_git(
        repo_root,
        ["diff", "--name-only", "--diff-filter=U"],
        check=False,
    )
    conflicted = [line.strip() for line in conflict_proc.stdout.splitlines() if line.strip()]
    run_git(repo_root, ["merge", "--abort"], check=False)
    detail = (
        _format_conflict_paths(conflicted)
        if conflicted
        else (merge.stderr or merge.stdout).strip()
    )
    suffix = f" ({detail})" if detail else ""
    return ApplyResult(
        ok=False,
        method="conflict",
        message=(
            f"No se pudo aplicar la integración en `{current}`: "
            f"conflicto al fusionar{suffix}. Se revirtió el merge."
        ),
        files=files,
        target_branch=current,
    )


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
    extra = _fallback_identity_env(integration_worktree)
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


def push_branch(
    repo_root: Path,
    branch: str,
    *,
    remote: str = "origin",
    set_upstream: bool = True,
) -> str:
    """Push `branch` to `remote` and return `"<remote>/<branch>"` on success."""
    branch = (branch or "").strip()
    remote = (remote or "").strip()
    if not branch:
        raise GitError("A branch name is required to push.")
    if not remote:
        raise GitError("A remote name is required to push.")

    args = ["push"]
    if set_upstream:
        args.append("-u")
    args.extend([remote, branch])

    proc = run_git(repo_root, args, check=False)
    if proc.returncode != 0:
        detail = "\n".join(
            part.strip() for part in (proc.stderr, proc.stdout) if part and part.strip()
        )
        raise GitError(
            f"git push {remote} {branch} failed (exit {proc.returncode}): "
            f"{detail or 'no output'}"
        )
    return f"{remote}/{branch}"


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
