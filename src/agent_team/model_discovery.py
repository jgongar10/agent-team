"""Dynamic model discovery for CLI coding agents and HTTP API providers."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_team.config import HTTP_PRESETS
from agent_team.gemini_catalog import gemini_efforts, native_gemini_catalog
from agent_team.opencode_relay import OpenCodeRelayClient
from agent_team.opencode_catalog import (
    is_opencode_model_id,
    parse_opencode_verbose_output,
    read_opencode_daemon_catalog,
)

_EFFORT_SUFFIX_RE = re.compile(r"^(?P<base>.+)-(?P<effort>low|medium|high|xhigh|max)$", re.IGNORECASE)
_EFFORT_LABEL_RE = re.compile(r"\s*\((?:low|medium|high|xhigh|max)\)\s*$", re.IGNORECASE)
_EFFORT_ORDER = ("low", "medium", "high", "xhigh", "max")
_EFFORT_DEFAULT_PREF = ("high", "medium", "xhigh", "max", "low")


@dataclass(frozen=True)
class ModelOption:
    """A selectable model entry returned by discovery or curated fallbacks."""

    id: str
    label: str = ""
    efforts: tuple[str, ...] = ()

    def display(self) -> str:
        if self.label and self.label != self.id:
            return f"{self.id:<34} {self.label}"
        return self.id


CURATED_CLI_MODELS: dict[str, list[ModelOption]] = {
    "antigravity": [
        ModelOption("gemini-4-neon-xhigh", "Gemini 4 Neon (XHigh)"),
        ModelOption("gemini-4-neon-high", "Gemini 4 Neon (High)"),
        ModelOption("gemini-4-carbon-high", "Gemini 4 Carbon (High)"),
        ModelOption("gemini-3.8-flash-high", "Gemini 3.8 Flash (High)"),
        ModelOption("claude-sonnet-5-5-high", "Claude Sonnet 5.5 (High)"),
        ModelOption("claude-opus-5-5-high", "Claude Opus 5.5 (High)"),
    ],
    "claude": [
        ModelOption("sonnet", "Claude Sonnet (equilibrado)"),
        ModelOption("opus", "Claude Opus (máximo razonamiento)"),
        ModelOption("haiku", "Claude Haiku (rápido y económico)"),
    ],
    "codex": [
        ModelOption("gpt-5.2-codex", "GPT-5.2 Codex"),
        ModelOption("gpt-5.1-codex", "GPT-5.1 Codex"),
        ModelOption("gpt-5.1-codex-mini", "GPT-5.1 Codex Mini (rápido)"),
        ModelOption("o3", "o3 (razonamiento)"),
    ],
    "opencode": [
        ModelOption("opencode/claude-sonnet-5-5", "Claude Sonnet 5.5"),
        ModelOption("opencode/deepseek-v4.1-flash-free", "DeepSeek v4.1 Flash (free)"),
        ModelOption("opencode/beam-free", "Beam (free)"),
    ],
    "aider": [
        ModelOption("sonnet", "Claude Sonnet"),
        ModelOption("gpt-4.1", "GPT-4.1"),
        ModelOption("deepseek", "DeepSeek"),
    ],
}

CURATED_HTTP_MODELS: dict[str, list[ModelOption]] = {
    "openai": [
        ModelOption("gpt-4.1", "GPT-4.1 (recomendado)"),
        ModelOption("gpt-4.1-mini", "GPT-4.1 Mini (rápido/barato)"),
        ModelOption("o3", "o3 (razonamiento)"),
        ModelOption("o4-mini", "o4-mini"),
    ],
    "openrouter": [
        ModelOption("anthropic/claude-sonnet-4", "Claude Sonnet 4"),
        ModelOption("openai/gpt-4.1", "GPT-4.1"),
        ModelOption("google/gemini-2.5-pro", "Gemini 2.5 Pro"),
        ModelOption("deepseek/deepseek-chat-v3", "DeepSeek V3"),
        ModelOption("qwen/qwen-2.5-coder-32b-instruct", "Qwen 2.5 Coder 32B"),
    ],
    "anthropic": [
        ModelOption("claude-sonnet-4-20250514", "Claude Sonnet 4"),
        ModelOption("claude-opus-4-20250514", "Claude Opus 4"),
        ModelOption("claude-3-5-haiku-latest", "Claude 3.5 Haiku (rápido)"),
    ],
    "gemini": [
        ModelOption("gemini-2.5-pro", "Gemini 2.5 Pro"),
        ModelOption("gemini-2.5-flash", "Gemini 2.5 Flash (rápido)"),
    ],
    "ollama": [
        ModelOption("qwen2.5-coder:14b", "Qwen 2.5 Coder 14B"),
        ModelOption("qwen2.5-coder:7b", "Qwen 2.5 Coder 7B"),
        ModelOption("llama3.1:8b", "Llama 3.1 8B"),
    ],
}


def parse_agy_models_output(output: str) -> list[ModelOption]:
    """Parse `agy models` tab-separated output into ModelOption entries."""
    models: list[ModelOption] = []
    seen: set[str] = set()
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.lower().startswith("fetching") or line.lower().startswith("available"):
            continue
        if "\t" in line:
            slug, label = line.split("\t", 1)
            slug = slug.strip()
            label = label.strip()
        else:
            parts = line.split(None, 1)
            slug = parts[0].strip()
            label = parts[1].strip() if len(parts) > 1 else ""
        if re.fullmatch(r"[a-z0-9][a-z0-9._:-]*", slug) and slug not in seen:
            seen.add(slug)
            models.append(ModelOption(id=slug, label=label))
    return models


def parse_opencode_models_output(output: str) -> list[ModelOption]:
    """Parse `opencode models` one-slug-per-line output into ModelOption entries."""
    models: list[ModelOption] = []
    seen: set[str] = set()
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not is_opencode_model_id(line):
            continue
        if line not in seen:
            seen.add(line)
            models.append(ModelOption(id=line, label=""))
    return models


def parse_ollama_list_output(output: str) -> list[ModelOption]:
    """Parse `ollama list` table output into installed ModelOption entries."""
    models: list[ModelOption] = []
    seen: set[str] = set()
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.upper().startswith("NAME"):
            continue
        parts = line.split()
        if not parts:
            continue
        slug = parts[0].strip()
        size = f"{parts[2]} {parts[3]}" if len(parts) >= 4 else ""
        if slug and slug not in seen:
            seen.add(slug)
            models.append(ModelOption(id=slug, label=f"local ({size})" if size else "local"))
    return models


def _run_quick_cmd(
    argv: list[str],
    timeout: float = 8.0,
    extra_env: dict[str, str] | None = None,
    cwd: Path | None = None,
) -> str:
    if not shutil.which(argv[0]):
        return ""
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    try:
        proc = subprocess.run(
            argv,
            text=True,
            capture_output=True,
            timeout=timeout,
            env=env,
            cwd=cwd,
            check=False,
        )
        if proc.returncode != 0:
            return ""
        return proc.stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _fetch_openai_compat_models(
    api_base: str,
    api_key: str | None,
    timeout: float = 5.0,
) -> list[ModelOption]:
    url = f"{api_base.rstrip('/')}/models"
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return []

    raw_data = payload.get("data", []) if isinstance(payload, dict) else []
    models: list[ModelOption] = []
    seen: set[str] = set()
    for item in raw_data:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id", "")).strip()
        name = str(item.get("name", "")).strip()
        if mid and mid not in seen:
            seen.add(mid)
            models.append(ModelOption(id=mid, label=name if name != mid else ""))
    models.sort(key=lambda m: m.id)
    return models


def discover_models(
    adapter: str,
    preset: str | None,
    *,
    api_base: str | None = None,
    api_key_env: str | None = None,
    api_style: str = "openai",
    allow_network: bool = True,
    extra_env: dict[str, str] | None = None,
    directory: Path | None = None,
) -> tuple[list[ModelOption], str]:
    """Return (models, source_label) discovered live or from curated fallbacks."""
    if adapter == "cli":
        if preset in ("antigravity", "agy", "gemini"):
            agy_cmd = ["agy", "models"]
            agy_env = dict(extra_env or {})
            if agy_env.get("AGENT_TEAM_AGY_MODEL_PROVIDER") == "gemini":
                agy_cmd[1:1] = ["--settings", '{"modelProvider":"gemini"}']
                key = os.environ.get(api_key_env or "GEMINI_API_KEY", "").strip()
                if not key:
                    return [], "Cuenta Gemini sin clave"
                agy_env["GEMINI_API_KEY"] = key
            live = parse_agy_models_output(
                _run_quick_cmd(agy_cmd, timeout=8.0, extra_env=agy_env, cwd=directory)
            )
            return (live, "agy models") if live else ([], "Catálogo de Antigravity no disponible")
        if preset == "opencode":
            oc_env = dict(extra_env or {})
            isolated = bool(oc_env.get("XDG_CONFIG_HOME"))
            relay = OpenCodeRelayClient()

            def run_opencode(*args: str, timeout: float = 8.0) -> str:
                argv = ["opencode", *(["--standalone"] if isolated else []), *args]
                final_env = dict(oc_env)
                if relay.is_active():
                    merged_env = {**os.environ, **final_env}
                    argv, prepared_env = relay.prepare_env_and_argv(argv, merged_env)
                    final_env.update(prepared_env)
                return _run_quick_cmd(argv, timeout=timeout, extra_env=final_env or None, cwd=directory)

            output = run_opencode("models")
            live = parse_opencode_models_output(output)
            if not live:
                return [], "Catálogo de OpenCode no disponible"
            details = {}
            if not isolated and allow_network:
                details = read_opencode_daemon_catalog(
                    run_opencode("service", "status", timeout=2.5),
                    env={**os.environ, **oc_env},
                    directory=directory or Path.cwd(),
                )
            if not details:
                # CLI v1 implemented --verbose, v2 instead exposes /api/model.
                details = parse_opencode_verbose_output(
                    run_opencode("models", "--verbose", timeout=4.0)
                )
            # The CLI (including its relay and account context) decides which
            # IDs are offered. The metadata only enriches those same IDs.
            return [
                ModelOption(model.id, details[model.id][0], details[model.id][1])
                if model.id in details else model
                for model in live
            ], "opencode models"

        curated = list(CURATED_CLI_MODELS.get(preset or "", []))
        return curated, "sugeridos"

    if adapter == "http" and preset == "gemini":
        key = os.environ.get(api_key_env or "GEMINI_API_KEY", "").strip()
        if not allow_network or not api_base or not key:
            return [], "Catálogo de Gemini no disponible"
        entries = native_gemini_catalog(api_base, key)
        if not entries:
            return [], "Catálogo de Gemini no disponible"
        return [
            ModelOption(model_id, label, gemini_efforts(model_id))
            for model_id, label in entries
        ], "Gemini API /models"

    if adapter == "http":
        if preset == "ollama":
            live = parse_ollama_list_output(
                _run_quick_cmd(["ollama", "list"], timeout=5.0, extra_env=extra_env)
            )
            if live:
                return live, "ollama list"
            if allow_network and api_base:
                live = _fetch_openai_compat_models(api_base, None, timeout=3.0)
                if live:
                    return live, "ollama API"

        if allow_network and api_style == "openai" and api_base:
            key = os.environ.get(api_key_env, "").strip() if api_key_env else None
            if key or not api_key_env:
                live = _fetch_openai_compat_models(api_base, key, timeout=5.0)
                if live:
                    return live, f"{preset or 'API'} /models"

        curated = list(CURATED_HTTP_MODELS.get(preset or "", []))
        if not curated and preset and preset in HTTP_PRESETS:
            default_model = str(HTTP_PRESETS[preset]["default_model"])
            curated = [ModelOption(id=default_model, label="por defecto")]
        return curated, "sugeridos"

    return [], ""


def group_models_for_picker(
    models: list[ModelOption],
    *,
    preset: str | None = None,
) -> list[dict[str, Any]]:
    """Collapse effort-suffixed model variants (e.g. `agy`) into clean picker rows."""
    preset_norm = (preset or "").strip().lower()
    collapse_efforts = preset_norm == "antigravity"
    is_opencode = preset_norm == "opencode"
    restricted_effort = preset_norm in ("opencode", "antigravity", "gemini")
    groups: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}

    for item in models:
        match = _EFFORT_SUFFIX_RE.match(item.id) if collapse_efforts else None
        if match:
            base = match.group("base")
            effort = match.group("effort").lower()
            clean_label = _EFFORT_LABEL_RE.sub("", item.label or "").strip() or base
            entry = by_key.get(base)
            if entry is None:
                entry = {
                    "key": base,
                    "label": clean_label,
                    "default_id": item.id,
                    "variants": {},
                    "efforts": [],
                }
                by_key[base] = entry
                groups.append(entry)
            entry["variants"][effort] = item.id
        elif is_opencode and "/" in item.id:
            provider_prefix, model_slug = item.id.split("/", 1)
            display_label = item.label.strip() if item.label and item.label != item.id else model_slug
            groups.append(
                {
                    "key": item.id,
                    "label": display_label,
                    "sub": provider_prefix,
                    "default_id": item.id,
                    "variants": {},
                    "efforts": list(item.efforts),
                }
            )
        else:
            display_label = item.label.strip() if item.label and item.label != item.id else item.id
            groups.append(
                {
                    "key": item.id,
                    "label": display_label,
                    "sub": item.id if display_label != item.id else "",
                    "default_id": item.id,
                    "variants": {},
                    "efforts": list(item.efforts),
                }
            )

    for entry in groups:
        variants = entry["variants"]
        if variants:
            entry["efforts"] = [e for e in _EFFORT_ORDER if e in variants]
            for pref in _EFFORT_DEFAULT_PREF:
                if pref in variants:
                    entry["default_id"] = variants[pref]
                    break
            entry.setdefault("sub", "")
        if restricted_effort:
            entry["efforts"] = [""] + [effort for effort in entry["efforts"] if effort]

    if is_opencode:
        # Put native opencode/* models first (free models at top), then google, ollama, and others
        def _oc_sort_key(entry: dict[str, Any]) -> tuple[int, int, str]:
            sub = str(entry.get("sub", "")).lower()
            lbl = str(entry.get("label", "")).lower()
            prov_rank = 0 if sub == "opencode" else (1 if sub == "google" else (2 if sub == "ollama" else 3))
            free_rank = 0 if (sub == "opencode" and "free" in lbl) else 1
            return (prov_rank, free_rank, lbl)

        groups.sort(key=_oc_sort_key)

    return groups


def filter_models(models: list[ModelOption], query: str) -> list[ModelOption]:
    """Filter ModelOption list by case-insensitive substring tokens."""
    tokens = [tok.lower() for tok in query.split() if tok.strip()]
    if not tokens:
        return list(models)
    matched: list[ModelOption] = []
    for item in models:
        haystack = f"{item.id} {item.label}".lower()
        if all(tok in haystack for tok in tokens):
            matched.append(item)
    return matched
