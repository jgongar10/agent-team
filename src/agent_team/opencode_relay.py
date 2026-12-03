"""Zero-dependency integration with local ``opencode-relay`` (IPv6 /64 rotation & session rebind).

When ``opencode-relay`` is installed (auto-detected at ``~/opencode-relay`` or configured via
``[opencode_relay]`` in ``team.toml`` / ``OPENCODE_RELAY_DIR``), this module:
  1. Ensures ``opencode`` invocations route through ``opencode-shim.sh`` (and the local proxy).
  2. Detects rotatable OpenCode quota / 429 errors (excluding billing / external API key errors).
  3. Coordinates IPv6 ``/64`` rotations with ``acp_retry.py``, ``guard.py``, and parallel
     ``agent-team`` workers via ``relay_api.coordinated_rotate`` (``fcntl.flock``).
  4. Rebinds rate-limited project/session buckets via ``projctl.rebind_session`` after
     consecutive quota failures so ``opencode run --session <id>`` can resume cleanly.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sys
import threading
from types import ModuleType
from typing import Any

DEFAULT_RELAY_DIR = Path.home() / "opencode-relay"
DEFAULT_SHIM_BIN_DIR = Path.home() / ".local" / "share" / "opencode-relay" / "bin"
DEFAULT_LOCAL_SHIM = Path.home() / ".local" / "bin" / "opencode"

# Mirror of opencode-relay/client/relay_api.py patterns (used as fallback if relay_api is absent).
QUOTA_RE = re.compile(
    r"QuotaExceeded|quota_exceeded|Free usage limit|FreeUsageLimit|free-limit|"
    r"usage limit reached|usage_limit|rate[_ ]limit|too many requests|"
    r"status=429|\"status\"\s*:\s*429|statusCode[\"']?\s*[:=]\s*429|"
    r"credits exhausted|free-tier usage",
    re.IGNORECASE,
)

NON_ROTATABLE_QUOTA_RE = re.compile(
    r"insufficient\s+balance|pay-as-you-go|billing\?credits=|"
    r"check your plan and billing|insufficient_quota|exceeded your current quota|"
    r"generativelanguage\.googleapis\.com|aistudio\.google\.com|ai\.dev/rate-limit|"
    r"api\.openai\.com|platform\.openai\.com|api\.anthropic\.com|console\.anthropic\.com",
    re.IGNORECASE,
)

_MOD_LOCK = threading.Lock()
_MOD_CACHE: dict[Path, ModuleType] = {}
_REBIND_LOCK = threading.Lock()


def _is_truthy_env(value: str | None) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _load_python_module(path: Path, module_name: str) -> ModuleType | None:
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        return None
    with _MOD_LOCK:
        cached = _MOD_CACHE.get(resolved)
        if cached is not None:
            return cached
        path_hash = hashlib.sha1(str(resolved).encode("utf-8")).hexdigest()[:12]
        unique_name = f"{module_name}_{path_hash}"
        spec = importlib.util.spec_from_file_location(unique_name, str(resolved))
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        # Register in sys.modules BEFORE exec_module so @dataclass(slots=True)
        # with `from __future__ import annotations` resolves cls.__module__ on Python 3.11+.
        sys.modules[unique_name] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception:
            sys.modules.pop(unique_name, None)
            raise
        _MOD_CACHE[resolved] = mod
        return mod


@dataclass
class OpenCodeRelaySettings:
    """Normalized settings for opencode-relay integration."""

    enabled: bool | None = None  # None = auto-detect, True = force on, False = disabled
    relay_dir: Path = DEFAULT_RELAY_DIR
    max_retries: int | None = None
    rebind_after: int | None = None
    rebind_tag: str = ""
    rotate_dedup_secs: float | None = None
    backoff_secs: float | None = None
    backoff_max_secs: float | None = None

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None = None) -> OpenCodeRelaySettings:
        data = raw if isinstance(raw, dict) else {}
        env_disabled = _is_truthy_env(os.environ.get("OPENCODE_RELAY_DISABLED"))
        raw_enabled = data.get("enabled")
        if env_disabled:
            enabled: bool | None = False
        elif raw_enabled is None:
            enabled = None
        else:
            enabled = bool(raw_enabled)

        raw_dir = str(data.get("dir") or data.get("relay_dir") or "").strip()
        if not raw_dir:
            raw_dir = os.environ.get("OPENCODE_RELAY_DIR", "").strip()
        relay_dir = Path(raw_dir).expanduser() if raw_dir else DEFAULT_RELAY_DIR

        def _opt_int(key: str) -> int | None:
            val = data.get(key)
            return int(val) if val is not None else None

        def _opt_float(key: str) -> float | None:
            val = data.get(key)
            return float(val) if val is not None else None

        return cls(
            enabled=enabled,
            relay_dir=relay_dir,
            max_retries=_opt_int("max_retries"),
            rebind_after=_opt_int("rebind_after"),
            rebind_tag=str(data.get("rebind_tag", "") or "").strip(),
            rotate_dedup_secs=_opt_float("rotate_dedup_secs"),
            backoff_secs=_opt_float("backoff_secs"),
            backoff_max_secs=_opt_float("backoff_max_secs"),
        )


class OpenCodeRelayClient:
    """Facade over a local ``opencode-relay`` installation."""

    def __init__(
        self,
        settings: OpenCodeRelaySettings | None = None,
        *,
        shim_bin_dir: Path | None = None,
    ) -> None:
        self.settings = settings or OpenCodeRelaySettings.from_dict()
        self._shim_bin_dir = shim_bin_dir if shim_bin_dir is not None else DEFAULT_SHIM_BIN_DIR

    @classmethod
    def from_config_dict(cls, raw: dict[str, Any] | None = None) -> OpenCodeRelayClient:
        return cls(OpenCodeRelaySettings.from_dict(raw))

    @property
    def relay_dir(self) -> Path:
        return self.settings.relay_dir

    @property
    def config_path(self) -> Path:
        return self.relay_dir / "config.json"

    @property
    def client_dir(self) -> Path:
        return self.relay_dir / "client"

    def is_installed(self) -> bool:
        return self.config_path.is_file() and (self.client_dir / "relay_api.py").is_file()

    def is_active(self) -> bool:
        if self.settings.enabled is False:
            return False
        if _is_truthy_env(os.environ.get("OPENCODE_RELAY_DISABLED")):
            return False
        return self.is_installed()

    def load_relay_json(self) -> dict[str, Any]:
        if not self.config_path.is_file():
            return {}
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def max_retries(self) -> int:
        if self.settings.max_retries is not None:
            return max(0, self.settings.max_retries)
        cfg = self.load_relay_json()
        return max(0, int(cfg.get("acp_max_retries", 6)))

    def rebind_after(self) -> int:
        if self.settings.rebind_after is not None:
            return max(0, self.settings.rebind_after)
        cfg = self.load_relay_json()
        return max(0, int(cfg.get("acp_rebind_after", 2)))

    def rebind_tag(self) -> str:
        if self.settings.rebind_tag:
            return self.settings.rebind_tag
        cfg = self.load_relay_json()
        return str(cfg.get("acp_rebind_tag", "auto") or "auto")

    def rotate_dedup_secs(self) -> float:
        if self.settings.rotate_dedup_secs is not None:
            return max(0.0, self.settings.rotate_dedup_secs)
        cfg = self.load_relay_json()
        return max(0.0, float(cfg.get("acp_rotate_dedup_secs", 5.0)))

    def retry_delay(self, attempt: int) -> float:
        cfg = self.load_relay_json()
        base = (
            self.settings.backoff_secs
            if self.settings.backoff_secs is not None
            else float(cfg.get("acp_retry_backoff_secs", 0.5))
        )
        cap = (
            self.settings.backoff_max_secs
            if self.settings.backoff_max_secs is not None
            else float(cfg.get("acp_retry_backoff_max_secs", 2.0))
        )
        if base <= 0 or cap <= 0:
            return 0.0
        return min(cap, base * (2 ** max(0, attempt - 1)))

    def shim_path(self) -> Path | None:
        """Return the active opencode-relay shim executable if present."""
        bin_shim = self._shim_bin_dir / "opencode"
        if bin_shim.is_file() and os.access(bin_shim, os.X_OK):
            return bin_shim
        direct_shim = self.client_dir / "opencode-shim.sh"
        if direct_shim.is_file() and os.access(direct_shim, os.X_OK):
            return direct_shim
        if DEFAULT_LOCAL_SHIM.is_file() and os.access(DEFAULT_LOCAL_SHIM, os.X_OK):
            try:
                if "opencode-shim.sh" in str(DEFAULT_LOCAL_SHIM.resolve()):
                    return DEFAULT_LOCAL_SHIM
            except OSError:
                pass
        return None

    def prepare_env_and_argv(
        self,
        argv: list[str],
        env: dict[str, str],
    ) -> tuple[list[str], dict[str, str]]:
        """Ensure ``opencode`` commands execute through the relay shim when active."""
        if not self.is_active() or not argv:
            return list(argv), dict(env)

        out_argv = list(argv)
        out_env = dict(env)

        # Forward any explicit team.toml [opencode_relay] overrides to run_retry.py
        if self.settings.max_retries is not None:
            out_env.setdefault("OUC_RUN_MAX_RETRIES", str(max(0, self.settings.max_retries)))
        if self.settings.rebind_after is not None:
            out_env.setdefault("OUC_RUN_REBIND_AFTER", str(max(0, self.settings.rebind_after)))
        if self.settings.rebind_tag:
            out_env.setdefault("OUC_RUN_REBIND_TAG", self.settings.rebind_tag)
        if self.settings.rotate_dedup_secs is not None:
            out_env.setdefault("OUC_RUN_ROTATE_DEDUP_SECS", str(max(0.0, self.settings.rotate_dedup_secs)))
        if self.settings.backoff_secs is not None:
            out_env.setdefault("OUC_RUN_RETRY_BACKOFF_SECS", str(max(0.0, self.settings.backoff_secs)))
        if self.settings.backoff_max_secs is not None:
            out_env.setdefault("OUC_RUN_RETRY_BACKOFF_MAX_SECS", str(max(0.0, self.settings.backoff_max_secs)))

        if out_argv[0] != "opencode":
            return out_argv, out_env

        bin_shim = self._shim_bin_dir / "opencode"
        if bin_shim.is_file() and os.access(bin_shim, os.X_OK):
            bin_dir_str = str(self._shim_bin_dir)
            current_path = out_env.get("PATH", "")
            parts = [p for p in current_path.split(os.pathsep) if p]
            if not parts or parts[0] != bin_dir_str:
                parts = [bin_dir_str] + [p for p in parts if p != bin_dir_str]
                out_env["PATH"] = os.pathsep.join(parts)
            return out_argv, out_env

        direct_shim = self.client_dir / "opencode-shim.sh"
        if direct_shim.is_file() and os.access(direct_shim, os.X_OK):
            out_argv[0] = str(direct_shim)
        return out_argv, out_env

    def shim_handles_run_retry(self, argv: list[str], env: dict[str, str]) -> bool:
        """Return True when ``opencode-shim.sh`` + ``run_retry.py`` already manage retries."""
        if not self.is_active() or not argv:
            return False
        if env.get("OPENCODE_RELAY_NO_RUN_RETRY") == "1":
            return False
        if not (self.client_dir / "run_retry.py").is_file():
            return False
        binary = argv[0]
        if binary == "opencode" and self.shim_path() is not None:
            return True
        try:
            resolved = str(Path(binary).expanduser().resolve())
            return "opencode-shim.sh" in resolved
        except OSError:
            return False

    def _load_relay_api(self) -> ModuleType | None:
        return _load_python_module(self.client_dir / "relay_api.py", "_agent_team_opencode_relay_api")

    def _load_projctl(self) -> ModuleType | None:
        return _load_python_module(self.client_dir / "projctl.py", "_agent_team_opencode_relay_projctl")

    def log(self, msg: str) -> None:
        """Append a line to ``<relay_dir>/logs/agent_team.log`` when relay_api is available."""
        if not self.is_active():
            return
        mod = self._load_relay_api()
        if mod is None or not hasattr(mod, "append_log") or not hasattr(mod, "LOGS_DIR"):
            return
        try:
            mod.append_log(Path(mod.LOGS_DIR) / "agent_team.log", msg)
        except Exception:
            pass

    def is_quota_text(self, text: str) -> bool:
        """Return True if text indicates a rotatable OpenCode quota / 429 error."""
        if not text:
            return False
        mod = self._load_relay_api() if self.is_installed() else None
        if mod is not None and hasattr(mod, "is_quota_text"):
            try:
                return bool(mod.is_quota_text(text))
            except Exception:
                pass
        return bool(QUOTA_RE.search(text) and not NON_ROTATABLE_QUOTA_RE.search(text))

    def coordinated_rotate(self, owner: str = "agent-team") -> tuple[bool, str, bool]:
        """Rotate the VPS IPv6 /64 block with cross-process lock & deduplication."""
        if not self.is_active():
            return False, "opencode-relay is not active", False
        mod = self._load_relay_api()
        if mod is None:
            return False, f"relay_api.py not found in {self.client_dir}", False

        dedup_secs = self.rotate_dedup_secs()

        def _do_rotate() -> tuple[bool, str]:
            ok, detail, _data = mod.rotate()
            return bool(ok), str(detail)

        try:
            ok, detail, reused = mod.coordinated_rotate(
                owner=owner,
                dedup_secs=dedup_secs,
                rotate_fn=_do_rotate,
            )
            return bool(ok), str(detail), bool(reused)
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}", False

    def rebind_session(
        self,
        session_id: str,
        *,
        db_path: Path | None = None,
    ) -> tuple[bool, str]:
        """Reassign a rate-limited OpenCode session to a fresh project/session bucket."""
        if not session_id or not self.is_active():
            return False, "missing session_id or inactive relay"
        mod = self._load_projctl()
        if mod is None or not hasattr(mod, "rebind_session"):
            return False, f"projctl.py not found in {self.client_dir}"

        tag = self.rebind_tag()
        try:
            try:
                res = mod.rebind_session(session_id, tag, db_path=db_path)
            except TypeError:
                with _REBIND_LOCK:
                    original_db = getattr(mod, "DB_PATH", None)
                    try:
                        if db_path is not None:
                            mod.DB_PATH = db_path
                        res = mod.rebind_session(session_id, tag)
                    finally:
                        if db_path is not None and original_db is not None:
                            mod.DB_PATH = original_db
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"

        if res is None:
            return False, f"session {session_id} not found or dir unavailable"
        old_pid, new_pid, new_ses, _worktree = res
        ses_part = f", ses->{new_ses[:16]}" if new_ses else ""
        return True, f"proj {old_pid[:12]}->{new_pid[:12]}{ses_part}"

    def proxy_address(self) -> tuple[str, int]:
        cfg = self.load_relay_json()
        host = str(cfg.get("local_proxy_host", "127.0.0.1") or "127.0.0.1")
        port = int(cfg.get("local_proxy_port", 41987) or 41987)
        return host, port

    def proxy_reachable(self, timeout: float = 0.4) -> tuple[bool, str]:
        host, port = self.proxy_address()
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True, f"{host}:{port}"
        except OSError as exc:
            return False, f"{host}:{port} ({exc})"

    def opencode_uses_shim(self) -> tuple[bool, str]:
        """Check whether `opencode` in PATH resolves to opencode-shim.sh."""
        found = shutil.which("opencode")
        if not found:
            return False, "opencode not in PATH"
        try:
            resolved = str(Path(found).resolve())
        except OSError:
            resolved = found
        uses_shim = "opencode-shim.sh" in resolved or "opencode-relay" in found
        return uses_shim, f"{found} -> {resolved}" if resolved != found else found

    def live_status(self, *, timeout: float = 2.0) -> dict[str, Any]:
        """Return lightweight structured telemetry for Web UI / API consumers."""
        active = self.is_active()
        if not active:
            return {
                "installed": self.is_installed(),
                "active": False,
                "relay_dir": str(self.relay_dir),
            }
        proxy_ok, proxy_addr = self.proxy_reachable(timeout=0.3)
        uses_shim, _shim_desc = self.opencode_uses_shim()
        out: dict[str, Any] = {
            "installed": True,
            "active": True,
            "relay_dir": str(self.relay_dir),
            "proxy_ok": proxy_ok,
            "proxy_addr": proxy_addr,
            "uses_shim": uses_shim,
            "run_retry_enabled": (self.client_dir / "run_retry.py").is_file(),
            "block": "",
            "source": "",
            "free_blocks": None,
            "burnt_blocks": None,
            "capacity": None,
            "requests": None,
        }
        mod = self._load_relay_api()
        if mod is not None and hasattr(mod, "get_state"):
            try:
                state = mod.get_state(timeout=timeout)
                if isinstance(state, dict) and state.get("ok"):
                    stats = state.get("stats") if isinstance(state.get("stats"), dict) else {}
                    out["block"] = str(state.get("block") or "")
                    out["source"] = str(state.get("source") or "")
                    out["requests"] = state.get("requests")
                    out["free_blocks"] = stats.get("free_blocks")
                    out["burnt_blocks"] = stats.get("burnt_blocks")
                    out["capacity"] = stats.get("capacity")
            except Exception:
                pass
        return out
