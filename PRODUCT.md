# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

A solo software engineer operating `agent-team` daily in extended local coding sessions alongside a code editor and terminal (desktop browser primary, with occasional quick status checks on mobile).

## Product Purpose

`agent-team` is a deterministic, zero-dependency Python 3.11+ multi-agent orchestration engine with a local chat-first Web UI (`agent-team ui`). It lets a developer delegate engineering tasks to an autonomous team of coding agents, monitor parallel workers in real time, inspect code diffs, manage multi-account CLI/API models, and control run lifecycles without ever mutating the primary working directory.

Success in the Web UI means calm, noise-free reading of conversations, code blocks, reasoning traces, and live worker status across long sessions, with fast access to controls only when needed.

## Positioning

Real `git worktree` isolation combined with a 3-tier token-optimized orchestration architecture: a frontier `lead` (with optional read-only `scout`) plans a dynamic task DAG, parallel cheap `worker`s implement disjoint scopes in isolated worktrees under objective shell verification, an intermediate `escalator`/`reviewer` rescues stalled attempts and performs a single integrated diff review, and everything runs provider-agnostically across local CLIs (`antigravity`, `claude`, `codex`, `opencode`, `aider`), stdlib HTTP APIs, and optional `opencode-relay` IPv6 rotation — with zero third-party runtime dependencies.

## Operating Context

- Served locally at `http://127.0.0.1:8765` via `agent-team ui` and kept open beside an IDE and terminal during multi-hour engineering work; occasionally checked from a mobile viewport.
- Core workflows in the Web UI:
  - `#equipo` group channel with automatic worktree orchestration (`auto_execute`), `@mention` routing, and live SSE streaming of text, reasoning, tool calls, and token usage.
  - Direct 1-on-1 conversations with fixed roles (`Líder`, `Revisor`) and dynamically spawned task workers (`Workers dinámicos`).
  - Inline per-role model, multi-account profile (Antigravity / OpenCode), and reasoning-effort picker (`Cuentas` + per-member trigger).
  - `Plantilla workers` policies (`max_parallel`, `escalate_after`, read-only `scout`).
  - On-demand unified `Diff` viewer, hot project switcher (`Proyectos`), active run controls (`Detener`, `Reanudar`, `Limpiar WT`), and `opencode-relay` health pill.

## Capabilities and Constraints

- **Zero third-party runtime dependencies & 100% offline:** Python 3.11+ standard library backend and plain HTML/CSS/vanilla JS assets in `src/agent_team/assets/web/` served under strict CSP (`default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'`). No external CDNs, remote fonts, or JS build step.
- **Working-tree safety:** All agent edits execute in isolated worktrees under `.agent-team/worktrees/`; the primary checkout stays untouched.
- **Language & domain vocabulary:** Spanish interface using established terms (`#equipo`, `Equipo fijo`, `Workers dinámicos`, `Plantilla workers`, `Líder`, `Revisor`, `Cuentas`, `Diff`, `Proyectos`, `Detener`, `Reanudar`, `Limpiar WT`).
- **Deterministic offline test suite:** Verified via `unittest` (`tests/test_web_chat_hub.py` enforces a DOM/CSS/JS contract including specific element IDs, collapsible 2-column workbench, and `color-scheme: dark;`).
- **Confirmed visual direction:** User explicitly chose the standing monochrome neutral dark direction (`Obsidiana Pura`) from live visual previews; `color-scheme: dark;` and all existing DOM/CSS contract assertions stay preserved.

## Brand Commitments

- Name: `agent-team` (lowercase, hyphenated).
- Voice: Concise, technical Spanish; direct labels without marketing fluff or filler explanations.
- Assets: No formal logo mark exists; standard geometric UI iconography is self-contained inline SVG.
- Standing visual preference (confirmed by user): Pure monochrome neutral dark interface (`Obsidiana Pura` — matte black/graphite neutral surfaces, crisp white primary action, zero hue-tinted chrome, zero decorative borders/arrows, color strictly reserved for semantic status dots and diff lines), executed at the craft bar of quiet modern developer tools (OpenBot / Claude / Linear).

## Evidence on Hand

- Running local Web UI at `http://127.0.0.1:8765` backed by `src/agent_team/web_server.py` and `src/agent_team/assets/web/{index.html,styles.css,app.js,ui_helpers.js}`.
- Product documentation and architecture constraints in `README.md` and `AGENTS.md`.
- Automated verification suite in `tests/test_web_chat_hub.py` and `tests/test_hardening_and_lifecycle.py`.
- Absences: No customer testimonials, commercial pricing, marketing benchmarks, or external brand imagery; never fabricate them.

## Product Principles

1. **Conversation and live signal first:** Agent responses, code blocks, reasoning traces, and worker status must read effortlessly across long sessions without decorative chrome competing for attention.
2. **Offline and weightless by construction:** Everything renders cleanly from local assets with zero external requests, build toolchains, or third-party runtime packages.
3. **Progressive operational depth:** Advanced controls (accounts/models, worker policies, diffs, run lifecycle actions, project switching, relay telemetry) remain one click away without crowding the resting chat view.
4. **Honest system state:** Live connection, streaming progress, worker failures, escalation, and relay health communicate real state plainly without theatrical animation.

## Accessibility & Inclusion

- Designed for sustained multi-hour reading without eye strain.
- Full keyboard navigation, clear `:focus-visible` indicators, proper ARIA roles/live regions, `prefers-reduced-motion` support, and usable responsive drawer layout on narrow viewports.
