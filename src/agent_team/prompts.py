"""Role prompt loading, isolated brief assembly, and structured JSON extraction."""

from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path
from typing import Any

from agent_team.models import ReviewResult, TaskSpec

FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)

_EXCLUDED_DIRS = {
    ".git",
    ".agent-team",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "target",
    "coverage",
}

_NOISE_FILENAMES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "uv.lock",
    "poetry.lock",
    "cargo.lock",
    "composer.lock",
    "gemfile.lock",
    "bun.lockb",
    "bun.lock",
}

_NOISE_SUFFIXES = (
    ".lock",
    ".min.js",
    ".min.css",
    ".map",
    ".snap",
    ".pyc",
    ".pyo",
    ".so",
    ".dylib",
    ".dll",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".pdf",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
)


def _is_noise_file(rel_path: str) -> bool:
    low = rel_path.lower()
    name = low.rsplit("/", 1)[-1]
    if name in _NOISE_FILENAMES:
        return True
    return low.endswith(_NOISE_SUFFIXES)


def collect_compact_tree(
    workdir: Path,
    *,
    max_files: int = 90,
    max_dirs: int = 30,
    max_per_dir: int = 10,
) -> str:
    """Build a token-efficient directory-grouped file tree for the Lead architect."""
    by_dir: dict[str, list[str]] = {}
    total_seen = 0
    truncated_total = False

    for path in sorted(workdir.rglob("*")):
        rel = path.relative_to(workdir)
        if any(part in _EXCLUDED_DIRS for part in rel.parts):
            continue
        if not path.is_file():
            continue
        rel_posix = rel.as_posix()
        if _is_noise_file(rel_posix):
            continue
        total_seen += 1
        if total_seen > max_files:
            truncated_total = True
            break
        parent = rel.parent.as_posix()
        key = "." if parent == "." else parent
        by_dir.setdefault(key, []).append(rel.name)

    if not by_dir:
        return "## Repo Tree\n(empty repository)"

    lines = ["## Repo Tree (compact)"]
    shown_dirs = 0
    for directory, names in by_dir.items():
        shown_dirs += 1
        if shown_dirs > max_dirs:
            lines.append(f"... (+{len(by_dir) - max_dirs} more dirs)")
            break
        prefix = "./" if directory == "." else f"{directory}/"
        if len(names) <= max_per_dir:
            lines.append(f"{prefix}: {', '.join(names)}")
        else:
            head = ", ".join(names[:max_per_dir])
            lines.append(f"{prefix}: {head} (+{len(names) - max_per_dir} more)")
    if truncated_total:
        lines.append("... (tree capped for token efficiency; use scout for deeper inspection)")
    return "\n".join(lines)


def compact_diff_for_review(diff_text: str, *, max_chars: int = 14_000) -> str:
    """Filter lockfiles/minified noise and fairly budget per-file code hunks for review."""
    raw = (diff_text or "").strip()
    if not raw:
        return "(empty diff)"

    sections: list[tuple[str, list[str], int, int, bool]] = []
    cur_path = ""
    cur_lines: list[str] = []
    adds = 0
    dels = 0

    def _flush() -> None:
        nonlocal cur_path, cur_lines, adds, dels
        if not cur_path and not cur_lines:
            return
        path = cur_path or "(diff)"
        sections.append((path, cur_lines, adds, dels, _is_noise_file(path)))
        cur_path = ""
        cur_lines = []
        adds = 0
        dels = 0

    for line in raw.splitlines():
        if line.startswith("diff --git "):
            _flush()
            parts = line.split()
            if len(parts) >= 4:
                cur_path = parts[3].removeprefix("b/")
            else:
                cur_path = line
            continue
        if line.startswith(("index ", "old mode ", "new mode ", "--- a/", "+++ b/", "--- /dev/null", "+++ /dev/null")):
            if line.startswith("+++ b/") and not cur_path:
                cur_path = line.removeprefix("+++ b/")
            continue
        if line.startswith("+") and not line.startswith("+++"):
            adds += 1
        elif line.startswith("-") and not line.startswith("---"):
            dels += 1
        cur_lines.append(line)
    _flush()

    if not sections:
        return raw[:max_chars] + ("\n... [diff truncated]" if len(raw) > max_chars else "")

    stat_lines = ["### Changed Files"]
    code_sections: list[tuple[str, list[str], int, int]] = []
    for path, body_lines, a_cnt, d_cnt, is_noise in sections:
        if is_noise:
            stat_lines.append(f"- {path} (+{a_cnt}/-{d_cnt}) [hunks omitted: generated/lockfile]")
        else:
            stat_lines.append(f"- {path} (+{a_cnt}/-{d_cnt})")
            code_sections.append((path, body_lines, a_cnt, d_cnt))

    header_block = "\n".join(stat_lines)
    if not code_sections:
        return header_block

    remaining = max(2_000, max_chars - len(header_block) - 120)
    per_file_floor = max(900, remaining // len(code_sections))

    rendered_blocks: list[str] = [header_block, ""]
    used = 0
    for idx, (path, body_lines, _a, _d) in enumerate(code_sections):
        files_left = len(code_sections) - idx
        fair_budget = max(per_file_floor, (remaining - used) // max(1, files_left))
        block_body = "\n".join(body_lines)
        if len(block_body) > fair_budget:
            # Prefer keeping hunk headers and +/- lines when a single file exceeds its budget
            compact_lines = [
                ln for ln in body_lines
                if ln.startswith(("@@", "+", "-", "Binary "))
            ]
            candidate = "\n".join(compact_lines)
            if len(candidate) <= fair_budget and candidate:
                block_body = candidate + "\n# [unchanged context trimmed]"
            else:
                block_body = block_body[:fair_budget] + "\n... [file diff truncated]"
        chunk = f"=== {path} ===\n{block_body}"
        rendered_blocks.append(chunk)
        used += len(chunk)
        if used >= remaining and idx + 1 < len(code_sections):
            omitted = len(code_sections) - idx - 1
            rendered_blocks.append(f"... [{omitted} more file(s) truncated; see stat above]")
            break

    return "\n".join(rendered_blocks)


class OutputParseError(ValueError):
    """Raised when an agent response does not contain valid expected JSON."""


def load_role_prompt(role: str, repo_root: Path, roles_dir: str = ".agent-team/roles") -> str:
    """Load a role prompt from project overrides first, falling back to packaged assets."""
    override_path = (repo_root / roles_dir / f"{role}.md").resolve()
    if override_path.is_file():
        return override_path.read_text(encoding="utf-8").strip()

    packaged = resources.files("agent_team").joinpath("assets", "roles", f"{role}.md")
    if packaged.is_file():
        return packaged.read_text(encoding="utf-8").strip()

    raise FileNotFoundError(f"Role prompt '{role}.md' not found in {override_path} or package assets.")


def collect_repo_snapshot(
    workdir: Path,
    scope_files: list[str] | None = None,
    max_file_bytes: int = 12_000,
    max_total_bytes: int = 40_000,
) -> str:
    """Build a bounded, context-isolated snapshot of repo structure and scoped files."""
    lines: list[str] = []
    excluded_dirs = {".git", ".agent-team", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}

    tracked: list[str] = []
    for path in sorted(workdir.rglob("*")):
        rel = path.relative_to(workdir)
        if any(part in excluded_dirs for part in rel.parts):
            continue
        if path.is_file():
            tracked.append(rel.as_posix())
            if len(tracked) >= 200:
                break

    lines.append("## Repository File Tree (partial, up to 200 files)")
    lines.extend(f"- {item}" for item in tracked)
    if not tracked:
        lines.append("- (empty repository)")

    if scope_files:
        total = 0
        lines.append("\n## Scoped File Contents")
        for rel_str in scope_files:
            candidate = (workdir / rel_str).resolve()
            try:
                candidate.relative_to(workdir.resolve())
            except ValueError:
                continue
            if not candidate.is_file():
                lines.append(f"\n### {rel_str}\n(file does not exist yet)")
                continue
            raw = candidate.read_bytes()
            if b"\x00" in raw[:512]:
                lines.append(f"\n### {rel_str}\n(binary file omitted)")
                continue
            snippet = raw[:max_file_bytes].decode("utf-8", errors="replace")
            if total + len(snippet) > max_total_bytes:
                lines.append(f"\n### {rel_str}\n(omitted: context byte budget reached)")
                continue
            total += len(snippet)
            truncated = "\n... [truncated]" if len(raw) > max_file_bytes else ""
            lines.append(f"\n### {rel_str}\n```\n{snippet}{truncated}\n```")

    return "\n".join(lines)


def build_lead_brief(
    role_prompt: str,
    goal: str,
    repo_snapshot: str,
    *,
    scout_brief: str = "",
) -> str:
    """Build a token-efficient isolated brief for the Lead planner."""
    scout_section = f"\n\n# Scout Findings (from cheap explorer)\n{scout_brief.strip()}" if scout_brief.strip() else ""
    return (
        f"{role_prompt}\n\n"
        f"# Objective\n{goal}\n\n"
        f"{repo_snapshot}{scout_section}\n\n"
        "# Output JSON (ONLY valid JSON)\n"
        "```json\n"
        "{\n"
        '  "plan_summary": "1-sentence plan",\n'
        '  "review_mode": "final",\n'
        '  "tasks": [\n'
        "    {\n"
        '      "id": "slug-id",\n'
        '      "worker_role": "backend",\n'
        '      "effort": "M",\n'
        '      "title": "Imperative title",\n'
        '      "description": "Self-contained instructions, contracts & edge cases",\n'
        '      "depends_on": [],\n'
        '      "scope_files": ["path/to/file.py"],\n'
        '      "acceptance_criteria": ["Observable check"],\n'
        '      "verify_cmds": []\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "```\n"
    )


def build_scout_brief(
    role_prompt: str,
    goal: str,
    questions: list[str],
    paths: list[str],
    repo_tree: str,
    *,
    answer_directly: bool = False,
) -> str:
    """Build a read-only exploration brief for a cheap Scout worker."""
    q_lines = "\n".join(f"- {q}" for q in questions) if questions else f"- Inspect relevant files for: {goal}"
    p_lines = "\n".join(f"- {p}" for p in paths) if paths else "- (auto-discover from tree)"
    mode_note = (
        "Answer the user's question directly in clear Spanish with exact file paths/symbols."
        if answer_directly
        else "Return a dense factual briefing (<= 2,200 chars) so the Team Lead can plan tasks without opening raw files."
    )
    return (
        f"{role_prompt}\n\n"
        f"# User Request\n{goal}\n\n"
        f"# Focus Questions\n{q_lines}\n\n"
        f"# Suggested Paths\n{p_lines}\n\n"
        f"{repo_tree}\n\n"
        f"# Deliverable\n{mode_note}\n"
    )


def build_spec_brief(role_prompt: str, goal: str, repo_snapshot: str) -> str:
    """Build the isolated brief for the pipeline Spec stage."""
    return (
        f"{role_prompt}\n\n"
        f"# Goal\n{goal}\n\n"
        f"{repo_snapshot}\n\n"
        "# Required Output Format\n"
        "Return ONLY a JSON object with this exact schema:\n"
        "```json\n"
        "{\n"
        '  "spec_markdown": "Concise technical specification in Markdown",\n'
        '  "scope_files": ["path/to/file.py"],\n'
        '  "acceptance_criteria": ["Observable requirement 1"],\n'
        '  "verify_cmds": []\n'
        "}\n"
        "```\n"
    )


def build_worker_brief(
    role_prompt: str,
    goal: str,
    task: TaskSpec,
    verify_cmds: list[str],
    spec_markdown: str = "",
    previous_feedback: str = "",
    previous_diff: str = "",
    include_http_file_protocol: bool = False,
    repo_snapshot: str = "",
) -> str:
    """Build a self-contained brief for a Worker or Escalator attempt."""
    sections = [
        role_prompt,
        f"# Overall Goal\n{goal}",
        f"# Assigned Task: {task.id} — {task.title}\n{task.description}",
    ]
    if spec_markdown.strip():
        sections.append(f"# Technical Specification\n{spec_markdown.strip()}")
    if task.scope_files:
        sections.append("# Target Files / Scope\n" + "\n".join(f"- {f}" for f in task.scope_files))
    if task.acceptance_criteria:
        sections.append(
            "# Acceptance Criteria\n" + "\n".join(f"- {c}" for c in task.acceptance_criteria)
        )
    if verify_cmds:
        sections.append(
            "# Objective Verification Commands\nYour changes MUST pass:\n"
            + "\n".join(f"- `{cmd}`" for cmd in verify_cmds)
        )
    if previous_feedback.strip():
        sections.append(
            "# Previous Attempt Failure / Review Feedback\n"
            "Fix every issue below before finishing:\n"
            f"{previous_feedback.strip()}"
        )
    if previous_diff.strip():
        clipped = previous_diff[:8000]
        sections.append(f"# Current Worktree Diff\n```diff\n{clipped}\n```")
    if repo_snapshot.strip():
        sections.append(repo_snapshot)

    if include_http_file_protocol:
        sections.append(
            "# Required File Edit Output Format (HTTP Mode)\n"
            "You cannot invoke local shell tools directly in this mode. Return ONLY a JSON object "
            "describing the exact file mutations to apply inside the worktree:\n"
            "```json\n"
            "{\n"
            '  "summary": "Brief description of changes made",\n'
            '  "files": [\n'
            "    {\n"
            '      "path": "relative/path/to/file.py",\n'
            '      "action": "write",\n'
            '      "content": "complete new file contents"\n'
            "    }\n"
            "  ]\n"
            "}\n"
            "```\n"
            "Valid actions are `write` (create/overwrite file) and `delete` (remove file). "
            "All paths MUST be relative to the repository root."
        )
    else:
        sections.append(
            "# Execution Instructions\n"
            "Apply the required code changes directly in the current working directory. "
            "Do not modify unrelated files or push git branches. At the end, provide a brief summary of what changed."
        )

    return "\n\n".join(sections) + "\n"


def build_reviewer_brief(
    role_prompt: str,
    goal: str,
    task: TaskSpec,
    diff_text: str,
    verify_summary: str,
) -> str:
    """Build a token-efficient fresh-context brief for the independent Reviewer."""
    compact_diff = compact_diff_for_review(diff_text, max_chars=14_000)

    criteria = (
        "\n".join(f"- {c}" for c in task.acceptance_criteria)
        if task.acceptance_criteria
        else "- Matches task contract cleanly without regressions"
    )
    return (
        f"{role_prompt}\n\n"
        f"# Goal\n{goal}\n\n"
        f"# Task: {task.id} — {task.title}\n{task.description[:1200]}\n\n"
        f"# Criteria\n{criteria}\n\n"
        f"# Verification\n{verify_summary}\n\n"
        f"# Diff\n```diff\n{compact_diff}\n```\n\n"
        "# Output JSON (ONLY valid JSON)\n"
        '```json\n{"approved": true, "summary": "1-sentence verdict", "issues": [], "suggestions": []}\n```\n'
    )


def build_final_reviewer_brief(
    role_prompt: str,
    goal: str,
    tasks: list[TaskSpec],
    diff_text: str,
    verify_summary: str,
) -> str:
    """Build a single integrated review brief covering all parallel worker tasks at once."""
    compact_diff = compact_diff_for_review(diff_text, max_chars=16_000)
    contract_lines: list[str] = []
    for t in tasks:
        crit = "; ".join(t.acceptance_criteria[:3]) if t.acceptance_criteria else t.title
        contract_lines.append(f"- `{t.id}` ({t.worker_role or 'worker'}): {t.title} — {crit[:180]}")
    contracts = "\n".join(contract_lines) or "- Match goal cleanly"

    return (
        f"{role_prompt}\n\n"
        f"# Goal\n{goal}\n\n"
        f"# Completed Task Contracts\n{contracts}\n\n"
        f"# Verification\n{verify_summary}\n\n"
        f"# Integrated Diff\n```diff\n{compact_diff}\n```\n\n"
        "# Output JSON (ONLY valid JSON)\n"
        '```json\n{"approved": true, "summary": "1-sentence verdict", "issues": [], "affected_tasks": []}\n```\n'
    )


def build_incremental_reviewer_brief(
    role_prompt: str,
    goal: str,
    previous_issues: list[str],
    fixup_diff: str,
    verify_summary: str,
) -> str:
    """Build a tiny incremental re-review brief checking only whether prior issues were fixed."""
    compact_diff = compact_diff_for_review(fixup_diff, max_chars=10_000)
    issues_txt = "\n".join(f"- {iss}" for iss in previous_issues) or "- (none listed)"
    return (
        f"{role_prompt}\n\n"
        f"# Goal\n{goal}\n\n"
        f"# Prior Blocking Issues to Verify Fixed\n{issues_txt}\n\n"
        f"# Verification\n{verify_summary}\n\n"
        f"# Incremental Fixup Diff\n```diff\n{compact_diff}\n```\n\n"
        "# Output JSON (ONLY valid JSON)\n"
        '```json\n{"approved": true, "summary": "1-sentence verdict", "issues": [], "affected_tasks": []}\n```\n'
    )


def build_judge_brief(
    role_prompt: str,
    goal: str,
    candidates: list[dict[str, Any]],
) -> str:
    """Build a fresh-context brief for the Tournament Judge."""
    blocks: list[str] = []
    for item in candidates:
        diff_snippet = str(item.get("diff", ""))[:10_000]
        blocks.append(
            f"## Candidate `{item['task_id']}` (agent: `{item['agent_name']}`)\n"
            f"- Verification passed: {item['verify_passed']}\n"
            f"- Verification summary: {item['verify_summary']}\n"
            f"- Diff:\n```diff\n{diff_snippet or '(empty diff)'}\n```"
        )

    joined = "\n\n".join(blocks)
    return (
        f"{role_prompt}\n\n"
        f"# Goal\n{goal}\n\n"
        f"# Candidates\n{joined}\n\n"
        "# Required Output Format\n"
        "Pick the single best candidate (preferring candidates that passed verification). "
        "Return ONLY a JSON object with this exact schema:\n"
        "```json\n"
        "{\n"
        '  "winner_task_id": "candidate-task-id",\n'
        '  "rationale": "Concrete technical reasons why this candidate won"\n'
        "}\n"
        "```\n"
    )


def extract_json_object(text: str) -> dict[str, Any]:
    """Extract the first valid JSON object from raw LLM output."""
    cleaned = text.strip()
    if not cleaned:
        raise OutputParseError("Agent returned empty output where JSON was expected.")

    # 1. Direct parse
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # 2. Fenced ```json ... ``` blocks
    for match in FENCED_JSON_RE.finditer(cleaned):
        try:
            parsed = json.loads(match.group(1))
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    # 3. Balanced scan using JSONDecoder.raw_decode
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(cleaned):
        if ch != "{":
            continue
        try:
            parsed, _ = decoder.raw_decode(cleaned[idx:])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    preview = cleaned[:300].replace("\n", " ")
    raise OutputParseError(f"Could not extract a JSON object from agent output: {preview!r}")


def parse_review_result(raw_text: str) -> ReviewResult:
    """Parse structured reviewer JSON into a ReviewResult."""
    payload = extract_json_object(raw_text)
    if "approved" not in payload:
        raise OutputParseError("Reviewer JSON missing required boolean field 'approved'.")
    return ReviewResult(
        approved=bool(payload["approved"]),
        summary=str(payload.get("summary", "")),
        issues=[str(i) for i in payload.get("issues", [])],
        suggestions=[str(s) for s in payload.get("suggestions", [])],
        affected_tasks=[str(t) for t in payload.get("affected_tasks", [])],
        raw_output=raw_text,
    )


def parse_plan_metadata(raw_text: str) -> dict[str, Any]:
    """Extract optional plan-level directives such as `review_mode` from Lead JSON."""
    payload = extract_json_object(raw_text)
    meta: dict[str, Any] = {}
    rm = str(payload.get("review_mode", "")).strip().lower()
    if rm in ("auto", "final", "per_task", "none"):
        meta["review_mode"] = rm
    return meta


def parse_task_plan(raw_text: str) -> tuple[str, list[TaskSpec]]:
    """Parse Lead planner JSON into (plan_summary, list[TaskSpec])."""
    payload = extract_json_object(raw_text)
    raw_tasks = payload.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise OutputParseError("Lead planner JSON must contain a non-empty 'tasks' list.")

    tasks: list[TaskSpec] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw_tasks, start=1):
        if not isinstance(item, dict):
            raise OutputParseError(f"Task #{idx} in planner output is not an object.")
        raw_id = str(item.get("id", f"task-{idx}")).strip()
        slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw_id).strip("-").lower() or f"task-{idx}"
        if slug in seen:
            raise OutputParseError(f"Duplicate task id '{slug}' in planner output.")
        seen.add(slug)
        normalized = dict(item)
        normalized["id"] = slug
        tasks.append(TaskSpec.from_dict(normalized))

    return str(payload.get("plan_summary", "")), tasks
