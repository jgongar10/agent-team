"""Offline tests for worker/escalator task prompt rendering and role assets."""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import agent_team
from agent_team.models import AgentSpec, TaskSpec, TeamConfig
from agent_team.presets import Orchestrator
from agent_team.scheduler import render_escalation_context, render_task_prompt

ROLE_TEXT = "# Role: Execution Worker\n\nYou are an Execution Worker.\n"

VERIFIER_HEADING = "## Previous attempt: verifier output"
DIFF_HEADING = "## Previous attempt: diff"


def _full_task() -> TaskSpec:
    """Build a fully populated TaskSpec covering every task contract field."""
    return TaskSpec(
        id="implement-parser",
        title="Implement the parser module",
        description="Build a deterministic parser for the sample record format.",
        depends_on=["bootstrap-project"],
        scope_files=["src/parser.py", "tests/test_parser.py"],
        acceptance_criteria=[
            "Parser returns one structured record per fixture line.",
            "Invalid input raises a clear ValueError with the offending line.",
        ],
        verify_cmds=[
            "python3 -m unittest tests.test_parser",
            "python3 -m compileall src",
        ],
        worker_role="backend",
        effort="M",
    )


def _init_temp_git_repo(root: Path) -> Path:
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test Bot"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(root), check=True)
    (root / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
    subprocess.run(["git", "commit", "-m", "initial commit"], cwd=str(root), check=True, capture_output=True)
    return root


class RenderTaskPromptTests(unittest.TestCase):
    def test_full_task_contract_contains_role_and_every_field(self) -> None:
        task = _full_task()
        prompt = render_task_prompt(ROLE_TEXT, task)

        self.assertTrue(prompt.startswith(ROLE_TEXT.strip()))
        self.assertIn("## Task contract", prompt)
        self.assertIn(f"- id: {task.id}", prompt)
        self.assertIn(f"- title: {task.title}", prompt)
        self.assertIn(f"- description: {task.description}", prompt)
        self.assertIn(f"- worker_role: {task.worker_role}", prompt)
        self.assertIn(f"- effort: {task.effort}", prompt)
        self.assertIn(f"- depends_on: {task.depends_on[0]}", prompt)
        for path in task.scope_files:
            with self.subTest(scope_file=path):
                self.assertIn(f"  - {path}", prompt)
        for criterion in task.acceptance_criteria:
            with self.subTest(acceptance_criterion=criterion):
                self.assertIn(f"  - {criterion}", prompt)
        for verify_cmd in task.verify_cmds:
            with self.subTest(verify_cmd=verify_cmd):
                self.assertIn(f"  - `{verify_cmd}`", prompt)

    def test_empty_optional_fields_produce_no_empty_headings_or_none(self) -> None:
        task = TaskSpec(
            id="minimal-task",
            title="Minimal task",
            description="Only the required task fields are populated.",
        )
        prompt = render_task_prompt("", task)

        self.assertIn("## Task contract", prompt)
        self.assertIn("- id: minimal-task", prompt)
        self.assertNotIn("None", prompt)
        self.assertIsNone(re.search(r"(?m)^- [a-z_]+:\s*$", prompt))
        for field in ("depends_on:", "scope_files:", "acceptance_criteria:", "verify_cmds:"):
            with self.subTest(field=field):
                self.assertNotIn(f"- {field}", prompt)

    def test_whitespace_only_optional_fields_are_omitted(self) -> None:
        task = TaskSpec(
            id="blank-optionals",
            title="Blank optional fields",
            description="Optional fields contain only whitespace.",
            depends_on=["", "   "],
            scope_files=["", "  "],
            acceptance_criteria=["   "],
            verify_cmds=["  "],
            worker_role="   ",
            effort=" ",
        )
        prompt = render_task_prompt("   ", task)

        self.assertIn("## Task contract", prompt)
        self.assertNotIn("None", prompt)
        self.assertIsNone(re.search(r"(?m)^- [a-z_]+:\s*$", prompt))
        for field in (
            "depends_on:",
            "scope_files:",
            "acceptance_criteria:",
            "verify_cmds:",
            "worker_role:",
            "effort:",
        ):
            with self.subTest(field=field):
                self.assertNotIn(f"- {field}", prompt)

    def test_feedback_appears_only_when_provided(self) -> None:
        task = _full_task()
        without_feedback = render_task_prompt(ROLE_TEXT, task)
        self.assertNotIn("## Feedback", without_feedback)

        blank_feedback = render_task_prompt(ROLE_TEXT, task, feedback="   \n  ")
        self.assertNotIn("## Feedback", blank_feedback)

        feedback = "The previous attempt failed verify_cmds; fix the parser edge case."
        with_feedback = render_task_prompt(ROLE_TEXT, task, feedback=feedback)
        self.assertIn(f"## Feedback\n{feedback}", with_feedback)

    def test_escalation_context_is_appended_verbatim(self) -> None:
        task = _full_task()
        context = f"{VERIFIER_HEADING}\n```\nAssertionError: boom\n```"
        prompt = render_task_prompt(ROLE_TEXT, task, escalation_context=context)

        self.assertTrue(prompt.endswith(context))
        self.assertIn(context, prompt)

        ignored = render_task_prompt(ROLE_TEXT, task, escalation_context="  \n\t ")
        self.assertNotIn(VERIFIER_HEADING, ignored)

    def test_escalation_context_is_empty_for_blank_inputs(self) -> None:
        self.assertEqual(render_escalation_context("", ""), "")
        self.assertEqual(render_escalation_context("   ", "\n\t "), "")


class RenderEscalationContextTests(unittest.TestCase):
    def test_both_previous_attempt_sections_are_rendered_when_given(self) -> None:
        verifier_output = "EXIT 1\nAssertionError: expected 3 records, got 2"
        diff = "diff --git a/src/parser.py b/src/parser.py\n+incomplete implementation"
        context = render_escalation_context(verifier_output, diff)

        self.assertIn(VERIFIER_HEADING, context)
        self.assertIn(DIFF_HEADING, context)
        self.assertIn(verifier_output, context)
        self.assertIn("+incomplete implementation", context)

        verifier_only = render_escalation_context(verifier_output, "")
        self.assertIn(VERIFIER_HEADING, verifier_only)
        self.assertNotIn(DIFF_HEADING, verifier_only)

        diff_only = render_escalation_context("", diff)
        self.assertIn(DIFF_HEADING, diff_only)
        self.assertNotIn(VERIFIER_HEADING, diff_only)

    def test_truncation_keeps_the_tail_and_marks_the_drop(self) -> None:
        head = "HEAD_SENTINEL " + ("x" * 500)
        tail = "TAIL_SENTINEL"
        context = render_escalation_context(f"{head}\n{tail}", "", max_chars=60)

        self.assertIn("[... truncated ", context)
        self.assertIn("truncated", context)
        self.assertIn(tail, context)
        self.assertNotIn("HEAD_SENTINEL", context)
        self.assertTrue(context.endswith(f"{tail}\n```"))

        long_diff = f"DIFF_HEAD_SENTINEL\n{('y' * 500)}\nDIFF_TAIL_SENTINEL"
        diff_context = render_escalation_context("", long_diff, max_chars=60)
        self.assertIn(DIFF_HEADING, diff_context)
        self.assertIn("truncated", diff_context)
        self.assertIn("DIFF_TAIL_SENTINEL", diff_context)
        self.assertNotIn("DIFF_HEAD_SENTINEL", diff_context)

    def test_short_inputs_are_not_truncated(self) -> None:
        context = render_escalation_context(
            "short verifier failure",
            "diff --git a/file.txt b/file.txt\n+ok",
            max_chars=10_000,
        )
        self.assertNotIn("truncated", context)
        self.assertIn("short verifier failure", context)
        self.assertIn("+ok", context)


class PackagedRolePromptTests(unittest.TestCase):
    def test_worker_and_escalator_roles_require_mandatory_output_format(self) -> None:
        roles_dir = Path(agent_team.__file__).resolve().parent / "assets" / "roles"
        for role in ("worker", "escalator"):
            with self.subTest(role=role):
                text = (roles_dir / f"{role}.md").read_text(encoding="utf-8")
                self.assertIn("## Output format (mandatory)", text)
                self.assertNotIn("{", text)
                self.assertNotIn("}", text)


class MockEscalationPromptTests(unittest.TestCase):
    def test_escalator_prompt_includes_previous_attempt_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_temp_git_repo(Path(tmp))
            verify_cmd = (
                f"{sys.executable} -c "
                '"import pathlib, sys; p = pathlib.Path(\'target.txt\'); '
                'sys.exit(0 if p.is_file() and \'FIXED_BY_ESCALATOR\' in p.read_text() else 1)"'
            )
            cfg = TeamConfig(
                preset="lead-workers",
                max_parallel=1,
                max_attempts=2,
                escalate_after=1,
                review_enabled=False,
                verify_cmds=[verify_cmd],
                roles={
                    "lead": "lead_mock",
                    "worker": "weak_worker",
                    "escalator": "strong_escalator",
                },
                agents={
                    "lead_mock": AgentSpec(
                        name="lead_mock",
                        adapter="mock",
                        mock_script={
                            "tasks": [
                                {
                                    "id": "fix-escalation",
                                    "title": "Fix target.txt after a failed attempt",
                                    "description": "Write FIXED_BY_ESCALATOR to target.txt.",
                                    "depends_on": [],
                                    "scope_files": ["target.txt"],
                                    "acceptance_criteria": ["target.txt contains FIXED_BY_ESCALATOR"],
                                }
                            ]
                        },
                    ),
                    "weak_worker": AgentSpec(
                        name="weak_worker",
                        adapter="mock",
                        mock_script={
                            "fail_attempts": [1],
                            "broken_files": {"target.txt": "BROKEN\n"},
                        },
                    ),
                    "strong_escalator": AgentSpec(
                        name="strong_escalator",
                        adapter="mock",
                        mock_script={"files": {"target.txt": "FIXED_BY_ESCALATOR\n"}},
                    ),
                },
            )

            escalator_briefs: list[str] = []

            def on_event(event_type: str, payload: dict) -> None:
                if (
                    event_type == "agent_status"
                    and payload.get("spec_name") == "strong_escalator"
                    and payload.get("brief")
                ):
                    escalator_briefs.append(str(payload["brief"]))

            orch = Orchestrator(
                repo_root=repo,
                config=cfg,
                log=lambda _: None,
                on_event=on_event,
            )
            state = orch.run("Escalate a broken worker attempt")

            self.assertEqual(state.status, "completed")
            self.assertTrue(escalator_briefs, "escalator prompt was never captured")
            self.assertIn("## Previous attempt:", escalator_briefs[-1])


if __name__ == "__main__":
    unittest.main()
