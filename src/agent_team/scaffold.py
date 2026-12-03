"""Project scaffolding (`agent-team init`) and diagnostics (`agent-team doctor`)."""

from __future__ import annotations

import os
import shutil
import subprocess
from importlib import resources
from pathlib import Path

from agent_team import git_ops
from agent_team.config import ConfigError, find_config_path, load_config
from agent_team.opencode_relay import OpenCodeRelayClient

ROLE_FILES = ("lead.md", "scout.md", "spec.md", "worker.md", "escalator.md", "reviewer.md", "judge.md")
GITIGNORE_ENTRIES = (".agent-team/runs/", ".agent-team/worktrees/")


def _asset_text(*parts: str) -> str:
    return resources.files("agent_team").joinpath("assets", *parts).read_text(encoding="utf-8")


def _write_if_allowed(dest: Path, content: str, *, force: bool) -> str:
    if dest.exists() and not force:
        return "skipped"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(content, encoding="utf-8")
    return "written"


def _ensure_gitignore(repo_root: Path) -> str:
    gi_path = repo_root / ".gitignore"
    existing = gi_path.read_text(encoding="utf-8") if gi_path.is_file() else ""
    existing_lines = {line.strip() for line in existing.splitlines()}
    missing = [entry for entry in GITIGNORE_ENTRIES if entry not in existing_lines]
    if not missing:
        return "unchanged"
    prefix = "" if (not existing or existing.endswith("\n")) else "\n"
    block = "\n# Agent Team runtime state\n" + "\n".join(missing) + "\n"
    gi_path.write_text(existing + prefix + block, encoding="utf-8")
    return "updated"


def init_project(
    target_dir: Path,
    *,
    force: bool = False,
    with_workflow: bool = True,
    with_agents_md: bool = True,
) -> dict[str, str]:
    """Bootstrap `.agent-team/`, role templates, optional AGENTS.md, and GitHub workflow."""
    root = target_dir.resolve()
    results: dict[str, str] = {}

    results[".agent-team/team.toml"] = _write_if_allowed(
        root / ".agent-team" / "team.toml",
        _asset_text("templates", "team.toml"),
        force=force,
    )
    results[".agent-team/task-contract.schema.json"] = _write_if_allowed(
        root / ".agent-team" / "task-contract.schema.json",
        _asset_text("templates", "task-contract.schema.json"),
        force=force,
    )

    for role_file in ROLE_FILES:
        results[f".agent-team/roles/{role_file}"] = _write_if_allowed(
            root / ".agent-team" / "roles" / role_file,
            _asset_text("roles", role_file),
            force=force,
        )

    if with_agents_md:
        results["AGENTS.md"] = _write_if_allowed(
            root / "AGENTS.md",
            _asset_text("templates", "AGENTS.md"),
            force=force,
        )

    if with_workflow:
        results[".github/workflows/agent-team.yml"] = _write_if_allowed(
            root / ".github" / "workflows" / "agent-team.yml",
            _asset_text("templates", "github-agent-team.yml"),
            force=force,
        )

    results[".gitignore"] = _ensure_gitignore(root)
    return results


def run_doctor(target_dir: Path, config_override: str | Path | None = None) -> tuple[bool, list[str]]:
    """Inspect environment prerequisites, git repo health, and configured agents."""
    lines: list[str] = []
    healthy = True

    # 1. Core binaries
    git_bin = shutil.which("git")
    if git_bin:
        lines.append(f"[OK]   git found: {git_bin}")
    else:
        lines.append("[FAIL] git not found in PATH")
        healthy = False

    gh_bin = shutil.which("gh")
    if gh_bin:
        auth = subprocess.run(["gh", "auth", "status"], text=True, capture_output=True, check=False)
        if auth.returncode == 0:
            lines.append(f"[OK]   gh CLI authenticated ({gh_bin})")
        else:
            lines.append(f"[WARN] gh found ({gh_bin}) but not authenticated (needed only for --open-pr)")
    else:
        lines.append("[WARN] gh CLI not installed (needed only for --open-pr)")

    # 2. Git repo check
    repo_root: Path | None = None
    try:
        repo_root = git_ops.resolve_repo_root(target_dir.resolve())
        head_sha = git_ops.resolve_commit_sha(repo_root, "HEAD")
        lines.append(f"[OK]   Git repository: {repo_root} (HEAD {head_sha[:8]})")
    except git_ops.GitError as exc:
        if config_override is not None:
            lines.append(f"[WARN] Current directory is not a git repo (run inside a git project to execute tasks)")
        else:
            lines.append(f"[FAIL] Not a valid git repo with commits: {exc}")
            healthy = False

    # 3. Config + agent readiness
    try:
        cfg_path = find_config_path(repo_root or target_dir.resolve(), config_override)
        cfg = load_config(cfg_path)
        lines.append(f"[OK]   Config loaded: {cfg_path} (preset='{cfg.preset}')")
    except ConfigError as exc:
        lines.append(f"[WARN] {exc}")
        return healthy, lines

    for name, spec in cfg.agents.items():
        if spec.adapter == "mock":
            lines.append(f"[OK]   Agent '{name}' (mock): ready")
        elif spec.adapter == "cli":
            binary = spec.command[0] if spec.command else ""
            found = shutil.which(binary) if binary else None
            if found:
                lines.append(f"[OK]   Agent '{name}' (cli:{spec.preset or binary}): {found}")
            else:
                lines.append(f"[WARN] Agent '{name}' (cli): binary '{binary}' not found in PATH")
        elif spec.adapter == "http":
            if spec.api_key_env:
                if os.environ.get(spec.api_key_env):
                    lines.append(
                        f"[OK]   Agent '{name}' (http:{spec.api_style}, model={spec.model}): "
                        f"{spec.api_key_env} set"
                    )
                else:
                    lines.append(
                        f"[WARN] Agent '{name}' (http:{spec.api_style}, model={spec.model}): "
                        f"env var {spec.api_key_env} is not set"
                    )
            else:
                lines.append(
                    f"[OK]   Agent '{name}' (http:{spec.api_style}, model={spec.model}): "
                    f"no API key required ({spec.api_base})"
                )

    has_opencode_agent = any(
        spec.adapter == "cli" and spec.preset == "opencode" for spec in cfg.agents.values()
    )
    relay = OpenCodeRelayClient.from_config_dict(cfg.opencode_relay)
    if has_opencode_agent or cfg.opencode_relay:
        if relay.is_active():
            shim = relay.shim_path()
            uses_shim, shim_desc = relay.opencode_uses_shim()
            proxy_ok, proxy_desc = relay.proxy_reachable()
            if proxy_ok:
                lines.append(
                    f"[OK]   opencode-relay active ({relay.relay_dir}): "
                    f"local proxy {proxy_desc}, max_retries={relay.max_retries()}, "
                    f"rebind_after={relay.rebind_after()}"
                )
            else:
                lines.append(
                    f"[WARN] opencode-relay configured ({relay.relay_dir}) "
                    f"but local proxy unreachable at {proxy_desc} "
                    "(run `systemctl --user start opencode-local-proxy`)"
                )
            if uses_shim:
                lines.append(f"[OK]   opencode shim in PATH: {shim_desc}")
            elif shim is not None:
                lines.append(
                    f"[OK]   opencode shim will be enforced by agent-team: {shim}"
                )
            else:
                lines.append(
                    f"[WARN] opencode-shim.sh not found under {relay.relay_dir}; "
                    f"PATH resolves to: {shim_desc}"
                )
        elif relay.settings.enabled is True:
            lines.append(
                f"[WARN] opencode-relay enabled in config but not installed at {relay.relay_dir}"
            )

    return healthy, lines
