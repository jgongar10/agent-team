"""Zero-dependency local Web UI server (`agent-team ui`) with REST + SSE streaming."""

from __future__ import annotations

import http.server
import json
import os
import queue
import re
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from importlib import resources
from pathlib import Path
from typing import Any, Callable, Iterable

from agent_team import agy_auth, git_ops
from agent_team.accounts import AccountStore
from agent_team.attachments import (
    ALLOWED_IMAGE_MIMES,
    MAX_ATTACHMENT_BYTES,
    MAX_ATTACHMENTS_PER_MESSAGE,
    AttachmentTooLargeError,
    parse_base64_upload,
    parse_multipart_upload,
    resolve_attachment_path,
    sanitize_filename,
    save_attachment,
)
from agent_team.chat_hub import ChatHub
from agent_team.config import (
    HTTP_PRESETS,
    MAX_DISPLAY_NAME_LENGTH,
    NoTeamConfig,
    build_mock_config,
    find_config_path,
    global_config_path,
    load_config,
    normalize_display_name,
)
from agent_team.model_discovery import ModelOption, discover_models, group_models_for_picker
from agent_team.models import utc_now_iso
from agent_team.opencode_relay import OpenCodeRelayClient
from agent_team.state import validate_run_id
from agent_team.usage_monitor import UsageMonitor

RECENT_PROJECTS_LIMIT = 12
SIBLING_PROJECTS_LIMIT = 50
BROWSE_MAX_ENTRIES = 500
MAX_JSON_BODY_BYTES = 2_000_000
MAX_ATTACHMENT_JSON_BODY_BYTES = 16 * 1024 * 1024
MAX_ATTACHMENT_MULTIPART_BODY_BYTES = MAX_ATTACHMENT_BYTES * 2 + 2_000_000

LOCAL_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "::1"})
CLIENT_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)
FORBIDDEN_JSON_CONTENT_TYPES = frozenset(
    {
        "text/plain",
        "application/x-www-form-urlencoded",
        "multipart/form-data",
    }
)

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "media-src 'self' blob: data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'"
)

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
}


class _HttpStatusError(Exception):
    """Internal HTTP error carrying an explicit status code."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _extract_host_name(raw_host: str) -> str:
    value = (raw_host or "").strip().lower()
    if not value:
        return ""
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            return ""
        return value[1:end]
    if ":" in value:
        host_part, port_part = value.rsplit(":", 1)
        if port_part.isdigit():
            return host_part
    return value


def _is_within_root(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False

STATIC_MIME: dict[str, str] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/ui_helpers.js": ("ui_helpers.js", "application/javascript; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


def _read_web_asset(filename: str) -> bytes:
    return resources.files("agent_team").joinpath("assets", "web", filename).read_bytes()


def _optional_bool(value: Any, *, field: str) -> bool | None:
    """Parse an optional boolean JSON field, rejecting ambiguous values."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "si", "sí"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"El campo '{field}' debe ser booleano.")


def _header_safe_filename(name: str) -> str:
    """Return an ASCII-only, header-safe filename for Content-Disposition."""
    safe = sanitize_filename(name or "attachment")
    safe = safe.encode("ascii", "replace").decode("ascii")
    return safe.replace('"', "_").replace("\\", "_").replace("\r", "_").replace("\n", "_") or "attachment"


def recent_projects_path() -> Path:
    """Return the user-wide recent projects file (~/.config/agent-team/recent-projects.json)."""
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".config")
    return (base / "agent-team" / "recent-projects.json").resolve()


def _is_git_repo(path: Path) -> bool:
    try:
        return (path / ".git").exists()
    except OSError:
        return False


_GITHUB_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_GITHUB_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]+$")


def _validate_github_segment(value: str, *, label: str) -> str:
    if (
        not value
        or value in (".", "..")
        or ".." in value
        or value.startswith("-")
        or not _GITHUB_SEGMENT_RE.fullmatch(value)
    ):
        raise ValueError(f"Nombre de {label} de GitHub inválido: {value!r}")
    return value


def _parse_github_repo_spec(raw: str) -> tuple[str, str, str]:
    """Strictly parse a GitHub repo spec into (owner, repo, clone_url).

    Accepts only:
    - ``owner/repo``
    - ``https://github.com/owner/repo[.git]``
    - ``git@github.com:owner/repo[.git]``
    """
    if not isinstance(raw, str):
        raise ValueError("El campo 'repo' debe ser una cadena de texto.")
    if any(ch in ("\r", "\n", "\t") for ch in raw):
        raise ValueError("La especificación del repositorio contiene caracteres de espacio no permitidos.")
    spec = raw.strip()
    if not spec:
        raise ValueError("Indica un repositorio de GitHub (ej. owner/repo o URL de GitHub).")
    if any(ch.isspace() for ch in spec):
        raise ValueError("La especificación del repositorio no puede contener espacios.")
    if "?" in spec or "#" in spec:
        raise ValueError("La URL del repositorio no puede contener parámetros de consulta ni fragmentos.")

    use_ssh = False
    if spec.startswith("https://"):
        prefix = "https://github.com/"
        if not spec.startswith(prefix):
            raise ValueError("Solo se permiten repositorios alojados en github.com.")
        parts = spec[len(prefix) :].split("/")
        if len(parts) != 2:
            raise ValueError("URL de GitHub inválida. Usa https://github.com/owner/repo[.git].")
        owner_raw, repo_raw = parts
    elif spec.startswith("git@"):
        prefix = "git@github.com:"
        if not spec.startswith(prefix):
            raise ValueError("Solo se permiten repositorios SSH alojados en github.com.")
        parts = spec[len(prefix) :].split("/")
        if len(parts) != 2:
            raise ValueError("URL SSH de GitHub inválida. Usa git@github.com:owner/repo[.git].")
        owner_raw, repo_raw = parts
        use_ssh = True
    else:
        if "://" in spec or ":" in spec or "@" in spec:
            raise ValueError(
                "Formato de repositorio no soportado. Usa owner/repo, "
                "https://github.com/owner/repo[.git] o git@github.com:owner/repo[.git]."
            )
        parts = spec.split("/")
        if len(parts) != 2:
            raise ValueError("Usa el formato owner/repo o una URL válida de github.com.")
        owner_raw, repo_raw = parts

    if repo_raw.endswith(".git"):
        repo_raw = repo_raw[:-4]

    owner = _validate_github_segment(owner_raw, label="propietario")
    repo = _validate_github_segment(repo_raw, label="repositorio")
    clone_url = (
        f"git@github.com:{owner}/{repo}.git"
        if use_ssh
        else f"https://github.com/{owner}/{repo}.git"
    )
    return owner, repo, clone_url


def _validate_github_branch(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("El campo 'branch' debe ser una cadena de texto.")
    if any(ch in ("\r", "\n", "\t") for ch in raw):
        raise ValueError("Nombre de rama inválido.")
    branch = raw.strip()
    if not branch:
        return None
    if (
        branch.startswith("-")
        or branch.startswith("/")
        or branch.endswith("/")
        or ".." in branch
        or "//" in branch
        or not _GITHUB_BRANCH_RE.fullmatch(branch)
    ):
        raise ValueError(f"Nombre de rama inválido: {branch!r}")
    return branch


def _has_team_config(path: Path) -> bool:
    try:
        return (path / "team.toml").is_file() or (path / ".agent-team" / "team.toml").is_file()
    except OSError:
        return False


def _describe_project(path: Path) -> dict[str, Any]:
    """Summarize a directory for the project picker (git / team.toml badges)."""
    return {
        "path": str(path),
        "name": path.name or str(path),
        "is_git": _is_git_repo(path),
        "has_team_config": _has_team_config(path),
        "exists": True,
    }


_RUN_ACTIONS = ("diff", "merge", "pr", "cleanup", "cancel", "resume")


def _parse_run_action(path: str) -> tuple[str, str] | None:
    """Split `/api/runs/<run_id>/<action>` into `(run_id, action)` when it matches."""
    if not path.startswith("/api/runs/"):
        return None
    for action in _RUN_ACTIONS:
        suffix = f"/{action}"
        if path.endswith(suffix):
            run_id = urllib.parse.unquote(path[len("/api/runs/") : -len(suffix)]).strip()
            if run_id:
                return validate_run_id(run_id), action
    return None


def _query_param(query: str, name: str, default: str = "") -> str:
    """Return the first value for a query-string parameter, or ``default``."""
    return urllib.parse.parse_qs(query).get(name, [default])[0]


def _query_flag(query: str, name: str) -> bool:
    """Return True when a query-string parameter uses a truthy textual value."""
    return _query_param(query, name, "0") in ("1", "true", "yes")


class AgentTeamHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Multi-threaded HTTP server supporting concurrent SSE streams and API calls."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        hub: ChatHub,
        *,
        recent_projects_file: Path | str | None = None,
        hub_factory: Callable[[Path], ChatHub] | None = None,
        discover_models_fn: Callable[..., tuple[list[ModelOption], str]] | None = None,
        agy_status_fn: Callable[[], dict[str, Any]] | None = None,
        agy_login_fn: Callable[..., dict[str, Any]] | None = None,
        agy_api_key_fn: Callable[..., dict[str, Any]] | None = None,
        account_store: AccountStore | None = None,
        allowed_roots: Iterable[Path | str] | None = None,
        relay_status_fn: Callable[[], dict[str, Any]] | None = None,
        usage_monitor: UsageMonitor | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.hub = hub
        self._hubs: dict[Path, ChatHub] = {hub.repo_root: hub}
        self._bound_host = str(server_address[0] or "127.0.0.1").strip().lower()
        self._allowed_hosts = set(LOCAL_HOSTNAMES)
        if self._bound_host and self._bound_host not in ("0.0.0.0", "::"):
            self._allowed_hosts.add(self._bound_host)

        if allowed_roots is not None:
            roots = [Path(r).expanduser().resolve() for r in allowed_roots]
        else:
            initial = hub.repo_root.resolve()
            candidates = [initial, initial.parent, Path.home().resolve()]
            roots = []
            for cand in candidates:
                if cand not in roots:
                    roots.append(cand)
        self.allowed_roots: tuple[Path, ...] = tuple(roots)

        self.recent_projects_file = (
            Path(recent_projects_file).expanduser()
            if recent_projects_file is not None
            else recent_projects_path()
        )
        self._hub_factory = hub_factory
        self._discover_models_fn = discover_models_fn or discover_models
        self._agy_status_fn = agy_status_fn or agy_auth.get_agy_status
        self._agy_login_fn = agy_login_fn or agy_auth.launch_agy_login
        self._agy_api_key_fn = agy_api_key_fn or agy_auth.configure_agy_gemini_api_key
        self._relay_status_fn = relay_status_fn
        if account_store is not None:
            self.account_store = account_store
        elif any(fn is not None for fn in (agy_status_fn, agy_login_fn, agy_api_key_fn)):
            self.account_store = AccountStore(
                accounts_file=hub.account_store.accounts_file,
                profiles_dir=hub.account_store.profiles_dir,
                agy_status_fn=self._agy_status_fn,
                agy_login_fn=self._agy_login_fn,
                agy_api_key_fn=self._agy_api_key_fn,
            )
        else:
            self.account_store = hub.account_store
        hub.account_store = self.account_store
        self._models_cache: dict[tuple[str, str, str, str], tuple[float, dict[str, Any]]] = {}
        self._agy_status_cache: tuple[float, dict[str, Any]] | None = None
        self._accounts_cache: tuple[float, dict[str, Any]] | None = None
        self._relay_status_cache: tuple[float, dict[str, Any]] | None = None

        self._sse_lock = threading.Lock()
        self._sse_clients = 0
        self.usage_monitor = usage_monitor or UsageMonitor(
            hub.bus,
            self.get_accounts_payload,
            relay_probe=self.get_relay_status_payload,
            has_clients_fn=self.has_sse_clients,
        )
        if getattr(self.usage_monitor, "has_clients_fn", None) is None:
            self.usage_monitor.has_clients_fn = self.has_sse_clients

        super().__init__(server_address, _RequestHandler)
        try:
            self.usage_monitor.start()
        except Exception:
            # The UI stays usable even if the optional live usage monitor cannot start.
            pass

    def server_close(self) -> None:
        """Stop background usage polling before releasing the listening socket."""
        stop = getattr(self.usage_monitor, "stop", None)
        try:
            if callable(stop):
                stop()
        finally:
            super().server_close()

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Ignore clients that vanished mid-response; report every other failure."""
        if isinstance(sys.exc_info()[1], CLIENT_DISCONNECT_ERRORS):
            return
        super().handle_error(request, client_address)

    def _is_path_allowed(self, resolved: Path) -> bool:
        return any(_is_within_root(resolved, root) for root in self.allowed_roots)

    def _sse_client_connected(self) -> None:
        with self._sse_lock:
            self._sse_clients += 1

    def _sse_client_disconnected(self) -> None:
        with self._sse_lock:
            if self._sse_clients > 0:
                self._sse_clients -= 1

    def has_sse_clients(self) -> bool:
        """Return True while at least one live `/api/events` stream is attached."""
        with self._sse_lock:
            return self._sse_clients > 0

    def _trigger_usage_refresh(self, reason: str) -> None:
        monitor = self.usage_monitor
        if monitor is None:
            return
        try:
            monitor.trigger_refresh(reason)
        except Exception:
            pass

    @staticmethod
    def _current_usage_snapshot(monitor: UsageMonitor) -> dict[str, Any]:
        """Build a snapshot from already-cached data without touching CLI probes."""
        builder = getattr(monitor, "_build_current_snapshot", None)
        if callable(builder):
            try:
                snapshot = builder()
                if isinstance(snapshot, dict):
                    snapshot.setdefault("ts", time.time())
                    snapshot.setdefault("accounts", [])
                    return snapshot
            except Exception:
                pass
        return {"ts": time.time(), "accounts": []}

    def get_usage_payload(self, *, refresh: bool = False) -> dict[str, Any]:
        """Return normalized usage, never blocking `/api/state` on slow provider probes."""
        monitor = self.usage_monitor
        if monitor is None:
            return {"ts": time.time(), "accounts": []}
        if refresh:
            try:
                return monitor.get_snapshot(refresh=True)
            except Exception:
                return {"ts": time.time(), "accounts": []}
        if isinstance(monitor, UsageMonitor) and monitor._accounts_cache is None:
            # The first paint must be instant: return telemetry we already have and let
            # the slow account/relay probes land through the `usage_update` SSE event.
            self._trigger_usage_refresh("state_empty")
            return self._current_usage_snapshot(monitor)
        try:
            return monitor.get_snapshot(refresh=False)
        except Exception:
            return self._current_usage_snapshot(monitor)

    def _rebind_usage_monitor(self, bus: Any) -> None:
        """Follow the active hub's event bus when the user switches projects."""
        monitor = self.usage_monitor
        if monitor is None or getattr(monitor, "event_bus", None) is bus:
            return
        was_running = getattr(monitor, "_listener_thread", None) is not None
        try:
            monitor.stop()
            monitor.event_bus = bus
            if was_running:
                monitor.start()
        except Exception:
            pass

    def get_relay_status_payload(self, *, refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not refresh and self._relay_status_cache and (now - self._relay_status_cache[0]) < 8.0:
            return self._relay_status_cache[1]
        if self._relay_status_fn is not None:
            payload = self._relay_status_fn()
        else:
            relay = OpenCodeRelayClient.from_config_dict(self.hub.config.opencode_relay)
            payload = relay.live_status(timeout=1.5)
        self._relay_status_cache = (now, payload)
        return payload

    def _active_hub_providers(self) -> set[str]:
        active: set[str] = set()
        if self.hub.dry_run:
            active.add("mock")
        for spec in self.hub.config.agents.values():
            if spec.adapter == "mock":
                active.add("mock")
            elif spec.preset:
                active.add(spec.preset)
        return active

    def get_accounts_payload(self, *, refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not refresh and self._accounts_cache and (now - self._accounts_cache[0]) < 20.0:
            return self._accounts_cache[1]
        payload = self.account_store.list_accounts_with_status(
            include_providers=self._active_hub_providers()
        )
        self._accounts_cache = (now, payload)
        if refresh:
            self._agy_status_cache = None
        return payload

    def handle_add_account(self, body: dict[str, Any]) -> dict[str, Any]:
        res = self.account_store.add_account(body)
        self._accounts_cache = None
        self._models_cache.clear()
        res["accounts_view"] = self.get_accounts_payload(refresh=True)
        self._trigger_usage_refresh("accounts_mutated")
        return res

    def handle_delete_account(self, account_id: str) -> dict[str, Any]:
        res = self.account_store.delete_account(account_id)
        self._accounts_cache = None
        self._models_cache.clear()
        res["accounts_view"] = self.get_accounts_payload(refresh=True)
        self._trigger_usage_refresh("accounts_mutated")
        return res

    def handle_account_login(self, account_id: str, body: dict[str, Any]) -> dict[str, Any]:
        res = self.account_store.launch_login(account_id, body)
        self._accounts_cache = None
        self._agy_status_cache = None
        self._models_cache.clear()
        if not res.get("launched"):
            res["accounts_view"] = self.get_accounts_payload(refresh=True)
        self._trigger_usage_refresh("accounts_mutated")
        return res

    def discover_models_payload(
        self,
        adapter: str,
        preset: str,
        *,
        account_id: str = "",
        refresh: bool = False,
    ) -> dict[str, Any]:
        acc_id = (account_id or "").strip()
        overlay = self.account_store.runtime_overlay(acc_id) if acc_id else {}
        adapter_norm = (adapter or str(overlay.get("adapter") or "cli")).strip().lower()
        preset_norm = (preset or str(overlay.get("preset") or "")).strip().lower()
        cache_key = (adapter_norm, preset_norm, acc_id, str(self.hub.repo_root))
        now = time.monotonic()
        if not refresh:
            cached = self._models_cache.get(cache_key)
            if cached and (now - cached[0]) < 60.0:
                return cached[1]

        api_base = str(overlay.get("api_base") or "") or None
        api_key_env = str(overlay.get("api_key_env") or "") or None
        api_style = "openai"
        extra_env = dict(overlay.get("env", {})) if isinstance(overlay.get("env"), dict) else None
        if adapter_norm == "http" and preset_norm in HTTP_PRESETS:
            pdef = HTTP_PRESETS[preset_norm]
            api_base = api_base or str(pdef["api_base"])
            if not api_key_env and pdef["api_key_env"]:
                api_key_env = str(pdef["api_key_env"])
            api_style = str(pdef["api_style"])

        options, source = self._discover_models_fn(
            adapter_norm,
            preset_norm or None,
            api_base=api_base,
            api_key_env=api_key_env,
            api_style=api_style,
            extra_env=extra_env,
            **({"directory": self.hub.repo_root} if preset_norm in ("opencode", "antigravity", "gemini") else {}),
        )
        payload = {
            "adapter": adapter_norm,
            "preset": preset_norm,
            "account_id": acc_id,
            "source": source,
            "models": [{"id": m.id, "label": m.label} for m in options],
            "grouped_models": group_models_for_picker(options, preset=preset_norm),
        }
        self._models_cache[cache_key] = (now, payload)
        return payload

    def validate_discovered_effort(self, selection: dict[str, Any]) -> None:
        """Reject a stale Web picker choice when the provider catalog is known."""
        effort = str(selection.get("reasoning_effort") or "").strip()
        model = str(selection.get("model") or "").strip()
        if not effort or not model:
            return
        preset = str(selection.get("preset") or "").strip().lower()
        adapter = str(selection.get("adapter") or "").strip().lower()
        account_id = str(selection.get("account_id") or "").strip()
        if preset not in ("opencode", "antigravity", "gemini"):
            return
        snapshot = self._models_cache.get((adapter, preset, account_id, str(self.hub.repo_root)))
        if not snapshot or not snapshot[1].get("models"):
            # Config files and CLI users can explicitly configure a provider
            # while the catalog is unavailable. The UI only offers Auto then.
            return
        groups = snapshot[1].get("grouped_models", [])
        for group in groups:
            variants = group.get("variants") or {}
            if model not in (group.get("key"), group.get("default_id"), *variants.values()):
                continue
            if effort in group.get("efforts", []) and (
                preset != "antigravity" or variants.get(effort) == model
            ):
                return
            raise ValueError(f"El modelo {model!r} no admite el esfuerzo {effort!r}. Elige Auto o un nivel que ofrezca el proveedor.")
        raise ValueError("Ese modelo no aparece en el catálogo actual de la cuenta. Actualiza la lista de modelos.")

    def get_agy_status_payload(self, *, refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not refresh and self._agy_status_cache and (now - self._agy_status_cache[0]) < 15.0:
            return self._agy_status_cache[1]
        payload = self._agy_status_fn()
        self._agy_status_cache = (now, payload)
        if refresh:
            self._accounts_cache = None
            for k in list(self._models_cache):
                if k[0] == "cli" and k[1] == "antigravity":
                    self._models_cache.pop(k, None)
        return payload

    def handle_agy_login(self, body: dict[str, Any]) -> dict[str, Any]:
        mode = str(body.get("mode", "oauth")).strip().lower()
        self._agy_status_cache = None
        self._accounts_cache = None
        for k in list(self._models_cache):
            if k[0] == "cli" and k[1] == "antigravity":
                self._models_cache.pop(k, None)
        if mode == "oauth":
            res = self._agy_login_fn(switch_account=bool(body.get("switch_account", False)))
            self._trigger_usage_refresh("accounts_mutated")
            return res
        if mode == "gemini_api_key":
            res = self._agy_api_key_fn(
                enabled=True,
                api_key=str(body.get("api_key", "")),
            )
            res["status"] = self.get_agy_status_payload(refresh=True)
            self._trigger_usage_refresh("accounts_mutated")
            return res
        if mode == "clear_api_key_mode":
            res = self._agy_api_key_fn(enabled=False)
            res["status"] = self.get_agy_status_payload(refresh=True)
            self._trigger_usage_refresh("accounts_mutated")
            return res
        raise ValueError(f"Modo de inicio de sesión agy no soportado: {mode!r}")

    # ------------------------------------------------------------------ projects

    def _sync_global_config_across_hubs(self, source_hub: ChatHub) -> None:
        """Keep all cached project hubs aligned with the shared global team model configuration."""
        with self._lock:
            for other in self._hubs.values():
                if other is source_hub:
                    continue
                other.sync_shared_team_config(source_hub.config, config_path=source_hub.config_path)

    def _make_hub(self, repo_root: Path) -> ChatHub:
        """Build (and cache) a ChatHub for another repository, keeping chats and runs alive."""
        if self._hub_factory is not None:
            return self._hub_factory(repo_root)
        template = self.hub
        cfg_path: Path | None = None
        config_required = False
        dry_run = template.dry_run and not template.config_required
        if dry_run:
            config = build_mock_config(preset=template.config.preset)
        elif template.config_path == global_config_path():
            cfg_path = template.config_path
            config = load_config(cfg_path) if cfg_path.is_file() else template.config
        else:
            try:
                cfg_path = find_config_path(repo_root)
            except NoTeamConfig:
                # The clone is valid even without a team. Don't copy providers,
                # credentials, or project-specific commands from another repo.
                config = build_mock_config(preset=template.config.preset)
                config_required = True
            else:
                config = load_config(cfg_path)
        hub = ChatHub(
            repo_root=repo_root,
            config=config,
            dry_run=dry_run,
            config_path=cfg_path,
            account_store=self.account_store,
            config_required=config_required,
        )
        if template.config_path == global_config_path():
            hub.sync_shared_team_config(template.config, config_path=template.config_path)
        return hub

    def list_projects(self) -> dict[str, Any]:
        """Return the active project, recent projects, and sibling git repos."""
        active_root = self.hub.repo_root
        recent: list[dict[str, Any]] = []
        for entry in self._load_recent():
            candidate = Path(entry["path"])
            if not candidate.is_dir():
                continue
            described = _describe_project(candidate)
            described["last_used"] = entry.get("last_used", "")
            recent.append(described)

        siblings: list[dict[str, Any]] = []
        try:
            children = sorted(active_root.parent.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            children = []
        for child in children:
            if len(siblings) >= SIBLING_PROJECTS_LIMIT:
                break
            if child.name.startswith("."):
                continue
            try:
                if not child.is_dir():
                    continue
                resolved = child.resolve()
            except OSError:
                continue
            if resolved == active_root or not _is_git_repo(resolved):
                continue
            siblings.append(_describe_project(resolved))

        return {
            "active": _describe_project(active_root),
            "recent": recent,
            "siblings": siblings,
        }

    def browse_projects(self, raw_path: str | None = None) -> dict[str, Any]:
        """Read-only directory explorer highlighting git repos and team.toml folders."""
        target = (raw_path or "").strip() or str(self.hub.repo_root)
        path = Path(target).expanduser()
        if not path.exists():
            raise FileNotFoundError(f"La ruta no existe: {path}")
        if not path.is_dir():
            raise ValueError(f"La ruta no es una carpeta: {path}")

        resolved = path.resolve()
        if not self._is_path_allowed(resolved):
            raise PermissionError(f"Ruta fuera de las carpetas permitidas: {resolved}")
        try:
            children = sorted(resolved.iterdir(), key=lambda p: p.name.lower())
        except OSError as exc:
            raise ValueError(f"No se pudo leer la carpeta {resolved}: {exc}") from exc

        entries: list[dict[str, Any]] = []
        truncated = False
        for child in children:
            if child.name.startswith("."):
                continue
            try:
                if not child.is_dir():
                    continue
                child_path = child.resolve()
            except OSError:
                continue
            if not self._is_path_allowed(child_path):
                continue
            if len(entries) >= BROWSE_MAX_ENTRIES:
                truncated = True
                break
            entries.append(_describe_project(child_path))

        payload = _describe_project(resolved)
        parent_str = str(resolved.parent) if self._is_path_allowed(resolved.parent) else ""
        payload.update(
            {
                "parent": parent_str,
                "entries": entries,
                "truncated": truncated,
            }
        )
        return payload

    def select_project(self, raw_path: str) -> dict[str, Any]:
        """Switch the active project, reusing a cached hub when it was already visited."""
        target = (raw_path or "").strip()
        if not target:
            raise ValueError("Indica la ruta del proyecto que quieres abrir.")
        path = Path(target).expanduser()
        if not path.exists():
            raise FileNotFoundError(f"La ruta no existe: {path}")
        if not path.is_dir():
            raise ValueError(f"La ruta no es una carpeta: {path}")
        resolved_target = path.resolve()
        if not self._is_path_allowed(resolved_target):
            raise PermissionError(f"Ruta fuera de las carpetas permitidas: {resolved_target}")
        try:
            repo_root = git_ops.resolve_repo_root(resolved_target)
        except git_ops.GitError as exc:
            raise ValueError(f"La carpeta no es un repositorio git: {path}") from exc
        if not self._is_path_allowed(repo_root.resolve()):
            raise PermissionError(f"Repositorio fuera de las carpetas permitidas: {repo_root}")

        with self._lock:
            hub = self._hubs.get(repo_root)
            if hub is not None and hub.config_required and self._hub_factory is None:
                try:
                    find_config_path(repo_root)
                except NoTeamConfig:
                    pass
                else:
                    # Reopening after setup should replace the preview with the configured project.
                    hub = None
            if hub is None:
                hub = self._make_hub(repo_root)
                self._hubs[repo_root] = hub
            previous = self.hub
            if previous is not hub and previous.config_path == global_config_path():
                hub.sync_shared_team_config(previous.config, config_path=previous.config_path)
            self.hub = hub
            if previous is not hub:
                # Notify SSE clients still attached to the previous bus so every tab reconnects.
                previous.bus.emit(
                    "project_changed",
                    {
                        "repo_root": str(repo_root),
                        "repo_name": repo_root.name,
                        "previous_repo_root": str(previous.repo_root),
                    },
                )
            self._record_recent(repo_root)
            payload = {
                "ok": True,
                "project": _describe_project(repo_root),
                "state": hub.snapshot(),
            }
        self._rebind_usage_monitor(hub.bus)
        return payload

    def open_github_project(
        self,
        repo_spec: Any,
        *,
        branch: Any = None,
        switch: Any = True,
    ) -> dict[str, Any]:
        """Clone a GitHub repository (or reuse an existing clone) under repo_root.parent."""
        owner, repo_name, clone_url = _parse_github_repo_spec(repo_spec)
        validated_branch = _validate_github_branch(branch)
        switch_flag = _optional_bool(switch, field="switch")
        if switch_flag is None:
            switch_flag = True

        parent_dir = self.hub.repo_root.resolve().parent
        target_dir = (parent_dir / repo_name).resolve()
        if target_dir == parent_dir or not _is_within_root(target_dir, parent_dir):
            raise ValueError(f"Ruta de destino inválida fuera de {parent_dir}")
        if not self._is_path_allowed(target_dir):
            raise PermissionError(f"Ruta fuera de las carpetas permitidas: {target_dir}")

        if target_dir.exists() or target_dir.is_symlink():
            if target_dir.is_dir() and _is_git_repo(target_dir):
                cloned = False
            else:
                raise _HttpStatusError(
                    409,
                    f"Ya existe una ruta que no es un repositorio git en: {target_dir}",
                )
        else:
            cmd = [
                "git",
                "clone",
                "--depth",
                "1",
                *(["-b", validated_branch] if validated_branch else []),
                "--",
                clone_url,
                str(target_dir),
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise _HttpStatusError(
                    500,
                    f"Tiempo de espera agotado al clonar {owner}/{repo_name}.",
                ) from exc
            except OSError as exc:
                raise _HttpStatusError(
                    500,
                    f"No se pudo ejecutar git clone: {exc}",
                ) from exc

            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()
                if not detail:
                    detail = f"git clone terminó con código {proc.returncode}"
                raise _HttpStatusError(
                    500,
                    f"Error al clonar {owner}/{repo_name}: {detail}",
                )
            cloned = True

        result: dict[str, Any] = {
            "ok": True,
            "owner": owner,
            "repo": repo_name,
            "path": str(target_dir),
            "cloned": cloned,
            "switched": False,
        }
        if switch_flag:
            selected = self.select_project(str(target_dir))
            result["switched"] = True
            result["project"] = selected["project"]
            result["state"] = selected["state"]
        return result

    def _load_recent(self) -> list[dict[str, str]]:
        path = self.recent_projects_file
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []
        raw = data.get("projects") if isinstance(data, dict) else data
        if not isinstance(raw, list):
            return []
        entries: list[dict[str, str]] = []
        for item in raw:
            if isinstance(item, str) and item.strip():
                entries.append({"path": item.strip(), "last_used": ""})
            elif isinstance(item, dict) and item.get("path"):
                entries.append(
                    {"path": str(item["path"]), "last_used": str(item.get("last_used", ""))}
                )
        return entries[:RECENT_PROJECTS_LIMIT]

    def _record_recent(self, repo_root: Path) -> None:
        with self._lock:
            entries = [
                entry for entry in self._load_recent() if Path(entry["path"]) != repo_root
            ]
            entries.insert(0, {"path": str(repo_root), "last_used": utc_now_iso()})
            entries = entries[:RECENT_PROJECTS_LIMIT]
            path = self.recent_projects_file
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
                tmp.write_text(
                    json.dumps({"version": 1, "projects": entries}, indent=2, ensure_ascii=False)
                    + "\n",
                    encoding="utf-8",
                )
                os.replace(tmp, path)
            except OSError:
                # Recent projects are a convenience: never fail a switch because of disk errors.
                pass


class _RequestHandler(http.server.BaseHTTPRequestHandler):
    server: AgentTeamHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_security_headers(self) -> None:
        for hdr, val in SECURITY_HEADERS.items():
            self.send_header(hdr, val)

    def _validate_request_origin(self, *, mutating: bool) -> bool:
        host_hdr = self.headers.get("Host", "")
        if host_hdr:
            hostname = _extract_host_name(host_hdr)
            if hostname not in self.server._allowed_hosts:
                self._send_json(403, {"error": f"Forbidden Host header: {host_hdr}"})
                return False

        if mutating:
            origin = (self.headers.get("Origin") or "").strip()
            if origin:
                if origin.lower() == "null":
                    self._send_json(403, {"error": "Forbidden null Origin header."})
                    return False
                parsed_origin = urllib.parse.urlparse(origin)
                origin_host = (parsed_origin.hostname or "").lower()
                if (
                    parsed_origin.scheme not in ("http", "https")
                    or origin_host not in self.server._allowed_hosts
                ):
                    self._send_json(403, {"error": f"Forbidden cross-origin request: {origin}"})
                    return False

            sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
                self._send_json(
                    403,
                    {"error": f"Forbidden Sec-Fetch-Site header: {sec_fetch_site}"},
                )
                return False
        return True

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(raw)
        except CLIENT_DISCONNECT_ERRORS:
            # The browser closed or reloaded the tab before reading the response.
            return

    def _read_raw_body(self, *, max_bytes: int = MAX_JSON_BODY_BYTES) -> bytes:
        raw_length = (self.headers.get("Content-Length") or "0").strip()
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise _HttpStatusError(400, f"Invalid Content-Length: {raw_length!r}") from exc
        if length < 0:
            raise _HttpStatusError(400, "Negative Content-Length is not allowed.")
        if length > max_bytes:
            raise AttachmentTooLargeError(
                f"El cuerpo de la petición supera el límite de {max_bytes} bytes."
            )
        if length == 0:
            return b""
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("Cuerpo de la petición incompleto.")
        return raw

    def _read_json_body(self, *, max_bytes: int = MAX_JSON_BODY_BYTES) -> dict[str, Any]:
        ctype_raw = (self.headers.get("Content-Type") or "").strip()
        media_type = ctype_raw.split(";", 1)[0].strip().lower() if ctype_raw else ""
        if media_type in FORBIDDEN_JSON_CONTENT_TYPES:
            raise _HttpStatusError(415, f"Unsupported Content-Type: {media_type}")

        raw_len = (self.headers.get("Content-Length") or "0").strip()
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise _HttpStatusError(400, f"Invalid Content-Length: {raw_len!r}") from exc
        if length < 0:
            raise _HttpStatusError(400, "Negative Content-Length is not allowed.")
        if length > max_bytes:
            raise _HttpStatusError(
                413,
                f"Payload too large ({length} bytes > {max_bytes} bytes).",
            )
        if length == 0:
            return {}
        if media_type and media_type != "application/json" and not media_type.endswith("+json"):
            raise _HttpStatusError(415, f"Unsupported Content-Type: {media_type}")

        raw = self.rfile.read(length)
        if len(raw) > max_bytes:
            raise _HttpStatusError(413, "Payload too large.")
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object.")
        return data

    def _handle_attachment_upload(self) -> None:
        content_type = (self.headers.get("Content-Type") or "").strip()
        media_type = content_type.split(";", 1)[0].strip().lower()
        try:
            if media_type == "multipart/form-data":
                raw = self._read_raw_body(max_bytes=MAX_ATTACHMENT_MULTIPART_BODY_BYTES)
                files = parse_multipart_upload(content_type, raw)
                if not files:
                    raise ValueError("No se recibió ningún archivo adjunto.")
                saved = [
                    save_attachment(
                        self.server.hub.repo_root,
                        filename=filename,
                        content_bytes=content,
                        mime_type=mime_type,
                    )
                    for filename, mime_type, content in files
                ]
            elif media_type == "application/json":
                body = self._read_json_body(max_bytes=MAX_ATTACHMENT_JSON_BODY_BYTES)
                if "files" in body:
                    items = body.get("files")
                    if not isinstance(items, list) or not items:
                        raise ValueError("La lista de archivos adjuntos está vacía o es inválida.")
                    if len(items) > MAX_ATTACHMENTS_PER_MESSAGE:
                        raise ValueError(
                            f"No se permiten más de {MAX_ATTACHMENTS_PER_MESSAGE} adjuntos por mensaje."
                        )
                    saved = []
                    for item in items:
                        filename, mime_type, content = parse_base64_upload(item)
                        saved.append(
                            save_attachment(
                                self.server.hub.repo_root,
                                filename=filename,
                                content_bytes=content,
                                mime_type=mime_type,
                            )
                        )
                else:
                    filename, mime_type, content = parse_base64_upload(body)
                    saved = [
                        save_attachment(
                            self.server.hub.repo_root,
                            filename=filename,
                            content_bytes=content,
                            mime_type=mime_type,
                        )
                    ]
            else:
                self._send_json(
                    415,
                    {"error": f"Content-Type no soportado: {media_type or '(vacío)'}"},
                )
                return
        except _HttpStatusError as exc:
            self._send_json(exc.status, {"error": exc.message})
            return
        except AttachmentTooLargeError as exc:
            self._send_json(413, {"error": str(exc)})
            return
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        except OSError as exc:
            self._send_json(500, {"error": f"No se pudo guardar el adjunto: {exc}"})
            return

        self._send_json(201, {"attachments": saved, "attachment": saved[0]})

    def _read_json_body_or_reply(self) -> dict[str, Any] | None:
        """Read the request JSON body, replying with a JSON error when it is invalid."""
        try:
            return self._read_json_body()
        except _HttpStatusError as exc:
            self._send_json(exc.status, {"error": exc.message})
        except AttachmentTooLargeError as exc:
            self._send_json(413, {"error": str(exc)})
        except (json.JSONDecodeError, ValueError) as exc:
            self._send_json(400, {"error": f"Invalid JSON: {exc}"})
        return None

    def _handle_route_exception(
        self, exc: Exception, *, fallback_status: int | None = None
    ) -> bool:
        """Translate a known route failure into a JSON response.

        Returns False when the exception is not part of the HTTP contract so the
        caller can let it propagate like any other unexpected server error.
        """
        if isinstance(exc, _HttpStatusError):
            self._send_json(exc.status, {"error": exc.message})
        elif isinstance(exc, git_ops.MergeConflictError):
            self._send_json(
                409, {"error": str(exc), "conflicted_files": exc.conflicted_files}
            )
        elif isinstance(exc, git_ops.WorkingTreeDirtyError):
            self._send_json(
                400,
                {
                    "error": str(exc),
                    "changed_count": exc.changed_count,
                    "branch": exc.branch,
                },
            )
        elif isinstance(exc, PermissionError):
            self._send_json(403, {"error": str(exc)})
        elif isinstance(exc, KeyError):
            self._send_json(404, {"error": str(exc)})
        elif isinstance(exc, FileNotFoundError):
            self._send_json(404, {"error": str(exc)})
        elif isinstance(exc, (ValueError, RuntimeError)):
            self._send_json(400, {"error": str(exc)})
        elif fallback_status is not None:
            self._send_json(fallback_status, {"error": str(exc)})
        else:
            return False
        return True

    def _run_json_route(self, route: Callable[[], bool]) -> bool:
        """Run a JSON route handler, mapping known domain errors to HTTP replies.

        ``route`` returns True when it matched the request. Unexpected exceptions
        are re-raised so they keep surfacing as server errors.
        """
        try:
            return route()
        except Exception as exc:
            if self._handle_route_exception(exc):
                return True
            raise

    def _serve_static_asset(self, path: str) -> None:
        filename, mime = STATIC_MIME[path]
        content = _read_web_asset(filename)
        try:
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(content)
        except CLIENT_DISCONNECT_ERRORS:
            return

    def _serve_attachment(self, path: str) -> None:
        attachment_id = urllib.parse.unquote(path[len("/api/attachments/") :])
        resolved = resolve_attachment_path(self.server.hub.repo_root, attachment_id)
        if resolved is None:
            self._send_json(404, {"error": "Adjunto no encontrado."})
            return
        file_path, meta = resolved
        try:
            content = file_path.read_bytes()
        except OSError:
            self._send_json(404, {"error": "Adjunto no encontrado."})
            return

        mime_type = str(meta.get("mime_type") or "application/octet-stream")
        is_inline_image = (
            str(meta.get("kind") or "").lower() == "image"
            and mime_type in ALLOWED_IMAGE_MIMES
        )
        safe_name = _header_safe_filename(str(meta.get("name") or file_path.name))
        disposition = "inline" if is_inline_image else "attachment"
        try:
            self.send_response(200)
            self.send_header(
                "Content-Type",
                mime_type if is_inline_image else "application/octet-stream",
            )
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "private, max-age=3600")
            self.send_header("Content-Disposition", f'{disposition}; filename="{safe_name}"')
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(content)
        except CLIENT_DISCONNECT_ERRORS:
            return

    # ---------------------------------------------------------------- GET routes

    def _get_state(self, path: str, query: str) -> bool:
        if path != "/api/state":
            return False
        snapshot = self.server.hub.snapshot()
        snapshot["usage"] = self.server.get_usage_payload(refresh=False)
        self._send_json(200, snapshot)
        return True

    def _get_queue(self, path: str, query: str) -> bool:
        if path != "/api/queue":
            return False
        channel = _query_param(query, "channel").strip() or None
        self._send_json(
            200,
            {"ok": True, "queue": self.server.hub.list_pending_queue(channel)},
        )
        return True

    def _get_team(self, path: str, query: str) -> bool:
        if path != "/api/team/names":
            return False
        self._send_json(200, self.server.hub.get_team_names())
        return True

    def _get_models(self, path: str, query: str) -> bool:
        if path == "/api/models/config":
            self._send_json(200, self.server.hub.get_models_config_view())
            return True
        if path == "/api/models/discover":
            payload = self.server.discover_models_payload(
                _query_param(query, "adapter"),
                _query_param(query, "preset"),
                account_id=_query_param(query, "account_id"),
                refresh=_query_flag(query, "refresh"),
            )
            self._send_json(200, payload)
            return True
        return False

    def _get_accounts(self, path: str, query: str) -> bool:
        if path != "/api/accounts":
            return False
        self._send_json(
            200,
            self.server.get_accounts_payload(refresh=_query_flag(query, "refresh")),
        )
        return True

    def _get_usage(self, path: str, query: str) -> bool:
        refresh = _query_flag(query, "refresh")
        if path == "/api/usage":
            self._send_json(200, self.server.get_usage_payload(refresh=refresh))
            return True
        if path == "/api/agy/status":
            self._send_json(200, self.server.get_agy_status_payload(refresh=refresh))
            return True
        if path == "/api/relay-status":
            self._send_json(200, self.server.get_relay_status_payload(refresh=refresh))
            return True
        return False

    def _get_projects(self, path: str, query: str) -> bool:
        if path == "/api/projects":
            self._send_json(200, self.server.list_projects())
            return True
        if path == "/api/projects/browse":
            try:
                payload = self.server.browse_projects(_query_param(query, "path"))
            except (ValueError, OSError) as exc:
                # PermissionError/FileNotFoundError keep their 403/404 mapping;
                # any other filesystem failure remains a 400 for this route.
                self._handle_route_exception(exc, fallback_status=400)
                return True
            self._send_json(200, payload)
            return True
        return False

    def _get_events(self, path: str, query: str) -> bool:
        if path != "/api/events":
            return False
        self._handle_sse(query)
        return True

    def _get_agents(self, path: str, query: str) -> bool:
        if not (path.startswith("/api/agents/") and path.endswith("/diff")):
            return False
        encoded_id = path[len("/api/agents/") : -len("/diff")]
        agent_id = urllib.parse.unquote(encoded_id)
        diff = self.server.hub.get_agent_diff(agent_id)
        self._send_json(200, {"agent_id": agent_id, "diff": diff})
        return True

    def _get_runs(self, path: str, query: str) -> bool:
        run_action = _parse_run_action(path)
        if run_action is None or run_action[1] != "diff":
            return False
        payload = self.server.hub.run_integrated_diff(run_action[0])
        self._send_json(200, payload)
        return True

    def _dispatch_get(self, path: str, query: str) -> bool:
        if path in STATIC_MIME:
            self._serve_static_asset(path)
            return True
        if path.startswith("/api/attachments/"):
            self._serve_attachment(path)
            return True
        return self._run_json_route(lambda: self._dispatch_get_api(path, query))

    def _dispatch_get_api(self, path: str, query: str) -> bool:
        for route in (
            self._get_state,
            self._get_queue,
            self._get_team,
            self._get_models,
            self._get_accounts,
            self._get_usage,
            self._get_projects,
            self._get_events,
            self._get_agents,
            self._get_runs,
        ):
            if route(path, query):
                return True
        return False

    def do_GET(self) -> None:
        if not self._validate_request_origin(mutating=False):
            return
        parsed = urllib.parse.urlparse(self.path)
        if self._dispatch_get(parsed.path, parsed.query):
            return
        self._send_json(404, {"error": f"Not found: {parsed.path}"})

    # --------------------------------------------------------------- POST routes

    def _attachments_field(self, body: dict[str, Any]) -> list[Any] | None:
        attachments = body.get("attachments") or []
        if not isinstance(attachments, list):
            self._send_json(400, {"error": "Los adjuntos deben ser una lista."})
            return None
        return attachments

    def _post_chat(self, path: str, body: dict[str, Any]) -> bool:
        if path != "/api/chat/team" and not path.startswith("/api/chat/agent/"):
            return False
        client_message_id = body.get("client_message_id", "")
        if not isinstance(client_message_id, str) or (
            client_message_id and not re.fullmatch(r"[a-zA-Z0-9._:-]{1,80}", client_message_id)
        ):
            raise ValueError("Identificador de envío no válido.")
        if path == "/api/chat/team":
            attachments = self._attachments_field(body)
            if attachments is None:
                return True
            msg = self.server.hub.send_team_message(
                str(body.get("content", "")),
                attachments=attachments,
                allow_delegation=bool(body.get("allow_delegation", True)),
                auto_execute=bool(body.get("auto_execute", True)),
                async_exec=True,
                **({"client_message_id": client_message_id} if client_message_id else {}),
            )
        elif path.startswith("/api/chat/agent/"):
            agent_id = urllib.parse.unquote(path[len("/api/chat/agent/") :])
            attachments = self._attachments_field(body)
            if attachments is None:
                return True
            msg = self.server.hub.send_direct_message(
                agent_id,
                str(body.get("content", "")),
                attachments=attachments,
                async_exec=True,
                **({"client_message_id": client_message_id} if client_message_id else {}),
            )
        else:
            return False
        self._send_json(
            202,
            {
                "ok": True,
                "message": msg,
                "queued": bool((msg.get("meta") or {}).get("queued")),
                "queue": self.server.hub.list_pending_queue(),
            },
        )
        return True

    def _post_cancel(self, path: str, body: dict[str, Any]) -> bool:
        if path != "/api/cancel":
            return False
        channel = body.get("channel")
        if "channel" in body and not isinstance(channel, str):
            raise ValueError("El canal de cancelación debe ser texto.")
        result = self.server.hub.cancel_active(
            channel=channel,
            clear_queue=bool(body.get("clear_queue", channel is None)),
        )
        self._send_json(200, result)
        return True

    def _post_runs(self, path: str, body: dict[str, Any]) -> bool:
        if path == "/api/runs/start":
            result = self.server.hub.start_run(
                str(body.get("goal", "")),
                preset=str(body["preset"]) if body.get("preset") else None,
                dry_run=bool(body.get("dry_run", False)),
                async_exec=True,
                auto_merge=_optional_bool(body.get("auto_merge"), field="auto_merge"),
                auto_push=_optional_bool(body.get("auto_push"), field="auto_push"),
            )
            self._send_json(202, result)
            return True
        if path == "/api/runs/select":
            run_id = str(body.get("run_id", "")).strip()
            state = self.server.hub.select_run(run_id)
            self._send_json(
                200,
                {"ok": True, "run": state.to_dict() if state is not None else None},
            )
            return True

        run_action = _parse_run_action(path)
        if run_action is None:
            return False
        run_id, action = run_action
        if action == "cancel":
            result = self.server.hub.cancel_active(run_id=run_id, clear_queue=False)
            status = 200
        elif action == "resume":
            result = self.server.hub.resume_run(
                run_id,
                async_exec=True,
                require_failed=bool(_optional_bool(body.get("require_failed"), field="require_failed")),
                auto_merge=_optional_bool(body.get("auto_merge"), field="auto_merge"),
                auto_push=_optional_bool(body.get("auto_push"), field="auto_push"),
            )
            status = 202
        elif action == "merge":
            result = self.server.hub.merge_run(
                run_id, squash=bool(body.get("squash", False))
            )
            status = 200
        elif action == "pr":
            result = self.server.hub.open_run_pr(
                run_id, draft=bool(body.get("draft", True))
            )
            status = 200
        elif action == "cleanup":
            result = self.server.hub.cleanup_run(
                run_id, delete_branches=bool(body.get("delete_branches", False))
            )
            status = 200
        else:
            return False
        self._send_json(status, result)
        return True

    def _post_projects(self, path: str, body: dict[str, Any]) -> bool:
        if path == "/api/projects/select":
            result = self.server.select_project(str(body.get("path", "")))
            self._send_json(200, result)
            return True
        if path == "/api/projects/github":
            result = self.server.open_github_project(
                body.get("repo"),
                branch=body.get("branch"),
                switch=body.get("switch", True),
            )
            self._send_json(201 if result.get("cloned") else 200, result)
            return True
        return False

    def _post_team(self, path: str, body: dict[str, Any]) -> bool:
        if path != "/api/team/names":
            return False
        updates: dict[str, str] = {}
        for field in ("team", "lead", "escalator"):
            if field not in body:
                continue
            value = body[field]
            if not isinstance(value, str):
                self._send_json(400, {"error": f"El campo '{field}' debe ser texto."})
                return True
            updates[field] = value

        agents_provided = "agents" in body
        agent_updates: dict[str, str] = {}
        if agents_provided:
            raw_agents = body["agents"]
            if not isinstance(raw_agents, dict):
                self._send_json(
                    400,
                    {"error": "El campo 'agents' debe ser un objeto {agent_id: nombre}."},
                )
                return True
            for raw_agent_id, raw_name in raw_agents.items():
                agent_id = str(raw_agent_id or "").strip()
                if not agent_id:
                    self._send_json(
                        400,
                        {"error": "El identificador de agente ('agent_id') no puede estar vacío."},
                    )
                    return True
                if not isinstance(raw_name, str):
                    self._send_json(
                        400,
                        {"error": f"El nombre del agente '{agent_id}' debe ser texto."},
                    )
                    return True
                cleaned = " ".join(raw_name.strip().lstrip("#@").strip().split())
                if not cleaned:
                    self._send_json(
                        400,
                        {"error": f"El nombre del agente '{agent_id}' no puede estar vacío."},
                    )
                    return True
                if len(cleaned) > MAX_DISPLAY_NAME_LENGTH:
                    self._send_json(
                        400,
                        {
                            "error": (
                                f"El nombre del agente '{agent_id}' supera los "
                                f"{MAX_DISPLAY_NAME_LENGTH} caracteres."
                            )
                        },
                    )
                    return True
                agent_updates[agent_id] = normalize_display_name(raw_name, "")

        if not updates and not agent_updates:
            self._send_json(400, {"error": "Debes indicar al menos un nombre para actualizar."})
            return True

        raw_scope = body.get("save_scope", "project")
        if not isinstance(raw_scope, str):
            self._send_json(400, {"error": "save_scope debe ser texto."})
            return True
        save_scope = raw_scope.strip().lower()
        if save_scope not in ("memory", "project", "global"):
            self._send_json(400, {"error": f"save_scope inválido: {save_scope!r}."})
            return True

        result: dict[str, Any] = self.server.hub.get_team_names()
        if updates:
            result = self.server.hub.update_team_names(
                team=updates.get("team"),
                lead=updates.get("lead"),
                escalator=updates.get("escalator"),
                save_scope=save_scope,
            )
        if agent_updates:
            result = self.server.hub.update_agent_names(agent_updates, save_scope)
        elif agents_provided:
            result = dict(result)
            result["agents"] = dict(
                getattr(self.server.hub.config, "agent_names", {}) or {}
            )
        if save_scope == "global":
            self.server._sync_global_config_across_hubs(self.server.hub)
        self._send_json(200, result)
        return True

    def _post_models(self, path: str, body: dict[str, Any]) -> bool:
        if path != "/api/models/config":
            return False
        tiers = body.get("tiers")
        if isinstance(tiers, dict):
            for selection in tiers.values():
                if isinstance(selection, dict):
                    self.server.validate_discovered_effort(selection)
        result = self.server.hub.update_models_config(body)
        if result.get("save_scope") == "global":
            self.server._sync_global_config_across_hubs(self.server.hub)
        self._send_json(200, result)
        return True

    def _post_agents(self, path: str, body: dict[str, Any]) -> bool:
        if not (path.startswith("/api/agents/") and path.endswith("/config")):
            return False
        encoded_id = path[len("/api/agents/") : -len("/config")]
        member_id = urllib.parse.unquote(encoded_id)
        self.server.validate_discovered_effort(body)
        result = self.server.hub.update_member_config(member_id, body)
        if result.get("save_scope") == "global":
            self.server._sync_global_config_across_hubs(self.server.hub)
        self._send_json(200, result)
        return True

    def _post_agy(self, path: str, body: dict[str, Any]) -> bool:
        if path != "/api/agy/login":
            return False
        self._send_json(200, self.server.handle_agy_login(body))
        return True

    def _post_accounts(self, path: str, body: dict[str, Any]) -> bool:
        if path == "/api/accounts":
            self._send_json(201, self.server.handle_add_account(body))
            return True
        if path.startswith("/api/accounts/") and path.endswith("/login"):
            encoded_id = path[len("/api/accounts/") : -len("/login")]
            account_id = urllib.parse.unquote(encoded_id)
            self._send_json(200, self.server.handle_account_login(account_id, body))
            return True
        if path.startswith("/api/accounts/") and path.endswith("/delete"):
            encoded_id = path[len("/api/accounts/") : -len("/delete")]
            account_id = urllib.parse.unquote(encoded_id)
            self._send_json(200, self.server.handle_delete_account(account_id))
            return True
        return False

    def _dispatch_post(self, path: str, body: dict[str, Any]) -> bool:
        for route in (
            self._post_chat,
            self._post_cancel,
            self._post_runs,
            self._post_projects,
            self._post_team,
            self._post_models,
            self._post_agents,
            self._post_agy,
            self._post_accounts,
        ):
            if route(path, body):
                return True
        return False

    def do_POST(self) -> None:
        if not self._validate_request_origin(mutating=True):
            return
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/attachments":
            self._handle_attachment_upload()
            return
        body = self._read_json_body_or_reply()
        if body is None:
            return
        if self._run_json_route(lambda: self._dispatch_post(parsed.path, body)):
            return
        self._send_json(404, {"error": f"Not found: {parsed.path}"})

    def do_DELETE(self) -> None:
        if not self._validate_request_origin(mutating=True):
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/api/queue":
            qs = urllib.parse.parse_qs(parsed.query)
            channel = (qs.get("channel", [""])[0] or "").strip() or None
            cleared = self.server.hub.clear_pending_queue(channel)
            self._send_json(
                200,
                {
                    "ok": True,
                    "cleared": cleared,
                    "queue": self.server.hub.list_pending_queue(channel),
                },
            )
            return
        if path.startswith("/api/queue/"):
            item_id = urllib.parse.unquote(path[len("/api/queue/") :]).strip()
            removed = bool(item_id) and self.server.hub.remove_queued_task(item_id)
            queue = self.server.hub.list_pending_queue()
            if removed:
                self._send_json(200, {"ok": True, "removed": True, "queue": queue})
            else:
                self._send_json(
                    404, {"ok": False, "error": "Not found", "queue": queue}
                )
            return
        if path.startswith("/api/accounts/"):
            account_id = urllib.parse.unquote(path[len("/api/accounts/") :]).strip()
            try:
                result = self.server.handle_delete_account(account_id)
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
                return
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return
            self._send_json(200, result)
            return
        self._send_json(404, {"error": f"Not found: {path}"})

    def _write_project_changed(self, repo_root: Path) -> None:
        """Tell a still-connected SSE client that the active project (and bus) changed."""
        data = json.dumps(
            {
                "seq": 0,
                "event_id": "",
                "type": "project_changed",
                "timestamp": utc_now_iso(),
                "payload": {"repo_root": str(repo_root), "repo_name": repo_root.name},
            },
            ensure_ascii=False,
        )
        payload = f"event: project_changed\ndata: {data}\n\n".encode("utf-8")
        try:
            self.wfile.write(payload)
            self.wfile.flush()
        except CLIENT_DISCONNECT_ERRORS:
            return

    def _handle_sse(self, query: str) -> None:
        qs = urllib.parse.parse_qs(query)
        since_raw = self.headers.get("Last-Event-ID") or (qs.get("since", ["0"])[0])
        try:
            since_seq = int(since_raw)
        except ValueError:
            since_seq = 0

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self._send_security_headers()
        self.end_headers()

        bus = self.server.hub.bus
        sub = None
        self.server._sse_client_connected()
        try:
            sub = bus.subscribe()
            # Replay missed events if client reconnected with Last-Event-ID
            if since_seq > 0:
                for ev in bus.history(since_seq=since_seq):
                    self.wfile.write(ev.to_sse().encode("utf-8"))
                self.wfile.flush()
            else:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()

            while True:
                if self.server.hub.bus is not bus:
                    # Project switched: close so the client reconnects to the new hub's bus.
                    self._write_project_changed(self.server.hub.repo_root)
                    return
                try:
                    ev = sub.get(timeout=15.0)
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                self.wfile.write(ev.to_sse().encode("utf-8"))
                self.wfile.flush()
                if self.server.hub.bus is not bus:
                    # A queued event was delivered before noticing the switch: still tell the
                    # client to rebind, otherwise another tab would miss /api/state reload.
                    if ev.type != "project_changed":
                        self._write_project_changed(self.server.hub.repo_root)
                    return
        except CLIENT_DISCONNECT_ERRORS:
            # The client closed the SSE stream: stop and release the subscription below.
            pass
        except OSError:
            pass
        finally:
            if sub is not None:
                bus.unsubscribe(sub)
            self.server._sse_client_disconnected()


def create_web_server(
    hub: ChatHub,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    recent_projects_file: Path | str | None = None,
    hub_factory: Callable[[Path], ChatHub] | None = None,
    discover_models_fn: Callable[..., tuple[list[ModelOption], str]] | None = None,
    agy_status_fn: Callable[[], dict[str, Any]] | None = None,
    agy_login_fn: Callable[..., dict[str, Any]] | None = None,
    agy_api_key_fn: Callable[..., dict[str, Any]] | None = None,
    account_store: AccountStore | None = None,
    allowed_roots: Iterable[Path | str] | None = None,
    relay_status_fn: Callable[[], dict[str, Any]] | None = None,
    usage_monitor: UsageMonitor | None = None,
) -> AgentTeamHTTPServer:
    """Create a bound AgentTeamHTTPServer ready to serve."""
    return AgentTeamHTTPServer(
        (host, port),
        hub,
        recent_projects_file=recent_projects_file,
        hub_factory=hub_factory,
        discover_models_fn=discover_models_fn,
        agy_status_fn=agy_status_fn,
        agy_login_fn=agy_login_fn,
        agy_api_key_fn=agy_api_key_fn,
        account_store=account_store,
        allowed_roots=allowed_roots,
        relay_status_fn=relay_status_fn,
        usage_monitor=usage_monitor,
    )


def serve_web_ui(
    hub: ChatHub,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> int:
    """Start the local Web UI server and block until Ctrl+C."""
    server = create_web_server(hub, host=host, port=port)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}"
    print(f"agent-team UI activa en {url}  (repo: {hub.repo_root})", flush=True)
    print("Pulsa Ctrl+C para detener el servidor.", flush=True)

    # Pre-warm agy & opencode accounts + live model catalogs in background so the UI opens instantaneously.
    def _prewarm_ui() -> None:
        try:
            server.get_accounts_payload(refresh=False)
            server.discover_models_payload("cli", "antigravity", account_id="default:antigravity")
            server.discover_models_payload("cli", "opencode", account_id="default:opencode")
        except Exception:
            pass

    threading.Thread(target=_prewarm_ui, daemon=True).start()

    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor detenido.", flush=True)
    finally:
        server.shutdown()
        server.server_close()
    return 0
