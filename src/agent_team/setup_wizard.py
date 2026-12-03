"""Streamlined interactive configuration menu (`agent-team setup` / `agent-team menu`)."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from agent_team import git_ops, tui
from agent_team.config import (
    CLI_PRESETS,
    HTTP_PRESETS,
    VALID_PRESETS,
    VALID_REVIEW_MODES,
    build_mock_config,
    global_config_path,
    load_config,
)
from agent_team.model_discovery import ModelOption, discover_models, filter_models
from agent_team.presets import Orchestrator
from agent_team.scaffold import init_project, run_doctor

InputFn = Callable[[str], str]
OutputFn = Callable[[str], None]
DiscoverModelsFn = Callable[..., tuple[list[ModelOption], str]]

PRESET_DESCRIPTIONS: dict[str, str] = {
    "lead-workers": "Líder fuerte + Trabajador rápido en paralelo (worktrees + escalado + review) — Recomendado",
    "pipeline": "Un solo agente secuencial: Spec -> Código -> Tests -> Review",
    "tournament": "Torneo best-of-N: varios modelos compiten en paralelo y un juez elige el mejor",
}

ROLE_DESCRIPTIONS: dict[str, str] = {
    "lead": "Planifica y divide el objetivo en tareas paralelas (lead-workers)",
    "spec": "Redacta la especificación técnica (pipeline)",
    "worker": "Ejecuta cada tarea en su git worktree aislado",
    "escalator": "Modelo senior que entra automáticamente tras fallos repetidos o conflictos",
    "reviewer": "Revisa el diff con contexto limpio y aprueba o pide cambios",
    "judge": "Elige la rama ganadora en modo tournament",
}


@dataclass
class AgentDraft:
    """Mutable agent configuration collected during setup."""

    name: str
    adapter: str  # "cli" | "http" | "mock"
    preset: str | None = None
    command: list[str] = field(default_factory=list)
    input_mode: str = "stdin"
    model: str | None = None
    api_base: str | None = None
    api_key_env: str | None = None
    api_style: str = "openai"
    temperature: float | None = None
    timeout_seconds: int = 600


@dataclass
class WizardState:
    """Complete setup state with opinionated best-practice 3-tier defaults."""

    repo_root: Path
    global_mode: bool = False
    with_agents_md: bool = True
    with_workflow: bool = True
    preset: str = "lead-workers"
    base_ref: str = "HEAD"
    max_parallel: int = 6
    max_attempts: int = 5
    escalate_after: int = 3
    review_enabled: bool = True
    review_mode: str = "auto"
    scout_enabled: bool = True
    auto_merge_integration: bool = True
    auto_merge_target: bool = True
    auto_push: bool = False
    push_remote: str = "origin"
    auto_merge_squash: bool = False
    fail_fast: bool = False
    cleanup_worktrees: bool = False
    verify_cmds: list[str] = field(default_factory=list)
    verify_timeout_seconds: int = 300
    agents: dict[str, AgentDraft] = field(default_factory=dict)
    roles: dict[str, str] = field(default_factory=dict)
    tournament_candidates: list[str] = field(default_factory=list)


class WizardIO:
    """Styled terminal I/O helper that stays 100% testable without a TTY."""

    def __init__(
        self,
        input_fn: InputFn | None = None,
        output_fn: OutputFn | None = None,
        use_color: bool | None = None,
        interactive_keys: bool | None = None,
    ) -> None:
        self.input_fn: InputFn = input_fn or input
        self.output_fn: OutputFn = output_fn or (lambda text="": print(text, flush=True))
        if use_color is None:
            self.use_color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
        else:
            self.use_color = use_color
        if interactive_keys is None:
            self.interactive_keys = (
                input_fn is None and output_fn is None and tui.is_interactive_tty()
            )
        else:
            self.interactive_keys = interactive_keys

    def _style(self, text: str, code: str) -> str:
        if not self.use_color:
            return text
        return f"\033[{code}m{text}\033[0m"

    def bold(self, text: str) -> str:
        return self._style(text, "1")

    def cyan(self, text: str) -> str:
        return self._style(text, "36")

    def green(self, text: str) -> str:
        return self._style(text, "32")

    def yellow(self, text: str) -> str:
        return self._style(text, "33")

    def red(self, text: str) -> str:
        return self._style(text, "31")

    def dim(self, text: str) -> str:
        return self._style(text, "2")

    def println(self, text: str = "") -> None:
        self.output_fn(text)

    def banner(self, title: str, subtitle: str = "") -> None:
        bar = "=" * 70
        self.println(self.cyan(bar))
        self.println(self.bold(f"  {title}"))
        if subtitle:
            self.println(self.dim(f"  {subtitle}"))
        self.println(self.cyan(bar))

    def step_header(self, step: int, total: int, title: str) -> None:
        self.println("")
        self.println(self.bold(self.cyan(f"[Paso {step}/{total}] {title}")))
        self.println(self.dim("-" * 70))

    def ask_text(
        self,
        prompt: str,
        *,
        default: str | None = None,
        allow_empty: bool = False,
        validator: Callable[[str], str | None] | None = None,
    ) -> str:
        while True:
            suffix = f" [{default}]" if default is not None and default != "" else ""
            raw = self.input_fn(f"{prompt}{suffix}: ").strip()
            value = raw if raw != "" else (default or "")
            if not value and not allow_empty:
                self.println(self.yellow("  Valor obligatorio. Intenta de nuevo."))
                continue
            if validator is not None:
                err = validator(value)
                if err:
                    self.println(self.yellow(f"  {err}"))
                    continue
            return value

    def ask_bool(self, prompt: str, *, default: bool = True) -> bool:
        if self.interactive_keys:
            return tui.confirm_menu(prompt, default=default, use_color=self.use_color)
        hint = "S/n" if default else "s/N"
        while True:
            raw = self.input_fn(f"{prompt} [{hint}]: ").strip().lower()
            if raw == "":
                return default
            if raw in ("s", "si", "sí", "y", "yes", "1", "true"):
                return True
            if raw in ("n", "no", "0", "false"):
                return False
            self.println(self.yellow("  Responde 's' (sí) o 'n' (no)."))

    def ask_int(
        self,
        prompt: str,
        *,
        default: int,
        min_value: int | None = None,
        max_value: int | None = None,
    ) -> int:
        while True:
            raw = self.input_fn(f"{prompt} [{default}]: ").strip()
            if raw == "":
                val = default
            else:
                try:
                    val = int(raw)
                except ValueError:
                    self.println(self.yellow("  Introduce un número entero válido."))
                    continue
            if min_value is not None and val < min_value:
                self.println(self.yellow(f"  Debe ser >= {min_value}."))
                continue
            if max_value is not None and val > max_value:
                self.println(self.yellow(f"  Debe ser <= {max_value}."))
                continue
            return val

    def ask_choice(
        self,
        prompt: str,
        options: list[tuple[str, str]],
        *,
        default_index: int = 1,
    ) -> str:
        if self.interactive_keys:
            return tui.select_menu(
                prompt,
                options,
                default_index=max(0, default_index - 1),
                use_color=self.use_color,
            )
        for idx, (_value, label) in enumerate(options, start=1):
            marker = self.green("*") if idx == default_index else " "
            self.println(f"  {marker} {idx}) {label}")
        while True:
            raw = self.input_fn(f"{prompt} [{default_index}]: ").strip()
            if raw == "":
                return options[default_index - 1][0]
            if raw.isdigit():
                pos = int(raw)
                if 1 <= pos <= len(options):
                    return options[pos - 1][0]
            for value, _label in options:
                if raw.lower() == value.lower():
                    return value
            self.println(self.yellow(f"  Elige un número entre 1 y {len(options)}."))


def detect_environment(repo_root: Path) -> dict[str, object]:
    """Detect installed CLI coding agents, ready HTTP providers/Ollama, and project tests."""
    detected_clis = {
        name: shutil.which(pdef["command"][0])
        for name, pdef in sorted(CLI_PRESETS.items())
    }
    detected_http: dict[str, bool] = {}
    for name, pdef in sorted(HTTP_PRESETS.items()):
        env_var = pdef["api_key_env"]
        if env_var:
            detected_http[name] = bool(os.environ.get(env_var, "").strip())
        else:
            detected_http[name] = bool(shutil.which("ollama"))

    verify_suggestions = detect_verify_suggestions(repo_root)
    return {
        "clis": detected_clis,
        "http": detected_http,
        "verify_suggestions": verify_suggestions,
    }


def detect_verify_suggestions(repo_root: Path) -> list[str]:
    """Infer sensible verification commands from repository marker files."""
    suggestions: list[str] = []
    if (repo_root / "pyproject.toml").is_file() or (repo_root / "pytest.ini").is_file():
        if shutil.which("pytest"):
            suggestions.append("pytest -q")
        elif (repo_root / "tests").is_dir():
            suggestions.append("python3 -m unittest discover -s tests -v")
    elif (repo_root / "tests").is_dir():
        suggestions.append("python3 -m unittest discover -s tests -v")

    pkg_json = repo_root / "package.json"
    if pkg_json.is_file():
        try:
            scripts = json.loads(pkg_json.read_text(encoding="utf-8")).get("scripts", {})
            if isinstance(scripts, dict):
                for key in ("typecheck", "lint", "test"):
                    if key in scripts:
                        cmd = "npm test" if key == "test" else f"npm run {key}"
                        suggestions.append(cmd)
        except (json.JSONDecodeError, OSError):
            pass

    if (repo_root / "Cargo.toml").is_file():
        suggestions.append("cargo test")

    if (repo_root / "go.mod").is_file():
        suggestions.append("go test ./...")

    return suggestions


def _toml_str(value: str) -> str:
    return json.dumps(value)


def _toml_bool(value: bool) -> str:
    return "true" if value else "false"


def _toml_list(values: list[str]) -> str:
    return "[" + ", ".join(_toml_str(v) for v in values) + "]"


def render_team_toml(state: WizardState) -> str:
    """Render WizardState into a clean, guaranteed-valid team.toml."""
    lines: list[str] = [
        "# Generado por `agent-team setup`",
        "",
        "[team]",
        f"preset = {_toml_str(state.preset)}",
        f"base_ref = {_toml_str(state.base_ref)}",
        f"max_parallel = {state.max_parallel}",
        f"max_attempts = {state.max_attempts}",
        f"escalate_after = {state.escalate_after}",
        f"review_enabled = {_toml_bool(state.review_enabled)}",
        f"review_mode = {_toml_str(state.review_mode)}",
        f"scout_enabled = {_toml_bool(state.scout_enabled)}",
        f"auto_merge_integration = {_toml_bool(state.auto_merge_integration)}",
        f"auto_merge_target = {_toml_bool(state.auto_merge_target)}",
        f"auto_push = {_toml_bool(state.auto_push)}",
        f"push_remote = {_toml_str(state.push_remote)}",
        f"auto_merge_squash = {_toml_bool(state.auto_merge_squash)}",
        f"cleanup_worktrees = {_toml_bool(state.cleanup_worktrees)}",
        f"fail_fast = {_toml_bool(state.fail_fast)}",
        "",
        "[verify]",
        f"commands = {_toml_list(state.verify_cmds)}",
        f"timeout_seconds = {state.verify_timeout_seconds}",
        "",
        "[roles]",
    ]
    for role in ("lead", "spec", "worker", "escalator", "reviewer", "judge"):
        if role in state.roles:
            lines.append(f"{role} = {_toml_str(state.roles[role])}")

    if state.tournament_candidates:
        lines.extend(
            [
                "",
                "[tournament]",
                f"candidates = {_toml_list(state.tournament_candidates)}",
            ]
        )

    for name, agent in state.agents.items():
        safe_key = name if all(ch.isalnum() or ch in ("_", "-") for ch in name) else _toml_str(name)
        lines.extend(["", f"[agents.{safe_key}]", f"adapter = {_toml_str(agent.adapter)}"])
        if agent.preset:
            lines.append(f"preset = {_toml_str(agent.preset)}")
        if agent.adapter == "cli" and agent.command:
            lines.append(f"command = {_toml_list(agent.command)}")
            lines.append(f"input_mode = {_toml_str(agent.input_mode)}")
        if agent.model:
            lines.append(f"model = {_toml_str(agent.model)}")
        if agent.adapter == "http":
            if agent.api_base and not agent.preset:
                lines.append(f"api_base = {_toml_str(agent.api_base)}")
            elif agent.api_base and agent.preset and agent.api_base != HTTP_PRESETS[agent.preset]["api_base"]:
                lines.append(f"api_base = {_toml_str(agent.api_base)}")
            if agent.api_key_env:
                lines.append(f"api_key_env = {_toml_str(agent.api_key_env)}")
            if not agent.preset:
                lines.append(f"api_style = {_toml_str(agent.api_style)}")
            if agent.temperature is not None:
                lines.append(f"temperature = {agent.temperature}")
        lines.append(f"timeout_seconds = {agent.timeout_seconds}")

    return "\n".join(lines) + "\n"


def _unique_alias(base: str, existing: set[str]) -> str:
    clean = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in base).strip("_-") or "agent"
    if clean not in existing:
        return clean
    idx = 2
    while f"{clean}_{idx}" in existing:
        idx += 1
    return f"{clean}_{idx}"


def _pick_model(
    io: WizardIO,
    *,
    adapter: str,
    preset: str | None,
    allow_default_none: bool,
    discover_fn: DiscoverModelsFn,
    api_base: str | None = None,
    api_key_env: str | None = None,
    api_style: str = "openai",
    page_size: int = 14,
) -> str | None:
    """Interactive model selector with live discovery and instant keyword filtering."""
    io.println(io.dim(f"  Buscando modelos disponibles para {preset or adapter}..."))
    all_models, source = discover_fn(
        adapter,
        preset,
        api_base=api_base,
        api_key_env=api_key_env,
        api_style=api_style,
    )

    if not all_models:
        if allow_default_none:
            raw = io.ask_text("Modelo opcional (Enter = default del CLI)", default="", allow_empty=True)
            return raw or None
        return io.ask_text("Nombre del modelo")

    if io.interactive_keys:
        pinned_top = (
            ("__DEFAULT__", "Usar el modelo por defecto del CLI") if allow_default_none else None
        )
        pinned_bottom = ("__MANUAL__", "Escribir otro ID manualmente...")
        picked = tui.searchable_select_menu(
            f"Modelo ({source})",
            [(opt.id, opt.display()) for opt in all_models],
            pinned_top=pinned_top,
            pinned_bottom=pinned_bottom,
            use_color=io.use_color,
        )
        if picked == "__DEFAULT__":
            return None
        if picked == "__MANUAL__":
            return io.ask_text("Escribe el ID exacto del modelo")
        return picked

    active_list = list(all_models)
    active_filter = ""
    show_all = False

    while True:
        shown = active_list if show_all else active_list[:page_size]
        header = f"Modelos ({source}, {len(active_list)} disponibles"
        if active_filter:
            header += f", filtro='{active_filter}'"
        header += "):"
        io.println("")
        io.println(io.bold(header))

        default_is_zero = allow_default_none and not active_filter
        if allow_default_none:
            zero_marker = io.green("*") if default_is_zero else " "
            io.println(f"  {zero_marker} 0) Usar el modelo por defecto del CLI")
        for idx, opt in enumerate(shown, start=1):
            marker = io.green("*") if (not default_is_zero and idx == 1) else " "
            io.println(f"  {marker} {idx}) {opt.display()}")

        if len(active_list) > len(shown):
            io.println(
                io.dim(
                    f"  ... mostrando {len(shown)} de {len(active_list)}. "
                    "Escribe una palabra para filtrar (ej. flash, free, neon, sonnet, qwen), "
                    "'todos' para ver todos, o 'otro' para escribir uno manual."
                )
            )
        else:
            io.println(
                io.dim("  Tip: escribe un número, una palabra para filtrar, 'reset' o 'otro' para manual.")
            )

        default_hint = "0" if default_is_zero else "1"
        raw = io.input_fn(f"Elige modelo o filtra [{default_hint}]: ").strip()

        if raw == "":
            return None if default_is_zero else shown[0].id
        if raw == "0" and allow_default_none:
            return None
        if raw.isdigit():
            pos = int(raw)
            if 1 <= pos <= len(shown):
                return shown[pos - 1].id
            io.println(io.yellow(f"  Número fuera de rango (1..{len(shown)})."))
            continue

        low = raw.lower()
        if low in ("todos", "all"):
            show_all = True
            continue
        if low in ("reset", "*"):
            active_list = list(all_models)
            active_filter = ""
            show_all = False
            continue
        if low in ("otro", "manual", "custom"):
            manual = io.ask_text("Escribe el ID exacto del modelo")
            return manual

        # Exact ID match
        for item in all_models:
            if raw == item.id:
                return item.id

        # Instant keyword filter
        filtered = filter_models(all_models, raw)
        if not filtered:
            io.println(
                io.yellow(
                    f"  Sin coincidencias para '{raw}'. Prueba otra palabra, 'reset' o 'otro'."
                )
            )
            continue
        active_list = filtered
        active_filter = raw
        show_all = len(filtered) <= 25


def _build_unified_provider_options(
    io: WizardIO,
    env_info: dict[str, object],
    *,
    allow_same_as: str | None = None,
    extra_reuse_options: list[tuple[str, str]] | None = None,
) -> list[tuple[str, str]]:
    """Build a single clean provider list with detected/installed tools first."""
    clis: dict[str, str | None] = env_info["clis"]  # type: ignore[assignment]
    http_ready: dict[str, bool] = env_info["http"]  # type: ignore[assignment]

    ready_opts: list[tuple[str, str]] = []
    other_opts: list[tuple[str, str]] = []

    if extra_reuse_options:
        ready_opts.extend(extra_reuse_options)
    elif allow_same_as:
        ready_opts.append(
            ("same", f"Usar el mismo agente principal ({allow_same_as}) — más simple")
        )

    for name in ("antigravity", "claude", "codex", "opencode", "aider"):
        if name not in CLI_PRESETS:
            continue
        binary = CLI_PRESETS[name]["command"][0]
        if clis.get(name):
            ready_opts.append(
                (f"cli:{name}", f"{name:<13} [CLI: {binary:<8}] — {io.green('✓ instalado')}")
            )
        else:
            other_opts.append(
                (f"cli:{name}", f"{name:<13} [CLI: {binary:<8}] — {io.dim('no detectado')}")
            )

    for name in ("ollama", "openrouter", "openai", "anthropic", "gemini"):
        if name not in HTTP_PRESETS:
            continue
        env_var = HTTP_PRESETS[name]["api_key_env"]
        tag = "local" if name == "ollama" else f"API {env_var}"
        if http_ready.get(name):
            ready_opts.append(
                (f"http:{name}", f"{name:<13} [HTTP: {tag}] — {io.green('✓ listo')}")
            )
        else:
            other_opts.append(
                (f"http:{name}", f"{name:<13} [HTTP: {tag}] — {io.dim('sin clave/servicio')}")
            )

    other_opts.extend(
        [
            ("cli:custom", "CLI custom    (escribir comando propio)"),
            ("http:custom", "API custom    (endpoint OpenAI-compatible o Anthropic)"),
            ("mock:mock", "mock          (simulador local sin gastar tokens)"),
        ]
    )
    return ready_opts + other_opts


def _prompt_agent_quick(
    io: WizardIO,
    *,
    purpose_title: str,
    alias_suffix: str,
    env_info: dict[str, object],
    existing_names: set[str],
    discover_fn: DiscoverModelsFn,
    allow_same_as: str | None = None,
    extra_reuse_options: list[tuple[str, str]] | None = None,
    default_index_override: int | None = None,
) -> AgentDraft | str | None:
    """Ask only provider + filterable model; returns AgentDraft, reuse key ('same:...'), or None."""
    io.println("")
    io.println(io.bold(purpose_title))
    options = _build_unified_provider_options(
        io,
        env_info,
        allow_same_as=allow_same_as,
        extra_reuse_options=extra_reuse_options,
    )
    if default_index_override is not None:
        default_idx = min(default_index_override, len(options))
    else:
        default_idx = 2 if (allow_same_as and len(options) > 1) else 1
    chosen = io.ask_choice("Elige herramienta/proveedor", options, default_index=default_idx)

    if chosen == "same":
        return None
    if chosen.startswith("reuse:"):
        return chosen.split(":", 1)[1]

    kind, preset = chosen.split(":", 1)

    if kind == "mock":
        alias = _unique_alias(f"mock_{alias_suffix}", existing_names)
        return AgentDraft(name=alias, adapter="mock", timeout_seconds=60)

    if kind == "cli":
        if preset == "custom":
            raw_cmd = io.ask_text(
                "Comando completo (soporta {prompt_file}, {workdir}, {model})",
                default="my-agent --prompt-file {prompt_file}",
            )
            input_mode = "file" if "{prompt_file}" in raw_cmd else "stdin"
            argv = shlex.split(raw_cmd)
            alias = _unique_alias(f"{argv[0]}_{alias_suffix}", existing_names)
            return AgentDraft(
                name=alias,
                adapter="cli",
                preset=None,
                command=argv,
                input_mode=input_mode,
                timeout_seconds=600,
            )

        model = _pick_model(
            io,
            adapter="cli",
            preset=preset,
            allow_default_none=True,
            discover_fn=discover_fn,
        )
        alias = _unique_alias(f"{preset}_{alias_suffix}", existing_names)
        return AgentDraft(
            name=alias,
            adapter="cli",
            preset=preset,
            model=model,
            timeout_seconds=600,
        )

    # HTTP provider
    if preset == "custom":
        api_style = io.ask_choice(
            "Formato de API",
            [
                ("openai", "OpenAI-compatible (/chat/completions)"),
                ("anthropic", "Anthropic Messages (/messages)"),
            ],
            default_index=1,
        )
        api_base = io.ask_text("URL base de la API", default="https://api.openai.com/v1")
        api_key_env = (
            io.ask_text(
                "Variable de entorno con la API key (Enter si no requiere)",
                default="OPENAI_API_KEY" if api_style == "openai" else "ANTHROPIC_API_KEY",
                allow_empty=True,
            )
            or None
        )
        model = _pick_model(
            io,
            adapter="http",
            preset=None,
            allow_default_none=False,
            discover_fn=discover_fn,
            api_base=api_base,
            api_key_env=api_key_env,
            api_style=api_style,
        )
        alias = _unique_alias(f"http_{alias_suffix}", existing_names)
        return AgentDraft(
            name=alias,
            adapter="http",
            preset=None,
            model=model,
            api_base=api_base,
            api_key_env=api_key_env,
            api_style=api_style,
            temperature=0.0,
            timeout_seconds=240,
        )

    pdef = HTTP_PRESETS[preset]
    api_base = str(pdef["api_base"])
    api_key_env = str(pdef["api_key_env"]) if pdef["api_key_env"] else None
    api_style = str(pdef["api_style"])
    model = _pick_model(
        io,
        adapter="http",
        preset=preset,
        allow_default_none=False,
        discover_fn=discover_fn,
        api_base=api_base,
        api_key_env=api_key_env,
        api_style=api_style,
    )
    alias = _unique_alias(f"{preset}_{alias_suffix}", existing_names)
    return AgentDraft(
        name=alias,
        adapter="http",
        preset=preset,
        model=model,
        api_base=api_base,
        api_key_env=api_key_env,
        api_style=api_style,
        temperature=0.0,
        timeout_seconds=240,
    )


def _configure_recipe_and_agents(
    io: WizardIO,
    state: WizardState,
    env_info: dict[str, object],
    discover_fn: DiscoverModelsFn,
    total_steps: int,
) -> None:
    io.step_header(2, total_steps, "Receta de equipo (topología)")
    preset_options = [(p, f"{p:<13} — {PRESET_DESCRIPTIONS[p]}") for p in VALID_PRESETS]
    default_idx = list(VALID_PRESETS).index(state.preset) + 1
    state.preset = io.ask_choice("¿Cómo quieres organizar tu equipo?", preset_options, default_index=default_idx)

    io.step_header(3, total_steps, "Elegir agentes y modelos")
    state.agents = {}
    state.roles = {}
    state.tournament_candidates = []

    if state.preset == "lead-workers":
        lead_ag = _prompt_agent_quick(
            io,
            purpose_title="1) LÍDER fijo (modelo frontera — solo planifica con mínimo gasto de tokens):",
            alias_suffix="lead",
            env_info=env_info,
            existing_names=set(),
            discover_fn=discover_fn,
        )
        assert isinstance(lead_ag, AgentDraft)
        state.agents[lead_ag.name] = lead_ag

        worker_ag = _prompt_agent_quick(
            io,
            purpose_title="2) WORKERS dinámicos (modelo barato — se crean en paralelo los necesarios):",
            alias_suffix="worker",
            env_info=env_info,
            existing_names=set(state.agents.keys()),
            discover_fn=discover_fn,
            allow_same_as=lead_ag.name,
        )
        if not isinstance(worker_ag, AgentDraft):
            worker_name = lead_ag.name
        else:
            state.agents[worker_ag.name] = worker_ag
            worker_name = worker_ag.name

        reuse_opts: list[tuple[str, str]] = [
            (f"reuse:{worker_name}", f"Reutilizar el modelo barato ({worker_name}) — mínimo coste"),
        ]
        if worker_name != lead_ag.name:
            reuse_opts.append(
                (f"reuse:{lead_ag.name}", f"Reutilizar el líder frontera ({lead_ag.name}) — más gasto frontera")
            )
        mid_ag = _prompt_agent_quick(
            io,
            purpose_title="3) REVISOR + ESCALADOR fijo (modelo intermedio — revisa 1 vez y rescata fallos sin gastar tokens del líder):",
            alias_suffix="reviewer",
            env_info=env_info,
            existing_names=set(state.agents.keys()),
            discover_fn=discover_fn,
            extra_reuse_options=reuse_opts,
            default_index_override=1,
        )
        if isinstance(mid_ag, AgentDraft):
            state.agents[mid_ag.name] = mid_ag
            mid_name = mid_ag.name
        elif isinstance(mid_ag, str) and mid_ag in state.agents:
            mid_name = mid_ag
        else:
            mid_name = worker_name

        state.roles = {
            "lead": lead_ag.name,
            "spec": lead_ag.name,
            "worker": worker_name,
            "escalator": mid_name,
            "reviewer": mid_name,
            "judge": mid_name,
        }
        state.tournament_candidates = list(state.agents.keys())

    elif state.preset == "pipeline":
        solo_ag = _prompt_agent_quick(
            io,
            purpose_title="Agente para todo el pipeline (Spec -> Código -> Tests -> Review):",
            alias_suffix="main",
            env_info=env_info,
            existing_names=set(),
            discover_fn=discover_fn,
        )
        assert solo_ag is not None
        state.agents[solo_ag.name] = solo_ag
        state.roles = {role: solo_ag.name for role in ("lead", "spec", "worker", "escalator", "reviewer", "judge")}
        state.tournament_candidates = [solo_ag.name]

    else:  # tournament
        cand1 = _prompt_agent_quick(
            io,
            purpose_title="Candidato 1 del torneo (compite en paralelo):",
            alias_suffix="c1",
            env_info=env_info,
            existing_names=set(),
            discover_fn=discover_fn,
        )
        assert cand1 is not None
        state.agents[cand1.name] = cand1
        state.tournament_candidates.append(cand1.name)

        cand2 = _prompt_agent_quick(
            io,
            purpose_title="Candidato 2 del torneo (compite en paralelo):",
            alias_suffix="c2",
            env_info=env_info,
            existing_names=set(state.agents.keys()),
            discover_fn=discover_fn,
        )
        assert cand2 is not None
        state.agents[cand2.name] = cand2
        state.tournament_candidates.append(cand2.name)

        while io.ask_bool("¿Añadir otro candidato más al torneo?", default=False):
            idx = len(state.tournament_candidates) + 1
            extra = _prompt_agent_quick(
                io,
                purpose_title=f"Candidato {idx} del torneo:",
                alias_suffix=f"c{idx}",
                env_info=env_info,
                existing_names=set(state.agents.keys()),
                discover_fn=discover_fn,
            )
            if extra is not None:
                state.agents[extra.name] = extra
                state.tournament_candidates.append(extra.name)

        state.roles = {
            "lead": cand1.name,
            "spec": cand1.name,
            "worker": cand2.name,
            "escalator": cand1.name,
            "reviewer": cand1.name,
            "judge": cand1.name,
        }


def _configure_verify_quick(io: WizardIO, state: WizardState, suggestions: list[str]) -> None:
    if state.global_mode:
        return
    if suggestions:
        io.println("Comandos de verificación detectados en este proyecto:")
        for cmd in suggestions:
            io.println(f"  - {io.cyan(cmd)}")
        if io.ask_bool("¿Usarlos para verificar cada tarea automáticamente?", default=True):
            state.verify_cmds = list(suggestions)
            return
    cmd = io.ask_text(
        "Comando de tests/verificación (ej. pytest -q, npm test — Enter para omitir)",
        default="",
        allow_empty=True,
    )
    if cmd:
        state.verify_cmds = [cmd]


def _advanced_menu(
    io: WizardIO,
    state: WizardState,
    env_info: dict[str, object],
    discover_fn: DiscoverModelsFn,
) -> None:
    """Optional advanced settings menu — only visited when the user explicitly requests it."""
    while True:
        io.println("")
        io.println(io.bold(io.cyan("--- Ajustes avanzados ---")))
        opts: list[tuple[str, str]] = [
            ("exec", f"Paralelismo, intentos, escalado y rama base (paralelo={state.max_parallel}, intentos={state.max_attempts}, escalar={state.escalate_after}, base={state.base_ref})"),
            ("flags", f"Revisión, scout, merge y limpieza (review={state.review_enabled}/{state.review_mode}, scout={state.scout_enabled}, auto_merge={state.auto_merge_integration}, fail_fast={state.fail_fast}, cleanup={state.cleanup_worktrees})"),
            ("roles", "Reasignar roles individuales o añadir un agente extra"),
            ("verify", f"Comandos de verificación y timeout ({len(state.verify_cmds)} cmd, {state.verify_timeout_seconds}s)"),
            ("preview", "Ver vista previa completa de team.toml"),
            ("back", "Volver al resumen"),
        ]
        if not state.global_mode:
            opts.insert(
                4,
                ("templates", f"Plantillas del proyecto (AGENTS.md={'sí' if state.with_agents_md else 'no'}, GitHub Action={'sí' if state.with_workflow else 'no'})"),
            )

        pick = io.ask_choice("¿Qué ajuste avanzado quieres cambiar?", opts, default_index=len(opts))
        if pick == "back":
            return
        if pick == "exec":
            state.base_ref = io.ask_text("Rama/ref base", default=state.base_ref)
            state.max_parallel = io.ask_int("Máximo en paralelo (max_parallel)", default=state.max_parallel, min_value=1, max_value=32)
            state.max_attempts = io.ask_int("Máximo de intentos por tarea (max_attempts)", default=state.max_attempts, min_value=1, max_value=20)
            state.escalate_after = io.ask_int(
                "Escalar a `escalator` tras cuántos fallos (escalate_after)",
                default=min(state.escalate_after, state.max_attempts),
                min_value=0,
                max_value=state.max_attempts,
            )
        elif pick == "flags":
            state.review_enabled = io.ask_bool("¿Activar revisión independiente (review_enabled)?", default=state.review_enabled)
            if state.review_enabled:
                rm_opts = [
                    ("auto", "auto — 1 revisión final integrada si hay varios workers, o por tarea si es 1 (Recomendado)"),
                    ("final", "final — siempre 1 sola revisión sobre el diff integrado completo"),
                    ("per_task", "per_task — revisar cada tarea individualmente"),
                    ("none", "none — omitir revisión"),
                ]
                rm_def = list(VALID_REVIEW_MODES).index(state.review_mode) + 1 if state.review_mode in VALID_REVIEW_MODES else 1
                state.review_mode = io.ask_choice("Modo de revisión (review_mode)", rm_opts, default_index=rm_def)
            state.scout_enabled = io.ask_bool("¿Permitir worker scout barato para que el líder no lea archivos grandes?", default=state.scout_enabled)
            state.auto_merge_integration = io.ask_bool("¿Fusionar automáticamente a la rama de integración?", default=state.auto_merge_integration)
            state.fail_fast = io.ask_bool("¿Detener nuevas tareas si una falla (fail_fast)?", default=state.fail_fast)
            state.cleanup_worktrees = io.ask_bool("¿Limpiar worktrees temporales al terminar?", default=state.cleanup_worktrees)
            if state.review_enabled and "reviewer" not in state.roles and state.agents:
                state.roles["reviewer"] = state.roles.get("escalator") or state.roles.get("lead") or next(iter(state.agents))
        elif pick == "roles":
            if io.ask_bool("¿Añadir un agente adicional al catálogo antes de asignar roles?", default=False):
                extra = _prompt_agent_quick(
                    io,
                    purpose_title="Nuevo agente adicional:",
                    alias_suffix="extra",
                    env_info=env_info,
                    existing_names=set(state.agents.keys()),
                    discover_fn=discover_fn,
                )
                if extra is not None:
                    state.agents[extra.name] = extra
            names = list(state.agents.keys())
            ag_opts = [
                (n, f"{n:<20} ({ag.preset or ag.adapter}" + (f": {ag.model}" if ag.model else "") + ")")
                for n, ag in state.agents.items()
            ]
            for role in ("lead", "spec", "worker", "escalator", "reviewer", "judge"):
                if role == "reviewer" and not state.review_enabled:
                    continue
                cur = state.roles.get(role)
                def_idx = names.index(cur) + 1 if cur in names else 1
                io.println(io.dim(f"\n  {role}: {ROLE_DESCRIPTIONS[role]}"))
                state.roles[role] = io.ask_choice(f"Agente para `{role}`", ag_opts, default_index=def_idx)
        elif pick == "verify":
            if state.verify_cmds:
                io.println("Comandos actuales: " + ", ".join(state.verify_cmds))
                if io.ask_bool("¿Limpiar lista actual?", default=False):
                    state.verify_cmds = []
            while True:
                cmd = io.ask_text("Añadir comando (Enter vacío para terminar)", default="", allow_empty=True)
                if not cmd:
                    break
                if cmd not in state.verify_cmds:
                    state.verify_cmds.append(cmd)
            state.verify_timeout_seconds = io.ask_int(
                "Timeout por comando (segundos)",
                default=state.verify_timeout_seconds,
                min_value=10,
            )
        elif pick == "templates":
            state.with_agents_md = io.ask_bool("¿Crear plantilla AGENTS.md?", default=state.with_agents_md)
            state.with_workflow = io.ask_bool("¿Crear .github/workflows/agent-team.yml?", default=state.with_workflow)
        elif pick == "preview":
            io.println("")
            io.println(io.dim("-" * 70))
            for line in render_team_toml(state).rstrip("\n").splitlines():
                io.println(f"  {line}")
            io.println(io.dim("-" * 70))


def _print_compact_summary(io: WizardIO, state: WizardState) -> None:
    io.println("")
    io.println(io.bold("Resumen del equipo configurado:"))
    dest = f"Perfil global ({global_config_path()})" if state.global_mode else str(state.repo_root / ".agent-team" / "team.toml")
    io.println(f"  Destino:      {dest}")
    io.println(f"  Topología:    {state.preset}")
    io.println(
        f"  Políticas:    paralelo={state.max_parallel}, intentos={state.max_attempts}, "
        f"escalar tras {state.escalate_after} fallos, review={'sí (' + state.review_mode + ')' if state.review_enabled else 'no'}, "
        f"scout={'sí' if state.scout_enabled else 'no'}"
    )
    io.println(f"  Verificación: {', '.join(state.verify_cmds) if state.verify_cmds else '(sin comandos aún)'}")
    io.println("  Agentes:")
    for name, ag in state.agents.items():
        model_label = ag.model or "(default CLI)"
        bound = [r for r, target in state.roles.items() if target == name]
        roles_txt = ", ".join(bound) if bound else "-"
        io.println(f"    - {io.bold(name):<24} [{ag.preset or ag.adapter}] modelo={model_label}  -> roles: {roles_txt}")


def run_setup_wizard(
    initial_path: Path | None = None,
    *,
    global_mode: bool = False,
    io: WizardIO | None = None,
    discover_models_fn: DiscoverModelsFn | None = None,
) -> int:
    """Run the streamlined 4-step interactive setup wizard with optional advanced menu."""
    io = io or WizardIO()
    discover_fn = discover_models_fn or discover_models
    total_steps = 4

    try:
        io.banner(
            "agent-team — Configuración rápida del equipo",
            "Solo 4 pasos con valores recomendados listos (y menú avanzado opcional).",
        )

        # Paso 1/4: Destino
        io.step_header(1, total_steps, "Destino")
        start_dir = (initial_path or Path.cwd()).expanduser().resolve()
        home_dir = Path.home().resolve()
        is_git_here = True
        try:
            detected_root = git_ops.resolve_repo_root(start_dir)
        except git_ops.GitError:
            detected_root = start_dir
            is_git_here = False

        if not global_mode and not is_git_here and start_dir == home_dir:
            io.println(
                io.yellow(
                    "  ! Estás en tu carpeta personal ($HOME), que no es un repositorio Git."
                )
            )
            scope = io.ask_choice(
                "¿Dónde guardamos la configuración?",
                [
                    ("global", f"Perfil global ({global_config_path()}) — sirve para todos tus proyectos (Recomendado)"),
                    ("project", "En un repositorio Git concreto (ej. ~/Projects/mi-repo)"),
                ],
                default_index=1,
            )
            if scope == "global":
                global_mode = True

        if global_mode:
            cfg_target = global_config_path()
            repo_root = cfg_target.parent
            io.println(io.green(f"  ✓ Perfil global: {cfg_target}"))
            if cfg_target.is_file():
                if not io.ask_bool(f"Ya existe {cfg_target}. ¿Sobrescribirlo?", default=True):
                    io.println(io.yellow("Cancelado sin cambios."))
                    return 0
            with_agents_md = False
            with_workflow = False
        else:
            raw_path = io.ask_text("Repositorio destino", default=str(detected_root))
            target_dir = Path(raw_path).expanduser().resolve()
            if not target_dir.exists():
                if io.ask_bool(f"El directorio {target_dir} no existe. ¿Crearlo?", default=True):
                    target_dir.mkdir(parents=True, exist_ok=True)
                else:
                    io.println(io.yellow("Cancelado."))
                    return 1
            try:
                repo_root = git_ops.resolve_repo_root(target_dir)
                io.println(io.green(f"  ✓ Repo Git: {repo_root}"))
            except git_ops.GitError:
                repo_root = target_dir
                io.println(io.yellow("  ! Aviso: aún no es un repo Git (recuerda ejecutar `git init`)."))

            existing_cfg = repo_root / ".agent-team" / "team.toml"
            if existing_cfg.is_file():
                if not io.ask_bool(f"Ya existe {existing_cfg}. ¿Sobrescribirlo?", default=True):
                    io.println(io.yellow("Cancelado sin cambios."))
                    return 0
            with_agents_md = True
            with_workflow = True

        env_info = detect_environment(repo_root)
        clis: dict[str, str | None] = env_info["clis"]  # type: ignore[assignment]
        http_ready: dict[str, bool] = env_info["http"]  # type: ignore[assignment]
        installed_clis = [k for k, v in clis.items() if v]
        ready_apis = [k for k, v in http_ready.items() if v]
        io.println(
            io.dim(
                f"  Detectado -> CLIs: {', '.join(installed_clis) or 'ninguno'} | "
                f"APIs/Ollama: {', '.join(ready_apis) or 'ninguna'}"
            )
        )

        state = WizardState(
            repo_root=repo_root,
            global_mode=global_mode,
            with_agents_md=with_agents_md,
            with_workflow=with_workflow,
        )

        # Paso 2 y Paso 3: Receta + Agentes/Modelos
        _configure_recipe_and_agents(io, state, env_info, discover_fn, total_steps)

        # Paso 4/4: Verificación rápida + Resumen + Guardar / Avanzado
        io.step_header(4, total_steps, "Verificación y guardar")
        suggestions: list[str] = env_info["verify_suggestions"]  # type: ignore[assignment]
        _configure_verify_quick(io, state, suggestions)

        while True:
            _print_compact_summary(io, state)
            action = io.ask_choice(
                "¿Qué quieres hacer?",
                [
                    ("save", "Guardar y comprobar configuración (Recomendado)"),
                    ("agents", "Cambiar receta, agentes o modelos"),
                    ("advanced", "Ajustes avanzados (paralelismo, escalado, roles, tests, plantillas)"),
                    ("cancel", "Cancelar sin guardar"),
                ],
                default_index=1,
            )
            if action == "save":
                break
            if action == "cancel":
                io.println(io.yellow("Cancelado sin escribir archivos."))
                return 0
            if action == "agents":
                _configure_recipe_and_agents(io, state, env_info, discover_fn, total_steps)
            elif action == "advanced":
                _advanced_menu(io, state, env_info, discover_fn)

        # Guardar y validar con load_config()
        rendered_toml = render_team_toml(state)
        if state.global_mode:
            cfg_path = global_config_path()
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text(rendered_toml, encoding="utf-8")
            scaffold_results = {str(cfg_path): "written"}
        else:
            scaffold_results = init_project(
                state.repo_root,
                force=False,
                with_workflow=state.with_workflow,
                with_agents_md=state.with_agents_md,
            )
            cfg_path = state.repo_root / ".agent-team" / "team.toml"
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text(rendered_toml, encoding="utf-8")
            scaffold_results[".agent-team/team.toml"] = "written"

        loaded = load_config(cfg_path)
        io.println("")
        for rel, status in scaffold_results.items():
            io.println(f"  [{status:<9}] {rel}")
        io.println(
            io.green(
                f"\n  ✓ Guardado y validado: {cfg_path} "
                f"(preset='{loaded.preset}', agentes={len(loaded.agents)})"
            )
        )

        # Diagnóstico automático rápido
        _healthy, lines = run_doctor(state.repo_root, config_override=cfg_path)
        io.println("")
        for line in lines:
            io.println(f"  {line}")

        # Dry-run opcional solo si estamos en un repo Git con commits
        if not state.global_mode:
            try:
                git_ops.resolve_commit_sha(state.repo_root, "HEAD")
                has_commits = True
            except git_ops.GitError:
                has_commits = False
            if has_commits and io.ask_bool(
                "\n¿Probar ahora con un `--dry-run --cleanup` (sin gastar tokens)?",
                default=False,
            ):
                mock_cfg = build_mock_config(preset=state.preset)
                orch = Orchestrator(repo_root=state.repo_root, config=mock_cfg, log=io.println)
                res = orch.run("Setup wizard smoke test", cleanup_override=True)
                if res.status == "completed":
                    io.println(io.green(f"  ✓ Smoke test completado ({res.run_id})."))
                else:
                    io.println(io.red(f"  ✗ Smoke test falló: {res.error}"))

        io.println("")
        io.println(io.bold("¡Listo! Ya puedes lanzar tu equipo con:"))
        if state.global_mode:
            io.println(io.cyan('  cd /ruta/a/tu/proyecto-git && agent-team run "Tu objetivo"'))
        else:
            io.println(io.cyan(f'  agent-team run "Tu objetivo" --repo "{state.repo_root}"'))
        return 0

    except (KeyboardInterrupt, EOFError):
        io.println("\n" + io.yellow("Configuración cancelada."))
        return 130
