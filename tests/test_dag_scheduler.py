"""Tests for DAG validation and resilient structured JSON parsing."""

from __future__ import annotations

import unittest

from agent_team.models import TaskSpec
from agent_team.prompts import (
    OutputParseError,
    extract_json_object,
    parse_review_result,
    parse_task_plan,
)
from agent_team.scheduler import DAGError, validate_dag


class DAGAndParsingTests(unittest.TestCase):
    def test_validate_dag_diamond_order(self) -> None:
        tasks = [
            TaskSpec(id="final", title="Final", description="d", depends_on=["b", "c"]),
            TaskSpec(id="b", title="B", description="d", depends_on=["a"]),
            TaskSpec(id="c", title="C", description="d", depends_on=["a"]),
            TaskSpec(id="a", title="A", description="d", depends_on=[]),
        ]
        order = validate_dag(tasks)
        self.assertEqual(order[0], "a")
        self.assertEqual(order[-1], "final")
        self.assertEqual(set(order[1:3]), {"b", "c"})

    def test_validate_dag_detects_cycle(self) -> None:
        tasks = [
            TaskSpec(id="a", title="A", description="d", depends_on=["b"]),
            TaskSpec(id="b", title="B", description="d", depends_on=["a"]),
        ]
        with self.assertRaises(DAGError):
            validate_dag(tasks)

    def test_validate_dag_detects_unknown_dep(self) -> None:
        tasks = [TaskSpec(id="a", title="A", description="d", depends_on=["ghost"])]
        with self.assertRaises(DAGError):
            validate_dag(tasks)

    def test_validate_dag_detects_self_dependency(self) -> None:
        tasks = [TaskSpec(id="a", title="A", description="d", depends_on=["a"])]
        with self.assertRaises(DAGError):
            validate_dag(tasks)

    def test_extract_json_from_fenced_block_and_prose(self) -> None:
        raw = 'Sure! Here is the plan:\n```json\n{"approved": true, "summary": "Looks solid"}\n```\nDone.'
        parsed = extract_json_object(raw)
        self.assertTrue(parsed["approved"])

        inline = 'Result -> {"approved": false, "summary": "Bug found", "issues": ["nil deref"]} <- end'
        rev = parse_review_result(inline)
        self.assertFalse(rev.approved)
        self.assertEqual(rev.issues, ["nil deref"])

    def test_parse_task_plan_normalizes_slugs(self) -> None:
        raw = """
{
  "plan_summary": "Two tasks",
  "tasks": [
    {"id": "Core API!", "title": "Core", "description": "Build core"},
    {"id": "Tests", "title": "Tests", "description": "Add tests", "depends_on": ["core-api"]}
  ]
}
"""
        summary, tasks = parse_task_plan(raw)
        self.assertEqual(summary, "Two tasks")
        self.assertEqual([t.id for t in tasks], ["core-api", "tests"])

    def test_extract_json_rejects_garbage(self) -> None:
        with self.assertRaises(OutputParseError):
            extract_json_object("no json anywhere here")


if __name__ == "__main__":
    unittest.main()
