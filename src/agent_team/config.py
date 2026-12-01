"""Configuration loading, built-in adapter presets, and validation."""

from __future__ import annotations

import os
import shlex
import tomllib
from pathlib import Path
from typing import Any

from agent_team.models import AgentSpec, TeamConfig

VALID_PRESETS = ("lead-workers", "pipeline", "tournament")
VALID_REVIEW_MODES = ("auto", "final", "per_task", "none")
VALID_ADAPTERS = ("cli", "http", "mock")
VALID_INPUT_MODES = ("stdin", "arg", "file")

# Default CLI command templates for popular headless coding agents.
# Placeholders supported in command elements: {model}, {prompt_file}, {workdir}, {role}
CLI_PRESETS: dict[str, dict[str, Any]] = {
    "antigravity": {
        "command": [
            "agy",
            "--output-format",
            "text",
            "--mode",
            "auto",
            "--disable-slash-commands",
            "-p",
        ],
        "model_flag": "--model",
        "input_mode": "arg",
    },
    "claude": {
        "command": ["claude", "-p", "--output-format", "text"],
        "model_flag": "--model",
        "input_mode": "stdin",
    },
    "codex": {
        "command": ["codex", "exec", "--full-auto", "-"],
        "model_flag": "--model",
        "input_mode": "stdin",
    },
    "opencode": {
        "command": ["opencode", "run"],
        "model_flag": "-m",
        "input_mode": "arg",
    },
    "aider": {
        "command": ["aider", "--yes-always", "--no-auto-commits", "--message-file", "{prompt_file}"],
        "model_flag": "--model",
        "input_mode": "file",
    },
}

CLI_PRESET_ALIASES: dict[str, str] = {
    "agy": "antigravity",
    "gemini": "antigravity",
}

# Default HTTP API presets (OpenAI-compatible + native Anthropic).
HTTP_PRESETS: dict[str, dict[str, Any]] = {
    "openai": {
        "api_base": "https://api.openai.com/v1",
        "api_key_env": "OPENAI_API_KEY",
        "api_style": "openai",
        "default_model": "gpt-4.1",
    },
    "openrouter": {
        "api_base": "https://openrouter.ai/api/v1",
        "api_key_env": "OPENROUTER_API_KEY",
        "api_style": "openai",
        "default_model": "anthropic/claude-sonnet-4",
    },
    "ollama": {
        "api_base": "http://127.0.0.1:11434/v1",
        "api_key_env": None,
        "api_style": "openai",
        "default_model": "qwen2.5-coder:14b",
    },
    "gemini": {
        "api_base": "https://generativelanguage.googleapis.com/v1beta/openai",
        "api_key_env": "GEMINI_API_KEY",
        "api_style": "openai",
        "default_model": "gemini-2.5-pro",
    },
    "anthropic": {
        "api_base": "https://api.anthropic.com/v1",
        "api_key_env": "ANTHROPIC_API_KEY",
        "api_style": "anthropic",
        "default_model": "claude-sonnet-4-20250514",
    },
}


class ConfigError(ValueError):
    """Raised when team.toml is missing or invalid."""


def _parse_command(raw_cmd: Any) -> list[str]:
    if raw_cmd is None:
        return []
    if isinstance(raw_cmd, str):
        return shlex.split(raw_cmd)
    if isinstance(raw_cmd, list):
        return [str(part) for part in raw_cmd]
    raise ConfigError(f"'command' must be a string or list of strings, got {type(raw_cmd).__name__}.")


def _build_agent_spec(name: str, raw: dict[str, Any]) -> AgentSpec:
    adapter = str(raw.get("adapter", "cli")).lower()
    if adapter not in VALID_ADAPTERS:
        raise ConfigError(
            f"Agent '{name}' uses invalid adapter '{adapter}'. Valid adapters: {', '.join(VALID_ADAPTERS)}."
        )

    preset = raw.get("preset")
    if preset is not None:
        preset = str(preset).lower()

    command = _parse_command(raw.get("command"))
    input_mode = str(raw.get("input_mode", "")).lower()
    model = str(raw["model"]) if raw.get("model") is not None else None
    api_base = str(raw["api_base"]) if raw.get("api_base") is not None else None
    api_key_env = str(raw["api_key_env"]) if raw.get("api_key_env") is not None else None
    api_style = str(raw.get("api_style", "openai")).lower()

    if adapter == "cli":
        if preset:
            preset = CLI_PRESET_ALIASES.get(preset, preset)
            if preset not in CLI_PRESETS:
                raise ConfigError(
                    f"Agent '{name}' references unknown CLI preset '{preset}'. "
                    f"Known CLI presets: {', '.join(sorted(CLI_PRESETS))}."
                )
            pdef = CLI_PRESETS[preset]
            if not command:
                command = list(pdef["command"])
                if model and pdef.get("model_flag"):
                    # Insert model flag right after the binary (and subcommand if present)
                    insert_idx = 2 if len(command) > 1 and not command[1].startswith("-") else 1
                    command[insert_idx:insert_idx] = [pdef["model_flag"], model]
            if not input_mode:
                input_mode = pdef["input_mode"]
        else:
            if not command:
                raise ConfigError(f"CLI agent '{name}' must define either 'preset' or 'command'.")
            if not input_mode:
                input_mode = "stdin"
        if input_mode not in VALID_INPUT_MODES:
            raise ConfigError(
                f"Agent '{name}' has invalid input_mode '{input_mode}'. "
                f"Valid modes: {', '.join(VALID_INPUT_MODES)}."
            )
    elif adapter == "http":
        if preset:
            if preset not in HTTP_PRESETS:
                raise ConfigError(
                    f"Agent '{name}' references unknown HTTP preset '{preset}'. "
                    f"Known HTTP presets: {', '.join(sorted(HTTP_PRESETS))}."
                )
            pdef = HTTP_PRESETS[preset]
            api_base = api_base or pdef["api_base"]
            if "api_key_env" not in raw:
                api_key_env = pdef["api_key_env"]
            if "api_style" not in raw:
                api_style = pdef["api_style"]
            model = model or pdef["default_model"]
        if not api_base:
            raise ConfigError(f"HTTP agent '{name}' must define 'api_base' or a known 'preset'.")
        if not model:
            raise ConfigError(f"HTTP agent '{name}' must define 'model' or a known 'preset'.")
        if api_style not in ("openai", "anthropic"):
            raise ConfigError(f"HTTP agent '{name}' has unsupported api_style '{api_style}'.")
        input_mode = "stdin"
    else:
        # mock adapter
        input_mode = "stdin"

    env = {str(k): os.path.expandvars(str(v)) for k, v in raw.get("env", {}).items()}
    extra_headers = {
        str(k): os.path.expandvars(str(v)) for k, v in raw.get("extra_headers", {}).items()
    }
    temperature = float(raw["temperature"]) if raw.get("temperature") is not None else None

    return AgentSpec(
        name=name,
        adapter=adapter,
        preset=preset,
        command=command,
        input_mode=input_mode,
        shell=bool(raw.get("shell", False)),
        model=model,
        api_base=api_base,
        api_key_env=api_key_env,
        api_style=api_style,
        temperature=temperature,
        max_tokens=int(raw.get("max_tokens", 4096)),
        timeout_seconds=int(raw.get("timeout_seconds", 600)),
        env=env,
        extra_headers=extra_headers,
        mock_script=dict(raw.get("mock_script", {})),
    )


def global_config_path() -> Path:
    """Return the user-wide default config path (~/.config/agent-team/team.toml)."""
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".config")
    return (base / "agent-team" / "team.toml").resolve()


def find_config_path(repo_root: Path, explicit: str | Path | None = None) -> Path:
    """Resolve team.toml from explicit path, project repo, or global user profile."""
    if explicit is not None:
        path = Path(explicit).expanduser().resolve()
        if not path.is_file():
            raise ConfigError(f"Configuration file not found: {path}")
        return path

    candidates = [
        repo_root / ".agent-team" / "team.toml",
        repo_root / "team.toml",
        global_config_path(),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise ConfigError(
        "No team.toml found. Run `agent-team setup` in your repository (or globally) or pass `--config <path>`."
    )


def load_config(config_path: Path) -> TeamConfig:
    """Parse and validate a team.toml file."""
    try:
        with config_path.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid TOML syntax in {config_path}: {exc}") from exc

    team_sec = data.get("team", {})
    verify_sec = data.get("verify", {})
    roles_sec = data.get("roles", {})
    tournament_sec = data.get("tournament", {})
    agents_sec = data.get("agents", {})

    preset = str(team_sec.get("preset", "lead-workers")).lower()
    if preset not in VALID_PRESETS:
        raise ConfigError(
            f"Invalid preset '{preset}' in {config_path}. Valid presets: {', '.join(VALID_PRESETS)}."
        )

    if not agents_sec:
        raise ConfigError(f"No [agents.<name>] entries defined in {config_path}.")

    agents = {
        str(name): _build_agent_spec(str(name), raw_agent)
        for name, raw_agent in agents_sec.items()
    }

    roles = {str(role): str(agent_name) for role, agent_name in roles_sec.items()}
    for role, agent_name in roles.items():
        if agent_name not in agents:
            raise ConfigError(
                f"[roles] maps '{role}' to unknown agent '{agent_name}' in {config_path}."
            )

    raw_verify_cmds = verify_sec.get("commands", [])
    if isinstance(raw_verify_cmds, str):
        verify_cmds = [raw_verify_cmds]
    else:
        verify_cmds = [str(cmd) for cmd in raw_verify_cmds]

    max_parallel = int(team_sec.get("max_parallel", 6))
    max_attempts = int(team_sec.get("max_attempts", 5))
    escalate_after = int(team_sec.get("escalate_after", 3))
    review_mode = str(team_sec.get("review_mode", "auto")).strip().lower()
    if review_mode not in VALID_REVIEW_MODES:
        raise ConfigError(
            f"Invalid team.review_mode '{review_mode}' in {config_path}. "
            f"Valid modes: {', '.join(VALID_REVIEW_MODES)}."
        )
    if max_parallel < 1:
        raise ConfigError("team.max_parallel must be >= 1.")
    if max_attempts < 1:
        raise ConfigError("team.max_attempts must be >= 1.")
    if escalate_after < 0:
        raise ConfigError("team.escalate_after must be >= 0.")

    candidates = [str(c) for c in tournament_sec.get("candidates", [])]
    for cand in candidates:
        if cand not in agents:
            raise ConfigError(f"[tournament].candidates references unknown agent '{cand}'.")

    return TeamConfig(
        preset=preset,
        base_ref=str(team_sec.get("base_ref", "HEAD")),
        max_parallel=max_parallel,
        max_attempts=max_attempts,
        escalate_after=escalate_after,
        review_enabled=bool(team_sec.get("review_enabled", True)),
        review_mode=review_mode,
        scout_enabled=bool(team_sec.get("scout_enabled", True)),
        auto_merge_integration=bool(team_sec.get("auto_merge_integration", True)),
        cleanup_worktrees=bool(team_sec.get("cleanup_worktrees", False)),
        fail_fast=bool(team_sec.get("fail_fast", False)),
        verify_cmds=verify_cmds,
        verify_timeout_seconds=int(verify_sec.get("timeout_seconds", 300)),
        worktree_root=str(team_sec.get("worktree_root", ".agent-team/worktrees")),
        runs_root=str(team_sec.get("runs_root", ".agent-team/runs")),
        roles_dir=str(team_sec.get("roles_dir", ".agent-team/roles")),
        roles=roles,
        tournament_candidates=candidates,
        agents=agents,
    )


def build_mock_config(preset: str = "lead-workers") -> TeamConfig:
    """Create an in-memory mock TeamConfig useful for dry runs and tests."""
    mock_agent = AgentSpec(name="mock", adapter="mock")
    return TeamConfig(
        preset=preset,
        max_parallel=2,
        max_attempts=3,
        escalate_after=1,
        review_enabled=True,
        roles={
            "lead": "mock",
            "spec": "mock",
            "worker": "mock",
            "escalator": "mock",
            "reviewer": "mock",
            "judge": "mock",
        },
        tournament_candidates=["mock-a", "mock-b"],
        agents={
            "mock": mock_agent,
            "mock-a": AgentSpec(name="mock-a", adapter="mock"),
            "mock-b": AgentSpec(name="mock-b", adapter="mock"),
        },
    )
