"""Deterministic mock adapter for offline testing, demos, and CI verification."""

from __future__ import annotations

import json
import time
from typing import Any

from agent_team.adapters.base import AgentAdapter, AgentRequest, AgentResponse


class MockAdapter(AgentAdapter):
    """Simulates every role cleanly without calling external LLMs."""

    def invoke(self, request: AgentRequest) -> AgentResponse:
        started = time.monotonic()
        script: dict[str, Any] = self.spec.mock_script

        if request.role == "lead":
            tasks = script.get("tasks") or [
                {
                    "id": "core-module",
                    "title": "Implement core module",
                    "description": "Create the primary module artifact for the goal.",
                    "depends_on": [],
                    "scope_files": ["agent_output_core.txt"],
                    "acceptance_criteria": ["agent_output_core.txt exists"],
                },
                {
                    "id": "helper-module",
                    "title": "Implement helper module",
                    "description": "Create an independent helper artifact in parallel.",
                    "depends_on": [],
                    "scope_files": ["agent_output_helper.txt"],
                    "acceptance_criteria": ["agent_output_helper.txt exists"],
                },
                {
                    "id": "integration-summary",
                    "title": "Integrate core and helper outputs",
                    "description": "Combine both upstream outputs into a final summary file.",
                    "depends_on": ["core-module", "helper-module"],
                    "scope_files": ["agent_output_summary.txt"],
                    "acceptance_criteria": ["agent_output_summary.txt references both modules"],
                },
            ]
            payload = {
                "plan_summary": script.get("plan_summary", "Mock parallel + integration DAG plan."),
                "tasks": tasks,
            }
            return AgentResponse(
                ok=True,
                output=json.dumps(payload, indent=2),
                duration_seconds=round(time.monotonic() - started, 3),
                summary=payload["plan_summary"],
            )

        if request.role == "spec":
            payload = {
                "spec_markdown": script.get(
                    "spec_markdown",
                    "## Mock Specification\n\nImplement the requested feature with deterministic output.",
                ),
                "scope_files": script.get("scope_files", ["pipeline_output.txt"]),
                "acceptance_criteria": script.get(
                    "acceptance_criteria", ["pipeline_output.txt exists and passes checks"]
                ),
                "verify_cmds": script.get("verify_cmds", []),
            }
            return AgentResponse(
                ok=True,
                output=json.dumps(payload, indent=2),
                duration_seconds=round(time.monotonic() - started, 3),
                summary="Generated mock technical specification",
            )

        if request.role == "reviewer":
            reject_attempts = set(script.get("reject_attempts", []))
            if request.attempt in reject_attempts:
                payload = {
                    "approved": False,
                    "summary": f"Mock review requested changes on attempt {request.attempt}.",
                    "issues": [f"Simulated blocking review issue on attempt {request.attempt}"],
                    "suggestions": ["Address the review feedback and re-verify."],
                }
            else:
                payload = {
                    "approved": True,
                    "summary": "Mock reviewer approved changes.",
                    "issues": [],
                    "suggestions": [],
                }
            return AgentResponse(
                ok=True,
                output=json.dumps(payload, indent=2),
                duration_seconds=round(time.monotonic() - started, 3),
                summary=payload["summary"],
            )

        if request.role == "judge":
            winner = script.get("winner_task_id")
            if not winner:
                # Pick first candidate mentioned in prompt
                for line in request.prompt.splitlines():
                    if line.startswith("## Candidate `"):
                        winner = line.split("`")[1]
                        break
            payload = {
                "winner_task_id": winner or "candidate-1",
                "rationale": script.get(
                    "rationale",
                    f"Selected '{winner or 'candidate-1'}' based on passing verification and clean diff.",
                ),
            }
            return AgentResponse(
                ok=True,
                output=json.dumps(payload, indent=2),
                duration_seconds=round(time.monotonic() - started, 3),
                summary=payload["rationale"],
            )

        # Worker / Escalator / Candidate code-editing roles
        if request.allow_file_edits:
            fail_attempts = set(script.get("fail_attempts", []))
            if request.attempt in fail_attempts:
                # Write a broken marker or fail explicitly if requested
                broken_files: dict[str, str] = script.get("broken_files", {})
                for rel, content in broken_files.items():
                    target = request.workdir / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, encoding="utf-8")
                if script.get("return_error_on_fail", False):
                    return AgentResponse(
                        ok=False,
                        output="",
                        stderr=f"Mock adapter simulated failure on attempt {request.attempt}",
                        exit_code=1,
                        duration_seconds=round(time.monotonic() - started, 3),
                        summary=f"Simulated error on attempt {request.attempt}",
                    )
                return AgentResponse(
                    ok=True,
                    output=f"Mock attempt {request.attempt} wrote intentionally incomplete output.",
                    duration_seconds=round(time.monotonic() - started, 3),
                    summary=f"Mock attempt {request.attempt} completed (expected to fail verify)",
                )

            files_by_task: dict[str, dict[str, str]] = script.get("files_by_task", {})
            files_to_write = files_by_task.get(request.task_id) or script.get("files")
            if not files_to_write:
                safe_id = request.task_id or "task"
                files_to_write = {
                    f"agent_output_{safe_id}.txt": (
                        f"task={safe_id}\nrole={request.role}\n"
                        f"agent={self.spec.name}\nattempt={request.attempt}\n"
                    )
                }

            for rel, content in files_to_write.items():
                target = request.workdir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")

            return AgentResponse(
                ok=True,
                output=f"Mock agent '{self.spec.name}' ({request.role}) updated {sorted(files_to_write)}.",
                duration_seconds=round(time.monotonic() - started, 3),
                summary=f"Updated {', '.join(sorted(files_to_write))}",
            )

        return AgentResponse(
            ok=True,
            output=f"Mock response for role '{request.role}'",
            duration_seconds=round(time.monotonic() - started, 3),
            summary="Mock OK",
        )
