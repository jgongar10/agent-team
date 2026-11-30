"""Interactive step-by-step configuration menu (`agent-team setup` / `agent-team menu`)."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from agent_team import git_ops
from agent_team.config import (
    CLI_PRESETS,
    HTTP_PRESETS,
    VALID_PRESETS,
    build_mock_config,
    global_config_path,
    load_config,
)
from agent_team.presets import Orchestrator
from agent_team.scaffold import init_project, run_doctor

InputFn = Callable[[str], str]
OutputFn = Callable[[str], None]

PRESET_DESCRIPTIONS: dict[str, str] = {
    "lead-workers": "Líder planifica DAG + trabajadores paralelos en git worktrees + escalado + revisor (Recomendado)",
    "pipeline": "Flujo secuencial determinista: Spec -> Implementación -> Verificación -> Review",
    "tournament": "Best-of-N: varios modelos compiten en paralelo en worktrees y un juez elige el ganador",
}

ROLE_DESCRIPTIONS: dict[str, str] = {
    "lead": "Planifica y descompone el objetivo en un DAG de tareas (lead-workers)",
    "spec": "Redacta la especificación técnica inicial (pipeline)",
    "worker": "Ejecuta cada tarea en su propio git worktree aislado",
    "escalator": "Modelo senior que entra automáticamente tras fallos repetidos o conflictos",
    "reviewer": "Revisa el diff con contexto limpio y aprueba o pide cambios",
    "judge": "Compara candidatos y elige la rama ganadora (tournament)",
}


@dataclass
class AgentDraft:
    """Mutable agent draft collected during the interactive wizard."""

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
    """Complete interactive setup state prior to generating team.toml."""

    repo_root: Path
    global_mode: bool = False
    with_agents_md: bool = True
    with_workflow: bool = True
    force_overwrite: bool = True
    preset: str = "lead-workers"
    base_ref: str = "HEAD"
    max_parallel: int = 3
    max_attempts: int = 4
    escalate_after: int = 2
    review_enabled: bool = True
    auto_merge_integration: bool = True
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
    ) -> None:
        self.input_fn: InputFn = input_fn or input
        self.output_fn: OutputFn = output_fn or (lambda text="": print(text, flush=True))
        if use_color is None:
            self.use_color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
        else:
            self.use_color = use_color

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
        bar = "=" * 68
        self.println(self.cyan(bar))
        self.println(self.bold(f"  {title}"))
        if subtitle:
            self.println(self.dim(f"  {subtitle}"))
        self.println(self.cyan(bar))

    def step_header(self, step: int, total: int, title: str) -> None:
        self.println("")
        self.println(self.bold(self.cyan(f"[Paso {step}/{total}] {title}")))
        self.println(self.dim("-" * 68))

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

    def ask_float_optional(self, prompt: str, *, default: float | None = None) -> float | None:
        hint = f" [{default}]" if default is not None else " [enter para omitir]"
        while True:
            raw = self.input_fn(f"{prompt}{hint}: ").strip()
            if raw == "":
                return default
            if raw.lower() in ("none", "null", "-"):
                return None
            try:
                return float(raw)
            except ValueError:
                self.println(self.yellow("  Introduce un número decimal válido (ej. 0.0) o pulsa Enter."))

    def ask_choice(
        self,
        prompt: str,
        options: list[tuple[str, str]],
        *,
        default_index: int = 1,
    ) -> str:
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

    def ask_multi_choice(
        self,
        prompt: str,
        options: list[tuple[str, str]],
        *,
        default_indices: list[int],
    ) -> list[str]:
        default_str = ",".join(str(i) for i in default_indices)
        for idx, (_value, label) in enumerate(options, start=1):
            marker = self.green("*") if idx in default_indices else " "
            self.println(f"  {marker} {idx}) {label}")
        while True:
            raw = self.input_fn(f"{prompt} (separados por coma o 'todos') [{default_str}]: ").strip()
            if raw == "":
                chosen_indices = list(default_indices)
            elif raw.lower() in ("todos", "all", "*"):
                chosen_indices = list(range(1, len(options) + 1))
            else:
                parts = [p.strip() for p in raw.split(",") if p.strip()]
                if not parts or not all(p.isdigit() for p in parts):
                    self.println(self.yellow("  Introduce números separados por coma (ej. 1,2) o 'todos'."))
                    continue
                chosen_indices = [int(p) for p in parts]
                if any(i < 1 or i > len(options) for i in chosen_indices):
                    self.println(self.yellow(f"  Cada número debe estar entre 1 y {len(options)}."))
                    continue
            deduped: list[str] = []
            for idx in chosen_indices:
                val = options[idx - 1][0]
                if val not in deduped:
                    deduped.append(val)
            if not deduped:
                self.println(self.yellow("  Debes elegir al menos una opción."))
                continue
            return deduped


def detect_environment(repo_root: Path) -> dict[str, object]:
    """Detect installed CLI coding agents, set API keys, and project verification commands."""
    detected_clis = {
        name: shutil.which(pdef["command"][0])
        for name, pdef in sorted(CLI_PRESETS.items())
    }
    detected_http = {}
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
    """Render WizardState into a clean, well-commented, guaranteed-valid team.toml."""
    lines: list[str] = [
        "# Generado interactivamente por `agent-team setup`",
        "",
        "[team]",
        f"preset = {_toml_str(state.preset)}",
        f"base_ref = {_toml_str(state.base_ref)}",
        f"max_parallel = {state.max_parallel}",
        f"max_attempts = {state.max_attempts}",
        f"escalate_after = {state.escalate_after}",
        f"review_enabled = {_toml_bool(state.review_enabled)}",
        f"auto_merge_integration = {_toml_bool(state.auto_merge_integration)}",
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
        # Quote TOML key only if it contains non-bare characters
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


def _validate_agent_alias(alias: str) -> str | None:
    if not all(ch.isalnum() or ch in ("_", "-") for ch in alias):
        return "Usa solo letras, números, '-' o '_' para el nombre del agente."
    return None


def _prompt_add_agent(io: WizardIO, env_info: dict[str, object], existing_names: set[str]) -> AgentDraft:
    io.println("")
    adapter = io.ask_choice(
        "Tipo de adaptador para este agente",
        [
            ("cli", "CLI local (Antigravity/agy, Claude Code, Codex, OpenCode, Aider o custom)"),
            ("http", "API HTTP directa (OpenAI, OpenRouter, Anthropic, Gemini API, Ollama o custom)"),
            ("mock", "Mock local (simulador sin gastar tokens, útil para pruebas)"),
        ],
        default_index=1,
    )

    if adapter == "mock":
        default_alias = "mock_agent" if "mock_agent" not in existing_names else f"mock_{len(existing_names) + 1}"
        alias = io.ask_text(
            "Nombre/alias para este agente",
            default=default_alias,
            validator=_validate_agent_alias,
        )
        return AgentDraft(name=alias, adapter="mock", timeout_seconds=60)

    if adapter == "cli":
        clis: dict[str, str | None] = env_info["clis"]  # type: ignore[assignment]
        cli_options: list[tuple[str, str]] = []
        default_idx = 1
        found_first = False
        for idx, (preset_name, pdef) in enumerate(sorted(CLI_PRESETS.items()), start=1):
            found = clis.get(preset_name)
            status = io.green("✓ instalado") if found else io.dim("no detectado en PATH")
            if found and not found_first:
                default_idx = idx
                found_first = True
            cli_options.append(
                (preset_name, f"{preset_name:<10} ({' '.join(pdef['command'])}) — {status}")
            )
        cli_options.append(("custom", "custom     (definir comando personalizado)"))

        chosen = io.ask_choice("Elige el CLI", cli_options, default_index=default_idx)
        if chosen == "custom":
            raw_cmd = io.ask_text(
                "Comando completo (soporta {prompt_file}, {workdir}, {model}, {role})",
                default="my-agent --prompt-file {prompt_file}",
            )
            input_mode = io.ask_choice(
                "¿Cómo recibe el prompt este comando?",
                [
                    ("stdin", "stdin — por entrada estándar"),
                    ("file", "file  — usando el placeholder {prompt_file}"),
                    ("arg", "arg   — añadido como último argumento"),
                ],
                default_index=2 if "{prompt_file}" in raw_cmd else 1,
            )
            model = io.ask_text("Modelo opcional (Enter para omitir)", default="", allow_empty=True) or None
            timeout = io.ask_int("Timeout en segundos", default=600, min_value=10)
            default_alias = shlex.split(raw_cmd)[0].replace(".", "_")
            if default_alias in existing_names:
                default_alias = f"{default_alias}_{len(existing_names) + 1}"
            alias = io.ask_text("Nombre/alias para este agente", default=default_alias, validator=_validate_agent_alias)
            return AgentDraft(
                name=alias,
                adapter="cli",
                preset=None,
                command=shlex.split(raw_cmd),
                input_mode=input_mode,
                model=model,
                timeout_seconds=timeout,
            )

        model = io.ask_text(
            f"Modelo para '{chosen}' (Enter para usar el default del CLI)",
            default="",
            allow_empty=True,
        ) or None
        timeout = io.ask_int("Timeout en segundos", default=600, min_value=10)
        default_alias = f"{chosen}_cli"
        if default_alias in existing_names:
            default_alias = f"{chosen}_{len(existing_names) + 1}"
        alias = io.ask_text("Nombre/alias para este agente", default=default_alias, validator=_validate_agent_alias)
        return AgentDraft(
            name=alias,
            adapter="cli",
            preset=chosen,
            model=model,
            timeout_seconds=timeout,
        )

    # HTTP adapter
    http_status: dict[str, bool] = env_info["http"]  # type: ignore[assignment]
    http_options: list[tuple[str, str]] = []
    default_idx = 1
    found_first = False
    for idx, (preset_name, pdef) in enumerate(sorted(HTTP_PRESETS.items()), start=1):
        ready = http_status.get(preset_name, False)
        env_label = pdef["api_key_env"] or "sin clave"
        badge = io.green(f"✓ {env_label}") if ready else io.dim(f"env: {env_label}")
        if ready and not found_first:
            default_idx = idx
            found_first = True
        http_options.append(
            (preset_name, f"{preset_name:<11} (default: {pdef['default_model']}) — {badge}")
        )
    http_options.append(("custom", "custom      (endpoint OpenAI-compatible o Anthropic propio)"))

    chosen = io.ask_choice("Elige el proveedor HTTP", http_options, default_index=default_idx)
    if chosen == "custom":
        api_style = io.ask_choice(
            "Formato de API",
            [
                ("openai", "openai    — OpenAI Chat Completions (/chat/completions)"),
                ("anthropic", "anthropic — Anthropic Messages (/messages)"),
            ],
            default_index=1,
        )
        api_base = io.ask_text("URL base de la API", default="https://api.openai.com/v1")
        model = io.ask_text("Nombre del modelo", default="gpt-4.1")
        api_key_env = (
            io.ask_text(
                "Variable de entorno con la API key (Enter si no requiere)",
                default="OPENAI_API_KEY" if api_style == "openai" else "ANTHROPIC_API_KEY",
                allow_empty=True,
            )
            or None
        )
        temp = io.ask_float_optional("Temperatura (ej. 0.0 o 0.2)", default=0.0)
        timeout = io.ask_int("Timeout en segundos", default=180, min_value=10)
        default_alias = f"http_{len(existing_names) + 1}"
        alias = io.ask_text("Nombre/alias para este agente", default=default_alias, validator=_validate_agent_alias)
        return AgentDraft(
            name=alias,
            adapter="http",
            preset=None,
            api_base=api_base,
            api_key_env=api_key_env,
            api_style=api_style,
            model=model,
            temperature=temp,
            timeout_seconds=timeout,
        )

    pdef = HTTP_PRESETS[chosen]
    model = io.ask_text("Modelo a usar", default=str(pdef["default_model"]))
    api_base = pdef["api_base"]
    if chosen == "ollama":
        api_base = io.ask_text("URL base de Ollama", default=str(pdef["api_base"]))
    api_key_env = pdef["api_key_env"]
    temp = io.ask_float_optional("Temperatura (ej. 0.0 para más determinismo)", default=0.0)
    timeout = io.ask_int("Timeout en segundos", default=240, min_value=10)
    default_alias = f"{chosen}_api"
    if default_alias in existing_names:
        default_alias = f"{chosen}_{len(existing_names) + 1}"
    alias = io.ask_text("Nombre/alias para este agente", default=default_alias, validator=_validate_agent_alias)
    return AgentDraft(
        name=alias,
        adapter="http",
        preset=chosen,
        model=model,
        api_base=str(api_base),
        api_key_env=str(api_key_env) if api_key_env else None,
        api_style=str(pdef["api_style"]),
        temperature=temp,
        timeout_seconds=timeout,
    )


def _configure_agents_section(io: WizardIO, state: WizardState, env_info: dict[str, object]) -> None:
    io.println("Define los agentes que formarán tu equipo (puedes mezclar CLIs locales y APIs HTTP).")
    io.println(io.dim("Tip: suele funcionar muy bien tener un agente rápido/barato para worker y uno frontera para lead/escalator/reviewer."))

    while True:
        if state.agents:
            io.println("\nAgentes actuales:")
            for name, ag in state.agents.items():
                detail = ag.preset or (" ".join(ag.command) if ag.command else ag.adapter)
                model_txt = f", model={ag.model}" if ag.model else ""
                io.println(f"  - {io.bold(name)} ({ag.adapter}: {detail}{model_txt})")

            action = io.ask_choice(
                "¿Qué quieres hacer con la lista de agentes?",
                [
                    ("continue", "Continuar al siguiente paso"),
                    ("add", "Añadir otro agente"),
                    ("remove", "Eliminar un agente existente"),
                ],
                default_index=1 if len(state.agents) >= 2 else 2,
            )
            if action == "continue":
                break
            if action == "remove":
                if len(state.agents) == 1:
                    io.println(io.yellow("  Debes mantener al menos 1 agente."))
                    continue
                to_del = io.ask_choice(
                    "Agente a eliminar",
                    [(n, n) for n in state.agents],
                    default_index=1,
                )
                del state.agents[to_del]
                continue

        draft = _prompt_add_agent(io, env_info, set(state.agents.keys()))
        state.agents[draft.name] = draft
        io.println(io.green(f"  ✓ Agente '{draft.name}' añadido."))


def _configure_roles_section(io: WizardIO, state: WizardState) -> None:
    agent_names = list(state.agents.keys())
    options = [
        (
            name,
            f"{name:<18} ({ag.adapter}:{ag.preset or 'custom'}"
            + (f", {ag.model}" if ag.model else "")
            + ")",
        )
        for name, ag in state.agents.items()
    ]

    for role in ("lead", "spec", "worker", "escalator", "reviewer", "judge"):
        if role == "reviewer" and not state.review_enabled:
            continue
        io.println("")
        io.println(io.bold(f"Rol `{role}`") + io.dim(f" — {ROLE_DESCRIPTIONS[role]}"))
        current = state.roles.get(role)
        if current in agent_names:
            default_idx = agent_names.index(current) + 1
        elif role == "worker" and len(agent_names) >= 2:
            default_idx = 2
        else:
            default_idx = 1
        state.roles[role] = io.ask_choice(f"Agente para `{role}`", options, default_index=default_idx)

    if len(agent_names) >= 2 or state.preset == "tournament":
        io.println("")
        io.println(io.bold("Candidatos de `tournament`") + io.dim(" (compiten en paralelo en modo best-of-N)"))
        default_indices = [
            agent_names.index(c) + 1 for c in state.tournament_candidates if c in agent_names
        ] or list(range(1, min(len(agent_names), 3) + 1))
        state.tournament_candidates = io.ask_multi_choice(
            "Elige candidatos para tournament",
            options,
            default_indices=default_indices,
        )
    else:
        state.tournament_candidates = list(agent_names)


def _configure_verify_section(io: WizardIO, state: WizardState, suggestions: list[str]) -> None:
    if suggestions and not state.verify_cmds:
        io.println("Comandos de verificación detectados automáticamente en tu proyecto:")
        for cmd in suggestions:
            io.println(f"  - {io.cyan(cmd)}")
        if io.ask_bool("¿Usar estos comandos detectados?", default=True):
            state.verify_cmds = list(suggestions)

    if state.verify_cmds:
        io.println("\nComandos de verificación actuales:")
        for idx, cmd in enumerate(state.verify_cmds, start=1):
            io.println(f"  {idx}. {cmd}")
        if io.ask_bool("¿Quieres limpiar la lista y escribirlos desde cero?", default=False):
            state.verify_cmds = []

    io.println(io.dim("Añade comandos de verificación (ej. pytest -q, npm test, ruff check .). Pulsa Enter vacío para terminar."))
    while True:
        cmd = io.ask_text("Añadir comando de verificación", default="", allow_empty=True)
        if not cmd:
            break
        if cmd not in state.verify_cmds:
            state.verify_cmds.append(cmd)
            io.println(io.green(f"  ✓ Añadido: {cmd}"))

    state.verify_timeout_seconds = io.ask_int(
        "Timeout por comando de verificación (segundos)",
        default=state.verify_timeout_seconds,
        min_value=10,
    )


def _configure_policies_section(io: WizardIO, state: WizardState) -> None:
    preset_options = [(p, f"{p:<13} — {PRESET_DESCRIPTIONS[p]}") for p in VALID_PRESETS]
    default_idx = list(VALID_PRESETS).index(state.preset) + 1
    state.preset = io.ask_choice("Topología / preset por defecto", preset_options, default_index=default_idx)

    state.base_ref = io.ask_text("Rama o ref base desde la que nacen los worktrees", default=state.base_ref)
    state.max_parallel = io.ask_int("Máximo de agentes en paralelo (max_parallel)", default=state.max_parallel, min_value=1, max_value=32)
    state.max_attempts = io.ask_int("Máximo de intentos por tarea (max_attempts)", default=state.max_attempts, min_value=1, max_value=20)
    default_esc = min(state.escalate_after, state.max_attempts)
    state.escalate_after = io.ask_int(
        "Escalar a `escalator` tras cuántos fallos del `worker` (escalate_after)",
        default=default_esc,
        min_value=0,
        max_value=state.max_attempts,
    )
    state.review_enabled = io.ask_bool("¿Activar revisión independiente tras pasar verificación?", default=state.review_enabled)
    state.auto_merge_integration = io.ask_bool(
        "¿Fusionar tareas aprobadas automáticamente a la rama de integración?",
        default=state.auto_merge_integration,
    )
    state.fail_fast = io.ask_bool("¿Detener nuevas tareas si alguna falla (fail_fast)?", default=state.fail_fast)
    state.cleanup_worktrees = io.ask_bool(
        "¿Limpiar worktrees temporales automáticamente al terminar cada ejecución?",
        default=state.cleanup_worktrees,
    )


def _print_summary(io: WizardIO, state: WizardState, rendered_toml: str) -> None:
    io.println("")
    io.println(io.bold("Resumen de configuración:"))
    if state.global_mode:
        io.println(f"  Destino:      Perfil global ({global_config_path()})")
    else:
        io.println(f"  Repositorio:  {state.repo_root}")
    io.println(f"  Preset:       {state.preset} (paralelo={state.max_parallel}, intentos={state.max_attempts}, escalar tras={state.escalate_after})")
    io.println(f"  Verificación: {', '.join(state.verify_cmds) if state.verify_cmds else '(ningún comando)'}")
    if not state.global_mode:
        io.println(f"  AGENTS.md:    {'sí' if state.with_agents_md else 'no'}  |  GitHub Action: {'sí' if state.with_workflow else 'no'}")
    io.println("")
    target_label = str(global_config_path()) if state.global_mode else ".agent-team/team.toml"
    io.println(io.bold(f"Vista previa de `{target_label}`:"))
    io.println(io.dim("-" * 68))
    for line in rendered_toml.rstrip("\n").splitlines():
        io.println(f"  {line}")
    io.println(io.dim("-" * 68))


def run_setup_wizard(
    initial_path: Path | None = None,
    *,
    global_mode: bool = False,
    io: WizardIO | None = None,
) -> int:
    """Run the interactive step-by-step configuration menu and write validated files."""
    io = io or WizardIO()
    total_steps = 8

    try:
        io.banner(
            "agent-team — Menú interactivo de configuración",
            "Te iré preguntando cada opción paso a paso hasta dejar tu equipo listo.",
        )

        # Paso 1: Destino (perfil global o repositorio Git) y archivos plantilla
        io.step_header(1, total_steps, "Destino y archivos base")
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
                    "  ! Estás en tu carpeta personal ($HOME), que no es un repositorio Git.\n"
                    "    No conviene crear AGENTS.md ni .github/ sueltos en $HOME."
                )
            )
            scope = io.ask_choice(
                "¿Dónde quieres guardar la configuración?",
                [
                    ("global", f"Perfil global reutilizable ({global_config_path()}) — válido para todos tus repos"),
                    ("project", "Elegir la ruta de un repositorio Git concreto (ej. ~/Projects/mi-repo)"),
                ],
                default_index=1,
            )
            if scope == "global":
                global_mode = True

        if global_mode:
            cfg_target = global_config_path()
            repo_root = cfg_target.parent
            io.println(io.green(f"  ✓ Modo perfil global: {cfg_target}"))
            if cfg_target.is_file():
                if not io.ask_bool(
                    f"Ya existe {cfg_target}. ¿Sobrescribirlo con la nueva configuración?",
                    default=True,
                ):
                    io.println(io.yellow("Configuración cancelada sin cambios."))
                    return 0
            with_agents_md = False
            with_workflow = False
        else:
            raw_path = io.ask_text("Directorio del repositorio destino", default=str(detected_root))
            target_dir = Path(raw_path).expanduser().resolve()
            if not target_dir.exists():
                if io.ask_bool(f"El directorio {target_dir} no existe. ¿Crearlo?", default=True):
                    target_dir.mkdir(parents=True, exist_ok=True)
                else:
                    io.println(io.yellow("Cancelado."))
                    return 1

            try:
                repo_root = git_ops.resolve_repo_root(target_dir)
                io.println(io.green(f"  ✓ Repositorio Git detectado: {repo_root}"))
            except git_ops.GitError:
                repo_root = target_dir
                io.println(io.yellow("  ! Aviso: este directorio aún no es un repo Git (recuerda ejecutar `git init`)."))

            existing_cfg = repo_root / ".agent-team" / "team.toml"
            if existing_cfg.is_file():
                if not io.ask_bool(
                    f"Ya existe {existing_cfg}. ¿Sobrescribirlo con la nueva configuración?",
                    default=True,
                ):
                    io.println(io.yellow("Configuración cancelada sin cambios."))
                    return 0

            with_agents_md = io.ask_bool("¿Crear/mantener plantilla AGENTS.md en el repositorio?", default=True)
            with_workflow = io.ask_bool("¿Instalar workflow de GitHub Actions (.github/workflows/agent-team.yml)?", default=True)

        # Detección silenciosa del entorno
        env_info = detect_environment(repo_root)
        clis: dict[str, str | None] = env_info["clis"]  # type: ignore[assignment]
        http_ready: dict[str, bool] = env_info["http"]  # type: ignore[assignment]
        installed_clis = [k for k, v in clis.items() if v]
        ready_apis = [k for k, v in http_ready.items() if v]
        io.println("")
        io.println(io.dim("Entorno detectado:"))
        io.println(f"  CLIs locales encontrados: {', '.join(installed_clis) if installed_clis else 'ninguno'}")
        io.println(f"  APIs/Ollama listas:       {', '.join(ready_apis) if ready_apis else 'ninguna detectada'}")

        state = WizardState(
            repo_root=repo_root,
            global_mode=global_mode,
            with_agents_md=with_agents_md,
            with_workflow=with_workflow,
            force_overwrite=True,
        )

        # Paso 2: Topología y políticas
        io.step_header(2, total_steps, "Topología, paralelismo y políticas de escalado")
        _configure_policies_section(io, state)

        # Paso 3: Agentes
        io.step_header(3, total_steps, "Catálogo de agentes (CLIs y/o APIs HTTP)")
        _configure_agents_section(io, state, env_info)

        # Paso 4: Roles
        io.step_header(4, total_steps, "Asignación de roles del equipo")
        _configure_roles_section(io, state)

        # Paso 5: Verificación objetiva
        io.step_header(5, total_steps, "Comandos de verificación objetiva (tests / lint)")
        suggestions: list[str] = env_info["verify_suggestions"]  # type: ignore[assignment]
        _configure_verify_section(io, state, suggestions)

        # Paso 6: Revisión final con bucle de edición
        while True:
            io.step_header(6, total_steps, "Revisión final antes de guardar")
            rendered_toml = render_team_toml(state)
            _print_summary(io, state, rendered_toml)
            decision = io.ask_choice(
                "¿Confirmas esta configuración?",
                [
                    ("save", "Guardar todo y validar configuración"),
                    ("policies", "Editar topología, paralelismo o políticas"),
                    ("agents", "Añadir o quitar agentes"),
                    ("roles", "Reasignar roles"),
                    ("verify", "Editar comandos de verificación"),
                    ("cancel", "Cancelar sin guardar"),
                ],
                default_index=1,
            )
            if decision == "save":
                break
            if decision == "cancel":
                io.println(io.yellow("Configuración cancelada sin escribir archivos."))
                return 0
            if decision == "policies":
                _configure_policies_section(io, state)
                if state.review_enabled and "reviewer" not in state.roles and state.agents:
                    state.roles["reviewer"] = state.roles.get("lead") or next(iter(state.agents))
            elif decision == "agents":
                _configure_agents_section(io, state, env_info)
                # Ensure roles and tournament candidates still reference existing agents
                fallback = next(iter(state.agents))
                for role, assigned in list(state.roles.items()):
                    if assigned not in state.agents:
                        state.roles[role] = fallback
                state.tournament_candidates = [
                    c for c in state.tournament_candidates if c in state.agents
                ] or list(state.agents.keys())
            elif decision == "roles":
                _configure_roles_section(io, state)
            elif decision == "verify":
                _configure_verify_section(io, state, suggestions)

        # Paso 7: Escribir archivos y validar con load_config()
        io.step_header(7, total_steps, "Guardando y validando configuración")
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

        # Validate generated file through the real config loader
        loaded = load_config(cfg_path)
        for rel, status in scaffold_results.items():
            io.println(f"  [{status:<9}] {rel}")
        io.println(
            io.green(
                f"\n  ✓ Validación correcta: {cfg_path} "
                f"(preset='{loaded.preset}', agentes={len(loaded.agents)})"
            )
        )

        # Paso 8: Diagnóstico y dry-run opcional
        io.step_header(8, total_steps, "Comprobación final")
        if io.ask_bool("¿Ejecutar `agent-team doctor` ahora?", default=True):
            _healthy, lines = run_doctor(state.repo_root, config_override=cfg_path)
            for line in lines:
                io.println(f"  {line}")

        can_dry_run = False
        if not state.global_mode:
            try:
                git_ops.resolve_commit_sha(state.repo_root, "HEAD")
                can_dry_run = True
            except git_ops.GitError:
                can_dry_run = False

        if can_dry_run and io.ask_bool(
            "¿Ejecutar un smoke test `--dry-run --cleanup` (sin gastar tokens) para verificar worktrees?",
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
        io.println(io.bold("¡Todo listo! Ya puedes lanzar tu equipo con:"))
        if state.global_mode:
            io.println(io.cyan('  cd /ruta/a/tu/proyecto-git && agent-team run "Describe tu objetivo aquí"'))
        else:
            io.println(io.cyan(f'  agent-team run "Describe tu objetivo aquí" --repo "{state.repo_root}"'))
        return 0

    except (KeyboardInterrupt, EOFError):
        io.println("\n" + io.yellow("Configuración cancelada por el usuario."))
        return 130
