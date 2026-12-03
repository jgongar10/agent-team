"""Objective verification harness running shell checks inside a task worktree."""

from __future__ import annotations

from contextlib import suppress
import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from agent_team.models import VerifyCommandResult, VerifyResult

VerifyProgressCallback = Callable[[dict[str, Any]], None]


def _verification_env(workdir: Path) -> dict[str, str]:
    """Build subprocess env, prepending `<workdir>/src` to `PYTHONPATH` for src-layout repos."""
    env = dict(os.environ)
    src_dir = (workdir / "src").resolve()
    if src_dir.is_dir():
        src_str = str(src_dir)
        existing = env.get("PYTHONPATH", "").strip()
        parts = [p for p in existing.split(os.pathsep) if p] if existing else []
        if src_str not in parts:
            parts.insert(0, src_str)
            env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def _terminate_proc(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "posix":
        with suppress(OSError):
            os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=1.5)
            return
        except subprocess.TimeoutExpired:
            pass
        with suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    else:
        with suppress(OSError):
            proc.kill()


def _run_command_streaming(
    cmd: str,
    workdir: Path,
    *,
    index: int,
    total: int,
    timeout_seconds: int,
    on_progress: VerifyProgressCallback | None,
    cancel_event: threading.Event | None,
) -> VerifyCommandResult:
    started = time.monotonic()
    if on_progress is not None:
        on_progress(
            {
                "type": "verify_cmd_start",
                "index": index,
                "total": total,
                "command": cmd,
            }
        )

    proc = subprocess.Popen(
        cmd,
        cwd=str(workdir),
        shell=True,
        env=_verification_env(workdir),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        start_new_session=(os.name == "posix"),
    )

    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []
    emit_lock = threading.Lock()
    last_emit = [0.0]

    def _maybe_emit_line(stream_name: str, line: str) -> None:
        if on_progress is None:
            return
        stripped = line.strip()
        if not stripped:
            return
        now = time.monotonic()
        with emit_lock:
            if now - last_emit[0] < 0.35:
                return
            last_emit[0] = now
        on_progress(
            {
                "type": "verify_output",
                "index": index,
                "total": total,
                "command": cmd,
                "stream": stream_name,
                "line": stripped[:200],
            }
        )

    def _drain(stream: Any, bucket: list[str], stream_name: str) -> None:
        if stream is None:
            return
        for line in stream:
            bucket.append(line)
            _maybe_emit_line(stream_name, line)

    t_out = threading.Thread(target=_drain, args=(proc.stdout, stdout_chunks, "stdout"), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, stderr_chunks, "stderr"), daemon=True)
    t_out.start()
    t_err.start()

    timed_out = False
    cancelled = False
    stop_watch = threading.Event()

    def _watch() -> None:
        nonlocal timed_out, cancelled
        while not stop_watch.wait(0.1):
            if proc.poll() is not None:
                return
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                _terminate_proc(proc)
                return
            if timeout_seconds > 0 and (time.monotonic() - started) >= timeout_seconds:
                timed_out = True
                _terminate_proc(proc)
                return

    watcher: threading.Thread | None = None
    if timeout_seconds > 0 or cancel_event is not None:
        watcher = threading.Thread(target=_watch, daemon=True)
        watcher.start()

    try:
        proc.wait()
    finally:
        stop_watch.set()
        if watcher is not None:
            watcher.join(timeout=2.0)
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                with suppress(OSError):
                    stream.close()

    elapsed = round(time.monotonic() - started, 3)
    stdout_text = "".join(stdout_chunks)
    stderr_text = "".join(stderr_chunks)

    if cancelled:
        res = VerifyCommandResult(
            command=cmd,
            exit_code=-2,
            stdout=stdout_text,
            stderr="Cancelled by user.",
            duration_seconds=elapsed,
            timed_out=False,
        )
    elif timed_out:
        res = VerifyCommandResult(
            command=cmd,
            exit_code=-1,
            stdout=stdout_text,
            stderr=f"Command timed out after {timeout_seconds}s.",
            duration_seconds=elapsed,
            timed_out=True,
        )
    else:
        res = VerifyCommandResult(
            command=cmd,
            exit_code=int(proc.returncode or 0),
            stdout=stdout_text,
            stderr=stderr_text,
            duration_seconds=elapsed,
            timed_out=False,
        )

    if on_progress is not None:
        on_progress(
            {
                "type": "verify_cmd_done",
                "index": index,
                "total": total,
                "command": cmd,
                "passed": res.passed,
                "exit_code": res.exit_code,
                "duration_seconds": elapsed,
            }
        )
    return res


def run_verification(
    workdir: Path,
    commands: list[str],
    *,
    timeout_seconds: int = 300,
    on_progress: VerifyProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> VerifyResult:
    """Execute verification commands sequentially in `workdir` and stop on first failure."""
    if not commands:
        return VerifyResult(
            passed=True,
            commands=[],
            summary="No verification commands configured (skipped).",
        )

    results: list[VerifyCommandResult] = []
    total = len(commands)
    for idx, cmd in enumerate(commands, start=1):
        if cancel_event is not None and cancel_event.is_set():
            return VerifyResult(
                passed=False,
                commands=results,
                summary="Verification cancelled by user.",
            )
        if on_progress is not None or cancel_event is not None:
            res = _run_command_streaming(
                cmd,
                workdir,
                index=idx,
                total=total,
                timeout_seconds=timeout_seconds,
                on_progress=on_progress,
                cancel_event=cancel_event,
            )
        else:
            started = time.monotonic()
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(workdir),
                    shell=True,
                    env=_verification_env(workdir),
                    text=True,
                    capture_output=True,
                    timeout=timeout_seconds if timeout_seconds > 0 else None,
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
