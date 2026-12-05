"""Configuration loading, built-in adapter presets, and validation."""

from __future__ import annotations

import json
import os
import shlex
import threading
import tomllib
from pathlib import Path
from typing import Any

from agent_team.opencode_catalog import is_opencode_variant_id
from agent_team.models import AgentSpec, TeamConfig

VALID_PRESETS = ("lead-workers", "pipeline", "tournament")
VALID_REVIEW_MODES = ("auto", "final", "per_task", "none")
VALID_REASONING_EFFORTS = ("low", "medium", "high", "xhigh", "max")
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


class NoTeamConfig(ConfigError):
    """No implicit project or global configuration was found."""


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

    raw_account_id = raw.get("account_id")
    account_id = str(raw_account_id).strip() if raw_account_id is not None and str(raw_account_id).strip() else None

    command = _parse_command(raw.get("command"))
    input_mode = str(raw.get("input_mode", "")).lower()
    model = str(raw["model"]) if raw.get("model") is not None else None
    raw_effort = raw.get("reasoning_effort")
    explicit_effort = str(raw_effort or "").strip()
    exact_variant = adapter == "cli" and preset == "opencode"
    reasoning_effort = (explicit_effort if exact_variant else explicit_effort.lower()) or None
    gemini_native = adapter == "http" and (
        preset == "gemini"
        or str(raw.get("api_style", "")).lower() in ("gemini", "google", "google-gemini", "generativelanguage")
    )
    accepted_effort = (
        is_opencode_variant_id(reasoning_effort) if exact_variant and reasoning_effort
        else reasoning_effort in VALID_REASONING_EFFORTS or (gemini_native and reasoning_effort == "minimal")
    )
    if reasoning_effort and not accepted_effort:
        raise ConfigError(
            f"Agent '{name}' has invalid reasoning_effort '{reasoning_effort}'. "
            f"Valid values: {', '.join(VALID_REASONING_EFFORTS)}."
        )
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
        native_google = api_style in ("gemini", "google", "google-gemini", "generativelanguage")
        if api_style not in ("openai", "anthropic") and not native_google:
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
        account_id=account_id,
        command=command,
        input_mode=input_mode,
        shell=bool(raw.get("shell", False)),
        model=model,
        reasoning_effort=reasoning_effort,
        api_base=api_base,
        api_key_env=api_key_env,
        api_style=api_style,
        temperature=temperature,
        max_tokens=int(raw.get("max_tokens", 4096)),
        timeout_seconds=max(0, int(raw.get("timeout_seconds", 0))),
        idle_timeout_seconds=max(0, int(raw.get("idle_timeout_seconds", 300))),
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
    raise NoTeamConfig(
        "No team.toml found. Run `agent-team setup` in your repository (or globally) or pass `--config <path>`."
    )


MAX_DISPLAY_NAME_LENGTH = 40


def normalize_display_name(value: Any, default: str) -> str:
    """Normalize a user-facing display name, falling back to `default` when empty.

    Strips surrounding whitespace and leading '#'/'@' mention markers, collapses
    any inner whitespace (including newlines) to single spaces, and truncates to
    40 characters.
    """
    text = "" if value is None else str(value)
    text = text.strip().lstrip("#@").strip()
    text = " ".join(text.split())
    if len(text) > MAX_DISPLAY_NAME_LENGTH:
        text = text[:MAX_DISPLAY_NAME_LENGTH]
    return text or default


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
    names_sec = data.get("names", {})
    if names_sec and not isinstance(names_sec, dict):
        raise ConfigError(f"[names] in {config_path} must be a TOML table.")
    raw_agent_names = names_sec.get("agents", {})
    if raw_agent_names and not isinstance(raw_agent_names, dict):
        raise ConfigError(f"[names.agents] in {config_path} must be a TOML table.")
    agent_names: dict[str, str] = {}
    if isinstance(raw_agent_names, dict):
        for agent_id, raw_name in raw_agent_names.items():
            key = str(agent_id).strip()
            if not key:
                continue
            name = normalize_display_name(raw_name, "")
            if name:
                agent_names[key] = name
    raw_relay_sec = data.get("opencode_relay", {})
    if raw_relay_sec and not isinstance(raw_relay_sec, dict):
        raise ConfigError(f"[opencode_relay] in {config_path} must be a TOML table.")
    opencode_relay: dict[str, Any] = dict(raw_relay_sec) if isinstance(raw_relay_sec, dict) else {}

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
    if opencode_relay:
        for spec in agents.values():
            if spec.preset == "opencode" and not spec.opencode_relay:
                spec.opencode_relay = dict(opencode_relay)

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

    # auto_apply is the canonical name; auto_merge_target is its legacy alias.
    # New key wins when both are present, otherwise fall back to the old one.
    if "auto_apply" in team_sec:
        auto_apply = bool(team_sec["auto_apply"])
    else:
        auto_apply = bool(team_sec.get("auto_merge_target", True))

    return TeamConfig(
        preset=preset,
        team_name=normalize_display_name(names_sec.get("team"), TeamConfig.team_name),
        lead_name=normalize_display_name(names_sec.get("lead"), TeamConfig.lead_name),
        escalator_name=normalize_display_name(names_sec.get("escalator"), TeamConfig.escalator_name),
        agent_names=agent_names,
        base_ref=str(team_sec.get("base_ref", "HEAD")),
        max_parallel=max_parallel,
        max_attempts=max_attempts,
        escalate_after=escalate_after,
        review_enabled=bool(team_sec.get("review_enabled", True)),
        review_mode=review_mode,
        scout_enabled=bool(team_sec.get("scout_enabled", True)),
        auto_merge_integration=bool(team_sec.get("auto_merge_integration", True)),
        auto_merge_target=auto_apply,
        auto_apply=auto_apply,
        auto_push=bool(team_sec.get("auto_push", False)),
        push_remote=str(team_sec.get("push_remote", "origin")).strip() or "origin",
        auto_merge_squash=bool(team_sec.get("auto_merge_squash", False)),
        enforce_scope=bool(team_sec.get("enforce_scope", True)),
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
        opencode_relay=opencode_relay,
    )


def build_agent_spec(name: str, raw: dict[str, Any]) -> AgentSpec:
    """Build and validate a single AgentSpec from config fields (preset or custom)."""
    return _build_agent_spec(name, raw)


def _toml_str(value: str) -> str:
    return json.dumps(value)


def _toml_bool(value: bool) -> str:
    return "true" if value else "false"


def _toml_list(values: list[str]) -> str:
    return "[" + ", ".join(_toml_str(v) for v in values) + "]"


def render_config_toml(config: TeamConfig) -> str:
    """Serialize any TeamConfig into clean, round-trippable team.toml text."""
    lines: list[str] = [
        "# Configuración de agent-team",
        "",
        "[team]",
        f"preset = {_toml_str(config.preset)}",
        f"base_ref = {_toml_str(config.base_ref)}",
        f"max_parallel = {config.max_parallel}",
        f"max_attempts = {config.max_attempts}",
        f"escalate_after = {config.escalate_after}",
        f"review_enabled = {_toml_bool(config.review_enabled)}",
        f"review_mode = {_toml_str(config.review_mode)}",
        f"scout_enabled = {_toml_bool(config.scout_enabled)}",
        f"auto_merge_integration = {_toml_bool(config.auto_merge_integration)}",
        f"auto_apply = {_toml_bool(config.auto_apply)}",
        f"auto_merge_target = {_toml_bool(config.auto_merge_target)}",
        f"auto_push = {_toml_bool(config.auto_push)}",
        f"push_remote = {_toml_str(config.push_remote)}",
        f"auto_merge_squash = {_toml_bool(config.auto_merge_squash)}",
        f"enforce_scope = {_toml_bool(config.enforce_scope)}",
        f"cleanup_worktrees = {_toml_bool(config.cleanup_worktrees)}",
        f"fail_fast = {_toml_bool(config.fail_fast)}",
    ]

    name_defaults = {
        "team": TeamConfig.team_name,
        "lead": TeamConfig.lead_name,
        "escalator": TeamConfig.escalator_name,
    }
    name_values = {
        "team": normalize_display_name(config.team_name, name_defaults["team"]),
        "lead": normalize_display_name(config.lead_name, name_defaults["lead"]),
        "escalator": normalize_display_name(config.escalator_name, name_defaults["escalator"]),
    }
    changed_names = {
        key: value for key, value in name_values.items() if value != name_defaults[key]
    }
    agent_name_values: dict[str, str] = {}
    for raw_agent_id, raw_agent_name in (getattr(config, "agent_names", {}) or {}).items():
        agent_id = str(raw_agent_id).strip()
        if not agent_id:
            continue
        agent_name = normalize_display_name(raw_agent_name, "")
        if agent_name:
            agent_name_values[agent_id] = agent_name
    if changed_names or agent_name_values:
        lines.extend(["", "[names]"])
        for key in ("team", "lead", "escalator"):
            if key in changed_names:
                lines.append(f"{key} = {_toml_str(changed_names[key])}")
        if agent_name_values:
            lines.extend(["", "[names.agents]"])
            for agent_id in sorted(agent_name_values):
                safe_key = (
                    agent_id
                    if all(ch.isalnum() or ch in ("_", "-") for ch in agent_id)
                    else _toml_str(agent_id)
                )
                lines.append(f"{safe_key} = {_toml_str(agent_name_values[agent_id])}")

    lines.extend(
        [
            "",
            "[verify]",
            f"commands = {_toml_list(config.verify_cmds)}",
            f"timeout_seconds = {config.verify_timeout_seconds}",
            "",
            "[roles]",
        ]
    )
    ordered_roles = ("lead", "spec", "worker", "escalator", "reviewer", "judge")
    for role in ordered_roles:
        if role in config.roles:
            lines.append(f"{role} = {_toml_str(config.roles[role])}")
    for role, target in config.roles.items():
        if role not in ordered_roles:
            lines.append(f"{role} = {_toml_str(target)}")

    if config.tournament_candidates:
        lines.extend(
            [
                "",
                "[tournament]",
                f"candidates = {_toml_list(config.tournament_candidates)}",
            ]
        )

    if config.opencode_relay:
        lines.extend(["", "[opencode_relay]"])
        ordered_relay_keys = (
            "enabled",
            "dir",
            "max_retries",
            "rebind_after",
            "rebind_tag",
            "rotate_dedup_secs",
            "backoff_secs",
            "backoff_max_secs",
        )
        emitted_keys: set[str] = set()
        for key in ordered_relay_keys:
            if key in config.opencode_relay:
                val = config.opencode_relay[key]
                if isinstance(val, bool):
                    lines.append(f"{key} = {_toml_bool(val)}")
                elif isinstance(val, (int, float)):
                    lines.append(f"{key} = {val}")
                else:
                    lines.append(f"{key} = {_toml_str(str(val))}")
                emitted_keys.add(key)
        for key, val in sorted(config.opencode_relay.items()):
            if key in emitted_keys:
                continue
            if isinstance(val, bool):
                lines.append(f"{key} = {_toml_bool(val)}")
            elif isinstance(val, (int, float)):
                lines.append(f"{key} = {val}")
            else:
                lines.append(f"{key} = {_toml_str(str(val))}")

    for name, agent in config.agents.items():
        safe_key = (
            name
            if all(ch.isalnum() or ch in ("_", "-") for ch in name)
            else _toml_str(name)
        )
        lines.extend(["", f"[agents.{safe_key}]", f"adapter = {_toml_str(agent.adapter)}"])
        if agent.preset:
            lines.append(f"preset = {_toml_str(agent.preset)}")
        if agent.account_id:
            lines.append(f"account_id = {_toml_str(agent.account_id)}")
        if agent.adapter == "cli" and not agent.preset and agent.command:
            lines.append(f"command = {_toml_list(agent.command)}")
            lines.append(f"input_mode = {_toml_str(agent.input_mode)}")
            if agent.shell:
                lines.append("shell = true")
        if agent.model:
            lines.append(f"model = {_toml_str(agent.model)}")
        if agent.reasoning_effort:
            lines.append(f"reasoning_effort = {_toml_str(agent.reasoning_effort)}")
        if agent.adapter == "http":
            if agent.api_base and (
                not agent.preset
                or agent.api_base != HTTP_PRESETS.get(agent.preset, {}).get("api_base")
            ):
                lines.append(f"api_base = {_toml_str(agent.api_base)}")
            if agent.api_key_env is not None and (
                not agent.preset
                or agent.api_key_env != HTTP_PRESETS.get(agent.preset, {}).get("api_key_env")
            ):
                lines.append(f"api_key_env = {_toml_str(agent.api_key_env)}")
            if not agent.preset:
                lines.append(f"api_style = {_toml_str(agent.api_style)}")
            if agent.temperature is not None:
                lines.append(f"temperature = {agent.temperature}")
            if agent.max_tokens != 4096:
                lines.append(f"max_tokens = {agent.max_tokens}")
        if agent.adapter == "cli" and agent.api_key_env:
            lines.append(f"api_key_env = {_toml_str(agent.api_key_env)}")
        lines.append(f"timeout_seconds = {agent.timeout_seconds}")
        if agent.idle_timeout_seconds != 300:
            lines.append(f"idle_timeout_seconds = {agent.idle_timeout_seconds}")
        if agent.env:
            lines.append(f"[agents.{safe_key}.env]")
            for env_k, env_v in sorted(agent.env.items()):
                ek = (
                    env_k
                    if all(ch.isalnum() or ch in ("_", "-") for ch in env_k)
                    else _toml_str(env_k)
                )
                lines.append(f"{ek} = {_toml_str(env_v)}")

    return "\n".join(lines) + "\n"


def save_config(config: TeamConfig, target_path: Path) -> Path:
    """Atomically write and validate `config` as `team.toml`."""
    resolved = target_path.expanduser().resolve()
    rendered = render_config_toml(config)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    tmp = resolved.with_name(f"{resolved.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(rendered, encoding="utf-8")
    try:
        load_config(tmp)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, resolved)
    return resolved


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
