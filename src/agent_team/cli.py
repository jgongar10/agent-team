"""Command-line interface for agent-team."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from agent_team import __version__, git_ops
from agent_team.config import (
    CLI_PRESETS,
    HTTP_PRESETS,
    VALID_PRESETS,
    ConfigError,
    NoTeamConfig,
    build_mock_config,
    find_config_path,
    global_config_path,
    load_config,
)
from agent_team.chat_hub import ChatHub
from agent_team.models import RunState
from agent_team.presets import Orchestrator
from agent_team.scaffold import init_project, run_doctor
from agent_team.setup_wizard import run_setup_wizard
from agent_team.state import RunStore
from agent_team.web_server import serve_web_ui


def _print_run_summary(state: RunState) -> None:
    print(f"\nRun ID:             {state.run_id}")
    print(f"Preset:             {state.preset}")
    print(f"Status:             {state.status}")
    print(f"Goal:               {state.goal}")
    print(f"Base SHA:           {state.base_sha[:10]}")
    print(f"Integration branch: {state.integration_branch}")
    if state.merged_to_branch:
        commit = f" ({state.merge_commit_sha[:10]})" if state.merge_commit_sha else ""
        print(f"Merged to branch:   {state.merged_to_branch}{commit}")
    if state.pushed_remote or state.pushed_branch:
        print(f"Pushed to:          {state.pushed_remote or '-'}/{state.pushed_branch or '-'}")
    if state.winner_task_id:
        print(f"Tournament winner:  {state.winner_task_id} ({state.judge_rationale})")
    if state.pr_url:
        print(f"Pull Request:       {state.pr_url}")
    if state.error:
        print(f"Error:              {state.error}")

    if state.tasks:
        print("\nTasks:")
        print(f"  {'TASK ID':<24} {'STATUS':<11} {'ATTEMPTS':<9} {'MERGED':<7} {'COMMIT':<10} AGENTS")
        print(f"  {'-' * 24} {'-' * 11} {'-' * 9} {'-' * 7} {'-' * 10} {'-' * 20}")
        for tid, ts in state.tasks.items():
            agents = ",".join(dict.fromkeys(a.agent_name for a in ts.attempts)) or "-"
            commit = ts.commit_sha[:8] if ts.commit_sha else "-"
            merged = "yes" if ts.merged else "no"
            print(
                f"  {tid:<24} {ts.status:<11} {len(ts.attempts):<9} {merged:<7} {commit:<10} {agents}"
            )
            if ts.last_error:
                print(f"    -> last_error: {ts.last_error.splitlines()[0][:120]}")


def _load_or_mock_config(repo_root: Path, args: argparse.Namespace):
    if getattr(args, "dry_run", False):
        cfg = build_mock_config(preset=getattr(args, "preset", None) or "lead-workers")
    else:
        cfg_path = find_config_path(repo_root, getattr(args, "config", None))
        cfg = load_config(cfg_path)

    if getattr(args, "preset", None):
        cfg.preset = args.preset
    if getattr(args, "base_ref", None):
        cfg.base_ref = args.base_ref
    if getattr(args, "max_parallel", None):
        cfg.max_parallel = args.max_parallel
    if getattr(args, "no_review", False):
        cfg.review_enabled = False
    return cfg


def _cmd_init(args: argparse.Namespace) -> int:
    target = Path(args.path).expanduser().resolve()
    if args.interactive:
        return run_setup_wizard(target)
    results = init_project(
        target,
        force=args.force,
        with_workflow=not args.no_workflow,
        with_agents_md=not args.no_agents_md,
    )
    print(f"Initialized agent-team in {target}:")
    for rel, status in results.items():
        print(f"  [{status:<9}] {rel}")
    print("\nNext steps:")
    print("  1. Run `agent-team setup` for an interactive configuration menu, or edit .agent-team/team.toml.")
    print("  2. Run `agent-team doctor` to verify tools & API keys.")
    print('  3. Test safely with `agent-team run "Smoke test" --dry-run`.')
    return 0


def _cmd_setup(args: argparse.Namespace) -> int:
    target = Path(args.path).expanduser().resolve()
    return run_setup_wizard(target, global_mode=args.global_mode)


def _cmd_run(args: argparse.Namespace) -> int:
    repo_root = git_ops.resolve_repo_root(Path(args.repo).expanduser().resolve())
    cfg = _load_or_mock_config(repo_root, args)
    orchestrator = Orchestrator(repo_root=repo_root, config=cfg)
    state = orchestrator.run(
        args.goal,
        preset_override=args.preset,
        open_pr=args.open_pr,
        draft_pr=not args.ready_pr,
        cleanup_override=True if args.cleanup else None,
        auto_merge=args.auto_merge,
        auto_push=args.auto_push,
    )
    _print_run_summary(state)
    return 0 if state.status == "completed" else 1


def _cmd_resume(args: argparse.Namespace) -> int:
    repo_root = git_ops.resolve_repo_root(Path(args.repo).expanduser().resolve())
    cfg = _load_or_mock_config(repo_root, args)
    orchestrator = Orchestrator(repo_root=repo_root, config=cfg)
    state = orchestrator.resume(
        args.run_id,
        open_pr=args.open_pr,
        draft_pr=not args.ready_pr,
        cleanup_override=True if args.cleanup else None,
        auto_merge=args.auto_merge,
        auto_push=args.auto_push,
    )
    _print_run_summary(state)
    return 0 if state.status == "completed" else 1


def _cmd_status(args: argparse.Namespace) -> int:
    repo_root = git_ops.resolve_repo_root(Path(args.repo).expanduser().resolve())
    runs_root = repo_root / ".agent-team" / "runs"
    store = RunStore(runs_root)
    if args.run_id:
        state = store.load_state(args.run_id)
    else:
        runs = store.list_runs()
        if not runs:
            print("No runs recorded yet.")
            return 0
        state = runs[0]
    _print_run_summary(state)
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    repo_root = git_ops.resolve_repo_root(Path(args.repo).expanduser().resolve())
    store = RunStore(repo_root / ".agent-team" / "runs")
    runs = store.list_runs()
    if not runs:
        print("No runs recorded yet.")
        return 0
    print(f"{'RUN ID':<24} {'PRESET':<14} {'STATUS':<11} {'TASKS':<7} GOAL")
    print(f"{'-' * 24} {'-' * 14} {'-' * 11} {'-' * 7} {'-' * 36}")
    for r in runs:
        done = sum(1 for t in r.tasks.values() if t.status == "completed")
        ratio = f"{done}/{len(r.tasks)}"
        print(f"{r.run_id:<24} {r.preset:<14} {r.status:<11} {ratio:<7} {r.goal[:60]}")
    return 0


def _cmd_cleanup(args: argparse.Namespace) -> int:
    repo_root = git_ops.resolve_repo_root(Path(args.repo).expanduser().resolve())
    cfg = build_mock_config()
    orchestrator = Orchestrator(repo_root=repo_root, config=cfg)
    orchestrator.cleanup(args.run_id, delete_branches=args.delete_branches)
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    healthy, lines = run_doctor(Path(args.repo).expanduser().resolve(), config_override=args.config)
    for line in lines:
        print(line)
    return 0 if healthy else 1


def _cmd_presets(_args: argparse.Namespace) -> int:
    print("Orchestration presets (--preset / team.preset):")
    for p in VALID_PRESETS:
        print(f"  - {p}")
    print("\nBuilt-in CLI adapter presets (agents.<name>.preset):")
    for name, info in sorted(CLI_PRESETS.items()):
        print(f"  - {name:<10} cmd={' '.join(info['command'])} (input={info['input_mode']})")
    print("\nBuilt-in HTTP adapter presets (agents.<name>.preset):")
    for name, info in sorted(HTTP_PRESETS.items()):
        print(
            f"  - {name:<10} style={info['api_style']:<9} "
            f"base={info['api_base']} (env={info['api_key_env'] or 'none'})"
        )
    return 0


def _cmd_tui(args: argparse.Namespace) -> int:
    from agent_team.terminal_ui import run_terminal

    repo = str(git_ops.resolve_repo_root(Path(args.repo).expanduser().resolve())) if args.repo else None
    return run_terminal(args.port, repo, check=args.check)


def _cmd_ui(args: argparse.Namespace) -> int:
    repo_root = git_ops.resolve_repo_root(Path(args.repo).expanduser().resolve())
    cfg_path: Path | None = None
    config_required = False
    explicit_cfg = getattr(args, "config", None)
    if getattr(args, "dry_run", False):
        cfg = _load_or_mock_config(repo_root, args)
    else:
        gpath = global_config_path()
        if explicit_cfg is None and gpath.is_file():
            cfg_path = gpath
            cfg = load_config(cfg_path)
            if getattr(args, "preset", None):
                cfg.preset = args.preset
            if getattr(args, "base_ref", None):
                cfg.base_ref = args.base_ref
            if getattr(args, "max_parallel", None):
                cfg.max_parallel = args.max_parallel
            if getattr(args, "no_review", False):
                cfg.review_enabled = False
        else:
            try:
                cfg_path = find_config_path(repo_root, explicit_cfg)
            except NoTeamConfig:
                config_required = True
                cfg = build_mock_config(preset=getattr(args, "preset", None) or "lead-workers")
            else:
                cfg = _load_or_mock_config(repo_root, args)
    hub = ChatHub(
        repo_root=repo_root, config=cfg, dry_run=args.dry_run, config_path=cfg_path,
        config_required=config_required,
    )
    if args.run_id:
        hub.select_run(args.run_id)
    return serve_web_ui(
        hub,
        host=args.host,
        port=args.port,
        open_browser=not args.no_open,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-team",
        description="Deterministic multi-agent orchestration engine with git worktree isolation.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_init = sub.add_parser("init", help="Bootstrap team.toml, role prompts, AGENTS.md, and CI workflow")
    p_init.add_argument("path", nargs="?", default=".", help="Target repository directory")
    p_init.add_argument("-i", "--interactive", action="store_true", help="Launch step-by-step interactive setup menu")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing files")
    p_init.add_argument("--no-workflow", action="store_true", help="Skip .github/workflows/agent-team.yml")
    p_init.add_argument("--no-agents-md", action="store_true", help="Skip AGENTS.md template")
    p_init.set_defaults(func=_cmd_init)

    p_setup = sub.add_parser(
        "setup",
        aliases=["menu"],
        help="Interactive step-by-step menu to configure your entire agent team",
    )
    p_setup.add_argument("path", nargs="?", default=".", help="Target repository directory")
    p_setup.add_argument(
        "-g",
        "--global",
        dest="global_mode",
        action="store_true",
        help="Save as global user profile (~/.config/agent-team/team.toml)",
    )
    p_setup.set_defaults(func=_cmd_setup)

    p_run = sub.add_parser("run", help="Start a new multi-agent run")
    p_run.add_argument("goal", help="High-level objective for the agent team")
    p_run.add_argument("--repo", default=".", help="Target git repository (default: current directory)")
    p_run.add_argument("--config", help="Path to team.toml")
    p_run.add_argument("--preset", choices=VALID_PRESETS, help="Override orchestration preset")
    p_run.add_argument("--base-ref", help="Git ref to branch from (default: config base_ref)")
    p_run.add_argument("--max-parallel", type=int, help="Override max concurrent workers")
    p_run.add_argument("--no-review", action="store_true", help="Disable independent reviewer stage")
    p_run.add_argument("--dry-run", action="store_true", help="Run with built-in mock adapter (zero tokens)")
    p_run.add_argument("--open-pr", action="store_true", help="Push integration branch and open GitHub PR")
    p_run.add_argument("--ready-pr", action="store_true", help="Open PR as ready instead of draft")
    p_run.add_argument("--cleanup", action="store_true", help="Remove temporary worktrees after run")
    p_run.add_argument(
        "--auto-merge",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Merge the integration branch into the current branch on success",
    )
    p_run.add_argument(
        "--auto-push",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Push the merged branch to the configured remote on success",
    )
    p_run.set_defaults(func=_cmd_run)

    p_res = sub.add_parser("resume", help="Resume an interrupted or failed run")
    p_res.add_argument("run_id", help="Run ID to resume")
    p_res.add_argument("--repo", default=".", help="Target git repository")
    p_res.add_argument("--config", help="Path to team.toml")
    p_res.add_argument("--dry-run", action="store_true", help="Resume with mock adapter")
    p_res.add_argument("--open-pr", action="store_true", help="Open GitHub PR upon completion")
    p_res.add_argument("--ready-pr", action="store_true", help="Open PR as ready instead of draft")
    p_res.add_argument("--cleanup", action="store_true", help="Remove temporary worktrees after run")
    p_res.add_argument(
        "--auto-merge",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Merge the integration branch into the current branch on success",
    )
    p_res.add_argument(
        "--auto-push",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Push the merged branch to the configured remote on success",
    )
    p_res.set_defaults(func=_cmd_resume)

    p_status = sub.add_parser("status", help="Inspect a run's tasks, attempts, and branches")
    p_status.add_argument("run_id", nargs="?", help="Run ID (defaults to most recent)")
    p_status.add_argument("--repo", default=".", help="Target git repository")
    p_status.set_defaults(func=_cmd_status)

    p_list = sub.add_parser("list", help="List recorded runs in this repository")
    p_list.add_argument("--repo", default=".", help="Target git repository")
    p_list.set_defaults(func=_cmd_list)

    p_clean = sub.add_parser("cleanup", help="Remove temporary git worktrees for a run")
    p_clean.add_argument("run_id", help="Run ID to clean up")
    p_clean.add_argument("--repo", default=".", help="Target git repository")
    p_clean.add_argument("--delete-branches", action="store_true", help="Also delete local run branches")
    p_clean.set_defaults(func=_cmd_cleanup)

    p_doc = sub.add_parser("doctor", help="Check git, gh, team.toml, CLI tools, and API keys")
    p_doc.add_argument("--repo", default=".", help="Target git repository")
    p_doc.add_argument("--config", help="Path to team.toml")
    p_doc.set_defaults(func=_cmd_doctor)

    p_pre = sub.add_parser("presets", help="List built-in orchestration, CLI, and HTTP presets")
    p_pre.set_defaults(func=_cmd_presets)

    p_ui = sub.add_parser(
        "ui",
        aliases=["web", "dashboard"],
        help="Launch local Web UI with live agent status, reasoning, context, diffs, 1-on-1 and #equipo chat",
    )
    p_ui.add_argument("--repo", default=".", help="Target git repository (default: current directory)")
    p_ui.add_argument("--config", help="Path to team.toml")
    p_ui.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_ui.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    p_ui.add_argument("--run-id", help="Pre-select an existing run ID")
    p_ui.add_argument("--dry-run", action="store_true", help="Run UI with built-in mock agents (zero tokens)")
    p_ui.add_argument("--no-open", action="store_true", help="Do not auto-open the browser")
    p_ui.set_defaults(func=_cmd_ui)

    p_tui = sub.add_parser("tui", help="Conecta una interfaz de terminal al chat local de Agent Team")
    p_tui.add_argument("--port", type=int, default=8765, help="Puerto de Agent Team en 127.0.0.1")
    p_tui.add_argument("--repo", help="Fija el proyecto que debe tener abierto el servidor")
    p_tui.add_argument("--check", action="store_true", help="Comprueba la conexión sin abrir la interfaz")
    p_tui.set_defaults(func=_cmd_tui)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ConfigError, git_ops.GitError, FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
