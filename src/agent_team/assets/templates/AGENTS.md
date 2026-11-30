# AGENTS.md — Portable Agent Team Operating Contract

This repository is configured for deterministic multi-agent orchestration via **agent-team**.

## Core Rules for All Agents
1. **Isolated worktrees:** Every code-editing agent runs in its own `git worktree` and branch (`agent-team/<run-id>/<task-id>`). Never force-push or modify other branches.
2. **Scope discipline:** Only edit files directly required by your assigned task contract and acceptance criteria.
3. **Objective verification is the source of truth:** A task is only complete when all configured `verify.commands` exit `0` and the independent reviewer approves the diff.
4. **Escalation protocol:** Do not weaken or delete tests to make verification pass. If blocked, leave clear diagnostics so the `escalator` tier can resolve the root cause cleanly.
5. **Context hygiene:** Keep summaries factual and concise (changed files, verification output, known trade-offs).

## Roles
Role prompts live in `.agent-team/roles/` and can be customized per repository:
- `lead.md` — Decomposes goals into a conflict-minimizing DAG of tasks.
- `spec.md` — Writes concise technical specifications for the `pipeline` preset.
- `worker.md` — Executes a single bounded task in an isolated worktree.
- `escalator.md` — Senior problem-solver invoked automatically after repeated failures or merge conflicts.
- `reviewer.md` — Fresh-context independent reviewer evaluating diffs against contracts.
- `judge.md` — Evaluates competing implementations in `tournament` (*best-of-N*) runs.
