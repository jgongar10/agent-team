"""Official Antigravity CLI (`agy`) authentication status, quota check, and sign-in helpers."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_SPINNER_CHARS = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

RunnerFn = Callable[[list[str], float], tuple[int, str, str]]


def agy_settings_path() -> Path:
    """Return the official Antigravity CLI settings file (~/.gemini/antigravity-cli/settings.json)."""
    return (Path.home() / ".gemini" / "antigravity-cli" / "settings.json").resolve()


def _clean_cli_text(text: str) -> str:
    cleaned = _ANSI_RE.sub("", text or "")
    return cleaned.replace("\r", "\n")


def parse_agy_usage_output(output: str) -> list[dict[str, str]]:
    """Parse `agy usage` TSV / table output into structured quota entries."""
    entries: list[dict[str, str]] = []
    for raw_line in _clean_cli_text(output).splitlines():
        line = raw_line.strip().lstrip(_SPINNER_CHARS).strip()
        if not line or line.lower().startswith(("fetching", "quota:")):
            continue
        if "\t" in line:
            parts = [p.strip() for p in line.split("\t") if p.strip()]
            if len(parts) >= 3:
                entries.append(
                    {
                        "group": parts[0],
                        "window": parts[1],
                        "remaining": parts[2],
                        "resets_at": parts[3] if len(parts) >= 4 else "",
                    }
                )
                continue
        # Fallback for space-aligned terminal output
        match = re.match(
            r"^(.+?)\s{2,}(.+?)\s{2,}(\d+%)\s*(.*)$",
            line,
        )
        if match:
            entries.append(
                {
                    "group": match.group(1).strip(),
                    "window": match.group(2).strip(),
                    "remaining": match.group(3).strip(),
                    "resets_at": match.group(4).strip(),
                }
            )
    return entries


def _default_runner(argv: list[str], timeout: float = 8.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            argv,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError:
        return 127, "", f"Binary not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return -1, "", f"Timed out after {timeout}s"
    except OSError as exc:
        return 1, "", str(exc)


def _read_agy_settings(settings_path: Path | None = None) -> dict[str, Any]:
    path = settings_path or agy_settings_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def read_agy_account_email(
    home_dir: Path | None = None,
    *,
    oauth_token_path: Path | None = None,
    cache_path: Path | None = None,
) -> str:
    """Return the signed-in `agy` account email without ever exposing OAuth secrets.

    Only the non-secret ``id_token_email`` field from the OAuth token file is read.
    When that file is missing or unreadable, the CLI project-id cache is used as a
    fallback because its keys are account emails.
    """
    base_home = Path(home_dir) if home_dir is not None else Path.home()
    token_file = oauth_token_path or (
        base_home / ".gemini" / "antigravity-acp" / "antigravity-oauth-token"
    )
    cache_file = cache_path or (
        base_home
        / ".gemini"
        / "antigravity-cli"
        / "cache"
        / "default_cloud_project_ids.json"
    )

    def _load_json_dict(path: Path) -> dict[str, Any]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    token_data = _load_json_dict(token_file)
    token_email = token_data.get("id_token_email")
    if isinstance(token_email, str):
        cleaned = token_email.strip()
        if cleaned and "@" in cleaned:
            return cleaned

    cache_data = _load_json_dict(cache_file)
    email_keys = [str(key).strip() for key in cache_data if "@" in str(key)]
    if len(email_keys) == 1:
        return email_keys[0]
    if len(cache_data) == 1 and email_keys:
        return email_keys[0]
    return ""


def detect_host_terminal() -> tuple[str, list[str]] | None:
    """Detect a native desktop terminal emulator for launching interactive `agy` login."""
    if sys.platform == "darwin":
        if shutil.which("open"):
            return ("Terminal.app", ["open", "-a", "Terminal"])
        return None

    if sys.platform.startswith("linux"):
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return None
        candidates: list[tuple[str, list[str]]] = [
            ("xdg-terminal-exec", ["xdg-terminal-exec"]),
            ("ghostty", ["ghostty", "-e"]),
            ("kitty", ["kitty"]),
            ("alacritty", ["alacritty", "-e"]),
            ("foot", ["foot"]),
            ("wezterm", ["wezterm", "start", "--"]),
            ("gnome-terminal", ["gnome-terminal", "--"]),
            ("konsole", ["konsole", "-e"]),
            ("xfce4-terminal", ["xfce4-terminal", "-x"]),
            ("xterm", ["xterm", "-e"]),
        ]
        for name, prefix in candidates:
            if shutil.which(prefix[0]):
                return (name, prefix)
        return None

    return None


def get_agy_status(
    *,
    settings_path: Path | None = None,
    runner: RunnerFn | None = None,
    binary_path: str | None = None,
    terminal_detector: Callable[[], tuple[str, list[str]] | None] | None = None,
) -> dict[str, Any]:
    """Return official `agy` installation, auth mode, live quota, and available model count."""
    run = runner or _default_runner
    agy_bin = binary_path if binary_path is not None else shutil.which("agy")
    term_info = (terminal_detector or detect_host_terminal)()
    settings = _read_agy_settings(settings_path)
    model_provider = str(settings.get("modelProvider", "")).strip().lower()
    gemini_key_set = bool(os.environ.get("GEMINI_API_KEY", "").strip())
    adc_enabled = os.environ.get("AGY_ADC_AUTH", "").strip().lower() in ("1", "true", "yes")

    base: dict[str, Any] = {
        "installed": bool(agy_bin),
        "binary": agy_bin or "",
        "authenticated": False,
        "auth_mode": "none",
        "model_provider": model_provider,
        "gemini_api_key_set": gemini_key_set,
        "adc_enabled": adc_enabled,
        "email": "",
        "quota": [],
        "models_count": 0,
        "terminal_available": bool(term_info),
        "terminal": term_info[0] if term_info else "",
        "detail": "",
    }

    if not agy_bin:
        base["detail"] = "El binario `agy` no está instalado en PATH."
        return base

    # Official Gemini API key mode
    if model_provider == "gemini":
        base["auth_mode"] = "gemini_api_key"
        base["authenticated"] = gemini_key_set
        base["email"] = read_agy_account_email() if gemini_key_set else ""
        base["detail"] = (
            "Modo oficial Gemini API Key activo (`GEMINI_API_KEY` detectada)."
            if gemini_key_set
            else "Modo Gemini API Key configurado, pero falta `GEMINI_API_KEY` en el entorno."
        )
        return base

    # Probe live session via official read-only `agy usage` and `agy models` in parallel
    from agent_team.model_discovery import parse_agy_models_output

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_usage = pool.submit(run, [agy_bin, "usage"], 8.0)
        fut_models = pool.submit(run, [agy_bin, "models"], 8.0)
        rc_usage, out_usage, err_usage = fut_usage.result()
        rc_models, out_models, err_models = fut_models.result()

    quota = parse_agy_usage_output(out_usage) if rc_usage == 0 else []
    models = parse_agy_models_output(out_models) if rc_models == 0 else []

    base["quota"] = quota
    base["models_count"] = len(models)

    if rc_usage == 0 or models:
        base["authenticated"] = True
        base["auth_mode"] = "adc" if adc_enabled else "oauth"
        base["email"] = read_agy_account_email()
        if quota:
            base["detail"] = (
                f"Sesión activa en Antigravity ({len(models)} modelos disponibles)."
                if models
                else "Sesión activa en Antigravity."
            )
        else:
            base["detail"] = f"Sesión activa en Antigravity ({len(models)} modelos)."
        return base

    err_hint = _clean_cli_text(err_usage or err_models or out_usage).strip()
    err_first = err_hint.splitlines()[0][:180] if err_hint else ""
    base["authenticated"] = False
    base["auth_mode"] = "none"
    base["detail"] = (
        f"Sin sesión activa en `agy` ({err_first}). Pulsa «Iniciar sesión en agy»."
        if err_first
        else "Sin sesión activa en `agy`. Pulsa «Iniciar sesión en agy» para autenticarte."
    )
    return base


def launch_agy_login(
    *,
    switch_account: bool = False,
    binary_path: str | None = None,
    terminal_detector: Callable[[], tuple[str, list[str]] | None] | None = None,
    popen_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Launch official interactive `agy` CLI in a host terminal to complete Google OAuth sign-in."""
    agy_bin = binary_path if binary_path is not None else shutil.which("agy")
    if not agy_bin:
        raise FileNotFoundError("No se encontró `agy` en PATH. Instala Antigravity CLI primero.")

    term_info = (terminal_detector or detect_host_terminal)()
    if term_info is None:
        return {
            "ok": False,
            "launched": False,
            "terminal": "",
            "command": "agy",
            "message": (
                "No se detectó un terminal gráfico en este entorno. "
                "Abre una terminal y ejecuta `agy` para completar el inicio de sesión oficial."
            ),
        }

    term_name, prefix = term_info
    if switch_account:
        script = (
            'printf "\\n  agent-team · Cambio de cuenta en agy\\n'
            '  1) Escribe /logout dentro de agy para cerrar la sesión actual.\\n'
            '  2) Vuelve a iniciar sesión con Google OAuth en el navegador.\\n'
            '  3) Luego pulsa «Comprobar» en la Web UI.\\n\\n"; '
            f'exec "{agy_bin}"'
        )
    else:
        script = (
            'printf "\\n  agent-team · Inicio de sesión en agy\\n'
            '  Completa el acceso con Google OAuth en la ventana del navegador\\n'
            '  y después pulsa «Comprobar» en la Web UI.\\n\\n"; '
            f'exec "{agy_bin}"'
        )

    if sys.platform == "darwin" and prefix[:2] == ["open", "-a"]:
        argv = [
            "osascript",
            "-e",
            f'tell application "Terminal" to do script "{agy_bin}"',
        ]
    else:
        argv = [*prefix, "sh", "-c", script]

    launcher = popen_fn or subprocess.Popen
    launcher(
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
        "command": "agy",
        "switch_account": switch_account,
        "message": (
            f"Abierto `agy` en {term_name}. "
            + (
                "Escribe `/logout` dentro de `agy` para cambiar de cuenta y vuelve a iniciar sesión."
                if switch_account
                else "Sigue el acceso con Google OAuth en tu navegador y pulsa «Comprobar»."
            )
        ),
    }


def configure_agy_gemini_api_key(
    *,
    enabled: bool,
    api_key: str | None = None,
    settings_path: Path | None = None,
) -> dict[str, Any]:
    """Enable or disable official `agy` Gemini API key mode (`modelProvider: 'gemini'`).

    Note: The API key itself is ONLY set in the running process environment (never written
    to `settings.json` or any repository file).
    """
    path = settings_path or agy_settings_path()
    settings = _read_agy_settings(path)

    if enabled:
        cleaned_key = (api_key or "").strip()
        if cleaned_key:
            os.environ["GEMINI_API_KEY"] = cleaned_key
        if not os.environ.get("GEMINI_API_KEY", "").strip():
            raise ValueError(
                "Indica una GEMINI_API_KEY (o expórtala en tu entorno) para activar el modo API Key."
            )
        settings["modelProvider"] = "gemini"
    else:
        settings.pop("modelProvider", None)

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)

    return {
        "ok": True,
        "settings_path": str(path),
        "model_provider": str(settings.get("modelProvider", "")),
        "gemini_api_key_set": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
    }
