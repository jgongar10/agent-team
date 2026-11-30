"""Role prompt loading, isolated brief assembly, and structured JSON extraction."""

from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path
from typing import Any

from agent_team.models import ReviewResult, TaskSpec

FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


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


def build_lead_brief(role_prompt: str, goal: str, repo_snapshot: str) -> str:
    """Build the isolated brief for the Lead planner."""
    return (
        f"{role_prompt}\n\n"
        f"# Objective\n{goal}\n\n"
        f"{repo_snapshot}\n\n"
        "# Required Output Format\n"
        "Return ONLY a JSON object with this exact schema:\n"
        "```json\n"
        "{\n"
        '  "plan_summary": "short architectural summary",\n'
        '  "tasks": [\n'
        "    {\n"
        '      "id": "slug-task-id",\n'
        '      "title": "Short imperative task title",\n'
        '      "description": "Concrete implementation instructions with full context",\n'
        '      "depends_on": [],\n'
        '      "scope_files": ["path/to/file.py"],\n'
        '      "acceptance_criteria": ["Observable requirement 1"],\n'
        '      "verify_cmds": []\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "```\n"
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
    """Build a fresh-context brief for the independent Reviewer."""
    clipped_diff = diff_text[:24_000]
    if len(diff_text) > 24_000:
        clipped_diff += "\n... [diff truncated]"

    criteria = (
        "\n".join(f"- {c}" for c in task.acceptance_criteria)
        if task.acceptance_criteria
        else "- Matches task description cleanly without regressions"
    )
    return (
        f"{role_prompt}\n\n"
        f"# Overall Goal\n{goal}\n\n"
        f"# Task Contract: {task.id} — {task.title}\n{task.description}\n\n"
        f"# Acceptance Criteria\n{criteria}\n\n"
        f"# Verification Result\n{verify_summary}\n\n"
        f"# Diff to Review\n```diff\n{clipped_diff or '(empty diff)'}\n```\n\n"
        "# Required Output Format\n"
        "Return ONLY a JSON object with this exact schema:\n"
        "```json\n"
        "{\n"
        '  "approved": true,\n'
        '  "summary": "Concise review verdict",\n'
        '  "issues": ["Blocking issue if approved is false"],\n'
        '  "suggestions": ["Optional non-blocking improvement"]\n'
        "}\n"
        "```\n"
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
        raw_output=raw_text,
    )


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
