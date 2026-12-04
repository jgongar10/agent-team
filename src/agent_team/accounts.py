"""Multi-account provider registry, live status probes, and official login launchers.

Metadata is stored in `~/.config/agent-team/accounts.json`. Raw API keys and OAuth
secrets are NEVER written to `accounts.json` or any repository file:
- CLI multi-account profiles use official isolated directories (`CODEX_HOME`,
  `CLAUDE_CONFIG_DIR`, XDG dirs for `opencode`) and launch the official CLI login.
- Extra Antigravity accounts use official `agy --settings '{"modelProvider":"gemini"}'`
  paired with a named API-key environment variable (`GEMINI_API_KEY_*`).
- API keys entered via the Web UI are applied only in the running server process
  environment (`os.environ[api_key_env]`).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from agent_team import agy_auth
from agent_team.models import utc_now_iso

RunnerWithEnvFn = Callable[[list[str], dict[str, str] | None, float], tuple[int, str, str]]

_ENV_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


FOCUS_UI_PROVIDERS: tuple[str, ...] = ("antigravity", "opencode")

PROVIDER_CATALOG: list[dict[str, Any]] = [
    {
        "provider": "antigravity",
        "adapter": "cli",
        "preset": "antigravity",
        "label": "Antigravity (agy)",
        "subtitle": "Antigravity CLI (agy)",
        "binary": "agy",
        "accent": "gemini",
        "icon": "gemini",
        "default_in_rail": True,
        "login_kind": "agy",
        "supports_multi_oauth": False,
        "api_base": "",
        "api_key_env": "GEMINI_API_KEY",
        "api_style": "openai",
    },
    {
        "provider": "opencode",
        "adapter": "cli",
        "preset": "opencode",
        "label": "OpenCode",
        "subtitle": "OpenCode CLI",
        "binary": "opencode",
        "accent": "opencode",
        "icon": "opencode",
        "default_in_rail": True,
        "login_kind": "cli_oauth",
        "supports_multi_oauth": True,
        "api_base": "",
        "api_key_env": "",
        "api_style": "openai",
    },
    {
        "provider": "claude",
        "adapter": "cli",
        "preset": "claude",
        "label": "Claude",
        "subtitle": "Claude Code CLI",
        "binary": "claude",
        "accent": "claude",
        "icon": "claude",
        "default_in_rail": False,
        "login_kind": "cli_oauth",
        "supports_multi_oauth": True,
        "api_base": "",
        "api_key_env": "",
        "api_style": "anthropic",
    },
    {
        "provider": "codex",
        "adapter": "cli",
        "preset": "codex",
        "label": "Codex",
        "subtitle": "OpenAI Codex CLI",
        "binary": "codex",
        "accent": "codex",
        "icon": "codex",
        "default_in_rail": False,
        "login_kind": "cli_oauth",
        "supports_multi_oauth": True,
        "api_base": "",
        "api_key_env": "",
        "api_style": "openai",
    },
    {
        "provider": "ollama",
        "adapter": "http",
        "preset": "ollama",
        "label": "Ollama",
        "subtitle": "Modelos locales",
        "binary": "ollama",
        "accent": "ollama",
        "icon": "ollama",
        "default_in_rail": False,
        "login_kind": "local",
        "supports_multi_oauth": False,
        "api_base": "http://127.0.0.1:11434/v1",
        "api_key_env": "",
        "api_style": "openai",
    },
    {
        "provider": "openrouter",
        "adapter": "http",
        "preset": "openrouter",
        "label": "OpenRouter",
        "subtitle": "API multimodelo",
        "binary": "",
        "accent": "openrouter",
        "icon": "openrouter",
        "default_in_rail": False,
        "login_kind": "api_key",
        "supports_multi_oauth": False,
        "api_base": "https://openrouter.ai/api/v1",
        "api_key_env": "OPENROUTER_API_KEY",
        "api_style": "openai",
    },
    {
        "provider": "openai",
        "adapter": "http",
        "preset": "openai",
        "label": "OpenAI API",
        "subtitle": "HTTP API",
        "binary": "",
        "accent": "codex",
        "icon": "codex",
        "default_in_rail": False,
        "login_kind": "api_key",
        "supports_multi_oauth": False,
        "api_base": "https://api.openai.com/v1",
        "api_key_env": "OPENAI_API_KEY",
        "api_style": "openai",
    },
    {
        "provider": "anthropic",
        "adapter": "http",
        "preset": "anthropic",
        "label": "Anthropic API",
        "subtitle": "HTTP API",
        "binary": "",
        "accent": "claude",
        "icon": "claude",
        "default_in_rail": False,
        "login_kind": "api_key",
        "supports_multi_oauth": False,
        "api_base": "https://api.anthropic.com/v1",
        "api_key_env": "ANTHROPIC_API_KEY",
        "api_style": "anthropic",
    },
    {
        "provider": "gemini",
        "adapter": "http",
        "preset": "gemini",
        "label": "Gemini API",
        "subtitle": "Google AI Studio API",
        "binary": "",
        "accent": "gemini",
        "icon": "gemini",
        "default_in_rail": False,
        "login_kind": "api_key",
        "supports_multi_oauth": False,
        "api_base": "https://generativelanguage.googleapis.com/v1beta/openai",
        "api_key_env": "GEMINI_API_KEY",
        "api_style": "openai",
    },
    {
        "provider": "aider",
        "adapter": "cli",
        "preset": "aider",
        "label": "Aider",
        "subtitle": "Aider CLI",
        "binary": "aider",
        "accent": "opencode",
        "icon": "aider",
        "default_in_rail": False,
        "login_kind": "local",
        "supports_multi_oauth": False,
        "api_base": "",
        "api_key_env": "",
        "api_style": "openai",
    },
    {
        "provider": "mock",
        "adapter": "mock",
        "preset": "",
        "label": "Simulador",
        "subtitle": "Mock local sin tokens",
        "binary": "",
        "accent": "neutral",
        "icon": "mock",
        "default_in_rail": False,
        "login_kind": "none",
        "supports_multi_oauth": False,
        "api_base": "",
        "api_key_env": "",
        "api_style": "openai",
    },
]

PROVIDER_BY_ID: dict[str, dict[str, Any]] = {p["provider"]: p for p in PROVIDER_CATALOG}


def accounts_config_path() -> Path:
    """Return `~/.config/agent-team/accounts.json` (respecting `XDG_CONFIG_HOME`)."""
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".config")
    return (base / "agent-team" / "accounts.json").resolve()


def profiles_root_dir() -> Path:
    """Return `~/.config/agent-team/profiles` for isolated official CLI profiles."""
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".config")
    return (base / "agent-team" / "profiles").resolve()


def default_account_id_for(adapter: str, preset: str | None) -> str:
    """Map `(adapter, preset)` to its built-in default account ID."""
    a = (adapter or "cli").strip().lower()
    p = (preset or "").strip().lower()
    if a == "mock":
        return "default:mock"
    if p in PROVIDER_BY_ID and PROVIDER_BY_ID[p]["adapter"] == a:
        return f"default:{p}"
    if p == "agy" and a == "cli":
        return "default:antigravity"
    return f"default:{p or a}"


@dataclass
class ProviderAccount:
    """Serializable non-secret metadata for a provider account."""

    id: str
    provider: str
    label: str
    subtitle: str = ""
    auth_mode: str = "oauth"  # "oauth" | "gemini_api_key" | "api_key" | "local" | "none"
    profile_dir: str = ""
    api_key_env: str = ""
    api_base: str = ""
    is_default: bool = False
    created_at: str = field(default_factory=utc_now_iso)

    def to_stored_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "provider": self.provider,
            "label": self.label,
            "subtitle": self.subtitle,
            "auth_mode": self.auth_mode,
            "profile_dir": self.profile_dir,
            "api_key_env": self.api_key_env,
            "api_base": self.api_base,
            "created_at": self.created_at,
        }


def _default_runner_with_env(
    argv: list[str],
    extra_env: dict[str, str] | None = None,
    timeout: float = 6.0,
) -> tuple[int, str, str]:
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
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError:
        return 127, "", f"Binary not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return -1, "", f"Timed out after {timeout}s"
    except OSError as exc:
        return 1, "", str(exc)


def _validate_env_var_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        return ""
    if not _ENV_VAR_RE.match(cleaned):
        raise ValueError(
            f"Nombre de variable de entorno inválido: {cleaned!r} (usa solo letras, números y '_')."
        )
    return cleaned


def _slugify_id(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", raw.strip().lower()).strip("-_")
    return slug[:36] or "cuenta"


class AccountStore:
    """Manages default + user-added provider accounts, status probes, and logins."""

    def __init__(
        self,
        *,
        accounts_file: Path | str | None = None,
        profiles_dir: Path | str | None = None,
        runner: RunnerWithEnvFn | None = None,
        which_fn: Callable[[str], str | None] | None = None,
        agy_status_fn: Callable[[], dict[str, Any]] | None = None,
        agy_login_fn: Callable[..., dict[str, Any]] | None = None,
        agy_api_key_fn: Callable[..., dict[str, Any]] | None = None,
        terminal_detector: Callable[[], tuple[str, list[str]] | None] | None = None,
        popen_fn: Callable[..., Any] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.accounts_file = (
            Path(accounts_file).expanduser().resolve()
            if accounts_file is not None
            else accounts_config_path()
        )
        self.profiles_dir = (
            Path(profiles_dir).expanduser().resolve()
            if profiles_dir is not None
            else profiles_root_dir()
        )
        self._runner = runner or _default_runner_with_env
        self._which = which_fn or shutil.which
        self._agy_status_fn = agy_status_fn or agy_auth.get_agy_status
        self._agy_login_fn = agy_login_fn or agy_auth.launch_agy_login
        self._agy_api_key_fn = agy_api_key_fn or agy_auth.configure_agy_gemini_api_key
        self._terminal_detector = terminal_detector or agy_auth.detect_host_terminal
        self._popen = popen_fn or subprocess.Popen

    # -------------------------------------------------------------- persistence

    def _load_extra_accounts(self) -> list[ProviderAccount]:
        path = self.accounts_file
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []
        raw_list = data.get("accounts", []) if isinstance(data, dict) else []
        out: list[ProviderAccount] = []
        seen: set[str] = set()
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            acc_id = str(item.get("id", "")).strip()
            provider = str(item.get("provider", "")).strip().lower()
            if not acc_id or acc_id in seen or provider not in PROVIDER_BY_ID:
                continue
            seen.add(acc_id)
            out.append(
                ProviderAccount(
                    id=acc_id,
                    provider=provider,
                    label=str(item.get("label", "")).strip() or PROVIDER_BY_ID[provider]["label"],
                    subtitle=str(item.get("subtitle", "")).strip(),
                    auth_mode=str(item.get("auth_mode", "")).strip() or "oauth",
                    profile_dir=str(item.get("profile_dir", "")).strip(),
                    api_key_env=str(item.get("api_key_env", "")).strip(),
                    api_base=str(item.get("api_base", "")).strip(),
                    is_default=False,
                    created_at=str(item.get("created_at", "")).strip() or utc_now_iso(),
                )
            )
        return out

    def _save_extra_accounts(self, accounts: list[ProviderAccount]) -> None:
        path = self.accounts_file
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "accounts": [a.to_stored_dict() for a in accounts if not a.is_default],
        }
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)

    def _build_default_account(self, pdef: dict[str, Any]) -> ProviderAccount:
        provider = pdef["provider"]
        default_mode = (
            "api_key"
            if pdef["login_kind"] == "api_key"
            else ("local" if pdef["login_kind"] == "local" else ("none" if pdef["login_kind"] == "none" else "oauth"))
        )
        return ProviderAccount(
            id=f"default:{provider}",
            provider=provider,
            label="Principal" if pdef["adapter"] == "cli" else ("Local" if provider == "ollama" else "Principal"),
            subtitle="",
            auth_mode=default_mode,
            profile_dir="",
            api_key_env=pdef["api_key_env"],
            api_base=pdef["api_base"],
            is_default=True,
        )

    def all_accounts(
        self,
        *,
        include_providers: set[str] | None = None,
    ) -> list[ProviderAccount]:
        """Return ordered default + extra accounts grouped cleanly by provider."""
        with self._lock:
            extras = self._load_extra_accounts()
        extras_by_provider: dict[str, list[ProviderAccount]] = {}
        for acc in extras:
            extras_by_provider.setdefault(acc.provider, []).append(acc)

        active_set = include_providers or set()
        result: list[ProviderAccount] = []
        for pdef in PROVIDER_CATALOG:
            prov = pdef["provider"]
            prov_extras = extras_by_provider.get(prov, [])
            show_default = (
                pdef["default_in_rail"]
                or bool(prov_extras)
                or prov in active_set
            )
            if not show_default:
                continue
            result.append(self._build_default_account(pdef))
            result.extend(prov_extras)
        return result

    def get_account(self, account_id: str) -> ProviderAccount | None:
        acc_id = (account_id or "").strip()
        if not acc_id:
            return None
        if acc_id.startswith("default:"):
            prov = acc_id.split(":", 1)[1]
            pdef = PROVIDER_BY_ID.get(prov)
            return self._build_default_account(pdef) if pdef else None
        with self._lock:
            for acc in self._load_extra_accounts():
                if acc.id == acc_id:
                    return acc
        return None

    # -------------------------------------------------------- runtime overlay

    def runtime_overlay(self, account_id: str | None) -> dict[str, Any]:
        """Resolve non-secret env vars, api_base, and api_key_env for running an agent."""
        if not account_id:
            return {"env": {}, "api_base": "", "api_key_env": "", "account_label": ""}
        acc = self.get_account(account_id)
        if acc is None:
            return {"env": {}, "api_base": "", "api_key_env": "", "account_label": ""}
        pdef = PROVIDER_BY_ID[acc.provider]
        env: dict[str, str] = {}
        api_base = acc.api_base or pdef["api_base"]
        api_key_env = acc.api_key_env or pdef["api_key_env"]

        if acc.profile_dir:
            pdir = Path(acc.profile_dir)
            if acc.provider == "codex":
                env["CODEX_HOME"] = str(pdir)
            elif acc.provider == "claude":
                env["CLAUDE_CONFIG_DIR"] = str(pdir)
            elif acc.provider == "opencode":
                env["XDG_CONFIG_HOME"] = str(pdir / "config")
                env["XDG_DATA_HOME"] = str(pdir / "data")

        if acc.provider == "antigravity" and acc.auth_mode == "gemini_api_key":
            env["AGENT_TEAM_AGY_MODEL_PROVIDER"] = "gemini"

        return {
            "account_id": acc.id,
            "account_label": f"{pdef['label']} · {acc.label}",
            "provider": acc.provider,
            "adapter": pdef["adapter"],
            "preset": pdef["preset"],
            "env": env,
            "api_base": api_base,
            "api_key_env": api_key_env,
        }

    # ------------------------------------------------------------ live probes

    def _probe_single(self, acc: ProviderAccount) -> dict[str, Any]:
        pdef = PROVIDER_BY_ID[acc.provider]
        overlay = self.runtime_overlay(acc.id)
        extra_env: dict[str, str] = dict(overlay["env"])
        binary = pdef["binary"]
        bin_path = self._which(binary) if binary else ""
        installed = bool(bin_path) if binary else True

        authenticated = False
        status_label = "Sin sesión"
        detail = ""
        subtitle = acc.subtitle or pdef["subtitle"]
        quota: list[dict[str, str]] = []
        auth_mode = acc.auth_mode
        email = ""

        if acc.provider == "mock":
            authenticated = True
            status_label = "Offline"
            subtitle = "Simulador local sin tokens"
            detail = "No consume tokens reales."
        elif acc.provider == "antigravity":
            if acc.auth_mode == "gemini_api_key" and not acc.is_default:
                env_name = acc.api_key_env or "GEMINI_API_KEY"
                has_key = bool(os.environ.get(env_name, "").strip())
                authenticated = installed and has_key
                status_label = "API Key activa" if authenticated else (f"Falta {env_name}" if installed else "agy no instalado")
                subtitle = acc.subtitle or f"{env_name} · agy --settings"
                detail = (
                    f"Perfil oficial con `agy --settings` usando `{env_name}`."
                    if authenticated
                    else f"Introduce la API Key para `{env_name}` (solo en memoria)."
                )
            else:
                st = self._agy_status_fn()
                installed = bool(st.get("installed", False))
                authenticated = bool(st.get("authenticated", False))
                auth_mode = str(st.get("auth_mode", "none"))
                quota = list(st.get("quota", []))
                email = str(st.get("email") or "").strip()
                detail = str(st.get("detail", ""))
                if not installed:
                    status_label = "No instalado"
                    subtitle = "Instala `agy` CLI"
                elif authenticated:
                    status_label = "API Key" if auth_mode == "gemini_api_key" else "Conectada"
                    if quota:
                        short = []
                        seen_groups: set[str] = set()
                        for q in quota:
                            raw_grp = str(q.get("group", "")).strip()
                            if raw_grp in seen_groups:
                                continue
                            seen_groups.add(raw_grp)
                            grp = (
                                raw_grp.replace(" Models", "")
                                .replace(" models", "")
                                .replace(" and ", "/")
                            )
                            short.append(f"{grp} {q.get('remaining', '')}")
                            if len(short) >= 2:
                                break
                        subtitle = " · ".join(short)
                    else:
                        subtitle = f"Sesión activa · {st.get('models_count', 0)} modelos"
                else:
                    status_label = "Sin sesión"
                    subtitle = "Inicia sesión en Antigravity (agy)"
        elif acc.provider == "claude":
            if not installed:
                status_label = "No instalado"
                subtitle = "Instala `claude` CLI"
                detail = "No se encontró el binario `claude` en PATH."
            else:
                rc, out, err = self._runner([bin_path, "auth", "status"], extra_env or None, 5.0)
                parsed: dict[str, Any] = {}
                try:
                    raw_obj = json.loads(out)
                    if isinstance(raw_obj, dict):
                        parsed = raw_obj
                except json.JSONDecodeError:
                    parsed = {}
                authenticated = bool(parsed.get("loggedIn")) or (
                    rc == 0 and "logged in" in (out + err).lower()
                )
                email = str(parsed.get("email") or parsed.get("accountEmail") or "").strip()
                org = str(parsed.get("orgName") or "").strip()
                method = str(parsed.get("authMethod") or "").strip()
                if authenticated:
                    status_label = "Conectada"
                    subtitle = email or org or acc.subtitle or (f"Sesión ({method})" if method and method != "none" else "Sesión Claude activa")
                    detail = f"Sesión activa en Claude CLI{f' ({email})' if email else ''}."
                else:
                    status_label = "Sin sesión"
                    subtitle = acc.subtitle or "Inicia sesión en Claude Code"
                    detail = "Ejecuta «Iniciar sesión» para abrir `claude auth login`."
        elif acc.provider == "codex":
            if not installed:
                status_label = "No instalado"
                subtitle = "Instala `codex` CLI"
                detail = "No se encontró el binario `codex` en PATH."
            else:
                rc, out, err = self._runner([bin_path, "login", "status"], extra_env or None, 5.0)
                combined = (out + "\n" + err).strip()
                first_line = combined.splitlines()[0].strip() if combined else ""
                authenticated = rc == 0 and "logged in" in combined.lower()
                if authenticated:
                    status_label = "Conectada"
                    subtitle = acc.subtitle or first_line or "Sesión Codex activa"
                    detail = first_line or "Sesión activa en OpenAI Codex CLI."
                else:
                    status_label = "Sin sesión"
                    subtitle = acc.subtitle or "Inicia sesión en Codex"
                    detail = first_line or "Pulsa «Iniciar sesión» para abrir `codex login`."
        elif acc.provider == "opencode":
            if not installed:
                status_label = "No instalado"
                subtitle = "Instala `opencode` CLI"
                detail = "No se encontró el binario `opencode` en PATH."
            else:
                oc_argv = [bin_path, "auth", "list"]
                if extra_env.get("XDG_CONFIG_HOME"):
                    oc_argv.insert(1, "--standalone")
                rc, out, _err = self._runner(oc_argv, extra_env or None, 5.0)
                lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
                authenticated = rc == 0 and len(lines) > 0
                if authenticated:
                    providers_seen: list[str] = []
                    for ln in lines:
                        tok = ln.split()[0]
                        if tok not in providers_seen:
                            providers_seen.append(tok)
                    status_label = "Conectada"
                    subtitle = acc.subtitle or (" · ".join(providers_seen[:3]) + f" ({len(lines)})")
                    detail = f"{len(lines)} credencial(es) activas en OpenCode."
                else:
                    status_label = "Sin sesión"
                    subtitle = acc.subtitle or "Conecta una cuenta en OpenCode"
                    detail = "Pulsa «Iniciar sesión» para abrir `opencode auth login`."
        elif acc.provider == "ollama":
            base_url = overlay["api_base"]
            authenticated = bool(installed or (acc.api_base and acc.api_base != pdef["api_base"]))
            status_label = "Local listo" if authenticated else "No instalado"
            subtitle = acc.subtitle or base_url.replace("http://", "").replace("https://", "")
            detail = "Servidor Ollama configurado." if authenticated else "Instala Ollama o indica una URL remota."
        elif acc.provider == "aider":
            authenticated = installed
            status_label = "Instalado" if installed else "No instalado"
            subtitle = acc.subtitle or "Aider CLI"
            detail = "CLI detectado en PATH." if installed else "No se encontró `aider` en PATH."
        else:
            # HTTP API-key providers (openrouter, openai, anthropic, gemini)
            env_name = overlay["api_key_env"]
            has_key = bool(env_name and os.environ.get(env_name, "").strip())
            authenticated = has_key
            status_label = "API Key lista" if has_key else f"Falta {env_name}"
            subtitle = acc.subtitle or (f"{env_name} configurada" if has_key else f"Configura {env_name}")
            detail = (
                f"Usando variable de entorno `{env_name}`."
                if has_key
                else f"Introduce la API Key (solo para esta sesión) o exporta `{env_name}`."
            )

        return {
            "id": acc.id,
            "provider": acc.provider,
            "provider_label": pdef["label"],
            "adapter": pdef["adapter"],
            "preset": pdef["preset"],
            "icon": pdef["icon"],
            "accent": pdef["accent"],
            "label": acc.label,
            "title": f"{pdef['label']} · {acc.label}",
            "subtitle": subtitle,
            "installed": installed,
            "authenticated": authenticated,
            "needs_attention": not authenticated,
            "status_label": status_label,
            "detail": detail,
            "auth_mode": auth_mode,
            "login_kind": pdef["login_kind"],
            "supports_multi_oauth": pdef["supports_multi_oauth"],
            "is_default": acc.is_default,
            "can_delete": not acc.is_default,
            "profile_dir": acc.profile_dir,
            "api_key_env": overlay["api_key_env"],
            "api_base": overlay["api_base"],
            "quota": quota,
            "email": email,
            "terminal_available": bool(self._terminal_detector()),
        }

    def list_accounts_with_status(
        self,
        *,
        include_providers: set[str] | None = None,
    ) -> dict[str, Any]:
        """Return all rail accounts with live parallel status probes and provider metadata."""
        accounts = self.all_accounts(include_providers=include_providers)
        with ThreadPoolExecutor(max_workers=min(8, max(1, len(accounts)))) as pool:
            probed = list(pool.map(self._probe_single, accounts))

        # Assign OpenBot-style 1, 2, 3 numbers per provider whenever a provider has >1 account
        counts_by_provider: dict[str, int] = {}
        for item in probed:
            counts_by_provider[item["provider"]] = counts_by_provider.get(item["provider"], 0) + 1
        seen_by_provider: dict[str, int] = {}
        for item in probed:
            prov = item["provider"]
            idx = seen_by_provider.get(prov, 0) + 1
            seen_by_provider[prov] = idx
            item["account_number"] = idx
            item["provider_count"] = counts_by_provider[prov]

        return {
            "accounts": probed,
            "providers": [
                {
                    "provider": p["provider"],
                    "adapter": p["adapter"],
                    "preset": p["preset"],
                    "label": p["label"],
                    "subtitle": p["subtitle"],
                    "icon": p["icon"],
                    "accent": p["accent"],
                    "login_kind": p["login_kind"],
                    "supports_multi_oauth": p["supports_multi_oauth"],
                    "api_key_env": p["api_key_env"],
                    "api_base": p["api_base"],
                }
                for p in PROVIDER_CATALOG
                if p["provider"] in FOCUS_UI_PROVIDERS
            ],
        }

    # ------------------------------------------------------------ mutations

    def add_account(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create a new provider account profile (never saving secrets to disk)."""
        provider = str(payload.get("provider", "")).strip().lower()
        if provider not in PROVIDER_BY_ID or provider == "mock":
            raise ValueError(f"Proveedor no soportado: {provider!r}")
        pdef = PROVIDER_BY_ID[provider]

        with self._lock:
            extras = self._load_extra_accounts()
            same_prov_count = 1 + sum(1 for a in extras if a.provider == provider)
            next_num = same_prov_count + 1

            label = str(payload.get("label", "")).strip() or f"Cuenta {next_num}"
            subtitle = str(payload.get("subtitle", "")).strip()
            base_id = f"{provider}-{next_num}"
            existing_ids = {a.id for a in extras}
            acc_id = base_id
            suffix = next_num
            while acc_id in existing_ids:
                suffix += 1
                acc_id = f"{provider}-{suffix}"

            profile_dir = ""
            api_base = str(payload.get("api_base", "")).strip() or pdef["api_base"]
            raw_env = str(payload.get("api_key_env", "")).strip()
            api_key_env = _validate_env_var_name(raw_env) if raw_env else ""
            raw_api_key = str(payload.get("api_key", "")).strip()

            if pdef["adapter"] == "cli" and pdef["supports_multi_oauth"]:
                auth_mode = "oauth"
                pdir = (self.profiles_dir / provider / _slugify_id(acc_id)).resolve()
                pdir.mkdir(parents=True, exist_ok=True)
                if provider == "opencode":
                    (pdir / "config").mkdir(parents=True, exist_ok=True)
                    (pdir / "data").mkdir(parents=True, exist_ok=True)
                profile_dir = str(pdir)
            elif provider == "antigravity":
                auth_mode = "gemini_api_key"
                if not api_key_env:
                    api_key_env = f"GEMINI_API_KEY_{next_num}"
                if raw_api_key:
                    os.environ[api_key_env] = raw_api_key
            elif provider == "ollama":
                auth_mode = "local"
                api_key_env = ""
            else:
                auth_mode = "api_key"
                if not api_key_env:
                    default_env = pdef["api_key_env"] or f"{provider.upper()}_API_KEY"
                    api_key_env = f"{default_env}_{next_num}"
                if raw_api_key:
                    os.environ[api_key_env] = raw_api_key

            new_acc = ProviderAccount(
                id=acc_id,
                provider=provider,
                label=label,
                subtitle=subtitle,
                auth_mode=auth_mode,
                profile_dir=profile_dir,
                api_key_env=api_key_env,
                api_base=api_base,
                is_default=False,
            )
            extras.append(new_acc)
            self._save_extra_accounts(extras)

        return {
            "ok": True,
            "account": self._probe_single(new_acc),
        }

    def delete_account(self, account_id: str) -> dict[str, Any]:
        """Remove a user-added extra account from `accounts.json` (preserves files on disk)."""
        acc_id = (account_id or "").strip()
        if not acc_id or acc_id.startswith("default:"):
            raise ValueError("No se puede eliminar la cuenta principal por defecto de un proveedor.")
        with self._lock:
            extras = self._load_extra_accounts()
            kept = [a for a in extras if a.id != acc_id]
            if len(kept) == len(extras):
                raise KeyError(f"Cuenta desconocida: {acc_id}")
            self._save_extra_accounts(kept)
        return {"ok": True, "deleted_id": acc_id}

    def launch_login(self, account_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Start official sign-in flow or configure in-session API key for an account."""
        payload = body or {}
        acc = self.get_account(account_id)
        if acc is None:
            raise KeyError(f"Cuenta desconocida: {account_id}")
        pdef = PROVIDER_BY_ID[acc.provider]
        mode = str(payload.get("mode", "")).strip().lower()

        # 1. Antigravity default account delegates directly to agy_auth
        if acc.provider == "antigravity" and acc.is_default:
            effective = mode or "oauth"
            if effective == "oauth":
                return self._agy_login_fn(switch_account=bool(payload.get("switch_account", False)))
            if effective == "gemini_api_key":
                res = self._agy_api_key_fn(enabled=True, api_key=str(payload.get("api_key", "")))
                res["account"] = self._probe_single(acc)
                return res
            if effective == "clear_api_key_mode":
                res = self._agy_api_key_fn(enabled=False)
                res["account"] = self._probe_single(acc)
                return res
            raise ValueError(f"Modo de login no soportado para Antigravity: {effective!r}")

        # 2. API Key providers & Antigravity extra Gemini API Key accounts (in-memory only!)
        if pdef["login_kind"] == "api_key" or (acc.provider == "antigravity" and not acc.is_default):
            api_key = str(payload.get("api_key", "")).strip()
            env_name = acc.api_key_env or pdef["api_key_env"]
            if not env_name:
                raise ValueError("Esta cuenta no tiene definida ninguna variable de API Key.")
            if mode == "clear":
                os.environ.pop(env_name, None)
                return {
                    "ok": True,
                    "launched": False,
                    "message": f"API Key limpiada de la sesión ({env_name}).",
                    "account": self._probe_single(acc),
                }
            if not api_key:
                raise ValueError(f"Introduce una API Key para {env_name}.")
            os.environ[env_name] = api_key
            return {
                "ok": True,
                "launched": False,
                "message": f"API Key aplicada en esta sesión para `{env_name}` (no se guarda en disco).",
                "account": self._probe_single(acc),
            }

        # 3. CLI OAuth providers (claude, codex, opencode) with official profile dir isolation
        if pdef["login_kind"] == "cli_oauth":
            binary = pdef["binary"]
            bin_path = self._which(binary)
            if not bin_path:
                raise FileNotFoundError(
                    f"No se encontró `{binary}` en PATH. Instala la CLI primero."
                )
            overlay = self.runtime_overlay(acc.id)
            env_exports = " ".join(
                f"{k}={shlex.quote(v)}" for k, v in sorted(overlay["env"].items())
            )
            switch = bool(payload.get("switch_account", False))
            if acc.provider == "claude":
                cli_cmd = (
                    f"{shlex.quote(bin_path)} auth logout; {shlex.quote(bin_path)} auth login"
                    if switch
                    else f"{shlex.quote(bin_path)} auth login"
                )
            elif acc.provider == "codex":
                cli_cmd = (
                    f"{shlex.quote(bin_path)} logout; {shlex.quote(bin_path)} login"
                    if switch
                    else f"{shlex.quote(bin_path)} login"
                )
            else:  # opencode
                standalone_flag = " --standalone" if overlay["env"].get("XDG_CONFIG_HOME") else ""
                if mode == "switch" or (switch and acc.is_default):
                    cli_cmd = f"{shlex.quote(bin_path)}{standalone_flag} auth switch"
                else:
                    cli_cmd = f"{shlex.quote(bin_path)}{standalone_flag} auth login"

            full_cmd = f"env {env_exports} {cli_cmd}" if env_exports else cli_cmd
            term_info = self._terminal_detector()
            if term_info is None:
                return {
                    "ok": False,
                    "launched": False,
                    "terminal": "",
                    "command": full_cmd,
                    "message": (
                        f"No se detectó terminal gráfico. Ejecuta manualmente:\n{full_cmd}"
                    ),
                }

            term_name, prefix = term_info
            banner = f"agent-team · {pdef['label']} ({acc.label})"
            script = (
                f'printf "\\n  {banner}\\n'
                '  Completa el inicio de sesión oficial y luego pulsa «Comprobar» en la Web UI.\\n\\n"; '
                f"{full_cmd}; "
                'printf "\\n  Listo. Puedes cerrar esta ventana.\\n"; '
                "read -r _unused || true"
            )
            if sys.platform == "darwin" and prefix[:2] == ["open", "-a"]:
                argv = [
                    "osascript",
                    "-e",
                    f'tell application "Terminal" to do script "{full_cmd}"',
                ]
            else:
                argv = [*prefix, "sh", "-c", script]

            self._popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return {
                "ok": True,
                "launched": True,
                "terminal": term_name,
                "command": full_cmd,
                "message": (
                    f"Abierto `{pdef['label']}` ({acc.label}) en {term_name}. "
                    "Completa el acceso y la Web UI actualizará el estado automáticamente."
                ),
            }

        return {
            "ok": True,
            "launched": False,
            "message": f"{pdef['label']} no requiere inicio de sesión interactivo.",
            "account": self._probe_single(acc),
        }
