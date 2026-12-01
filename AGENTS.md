# AGENTS.md — agent-team Repository Guide

This repository implements `agent-team`, a zero-dependency Python 3.11+ multi-agent orchestration engine.

## Architecture Overview
- `src/agent_team/models.py` — Pure dataclasses for configuration, DAG tasks, attempts, reviews, and run state.
- `src/agent_team/config.py` — `team.toml` loader (repo + global `~/.config/agent-team/team.toml`) + built-in CLI (`antigravity`, `claude`, `codex`, `opencode`, `aider`) and HTTP (`openai`, `openrouter`, `ollama`, `gemini`, `anthropic`) presets.
- `src/agent_team/adapters/` — Pluggable execution adapters (`cli.py`, `http.py`, `mock.py`).
- `src/agent_team/git_ops.py` — Isolated `git worktree` management, commits, integration merges, and `gh pr create`.
- `src/agent_team/verifier.py` — Objective verification runner executing project shell checks with timeouts.
- `src/agent_team/scheduler.py` — DAG validator, parallel `ThreadPoolExecutor` scheduler, automatic escalation (`worker -> escalator`), and fresh-context review loop.
- `src/agent_team/presets.py` — High-level `Orchestrator` implementing `lead-workers`, `pipeline`, and `tournament`.
- `src/agent_team/state.py` — Atomic `.agent-team/runs/<run-id>/run.json` persistence and audit artifact storage.
- `src/agent_team/events.py`, `chat_hub.py`, `web_server.py` & `assets/web/` — Live SSE event bus, 1-on-1 & `#equipo` mention-routed chat sessions, and zero-dependency local Web UI (`agent-team ui`).
- `src/agent_team/scaffold.py`, `model_discovery.py`, `tui.py`, `setup_wizard.py` & `cli.py` — `init`, live model discovery, arrow-key TUI widgets, 4-step `setup`/`menu` wizard, `doctor`, and full CLI surface.
- `src/agent_team/assets/` — Packaged role prompts (`roles/*.md`) and templates (`templates/*`).

## Constraints
- **Zero third-party runtime dependencies:** Stick strictly to Python 3.11+ standard library in `src/agent_team/`.
- **Keep tests deterministic and offline:** Run `python3 -m unittest discover -s tests -v` before committing.
- **Never mutate the user's primary working directory during runs:** All edits happen in isolated worktrees under `.agent-team/worktrees/`.
