"""Persistent, thread-safe run state and artifact storage."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_team.models import RunState

_SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def validate_run_id(run_id: str) -> str:
    """Validate that `run_id` is a safe single path segment (no traversal or separators)."""
    cleaned = str(run_id or "").strip()
    if (
        not cleaned
        or cleaned in (".", "..")
        or ".." in cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or "\x00" in cleaned
        or not _SAFE_RUN_ID_RE.match(cleaned)
    ):
        raise ValueError(f"Invalid run_id: {run_id!r}")
    return cleaned


def generate_run_id() -> str:
    """Create a sortable, collision-free run identifier."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    suffix = uuid.uuid4().hex[:6]
    return f"{stamp}-{suffix}"


class RunStore:
    """Manages `.agent-team/runs/<run-id>/` state JSON and audit logs."""

    def __init__(self, runs_root: Path) -> None:
        self.runs_root = runs_root.resolve()
        self._lock = threading.Lock()

    def run_dir(self, run_id: str) -> Path:
        safe_id = validate_run_id(run_id)
        target = (self.runs_root / safe_id).resolve()
        if target.parent != self.runs_root:
            raise ValueError(f"run_id escapes runs_root: {run_id!r}")
        return target

    def state_path(self, run_id: str) -> Path:
        return self.run_dir(run_id) / "run.json"

    def ensure_run_dirs(self, run_id: str) -> Path:
        base = self.run_dir(run_id)
        (base / "prompts").mkdir(parents=True, exist_ok=True)
        (base / "outputs").mkdir(parents=True, exist_ok=True)
        (base / "diffs").mkdir(parents=True, exist_ok=True)
        return base

    def save_state(self, state: RunState) -> Path:
        """Atomically persist RunState to run.json."""
        with self._lock:
            state.touch()
            rdir = self.ensure_run_dirs(state.run_id)
            target = rdir / "run.json"
            tmp = rdir / f"run.json.{os.getpid()}.{threading.get_ident()}.tmp"
            tmp.write_text(json.dumps(state.to_dict(), indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, target)
            return target

    def load_state(self, run_id: str) -> RunState:
        """Load an existing RunState from disk."""
        path = self.state_path(run_id)
        if not path.is_file():
            raise FileNotFoundError(f"Run '{run_id}' not found at {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return RunState.from_dict(data)

    def list_runs(self) -> list[RunState]:
        """Return all stored runs sorted newest-first."""
        if not self.runs_root.is_dir():
            return []
        runs: list[RunState] = []
        for entry in sorted(self.runs_root.iterdir(), reverse=True):
            state_file = entry / "run.json"
            if state_file.is_file():
                try:
                    runs.append(RunState.from_dict(json.loads(state_file.read_text(encoding="utf-8"))))
                except (json.JSONDecodeError, KeyError):
                    continue
        return runs

    def write_prompt(self, run_id: str, name: str, content: str) -> Path:
        rdir = self.ensure_run_dirs(run_id)
        path = rdir / "prompts" / f"{name}.md"
        path.write_text(content, encoding="utf-8")
        return path

    def write_output(self, run_id: str, name: str, content: str) -> Path:
        rdir = self.ensure_run_dirs(run_id)
        path = rdir / "outputs" / f"{name}.log"
        path.write_text(content, encoding="utf-8")
        return path

    def write_diff(self, run_id: str, name: str, diff_text: str) -> Path:
        rdir = self.ensure_run_dirs(run_id)
        path = rdir / "diffs" / f"{name}.patch"
        path.write_text(diff_text, encoding="utf-8")
        return path

    def write_json_artifact(self, run_id: str, filename: str, payload: Any) -> Path:
        rdir = self.ensure_run_dirs(run_id)
        path = rdir / filename
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return path
