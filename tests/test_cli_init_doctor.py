"""Tests for CLI commands: init, doctor, presets, run --dry-run, status, list, cleanup."""

from __future__ import annotations

import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_team.cli import _load_or_mock_config, build_parser, main


def _init_git_repo(root: Path) -> Path:
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "CLI Test"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.email", "cli@example.com"], cwd=str(root), check=True)
    (root / "app.py").write_text("print('hi')\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)
    return root


class CLITests(unittest.TestCase):
    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_init_doctor_dry_run_status_list_cleanup_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))

            # 1. init
            code, out, _ = self._run_cli(["init", str(repo)])
            self.assertEqual(code, 0)
            self.assertTrue((repo / ".agent-team" / "team.toml").is_file())
            self.assertTrue((repo / ".agent-team" / "roles" / "lead.md").is_file())
            self.assertTrue((repo / "AGENTS.md").is_file())
            self.assertTrue((repo / ".github" / "workflows" / "agent-team.yml").is_file())
            self.assertIn(".agent-team/worktrees/", (repo / ".gitignore").read_text(encoding="utf-8"))

            # 2. doctor
            code, out, _ = self._run_cli(["doctor", "--repo", str(repo)])
            self.assertEqual(code, 0)
            self.assertIn("Config loaded", out)

            # 3. presets
            code, out, _ = self._run_cli(["presets"])
            self.assertEqual(code, 0)
            self.assertIn("lead-workers", out)
            self.assertIn("openrouter", out)

            # 4. dry-run
            code, out, _ = self._run_cli(
                ["run", "Build smoke feature", "--repo", str(repo), "--dry-run"]
            )
            self.assertEqual(code, 0)
            self.assertIn("Status:             completed", out)

            # Extract run_id from output
            run_id = ""
            for line in out.splitlines():
                if line.startswith("Run ID:"):
                    run_id = line.split(":", 1)[1].strip()
            self.assertTrue(run_id)

            # 5. status & list
            code, status_out, _ = self._run_cli(["status", "--repo", str(repo)])
            self.assertEqual(code, 0)
            self.assertIn(run_id, status_out)

            code, list_out, _ = self._run_cli(["list", "--repo", str(repo)])
            self.assertEqual(code, 0)
            self.assertIn(run_id, list_out)

            # 6. cleanup
            code, _, _ = self._run_cli(
                ["cleanup", run_id, "--repo", str(repo), "--delete-branches"]
            )
            self.assertEqual(code, 0)

    def test_ui_opens_without_a_team_but_rejects_an_explicit_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            args = ["ui", "--repo", str(repo), "--no-open"]
            with mock.patch.dict("os.environ", {"XDG_CONFIG_HOME": str(repo / "clean-config")}), \
                    mock.patch("agent_team.cli.serve_web_ui", return_value=0) as serve:
                code, _, err = self._run_cli(args)
                self.assertEqual(code, 0, err)
                self.assertTrue(serve.call_args.args[0].config_required)
                serve.reset_mock()
                code, _, err = self._run_cli([*args, "--config", str(repo / "absent.toml")])
                self.assertEqual(code, 2)
                self.assertIn("Configuration file not found", err)
                serve.assert_not_called()

    def test_ui_dry_run_loads_mock_config_without_preset_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            args = build_parser().parse_args(["ui", "--repo", str(repo), "--dry-run", "--no-open"])
            cfg = _load_or_mock_config(repo, args)
            self.assertEqual(cfg.preset, "lead-workers")
            self.assertIn("lead", cfg.roles)


if __name__ == "__main__":
    unittest.main()
