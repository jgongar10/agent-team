"""Readable tool action summaries, plan extraction, worktree file stats, and ETA estimation."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any

from agent_team import git_ops
from agent_team.models import RunState

EFFORT_MULTIPLIERS: dict[str, float] = {
    "S": 0.6,
    "M": 1.0,
    "L": 1.75,
}

DEFAULT_IMPL_SECONDS = 90.0
DEFAULT_VERIFY_SECONDS = 15.0
DEFAULT_REVIEW_SECONDS = 30.0
DEFAULT_MERGE_SECONDS = 3.0

_PLAN_TOOL_NAMES = frozenset(
    {
        "todowrite",
        "todo_write",
        "write_todos",
        "writetodos",
        "update_plan",
        "updateplan",
        "update_steps",
        "updatesteps",
        "set_plan",
        "task_plan",
    }
)

_READ_TOOLS = frozenset(
    {
        "read",
        "read_file",
        "view_file",
        "view_file_outline",
        "view_code_item",
        "cat",
        "open_file",
        "list_dir",
        "ls",
        "find_by_name",
        "glob",
        "listdir",
    }
)

_EDIT_TOOLS = frozenset(
    {
        "edit",
        "edit_file",
        "write",
        "write_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "apply_patch",
        "patch",
        "str_replace_editor",
        "create_file",
        "delete_file",
        "multiedit",
        "notebookedit",
    }
)

_SEARCH_TOOLS = frozenset(
    {
        "grep",
        "grep_search",
        "ripgrep",
        "search",
        "search_files",
        "codebase_search",
        "find",
        "search_web",
        "web_search",
        "websearch",
        "webfetch",
        "web_fetch",
    }
)

_COMMAND_TOOLS = frozenset(
    {
        "bash",
        "shell",
        "run_command",
        "execute",
        "exec",
        "terminal",
        "command",
        "run_shell_command",
    }
)

_PATH_KEYS = (
    "path",
    "file_path",
    "filePath",
    "Path",
    "TargetFile",
    "AbsolutePath",
    "DirectoryPath",
    "SearchPath",
    "filename",
    "file",
    "target",
)

_CMD_KEYS = ("command", "CommandLine", "cmd", "script")
_QUERY_KEYS = ("pattern", "query", "Query", "regex", "Pattern", "glob", "url")

_CD_PREFIX_RE = re.compile(r"^\s*cd\s+[^&;]+\s*&&\s*")


def parse_iso_timestamp(iso_str: str) -> float | None:
    """Parse an ISO-8601 UTC timestamp into POSIX epoch seconds."""
    raw = str(iso_str or "").strip()
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def normalize_effort(raw: Any) -> str:
    """Normalize an optional task effort size to 'S', 'M', 'L', or ''."""
    val = str(raw or "").strip().upper()
    if val in ("S", "SMALL", "LOW", "XS"):
        return "S"
    if val in ("M", "MEDIUM", "MED", "NORMAL"):
        return "M"
    if val in ("L", "LARGE", "HIGH", "XL"):
        return "L"
    return ""


def _short_path(raw: str) -> str:
    text = str(raw or "").strip().replace("\\", "/").rstrip("/")
    if not text:
        return ""
    parts = [p for p in text.split("/") if p and p != "."]
    if not parts:
        return text
    if len(parts) == 1:
        return parts[0]
    tail = f"{parts[-2]}/{parts[-1]}"
    if len(tail) <= 36:
        return tail
    return parts[-1]


def _short_command(raw: str, max_len: int = 40) -> str:
    cmd = " ".join(str(raw or "").split())
    cmd = _CD_PREFIX_RE.sub("", cmd).strip()
    if len(cmd) <= max_len:
        return cmd
    return cmd[: max_len - 1].rstrip() + "…"


def _short_query(raw: str, max_len: int = 30) -> str:
    text = " ".join(str(raw or "").split()).strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip() + "…"


def _first_param(params: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        val = params.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def extract_plan_steps(tool_entry: dict[str, Any]) -> list[dict[str, str]] | None:
    """Extract normalized checklist steps from todo/plan tool invocations when present."""
    name = str(tool_entry.get("name") or "").strip().lower()
    norm_name = re.sub(r"[^a-z0-9_]+", "", name)
    params = tool_entry.get("parameters")
    if not isinstance(params, dict):
        return None

    is_plan_tool = norm_name in _PLAN_TOOL_NAMES or ("todo" in norm_name) or (
        norm_name.endswith("plan") and any(k in params for k in ("steps", "plan", "todos", "items"))
    )
    if not is_plan_tool:
        return None

    raw_items: Any = None
    for key in ("todos", "steps", "plan", "items", "tasks"):
        candidate = params.get(key)
        if isinstance(candidate, list):
            raw_items = candidate
            break
    if not isinstance(raw_items, list) or not raw_items:
        return None

    steps: list[dict[str, str]] = []
    for item in raw_items[:20]:
        if isinstance(item, str) and item.strip():
            steps.append({"title": item.strip()[:120], "status": "pending"})
            continue
        if not isinstance(item, dict):
            continue
        title = str(
            item.get("content")
            or item.get("title")
            or item.get("step")
            or item.get("activeForm")
            or item.get("text")
            or item.get("description")
            or ""
        ).strip()
        if not title:
            continue
        raw_status = str(item.get("status") or item.get("state") or "pending").strip().lower()
        if raw_status in ("completed", "done", "finished", "passed", "skipped", "cancelled"):
            norm_status = "done"
        elif raw_status in ("in_progress", "in-progress", "running", "active", "working"):
            norm_status = "in_progress"
        else:
            norm_status = "pending"
        steps.append({"title": title[:120], "status": norm_status})

    return steps or None


def format_tool_action(tool_entry: dict[str, Any]) -> dict[str, Any]:
    """Translate a raw tool call into concise active/past Spanish summaries."""
    raw_name = str(tool_entry.get("name") or "tool").strip()
    low = raw_name.lower()
    norm = re.sub(r"[^a-z0-9_]+", "", low)
    params = tool_entry.get("parameters") if isinstance(tool_entry.get("parameters"), dict) else {}
    state = str(tool_entry.get("state") or "DONE").upper()
    has_error = bool(tool_entry.get("error")) or state in ("ERROR", "FAILED")

    plan_steps = extract_plan_steps(tool_entry)
    if plan_steps:
        done = sum(1 for s in plan_steps if s["status"] == "done")
        active_step = next((s["title"] for s in plan_steps if s["status"] == "in_progress"), "")
        target = active_step or f"{done}/{len(plan_steps)} pasos"
        return {
            "kind": "plan",
            "active": f"Plan ({done}/{len(plan_steps)}): {_short_query(active_step, 34)}"
            if active_step
            else f"Actualizando plan ({done}/{len(plan_steps)})",
            "past": f"Plan actualizado ({done}/{len(plan_steps)})",
            "target": target,
            "is_mutating": False,
            "ok": not has_error,
            "plan_steps": plan_steps,
        }

    path_val = _short_path(_first_param(params, _PATH_KEYS))
    cmd_val = _short_command(_first_param(params, _CMD_KEYS))
    query_val = _short_query(_first_param(params, _QUERY_KEYS))

    if norm in _EDIT_TOOLS or any(tok in norm for tok in ("edit", "write", "patch", "replace", "delete")):
        is_delete = "delete" in norm or "remove" in norm
        is_create = "write" in norm or "create" in norm
        if is_delete:
            act = f"Eliminando {path_val}" if path_val else "Eliminando archivo"
            past = f"Eliminó {path_val}" if path_val else "Eliminó archivo"
        elif is_create and "edit" not in norm:
            act = f"Escribiendo {path_val}" if path_val else "Escribiendo archivo"
            past = f"Escribió {path_val}" if path_val else "Escribió archivo"
        else:
            act = f"Editando {path_val}" if path_val else "Editando archivo"
            past = f"Editó {path_val}" if path_val else "Editó archivo"
        return {
            "kind": "edit",
            "active": act,
            "past": past,
            "target": path_val,
            "is_mutating": True,
            "ok": not has_error,
        }

    if norm in _COMMAND_TOOLS or any(tok in norm for tok in ("bash", "shell", "command", "exec", "terminal")):
        act = f"Ejecutando {cmd_val}" if cmd_val else "Ejecutando comando"
        past = f"Ejecutó {cmd_val}" if cmd_val else "Ejecutó comando"
        return {
            "kind": "command",
            "active": act,
            "past": past,
            "target": cmd_val,
            "is_mutating": True,
            "ok": not has_error,
        }

    if norm in _SEARCH_TOOLS or any(tok in norm for tok in ("grep", "search", "find")):
        if query_val:
            act = f"Buscando «{query_val}»"
            past = f"Buscó «{query_val}»"
        elif path_val:
            act = f"Buscando en {path_val}"
            past = f"Buscó en {path_val}"
        else:
            act = "Buscando en el repo"
            past = "Buscó en el repo"
        return {
            "kind": "search",
            "active": act,
            "past": past,
            "target": query_val or path_val,
            "is_mutating": False,
            "ok": not has_error,
        }

    if norm in _READ_TOOLS or any(tok in norm for tok in ("read", "view", "list", "glob")):
        if norm in ("list_dir", "ls", "listdir", "glob", "find_by_name"):
            act = f"Explorando {path_val}" if path_val else "Explorando archivos"
            past = f"Exploró {path_val}" if path_val else "Exploró archivos"
        else:
            act = f"Leyendo {path_val}" if path_val else "Leyendo archivo"
            past = f"Leyó {path_val}" if path_val else "Leyó archivo"
        return {
            "kind": "read",
            "active": act,
            "past": past,
            "target": path_val,
            "is_mutating": False,
            "ok": not has_error,
        }

    target = path_val or cmd_val or query_val
    act = f"{raw_name}: {target}" if target else f"Usando {raw_name}"
    past = f"{raw_name}: {target}" if target else raw_name
    return {
        "kind": "tool",
        "active": act,
        "past": past,
        "target": target,
        "is_mutating": False,
        "ok": not has_error,
    }


def collect_worktree_file_stats(
    worktree_path: Path | str,
    *,
    base_ref: str = "HEAD",
    max_files: int = 20,
) -> dict[str, Any]:
    """Return compact per-file +/- stats for modified & untracked files in a worktree."""
    empty = {"files": [], "file_count": 0, "additions": 0, "deletions": 0}
    if not worktree_path:
        return empty
    wt = Path(worktree_path)
    if not wt.is_dir():
        return empty

    ref = base_ref or "HEAD"
    proc = git_ops.run_git(wt, ["diff", "--numstat", ref], check=False)
    by_path: dict[str, tuple[int, int]] = {}
    if proc.returncode == 0:
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            added, deleted, rel = parts[0], parts[1], parts[2].strip()
            if not rel:
                continue
            by_path[rel] = (
                int(added) if added.isdigit() else 0,
                int(deleted) if deleted.isdigit() else 0,
            )

    untracked_proc = git_ops.run_git(
        wt, ["ls-files", "--others", "--exclude-standard"], check=False
    )
    if untracked_proc.returncode == 0:
        for rel in [ln.strip() for ln in untracked_proc.stdout.splitlines() if ln.strip()]:
            if rel in by_path:
                continue
            fpath = wt / rel
            if not fpath.is_file():
                continue
            add_lines = 0
            try:
                raw = fpath.read_bytes()
                if b"\x00" not in raw[:512] and len(raw) <= 500_000:
                    add_lines = len(raw.splitlines())
            except OSError:
                add_lines = 0
            by_path[rel] = (add_lines, 0)

    if not by_path:
        return empty

    items = [
        {"path": p, "additions": a, "deletions": d}
        for p, (a, d) in sorted(by_path.items())
    ]
    total_add = sum(x["additions"] for x in items)
    total_del = sum(x["deletions"] for x in items)
    return {
        "files": items[:max_files],
        "file_count": len(items),
        "additions": total_add,
        "deletions": total_del,
    }


def format_file_stats_brief(file_stats: dict[str, Any] | None) -> str:
    """Render compact summary like '3 archivos · +84/-12'."""
    if not isinstance(file_stats, dict):
        return ""
    count = int(file_stats.get("file_count") or 0)
    if count <= 0:
        return ""
    adds = int(file_stats.get("additions") or 0)
    dels = int(file_stats.get("deletions") or 0)
    noun = "archivo" if count == 1 else "archivos"
    if adds or dels:
        return f"{count} {noun} · +{adds}/-{dels}"
    return f"{count} {noun}"


def _quantile(values: list[float], q: float) -> float:
    ordered = sorted(v for v in values if v > 0.0)
    if not ordered:
        return 0.0
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * max(0.0, min(1.0, q))
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    frac = pos - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


@dataclass
class DurationStats:
    """Historical task attempt durations extracted from recorded runs."""

    overall: list[float] = field(default_factory=list)
    by_agent: dict[str, list[float]] = field(default_factory=dict)
    by_role: dict[str, list[float]] = field(default_factory=dict)
    verify_seconds: float = DEFAULT_VERIFY_SECONDS
    review_seconds: float = DEFAULT_REVIEW_SECONDS

    def expected_attempt_seconds(
        self,
        *,
        agent_name: str = "",
        worker_role: str = "",
        effort: str = "",
    ) -> float:
        """Estimate typical duration (P50) for one task attempt."""
        samples: list[float] = []
        if agent_name and len(self.by_agent.get(agent_name, [])) >= 2:
            samples = self.by_agent[agent_name]
        elif worker_role and len(self.by_role.get(worker_role, [])) >= 2:
            samples = self.by_role[worker_role]
        elif self.overall:
            samples = self.overall

        base = _quantile(samples, 0.5) if samples else DEFAULT_IMPL_SECONDS
        mult = EFFORT_MULTIPLIERS.get(normalize_effort(effort), 1.0)
        return round(max(1.0, base * mult), 1)


def load_duration_stats(runs: list[RunState], *, max_runs: int = 25) -> DurationStats:
    """Compute historical duration buckets from recent RunState records."""
    stats = DurationStats()
    for run in runs[:max_runs]:
        for ts in run.tasks.values():
            wrole = (ts.spec.worker_role or "").strip().lower()
            for att in ts.attempts:
                dur = float(att.duration_seconds or 0.0)
                if dur <= 0.05:
                    continue
                if att.status == "passed":
                    stats.overall.append(dur)
                    if att.agent_name:
                        stats.by_agent.setdefault(att.agent_name, []).append(dur)
                    if wrole:
                        stats.by_role.setdefault(wrole, []).append(dur)
    return stats


def estimate_worker_eta(
    *,
    status: str,
    phase: str,
    elapsed_seconds: float,
    phase_elapsed_seconds: float = 0.0,
    expected_seconds: float = DEFAULT_IMPL_SECONDS,
    plan_steps: list[dict[str, Any]] | None = None,
    has_verify: bool = False,
    per_task_review: bool = False,
    verify_expected: float = DEFAULT_VERIFY_SECONDS,
    review_expected: float = DEFAULT_REVIEW_SECONDS,
) -> dict[str, Any]:
    """Compute an honest ETA estimate for a single worker.

    Returns `{expected_seconds, remaining_seconds, overtime}`.
    When elapsed exceeds expected duration by >15%, `remaining_seconds` becomes `None`
    and `overtime` becomes `True` so the UI never freezes on a fake `0s` countdown.
    """
    st = (status or "idle").lower()
    ph = (phase or st).lower()
    elapsed = max(0.0, float(elapsed_seconds or 0.0))
    phase_elapsed = max(0.0, float(phase_elapsed_seconds or 0.0))
    base_expected = max(1.0, float(expected_seconds or DEFAULT_IMPL_SECONDS))

    if st in ("completed", "failed", "cancelled", "blocked"):
        return {
            "expected_seconds": round(base_expected, 1),
            "remaining_seconds": 0.0,
            "overtime": False,
        }

    tail_verify = verify_expected if has_verify else 0.0
    tail_review = review_expected if per_task_review else 0.0

    if st in ("idle", "pending") and ph in ("", "idle", "pending"):
        total_est = round(base_expected + tail_verify + tail_review, 1)
        return {
            "expected_seconds": total_est,
            "remaining_seconds": total_est,
            "overtime": False,
        }

    if ph == "merging":
        rem = max(1.0, DEFAULT_MERGE_SECONDS - phase_elapsed)
        return {
            "expected_seconds": round(max(elapsed + rem, base_expected), 1),
            "remaining_seconds": round(rem, 1),
            "overtime": False,
        }

    if ph == "reviewing" or st == "reviewing":
        if phase_elapsed > review_expected * 1.35:
            return {
                "expected_seconds": round(base_expected + tail_verify + review_expected, 1),
                "remaining_seconds": None,
                "overtime": True,
            }
        rem = max(2.0, review_expected - phase_elapsed) + DEFAULT_MERGE_SECONDS
        return {
            "expected_seconds": round(elapsed + rem, 1),
            "remaining_seconds": round(rem, 1),
            "overtime": False,
        }

    if ph == "verifying" or st == "verifying":
        if phase_elapsed > verify_expected * 1.5:
            return {
                "expected_seconds": round(base_expected + verify_expected + tail_review, 1),
                "remaining_seconds": None,
                "overtime": True,
            }
        rem = max(2.0, verify_expected - phase_elapsed) + tail_review + DEFAULT_MERGE_SECONDS
        return {
            "expected_seconds": round(elapsed + rem, 1),
            "remaining_seconds": round(rem, 1),
            "overtime": False,
        }

    # Implementing / thinking / running_tool
    impl_expected = base_expected
    if plan_steps and len(plan_steps) >= 2:
        total_steps = len(plan_steps)
        done_steps = sum(1 for s in plan_steps if str(s.get("status", "")).lower() == "done")
        if 0 < done_steps < total_steps and elapsed >= 3.0:
            step_projected = elapsed * (total_steps / done_steps)
            impl_expected = 0.65 * step_projected + 0.35 * base_expected

    total_expected = impl_expected + tail_verify + tail_review
    if elapsed > total_expected * 1.15:
        return {
            "expected_seconds": round(total_expected, 1),
            "remaining_seconds": None,
            "overtime": True,
        }

    rem = max(3.0, total_expected - elapsed)
    return {
        "expected_seconds": round(total_expected, 1),
        "remaining_seconds": round(rem, 1),
        "overtime": False,
    }


def estimate_dag_remaining_seconds(
    tasks: list[dict[str, Any]],
    *,
    max_parallel: int = 6,
    final_review_pending: bool = False,
    final_review_seconds: float = DEFAULT_REVIEW_SECONDS,
) -> dict[str, Any]:
    """Estimate remaining wall-clock time for a DAG respecting dependencies & max_parallel.

    Each item in `tasks` expects:
      task_id, status, depends_on, expected_seconds, remaining_seconds, duration_seconds, overtime
    """
    if not tasks:
        return {
            "estimated_remaining_seconds": 0.0,
            "estimated_total_seconds": 0.0,
            "overtime": False,
        }

    slots = max(1, int(max_parallel or 1))

    # Recalibrate pending estimates using completed tasks from this run when available
    completed_actual = 0.0
    completed_expected = 0.0
    for item in tasks:
        if item.get("status") == "completed":
            dur = float(item.get("duration_seconds") or 0.0)
            exp = float(item.get("expected_seconds") or 0.0)
            if dur > 0.05 and exp > 0.05:
                completed_actual += dur
                completed_expected += exp

    pace_ratio = 1.0
    if completed_expected > 0.0:
        pace_ratio = max(0.4, min(2.5, completed_actual / completed_expected))

    # Build remaining work items for greedy topological list scheduling
    rem_by_id: dict[str, float] = {}
    deps_by_id: dict[str, list[str]] = {}
    state_by_id: dict[str, str] = {}
    any_overtime = False

    for item in tasks:
        tid = str(item["task_id"])
        st = str(item.get("status") or "pending").lower()
        state_by_id[tid] = st
        deps_by_id[tid] = [str(d) for d in item.get("depends_on") or []]
        if st in ("completed", "failed", "cancelled", "blocked"):
            rem_by_id[tid] = 0.0
            continue
        if item.get("overtime"):
            any_overtime = True
        if st in ("running", "working", "thinking", "running_tool", "verifying", "reviewing"):
            rem = item.get("remaining_seconds")
            if rem is None:
                exp = float(item.get("expected_seconds") or DEFAULT_IMPL_SECONDS)
                rem_by_id[tid] = max(10.0, exp * 0.25)
            else:
                rem_by_id[tid] = max(1.0, float(rem))
        else:
            exp = float(item.get("expected_seconds") or DEFAULT_IMPL_SECONDS)
            rem_by_id[tid] = max(1.0, exp * pace_ratio)

    # Simulate execution from t=0: running tasks occupy slots immediately
    finish_time: dict[str, float] = {}
    in_flight: list[tuple[float, str]] = []
    pending: set[str] = set()

    for tid, st in state_by_id.items():
        if st in ("completed", "failed", "cancelled", "blocked"):
            finish_time[tid] = 0.0
        elif st in ("running", "working", "thinking", "running_tool", "verifying", "reviewing"):
            ft = rem_by_id[tid]
            finish_time[tid] = ft
            in_flight.append((ft, tid))
        else:
            pending.add(tid)

    now_t = 0.0
    guard = len(tasks) * 4 + 10
    while (pending or in_flight) and guard > 0:
        guard -= 1
        # Schedule ready pending tasks into available slots
        ready = sorted(
            [
                tid
                for tid in pending
                if all(dep in finish_time and finish_time[dep] <= now_t for dep in deps_by_id.get(tid, []))
            ],
            key=lambda tid: -rem_by_id.get(tid, 0.0),
        )
        while ready and len(in_flight) < slots:
            tid = ready.pop(0)
            pending.remove(tid)
            ft = now_t + rem_by_id[tid]
            finish_time[tid] = ft
            in_flight.append((ft, tid))

        if not in_flight:
            # Defensive break for unexpected unschedulable pending tasks
            break

        next_t = min(ft for ft, _ in in_flight)
        now_t = max(now_t, next_t)
        in_flight = [(ft, tid) for ft, tid in in_flight if ft > now_t + 1e-9]

    dag_remaining = max(finish_time.values(), default=0.0)
    if final_review_pending:
        dag_remaining += max(5.0, float(final_review_seconds or DEFAULT_REVIEW_SECONDS))

    only_running_and_overtime = (
        any_overtime
        and not any(
            st in ("pending", "idle") for st in state_by_id.values()
        )
        and not final_review_pending
    )

    return {
        "estimated_remaining_seconds": None if only_running_and_overtime else round(dag_remaining, 1),
        "estimated_total_seconds": round(
            completed_actual + dag_remaining, 1
        ),
        "overtime": only_running_and_overtime,
    }
