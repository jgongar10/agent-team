"""Objective verification harness running shell checks inside a task worktree."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from agent_team.models import VerifyCommandResult, VerifyResult


def run_verification(
    workdir: Path,
    commands: list[str],
    *,
    timeout_seconds: int = 300,
) -> VerifyResult:
    """Execute verification commands sequentially in `workdir` and stop on first failure."""
    if not commands:
        return VerifyResult(
            passed=True,
            commands=[],
            summary="No verification commands configured (skipped).",
        )

    results: list[VerifyCommandResult] = []
    for cmd in commands:
        started = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(workdir),
                shell=True,
                text=True,
                capture_output=True,
                timeout=timeout_seconds,
                check=False,
            )
            elapsed = round(time.monotonic() - started, 3)
            res = VerifyCommandResult(
                command=cmd,
                exit_code=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                duration_seconds=elapsed,
                timed_out=False,
            )
        except subprocess.TimeoutExpired as exc:
            elapsed = round(time.monotonic() - started, 3)
            res = VerifyCommandResult(
                command=cmd,
                exit_code=-1,
                stdout=(exc.stdout or "") if isinstance(exc.stdout, str) else "",
                stderr=f"Command timed out after {timeout_seconds}s.",
                duration_seconds=elapsed,
                timed_out=True,
            )

        results.append(res)
        if not res.passed:
            return VerifyResult(
                passed=False,
                commands=results,
                summary=f"Verification failed at `{cmd}` (exit {res.exit_code}).",
            )

    return VerifyResult(
        passed=True,
        commands=results,
        summary=f"All {len(results)} verification command(s) passed.",
    )
