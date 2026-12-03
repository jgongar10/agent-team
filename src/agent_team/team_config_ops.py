"""Provider catalog, 3-tier model serialization, and AgentSpec builders for ChatHub."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any

from agent_team.accounts import AccountStore, default_account_id_for
from agent_team.config import CLI_PRESETS, HTTP_PRESETS, build_agent_spec, global_config_path
from agent_team.models import AgentSpec, TeamConfig


def list_available_providers() -> list[dict[str, Any]]:
    """List selectable CLI, HTTP, and mock providers with live local availability."""
    providers: list[dict[str, Any]] = []
    cli_order = ("antigravity", "opencode", "claude", "codex", "aider")
    for name in cli_order:
        if name not in CLI_PRESETS:
            continue
        binary = CLI_PRESETS[name]["command"][0]
        found = bool(shutil.which(binary))
        label = f"{name} (CLI: {binary})"
        providers.append(
            {
                "key": f"cli:{name}",
                "adapter": "cli",
                "preset": name,
                "label": label,
                "available": found,
                "hint": "instalado" if found else "no detectado",
            }
        )
    http_order = ("ollama", "openrouter", "openai", "anthropic", "gemini")
    for name in http_order:
        if name not in HTTP_PRESETS:
            continue
        pdef = HTTP_PRESETS[name]
        env_var = pdef["api_key_env"]
        ready = bool(os.environ.get(env_var, "").strip()) if env_var else bool(shutil.which("ollama"))
        hint = "local" if name == "ollama" else (f"{env_var} lista" if ready else f"falta {env_var}")
        providers.append(
            {
                "key": f"http:{name}",
                "adapter": "http",
                "preset": name,
                "label": f"{name} (HTTP API)",
                "available": ready,
                "hint": hint,
                "api_base": pdef["api_base"],
                "api_key_env": env_var,
                "api_style": pdef["api_style"],
            }
        )
    providers.append(
        {
            "key": "mock:mock",
            "adapter": "mock",
            "preset": "",
            "label": "mock (simulador sin tokens)",
            "available": True,
            "hint": "offline",
        }
    )
    return providers


def serialize_tier_spec(spec: AgentSpec | None, agent_name: str = "") -> dict[str, Any]:
    if spec is None:
        return {
            "agent_name": agent_name,
            "adapter": "mock",
            "preset": "",
            "account_id": "default:mock",
            "model": "",
            "reasoning_effort": "",
            "api_base": "",
            "api_key_env": "",
            "api_style": "openai",
        }
    return {
        "agent_name": spec.name,
        "adapter": spec.adapter,
        "preset": spec.preset or "",
        "account_id": spec.account_id or default_account_id_for(spec.adapter, spec.preset),
        "model": spec.model or "",
        "reasoning_effort": spec.reasoning_effort or "",
        "api_base": spec.api_base or "",
        "api_key_env": spec.api_key_env or "",
        "api_style": spec.api_style or "openai",
    }


def build_models_config_view(
    *,
    cfg: TeamConfig,
    repo_root: Path,
    config_path: Path | None,
    dry_run: bool,
) -> dict[str, Any]:
    """Return active 3-tier model configuration, policies, save targets, and providers."""
    lead_name = cfg.roles.get("lead", "")
    worker_name = cfg.roles.get("worker", lead_name)
    reviewer_name = cfg.roles.get("reviewer") or cfg.roles.get("escalator") or worker_name

    lead_spec = cfg.agents.get(lead_name)
    worker_spec = cfg.agents.get(worker_name)
    reviewer_spec = cfg.agents.get(reviewer_name)

    if reviewer_name == worker_name and reviewer_name != lead_name:
        rev_mode = "same_worker"
    elif reviewer_name == lead_name and reviewer_name != worker_name:
        rev_mode = "same_lead"
    elif reviewer_name == worker_name == lead_name:
        rev_mode = "same_worker"
    else:
        rev_mode = "custom"

    project_cfg_path = (repo_root / ".agent-team" / "team.toml").resolve()
    global_cfg_path = global_config_path()
    if config_path == global_cfg_path:
        scope = "global"
    elif config_path is not None and config_path.is_relative_to(repo_root):
        scope = "project"
    else:
        scope = "project" if project_cfg_path.is_file() else ("global" if global_cfg_path.is_file() else "memory")

    return {
        "config_path": str(config_path) if config_path else "",
        "config_scope": scope,
        "project_config_path": str(project_cfg_path),
        "global_config_path": str(global_cfg_path),
        "preset": cfg.preset,
        "dry_run": dry_run,
        "auto_merge_integration": cfg.auto_merge_integration,
        "auto_merge_target": cfg.auto_merge_target,
        "auto_push": cfg.auto_push,
        "push_remote": cfg.push_remote,
        "auto_merge_squash": cfg.auto_merge_squash,
        "enforce_scope": cfg.enforce_scope,
        "policies": {
            "max_parallel": cfg.max_parallel,
            "max_attempts": cfg.max_attempts,
            "escalate_after": cfg.escalate_after,
            "review_enabled": cfg.review_enabled,
            "review_mode": cfg.review_mode,
            "scout_enabled": cfg.scout_enabled,
            "auto_merge_integration": cfg.auto_merge_integration,
            "auto_merge_target": cfg.auto_merge_target,
            "auto_push": cfg.auto_push,
            "push_remote": cfg.push_remote,
            "auto_merge_squash": cfg.auto_merge_squash,
            "enforce_scope": cfg.enforce_scope,
        },
        "tiers": {
            "lead": serialize_tier_spec(lead_spec, lead_name),
            "worker": {
                **serialize_tier_spec(worker_spec, worker_name),
                "same_as_lead": bool(worker_name == lead_name),
            },
            "reviewer": {
                **serialize_tier_spec(reviewer_spec, reviewer_name),
                "mode": rev_mode,
            },
        },
        "providers": list_available_providers(),
    }


def build_tier_agent(
    raw: dict[str, Any],
    *,
    account_store: AccountStore,
    suffix: str,
    existing_names: set[str],
) -> AgentSpec:
    account_id = str(raw.get("account_id", "")).strip() or None
    overlay = account_store.runtime_overlay(account_id) if account_id else {}
    adapter = str(raw.get("adapter") or overlay.get("adapter") or "cli").strip().lower()
    preset = str(raw.get("preset") or overlay.get("preset") or "").strip().lower() or None
    model = str(raw.get("model", "")).strip() or None
    reasoning_effort = str(raw.get("reasoning_effort", "")).strip().lower() or None
    env_overlay = dict(overlay.get("env", {})) if isinstance(overlay.get("env"), dict) else {}

    if adapter == "mock":
        base_name = f"mock_{suffix}"
        spec_raw: dict[str, Any] = {"adapter": "mock", "timeout_seconds": 60}
    elif adapter == "cli":
        if not preset:
            raise ValueError(f"El nivel '{suffix}' con adaptador CLI requiere un preset.")
        base_name = f"{preset}_{suffix}"
        spec_raw = {
            "adapter": "cli",
            "preset": preset,
            "timeout_seconds": max(0, int(raw.get("timeout_seconds", 0))),
            "idle_timeout_seconds": max(0, int(raw.get("idle_timeout_seconds", 300))),
        }
        if account_id:
            spec_raw["account_id"] = account_id
        if model:
            spec_raw["model"] = model
        if reasoning_effort:
            spec_raw["reasoning_effort"] = reasoning_effort
        if env_overlay:
            spec_raw["env"] = env_overlay
        if overlay.get("api_key_env") and env_overlay.get("AGENT_TEAM_AGY_MODEL_PROVIDER") == "gemini":
            spec_raw["api_key_env"] = str(overlay["api_key_env"])
    elif adapter == "http":
        base_name = f"{preset or 'http'}_{suffix}"
        spec_raw = {
            "adapter": "http",
            "timeout_seconds": max(0, int(raw.get("timeout_seconds", 0))),
            "idle_timeout_seconds": max(0, int(raw.get("idle_timeout_seconds", 300))),
        }
        if preset:
            spec_raw["preset"] = preset
        if account_id:
            spec_raw["account_id"] = account_id
        if model:
            spec_raw["model"] = model
        if reasoning_effort:
            spec_raw["reasoning_effort"] = reasoning_effort
        api_base = str(raw.get("api_base") or overlay.get("api_base") or "").strip()
        if api_base:
            spec_raw["api_base"] = api_base
        api_key_env_val = str(raw.get("api_key_env") or overlay.get("api_key_env") or "").strip()
        if api_key_env_val:
            spec_raw["api_key_env"] = api_key_env_val
        if raw.get("api_style"):
            spec_raw["api_style"] = str(raw["api_style"]).strip().lower()
    else:
        raise ValueError(f"Adaptador no soportado: {adapter!r}")

    alias = re.sub(r"[^a-zA-Z0-9_-]+", "_", base_name).strip("_-") or suffix
    if alias in existing_names:
        idx = 2
        while f"{alias}_{idx}" in existing_names:
            idx += 1
        alias = f"{alias}_{idx}"
    return build_agent_spec(alias, spec_raw)
