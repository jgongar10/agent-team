---
name: agent-team
description: Obsidiana Pura dark monochrome operational design system for local multi-agent orchestration — matte obsidian reading wall, quiet carbon shell, crisp white primary action, and semantic-only status color.
colors:
  cta-white: "#f2f2f5"
  cta-white-hover: "#ffffff"
  cta-contrast: "#0b0b0c"
  selection-wash: "rgba(255, 255, 255, 0.085)"
  focus-border: "rgba(255, 255, 255, 0.22)"
  obsidian-canvas: "#0b0b0c"
  carbon-shell: "#0f0f11"
  code-well: "#111114"
  inset-well: "#121215"
  graphite-surface: "#141417"
  elevated-sub: "#17171b"
  user-turn: "#1b1b1f"
  elevated-panel: "#1c1c21"
  elevated-hover: "#24242a"
  popover-active: "#25252b"
  shell-hover: "rgba(255, 255, 255, 0.05)"
  ghost-hover: "rgba(255, 255, 255, 0.055)"
  danger-surface: "rgba(255, 255, 255, 0.06)"
  code-inline: "rgba(255, 255, 255, 0.065)"
  border-hairline: "rgba(255, 255, 255, 0.065)"
  border-strong: "rgba(255, 255, 255, 0.14)"
  ink-primary: "#f2f2f5"
  ink-secondary: "#a8a8b3"
  ink-muted: "#8c8c98"
  dot-cancelled: "#71717a"
  dot-idle: "#52525b"
  signal-green: "#34d399"
  signal-green-soft: "rgba(52, 211, 153, 0.13)"
  signal-amber: "#f59e0b"
  signal-amber-soft: "rgba(245, 158, 11, 0.13)"
  signal-red: "#f87171"
  signal-red-soft: "rgba(248, 113, 113, 0.14)"
  diff-add-text: "#86efac"
  diff-add-bg: "rgba(34, 197, 94, 0.12)"
  diff-del-text: "#fca5a5"
  diff-del-bg: "rgba(239, 68, 68, 0.13)"
  diff-hunk-text: "#d4d4dc"
  diff-meta-text: "#9a9aa6"
typography:
  headline:
    fontFamily: "\"SF Pro Text\", \"Segoe UI\", system-ui, -apple-system, BlinkMacSystemFont, sans-serif"
    fontSize: "16px"
    fontWeight: 600
    lineHeight: 1.35
    letterSpacing: "-0.02em"
  title:
    fontFamily: "\"SF Pro Text\", \"Segoe UI\", system-ui, -apple-system, BlinkMacSystemFont, sans-serif"
    fontSize: "14px"
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: "-0.015em"
  body:
    fontFamily: "\"SF Pro Text\", \"Segoe UI\", system-ui, -apple-system, BlinkMacSystemFont, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.65
    letterSpacing: "0em"
  ui:
    fontFamily: "\"SF Pro Text\", \"Segoe UI\", system-ui, -apple-system, BlinkMacSystemFont, sans-serif"
    fontSize: "13px"
    fontWeight: 500
    lineHeight: 1.35
    letterSpacing: "0em"
  label:
    fontFamily: "\"SF Pro Text\", \"Segoe UI\", system-ui, -apple-system, BlinkMacSystemFont, sans-serif"
    fontSize: "11.5px"
    fontWeight: 500
    lineHeight: 1.3
    letterSpacing: "0em"
  code:
    fontFamily: "ui-monospace, \"JetBrains Mono\", \"Cascadia Mono\", SFMono-Regular, Menlo, Consolas, monospace"
    fontSize: "12.2px"
    fontWeight: 400
    lineHeight: 1.55
    letterSpacing: "0em"
  mono-meta:
    fontFamily: "ui-monospace, \"JetBrains Mono\", \"Cascadia Mono\", SFMono-Regular, Menlo, Consolas, monospace"
    fontSize: "11px"
    fontWeight: 500
    lineHeight: 1.35
    letterSpacing: "0em"
    fontFeature: "tnum"
rounded:
  xs: "4px"
  sm: "7px"
  control: "8px"
  md: "10px"
  lg: "14px"
  bubble: "16px"
  composer: "18px"
  full: "999px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "24px"
  stream-gap: "26px"
  topbar-height: "42px"
  sidebar-width: "232px"
  reading-measure: "70ch"
components:
  button-primary:
    backgroundColor: "{colors.cta-white}"
    textColor: "{colors.cta-contrast}"
    typography: "{typography.ui}"
    rounded: "{rounded.sm}"
    padding: "6px 14px"
  button-primary-hover:
    backgroundColor: "{colors.cta-white-hover}"
  button-ghost:
    backgroundColor: "transparent"
    textColor: "{colors.ink-secondary}"
    typography: "{typography.ui}"
    rounded: "{rounded.sm}"
    padding: "5px 10px"
  button-ghost-hover:
    backgroundColor: "{colors.ghost-hover}"
    textColor: "{colors.ink-primary}"
  button-danger:
    backgroundColor: "{colors.danger-surface}"
    textColor: "{colors.ink-primary}"
    typography: "{typography.ui}"
    rounded: "{rounded.sm}"
    padding: "5px 10px"
  button-danger-hover:
    backgroundColor: "{colors.signal-red-soft}"
    textColor: "{colors.diff-del-text}"
  button-send:
    backgroundColor: "{colors.cta-white}"
    textColor: "{colors.cta-contrast}"
    rounded: "{rounded.full}"
    width: "30px"
    height: "30px"
  channel-row:
    backgroundColor: "transparent"
    textColor: "{colors.ink-secondary}"
    typography: "{typography.ui}"
    rounded: "{rounded.control}"
    padding: "7px 9px"
  channel-row-hover:
    backgroundColor: "{colors.shell-hover}"
    textColor: "{colors.ink-primary}"
  channel-row-active:
    backgroundColor: "{colors.selection-wash}"
    textColor: "{colors.ink-primary}"
    rounded: "{rounded.control}"
    padding: "7px 9px"
  model-trigger-pill:
    backgroundColor: "{colors.graphite-surface}"
    textColor: "{colors.ink-primary}"
    typography: "{typography.mono-meta}"
    rounded: "{rounded.control}"
    padding: "5px 10px 5px 8px"
  model-trigger-pill-hover:
    backgroundColor: "{colors.elevated-panel}"
  input-search:
    backgroundColor: "transparent"
    textColor: "{colors.ink-primary}"
    typography: "{typography.ui}"
    rounded: "{rounded.sm}"
    padding: "5px 9px 5px 28px"
  composer-well:
    backgroundColor: "{colors.graphite-surface}"
    textColor: "{colors.ink-primary}"
    typography: "{typography.body}"
    rounded: "{rounded.composer}"
    padding: "10px 10px 10px 16px"
  composer-well-focus:
    backgroundColor: "{colors.elevated-sub}"
  code-block:
    backgroundColor: "{colors.code-well}"
    textColor: "{colors.ink-primary}"
    typography: "{typography.code}"
    rounded: "{rounded.md}"
    padding: "12px 14px"
  user-turn:
    backgroundColor: "{colors.user-turn}"
    textColor: "{colors.ink-primary}"
    typography: "{typography.body}"
    rounded: "{rounded.bubble}"
    padding: "10px 15px"
  floating-panel:
    backgroundColor: "{colors.elevated-panel}"
    textColor: "{colors.ink-primary}"
    rounded: "{rounded.lg}"
    width: "392px"
---

# Design System: agent-team

## Overview

**Creative North Star: "Obsidiana Pura (Monochrome Operational Studio)"**

`agent-team` is built as a whisper-quiet monochrome dark developer workspace where the shell disappears behind the engineering signal. A matte obsidian reading canvas (`#0b0b0c`) carries unboxed agent prose, fenced code blocks, and collapsible reasoning traces at a calm `70ch` measure, framed by a restrained carbon topbar and navigation rail (`#0f0f11`) that give instant orientation across active repositories, accounts, relay health, and parallel `git worktree` workers without visual noise.

Designed for a solo software engineer running multi-hour local coding sessions beside an IDE and terminal, the interface is dark-only (`color-scheme: dark`), 100% offline, and zero-dependency — built exclusively from plain HTML, CSS custom properties, inline geometric SVGs, and vanilla JavaScript under a strict `default-src 'self'` Content Security Policy. It explicitly rejects hue-tinted shells, decorative row borders and directional arrows, boxed agent chat cards, ghost-bordered popups, and gratuitous color chrome so crisp white actions and true semantic status dots carry unambiguous meaning.

**Key Characteristics:**
- **Pure Matte Obsidian & Carbon Surfaces:** Nearly achromatic neutral layers step cleanly from `#0b0b0c` canvas through `#0f0f11` shell and `#141417` controls to `#17171b` / `#1c1c21` floating panels with zero hue-tinted chrome.
- **Crisp White Primary Action:** High-contrast neutral white (`#f2f2f5` with `#0b0b0c` foreground) drives primary buttons, the circular send button, active checkboxes, active radio dots, and unread counts.
- **Borderless Tonal Selection:** Active sidebar rows and selected model options shift cleanly via a translucent white wash (`rgba(255, 255, 255, 0.085)`) with no active outlines or trailing directional arrows.
- **Semantic-Only Color Discipline:** Color appears exclusively on live operational status dots (`#34d399`, `#f59e0b`, `#f87171`), unified diff lines, auth/form errors, and hover feedback on destructive pills (`Detener`).
- **Unboxed Reading Stream:** Agent responses render flush on the obsidian canvas at `70ch`, contrasted only by borderless `16px`-radius user turns (`#1b1b1f`) and recessed code wells (`#111114`).
- **Shadow-Only Floating Overlays:** Modals, the two-column model/account popover, mention autocomplete, toasts, and the mobile slide-over drawer lift on `#1c1c21` via deep black shadows with `border: none`.

## Colors

A disciplined, near-achromatic matte obsidian and carbon-graphite palette (neutral OKLCH chroma `0.002`–`0.018`) paired with crisp white primary actions and strict semantic color reserved solely for operational status dots, unified diffs, auth warnings, and destructive feedback.

### Primary
- **Crisp White CTA** (`#f2f2f5`): Monochrome primary interactive fill (`17.61:1` against `#0b0b0c`) used for primary submit/save buttons (`Guardar`, `Abrir`), the circular composer send button, active custom checkboxes, active model radio indicators, unread count pills, and working-state status dots.
- **Pure White Hover** (`#ffffff`): Hover state for crisp white primary buttons and the circular send button (`19.67:1` against `#0b0b0c`).
- **Obsidian Contrast Ink** (`#0b0b0c`): Dark ink rendered inside solid white primary fills — button labels, upward send arrow, checkbox checkmarks, and unread badge numbers.
- **Selection Wash** (`rgba(255, 255, 255, 0.085)`): Borderless translucent white wash marking active sidebar destinations, current project rows, and selected model rows (note: landed at `0.085` opacity in CSS versus `0.08` in the surface brief for slightly firmer active separation on carbon `#0f0f11`).
- **Focus Border** (`rgba(255, 255, 255, 0.22)`): Crisp neutral perimeter tightening on the focused composer well, active provider tiles, focused text inputs, API key fields, popover search, and effort select.

### Neutral
- **Obsidian Canvas** (`#0b0b0c`): Deepest matte reading plane behind the seamless chat header, unboxed conversation stream, bottom composer wrap, and recessed unified Diff viewer.
- **Carbon Shell** (`#0f0f11`): Quiet docked perimeter surface for the `42px` topbar and desktop `232px` sidebar directory.
- **Code Well** (`#111114`): Recessed container background for fenced code blocks and expanded reasoning/tool trace drawers.
- **Inset Well** (`#121215`): Recessed well for manual path and API key inputs, popover model search, segmented target tab tracks, quota pills, notice boxes, and unchecked custom checkboxes.
- **Graphite Surface** (`#141417`): Resting control plane on the obsidian canvas for the floating bottom composer, inline model trigger pill, review select control, numeric policy inputs, focused search inputs, auth drawer, and provider tiles.
- **Elevated Sub-Surface** (`#17171b`): Dedicated subordinate elevated plane (`--bg-elevated-sub`) framing modal header/footer bands, the active project card, the popover target bar, left provider icon rail, and effort footer — and matching the focused bottom composer well (`:focus-within`).
- **User Turn** (`#1b1b1f`): Borderless neutral bubble fill distinguishing the engineer's own prompts from unboxed agent responses.
- **Elevated Panel** (`#1c1c21`): Floating matte overlay plane (`--bg-elevated`) for Diff and Project modals, the two-column model/account popover, mention autocomplete list, toast notifications, the circular scroll-to-bottom trigger, and the mobile slide-over navigation drawer.
- **Elevated Hover** (`#24242a`): Hover background (`--bg-elevated-hover`) for rows and controls sitting on elevated panels (`#1c1c21`) and loading skeleton bars/dots inside the model list.
- **Popover Active** (`#25252b`): Solid lifted neutral fill for active segmented target tabs (`Líder`, `Revisor`, `Workers`), active provider rail icons, active header icon toggles, and active provider selection tiles inside the popover.
- **Shell Hover** (`rgba(255, 255, 255, 0.05)`): Subtle translucent hover wash inside the carbon shell (topbar pickers, icon buttons, sidebar filter input, resting sidebar rows, provider rail items).
- **Ghost Hover** (`rgba(255, 255, 255, 0.055)`): Subtle hover wash for ghost buttons, code copy buttons, and the inline `Auto` checkbox label on the reading canvas.
- **Danger Rest Surface** (`rgba(255, 255, 255, 0.06)`): Borderless neutral resting fill for destructive pill buttons (`.btn-danger`, paired with a `6px` semantic red status dot) and unified diff file header bars.
- **Code Inline Fill** (`rgba(255, 255, 255, 0.065)`): Soft neutral chip surface for inline `<code>` spans, resting worker count pills, and effort tags inside the model trigger pill.
- **Hairline Border** (`rgba(255, 255, 255, 0.065)`): Quiet `1px` structural seam separating docked architectural surfaces (topbar bottom, sidebar right, modal head/foot bands, popover rail seam, code blocks, diff viewer, policy setting rows).
- **Strong Border** (`rgba(255, 255, 255, 0.14)`): Interactive control perimeter for focused search fields, hovered model triggers and selects, numeric inputs, text fields, checkboxes, blockquotes, link underlines, multi-account badges, and scrollbar thumbs.
- **Primary Ink** (`#f2f2f5`): High-contrast neutral white foreground (`17.61:1` on Obsidian Canvas, `17.14:1` on Carbon Shell, `16.00:1` on Elevated Sub-Surface, `15.19:1` on Elevated Panel) for conversation prose, headings, active rows, quota highlights, and code text.
- **Secondary Ink** (`#a8a8b3`): Balanced neutral silver foreground (`8.35:1` on Obsidian Canvas, `8.13:1` on Carbon Shell, `7.59:1` on Elevated Sub-Surface, `7.21:1` on Elevated Panel) for inactive sidebar rows, agent sender names, ghost buttons, git/team badges, blockquotes, and reasoning/tool trace logs.
- **Muted Ink** (`#8c8c98`): Supporting metadata foreground (`5.92:1` on Obsidian Canvas, `5.76:1` on Carbon Shell, `5.38:1` on Elevated Sub-Surface, `5.11:1` on Elevated Panel, `4.72:1` on active carbon rows) for section labels, timestamps, token counts, hints, carets, and placeholders.
- **Cancelled Dot** (`#71717a`): Muted neutral zinc `7px` status dot marking completed cancellation (`cancelled`) distinct from active or failed states.
- **Idle Dot** (`#52525b`): Low-prominence `7px` status dot for idle or waiting agents.

### Semantic Signals
- **Signal Green** (`#34d399`) & **Signal Green Soft** (`rgba(52, 211, 153, 0.13)`): Online SSE connection dot, authenticated account dot, healthy `opencode-relay` dot, completed worker status dot, and success toast dot. (Non-status metadata like `.badge-git` and `.ob-quota-pill strong` remain strictly monochrome neutral.)
- **Signal Amber** (`#f59e0b`) & **Signal Amber Soft** (`rgba(245, 158, 11, 0.13)`): Connecting/thinking/verifying/reviewing status dots (paired with a soft `2px` `rgba(245, 158, 11, 0.2)` active ring), attention dot on unauthenticated provider rail items, warning account text/drawer, offline relay dot, and warning toast dot.
- **Signal Red** (`#f87171`) & **Signal Red Soft** (`rgba(248, 113, 113, 0.14)`): Failed/blocked/cancelling worker status dots, disconnected SSE indicator, the `6px` dot and soft hover wash on destructive `Detener` / account delete actions, form error banners, and error toast dot.
- **Diff Add Ink** (`#86efac`) & **Diff Add Fill** (`rgba(34, 197, 94, 0.12)`): Added lines (`+`) inside the unified Diff viewer (`11.99:1` on canvas composite).
- **Diff Delete Ink** (`#fca5a5`) & **Diff Delete Fill** (`rgba(239, 68, 68, 0.13)`): Removed lines (`-`) inside the unified Diff viewer (`8.77:1` on soft red over canvas) and hover/error foreground for destructive buttons and form error banners.
- **Diff Hunk Ink** (`#d4d4dc`) & **Diff Meta Ink** (`#9a9aa6`): Neutral high-legibility inks for diff hunk headers (`@@`, over `rgba(255, 255, 255, 0.05)`) and file metadata lines (`---`, `+++`, `index`).

### Named Rules
**The Zero-Chroma Chrome Rule.** Every shell, canvas, control, metadata badge (`git`, `team`, quota pills), selection wash, hover surface, and border stays neutral monochrome (`#0b0b0c`–`#25252b` and translucent white). Never introduce hue-tinted backgrounds, colored borders, or brand accent washes into navigation or layout chrome.

**The Semantic-Only Color Rule.** Chromatic hues (`#34d399`, `#f59e0b`, `#f87171`, and unified diff greens/reds) are restricted strictly to real operational status dots, diff lines, auth warnings, and destructive hover/error feedback. Even resting destructive actions (`Detener`) stay neutral pills led by a `6px` semantic red dot until hovered.

**The Neutral Ink Floor Rule.** Primary (`#f2f2f5`), secondary (`#a8a8b3`), and muted (`#8c8c98`) inks maintain WCAG AA (`>= 4.5:1`) readability across resting canvas, carbon shell, elevated sub-surface, and elevated panel planes (`5.11:1`–`17.61:1`); on lifted selected rows inside `#1c1c21`, step secondary labels up to `#a8a8b3` rather than letting `#8c8c98` dip under `4.5:1`.

## Typography

**UI & Heading Font:** `"SF Pro Text", "Segoe UI", system-ui, -apple-system, BlinkMacSystemFont, sans-serif` (offline neo-grotesque system sans; zero external web fonts under strict `font-src 'self'` CSP).
**Body Font:** `"SF Pro Text", "Segoe UI", system-ui, -apple-system, BlinkMacSystemFont, sans-serif`.
**Code & Telemetry Font:** `ui-monospace, "JetBrains Mono", "Cascadia Mono", SFMono-Regular, Menlo, Consolas, monospace` (paired with `font-variant-numeric: tabular-nums` on counts, timestamps, token summaries, numeric settings, and relay telemetry).

**Character:** Quiet, unornamented technical clarity — clean neo-grotesque prose for reading long agent explanations paired with crisp tabular monospace for code, diffs, model identifiers, task slugs, and live counters. As an operational workstation rather than a marketing site, there is no Display hero tier.

### Hierarchy
- **Headline** (`600`, `16px`, `1.35`, `-0.02em`): Empty-channel heading; markdown headings inside messages scale proportionally (`h1` `1.18rem`, `h2` `1.06rem`, `h3`/`h4` `0.96rem` relative to the `14px` root with `text-wrap: balance`).
- **Title** (`600`, `14px`, `1.3`, `-0.015em`): Seamless channel header title (`# equipo`, `Líder`, `Plantilla workers`), modal headers, and popover account/add-view titles.
- **Body** (`400`, `14px`, `1.65`, `0em`): Unboxed agent conversation prose and user turns constrained to `70ch` max line measure (`1.55` base line-height on root shell).
- **UI** (`500`, `13px`, `1.35`, `0em`): Repository picker (`600`), sidebar destination names (`500` resting / `600` active), popover model rows (`400` resting / `600` selected), buttons (`12.5px`, `500`–`600`), and composer textarea (`13.5px`, `1.5`).
- **Label** (`500`, `11.5px`, `1.3`, `0em`): Sentence-case sidebar group titles (`Equipo fijo`, `Workers dinámicos`) and `11px` project modal section labels (`Activo`, `Recientes`, `Repositorios`, `Carpetas`); dynamic worker role tags use `11px` (`500`, `1.25`, `0.04em`, uppercase) to separate domain role from the monospace task slug beneath.
- **Code** (`400`, `12.2px`, `1.55`, monospace): Fenced code blocks and inline code spans (`#e4e4ec` inline text); unified Diff viewer runs at `11.8px` (`1.55`), and collapsible reasoning/tool logs run at `11.5px` (`1.55`).
- **Mono Meta** (`500`, `11px`–`12px`, `1.35`, monospace, `tabular-nums`): Dynamic worker task slugs (`12px`), inline model identifiers (`12px`), relay telemetry (`11.5px`), message timestamps and token counts (`11px`), sidebar worker count pills (`11px`, `600`), unread counters (`11px`, `700`), and repository paths (`11px`).

### Named Rules
**The Zero-Display Operate Scale Rule.** Type hierarchy stays compact between `11px` metadata labels and `16px` empty-state headings, anchored by `14px` body prose and `14px` semibold titles. Group labels stay calm sentence case, while tabular monospace carries every code block, model ID, task slug, timestamp, token count, and relay metric.

## Layout

The application locks to the viewport (`100vh` / `100dvh`, `overflow: hidden` on `body`) as a vertical flex shell: a fixed `42px` carbon topbar (`padding: 0 12px`, `gap: 12px`) above a `2-column CSS Grid` workbench (`232px` carbon sidebar + `minmax(0, 1fr)` matte obsidian reading wall). Toggling the sidebar collapses desktop layout cleanly to a single `minmax(0, 1fr)` column while keeping topbar controls fixed in place.

Inside the obsidian reading wall:
- **Seamless Header:** `min-height: 46px`, `padding: 8px 24px`, single horizontal row on `#0b0b0c` with a transparent bottom border (`border-bottom: 1px solid transparent`) so the header flows directly into the reading column, aligning channel title and inline model/policy triggers left against search and run/diff actions right.
- **Reading Stream:** Flex-centered scroll column (`padding: 20px 28px 36px`, `gap: 26px`) capping every message row at `min(100%, 70ch)`.
- **Floating Bottom Composer:** Anchored footer (`padding: 8px 24px 18px`) centering a `min(100%, 70ch)` rounded `18px` input bar directly aligned with the `70ch` message stream.
- **Worker Policies View:** Centered single column (`width: min(500px, 100%)`, `padding: 40px 24px`) of hairline-separated setting rows (`padding: 16px 2px`).
- **Spacing Rhythm:** Built on a tight `4px` base step — `4px` (`xs`), `8px` (`sm`), `12px` (`md`), `16px` (`lg`), `24px` (`xl`), with `26px` vertical separation between conversation turns.

**Responsive Behavior:**
- **`<= 760px` (Drawer Breakpoint):** Workbench grid collapses to `minmax(0, 1fr)`. The sidebar becomes a fixed left slide-over drawer anchored directly beneath the topbar (`top: var(--topbar-height)` / `42px`, `bottom: 0`, `width: min(260px, 84vw)`, `z-index: 30`, lifted onto Elevated Panel `#1c1c21`, `border-right: none`, `shadow-modal`, translating `-100% -> 0` in `180ms`) over a matching below-topbar scrim (`top: 42px`, `rgba(0, 0, 0, 0.68)`), leaving topbar toggle, repo picker, and account controls continuously accessible. Chat header tightens to `padding: 8px 14px` and wraps; chat search narrows (`106px` resting / `152px` active); stream padding tightens to `18px 14px 26px` (`gap: 22px`); composer wraps at `8px 12px 14px`; user turn max-width expands from `80%` to `90%`; icon buttons grow from `30px` to `34px` for touch ergonomics.
- **`<= 480px` (Compact Topbar Breakpoint):** The `opencode-relay` telemetry pill hides (`display: none`) to keep repository picker, `Cuentas`, and connection dot legible without crowding.

### Named Rules
**The Seventy-Character Reading Wall Rule.** Agent responses, user turns, and the floating bottom composer all share one centered `70ch` column inside the obsidian reading wall so sustained reading stays effortless at any desktop width inside a viewport-locked shell.

## Elevation & Depth

`agent-team` uses a **two-tier matte depth architecture**: docked structural planes separate via subtle neutral luminance steps and `1px` hairline seams (`rgba(255, 255, 255, 0.065)`), while every transient floating overlay detaches on `#1c1c21` (with subordinate `#17171b` rails/bands) via pure-black ambient shadow alone (`border: none`) — never ghost outlines or colored glows.

- **Plane 0 — Obsidian Reading Canvas & Wells (`#0b0b0c`, `#111114`, `#121215`):** Seamless chat header, unboxed conversation stream, fenced code blocks, recessed search/modal fields, and unified Diff viewer.
- **Plane 1 — Carbon Shell & Surface Controls (`#0f0f11`, `#141417`):** Topbar, desktop `232px` sidebar, floating bottom composer, and inline model/select triggers, anchored by `1px` `rgba(255, 255, 255, 0.065)` seams.
- **Plane 2 — Shadow-Only Floating Overlays (`#1c1c21` with `#17171b` bands/rails):** Diff and Project modals, two-column model/account popover, mention autocomplete list, toast stack, circular scroll-to-bottom button, and below-topbar mobile slide-over drawer — zero outer border, pure black depth shadows.

### Shadow Vocabulary
- **Floating Control Shadow** (`box-shadow: 0 14px 36px rgba(0, 0, 0, 0.56), 0 4px 12px rgba(0, 0, 0, 0.42)`): Medium ambient lift for mention autocomplete popover, toast notifications, and the floating circular scroll-to-bottom button.
- **Modal & Popover Shadow** (`box-shadow: 0 28px 68px rgba(0, 0, 0, 0.78), 0 8px 20px rgba(0, 0, 0, 0.5)`): Deep ambient lift for Diff and Project modals (over `rgba(0, 0, 0, 0.72)` backdrop), the two-column model/account popover, and the mobile slide-over drawer.
- **Composer Focus Ring** (`box-shadow: 0 0 0 2px rgba(255, 255, 255, 0.09)`): Whisper-quiet neutral focus halo applied solely to the floating bottom composer on `:focus-within` (paired with universal `2px solid rgba(242, 242, 245, 0.72)` `:focus-visible` outlines across keyboard-focusable controls).
- **Active Status Dot Rings** (`box-shadow: 0 0 0 2px rgba(245, 158, 11, 0.2)` for amber `thinking`/`verifying`/`reviewing` and `0 0 0 2px rgba(242, 242, 245, 0.22)` for crisp white `working`/`running_tool`): Quiet `2px` halo distinguishing live in-flight workers at a glance even without animation.

**Motion Grammar:** Every state transition runs on a single deceleration curve (`cubic-bezier(0.22, 1, 0.36, 1)`): `120ms`–`140ms` for list hovers, sidebar rows, toggles, and disclosures; `150ms` for buttons, expanding search, rotating detail chevrons, toasts, and popovers (`translateY(-4px) -> 0`); `160ms` for modal entry (`translateY(6px) -> 0`); and `180ms` for the mobile slide-over drawer. Ambient pulsing applies solely to live active status dots (`1.6s ease-in-out`, subtle opacity floor `1 -> 0.72`) and model loading skeletons (`1.5s`), gated by `prefers-reduced-motion: no-preference` and collapsed to `0.01ms` under `prefers-reduced-motion: reduce`.

### Named Rules
**The Shadow-Alone Floating Plane Rule.** Docked shell surfaces separate with subtle tonal shifts and `1px` hairlines, whereas floating overlays (modals, model/account popover, mention popover, toasts, scroll-to-bottom trigger, and below-topbar mobile drawer) lift onto `#1c1c21` with `border: none` and pure-black shadows (`0 14px 36px …`, `0 28px 68px …`) alone.

**The Functional Feedback Motion Rule.** State feedback runs `120ms`–`180ms` on `cubic-bezier(0.22, 1, 0.36, 1)` exclusively to confirm interaction or overlay changes; ambient pulsing is restricted to live in-flight status dots (whisper `1 -> 0.72` opacity) and loading skeletons, and `prefers-reduced-motion: reduce` collapses all animation and transition durations to `0.01ms`.

## Shapes

Corner geometry steps gently and proportionally from micro tags to softly rounded conversational frames, keeping interactive controls crisp while letting user turns and the floating composer feel tactile and inviting.

- **Micro Elements (`4px`–`5px`):** Custom checkboxes (`14px` inline / `17px` settings), inline `<code>` spans, inline `@mention` chips, copy buttons, and skeleton bars use `4px`; effort pills, segmented target tabs, and diff file headers use `5px`.
- **Interactive Controls (`7px`–`9px`):** Primary/ghost/danger/icon buttons, topbar pickers, search/text inputs, project rows, model rows, auth drawer, and provider tiles use `7px` (`--radius-sm`); sidebar rows, model trigger pill, and select dropdowns use `8px`; popover provider rail buttons use `9px`.
- **Content Wells & Compact Popovers (`10px`):** Fenced code blocks, unified diff viewer, mention autocomplete popover, and toast notifications.
- **Floating Shells (`14px`):** Diff and Project modal cards and the two-column model/account popover.
- **Conversational Frames (`16px`–`18px`):** Borderless user turn bubbles use `16px`; the floating bottom composer frame uses `18px`.
- **Pills & Circles (`999px` / `50%`):** Circular `30px` crisp-white send button, `34px` circular scroll-to-bottom button, `5px`–`7px` live status dots, `16px` radio circles, unread/worker/project/quota pill badges, and `6px` scrollbars.
- **Iconography:** Self-contained geometric inline SVGs (`11px`–`19px`, `1.5`–`2` stroke width, round caps/joins) inheriting monochrome ink tokens.

### Named Rules
**The Proportional Corner Ladder Rule.** Radii scale strictly with element weight: `4px`–`5px` for micro tags and checkboxes; `7px`–`9px` for interactive controls, rows, and rail tiles; `10px` for code wells and compact popovers; `14px` for floating modal/popover shells; `16px`–`18px` for user turns and the bottom composer; and `999px` / `50%` for circular actions, dots, and counter pills.

## Components

Every component rests quietly with minimal visible chrome, surfacing subtle neutral tonal feedback on hover, selection, or focus.

### Buttons
Monochrome hierarchy anchored by crisp white primary confirmation, invisible-at-rest ghosts, and borderless neutral destructive pills led by a semantic red status dot.
- **Shape:** Crisp interactive rectangle (`7px` radius); circular pill (`999px`) for the composer send button.
- **Primary:** Crisp White CTA fill (`#f2f2f5`), Obsidian Contrast Ink (`#0b0b0c`), `600` weight, `padding: 6px 14px` (`4px 9px` compact). Hover brightens to `#ffffff`; disabled drops to `0.4` opacity.
- **Send Button:** Circular `30px × 30px` crisp white button (`#f2f2f5`) with dark upward arrow glyph (`#0b0b0c`), brightening to `#ffffff` on hover, compressing gently on press (`scale(0.96)`), and dimming to `0.35` opacity when disabled.
- **Ghost:** Transparent and borderless at rest with Secondary Ink (`#a8a8b3`) text (`padding: 5px 10px`); hover adds Ghost Hover fill (`rgba(255, 255, 255, 0.055)`) and Primary Ink (`#f2f2f5`). Used for `Reanudar`, `Limpiar WT`, `Diff`, `Copiar`, `Recargar`, `Cancelar`.
- **Danger:** Borderless neutral pill (`rgba(255, 255, 255, 0.06)` fill, Primary Ink `#f2f2f5`, `padding: 5px 10px` / `4px 9px` compact) preceded by a `6px` semantic red status dot (`#f87171`). Hover shifts cleanly into soft semantic red wash (`rgba(248, 113, 113, 0.14)`) with `#fca5a5` ink — zero red outline. Reserved for `Detener` and account removal.
- **Icon Button:** `30px × 30px` (`26px` small, `34px` on mobile), transparent at rest, shifting to Shell Hover (`rgba(255, 255, 255, 0.05)`) and Primary Ink on hover.
- **Focus:** Universal `2px solid rgba(242, 242, 245, 0.72)` `:focus-visible` outline at `2px` offset.

### Chips & Status Telemetry
Tabular neutral pills and `5px`–`7px` live dots reporting state without competing with prose.
- **Topbar Pickers (`repo-picker`, `accounts-pill-btn`, `relay-pill`):** Transparent and borderless at rest on the carbon topbar (`7px` radius), gaining `rgba(255, 255, 255, 0.05)` fill on hover. Once connected, `conn-pill` visually hides `#connText` using an accessible `sr-only` clip pattern so screen readers keep status context while only a quiet `6px` green dot remains visible.
- **Model & Effort Trigger Pill & Policy Select:** `Graphite Surface` (`#141417`) fill with `1px solid rgba(255, 255, 255, 0.065)` border (`8px` radius, `padding: 5px 10px 5px 8px`), pairing a `17px` monochrome white provider SVG, monospace model ID (`12px`), optional `rgba(255, 255, 255, 0.065)` (`5px` radius) effort pill, and muted caret. The companion revision-mode select (`.pill-select-wrap` + `.pill-select`) uses matching `#141417` styling with `padding: 5px 26px 5px 10px` and a positioned `11px` muted SVG caret (`right: 8px`). Both lift to `#1c1c21` with `rgba(255, 255, 255, 0.14)` border on hover.
- **Counters & Badges (`group-count`, `unread-badge`, `badge`, `ob-quota-pill`):** Full pills (`999px`) in `11px` tabular monospace, staying strictly neutral monochrome (including `.badge-git`, `.badge-team`, and `.ob-quota-pill strong` in Primary Ink). Active worker counts lift from `rgba(255, 255, 255, 0.065)` to `rgba(255, 255, 255, 0.13)` with Primary Ink; unread counts use solid Crisp White (`#f2f2f5`) with `#0b0b0c` digits.
- **Inline `@mention` Chips:** Monospace `12px` Primary Ink inside `rgba(255, 255, 255, 0.09)` (`4px` radius).

### Cards / Containers & Reading Stream
Unboxed agent prose on obsidian paired with borderless user turns, recessed code wells, and shadow-only modals.
- **Agent Message Row:** Unboxed directly on Obsidian Canvas (`#0b0b0c`), `70ch` max width, led by a quiet `11.5px` metadata line (semibold Secondary Ink sender + `11px` tabular monospace timestamp and optional token count). Collapsible `<details>` disclosures (`Razonamiento`, `Herramientas · N`) remain plain text triggers with a `90°`-rotating chevron until opened into a `Code Well` (`#111114`) monospace drawer (`max-height: 260px`, `1px solid rgba(255, 255, 255, 0.065)`).
- **User Turn:** Right-aligned container capped at `80%` width (`90%` mobile), `User Turn` fill (`#1b1b1f`), `border: none`, `16px` radius, `padding: 10px 15px`.
- **Fenced Code Block:** `Code Well` (`#111114`), `1px solid rgba(255, 255, 255, 0.065)` border, `10px` radius, topped by a subtle translucent header (`rgba(255, 255, 255, 0.025)`, `padding: 6px 12px`) carrying monospace language label and ghost `Copiar` button; body uses `padding: 12px 14px` at `12.2px` monospace.
- **Floating Modals (`Diff`, `Proyectos`):** Elevated Panel (`#1c1c21`), `14px` radius, `border: none`, `shadow-modal` over a `rgba(0, 0, 0, 0.72)` backdrop (`max-width: 780px` wide variant), framed internally by Elevated Sub-Surface (`#17171b`) header, footer, and active project cards separated by `1px solid rgba(255, 255, 255, 0.065)`.

### Inputs / Fields
Quiet matte fields that suppress native browser cancel chrome and surface borders and contrast only on hover or focus.
- **Floating Bottom Composer:** `Graphite Surface` (`#141417`) frame, `1px solid rgba(255, 255, 255, 0.09)` border, `18px` radius, `padding: 10px 10px 10px 16px`, housing an auto-growing transparent textarea (`13.5px`, `max-height: 180px`), inline `Auto` custom checkbox (`14px`, `4px` radius), and the circular `30px` white send button. `:focus-within` shifts the frame to `#17171b`, tightens the border to `rgba(255, 255, 255, 0.22)`, and adds a whisper `2px` neutral halo (`rgba(255, 255, 255, 0.09)`).
- **Expanding Chat Search:** Starts transparent and borderless (`116px` desktop / `106px` mobile, `7px` radius, `padding-left: 28px`, native WebKit cancel button hidden) and expands smoothly in `150ms` to `192px` (`152px` mobile) in `Graphite Surface` (`#141417`) with `rgba(255, 255, 255, 0.14)` border when focused or populated.
- **Sidebar Filter & Modal Inputs:** Transparent at rest in the sidebar (`rgba(255, 255, 255, 0.05)` hover -> `#141417` focus), and `Inset Well` (`#121215`) with `1px solid rgba(255, 255, 255, 0.14)` in modals/popovers (`7px` radius), deepening to `#0b0b0c` with `rgba(255, 255, 255, 0.22)` border on focus.
- **Form Errors:** `Signal Red Soft` fill (`rgba(248, 113, 113, 0.14)`), translucent red border (`rgba(248, 113, 113, 0.34)`), `7px` radius, `padding: 9px 11px`, `#fca5a5` `12px` copy.

### Navigation (Carbon Directory Rail)
Minimal channel and worker directory on Carbon Shell (`#0f0f11` on desktop, lifting to `#1c1c21` as a below-topbar slide-over drawer at `<= 760px`), `232px` wide, `1px solid rgba(255, 255, 255, 0.065)` right seam on desktop, `padding: 10px 8px 18px`.
- **Structure:** Borderless search input followed by grouped sections (`# equipo`, `Equipo fijo` + `Plantilla workers`, and `Workers dinámicos` with live `active/total` pill) separated by `16px` gaps and calm `11.5px` sentence-case group titles.
- **States:** Resting rows are transparent with Secondary Ink (`#a8a8b3`) text and muted `22px` icon slot (`padding: 7px 9px`, `8px` radius). Hover shifts to Shell Hover (`rgba(255, 255, 255, 0.05)`) and Primary Ink. Active selection adopts the borderless Selection Wash (`rgba(255, 255, 255, 0.085)`), `600` weight, and Primary Ink icon — with zero active borders and zero trailing directional arrows. Fixed role icons carry an inset `7px` status dot anchored bottom-right with a cutout ring (`#0f0f11` resting / `#1f1f24` active).

### Signature Component: Borderless Structured Worker Row
Dynamic `git worktree` task agents render as quiet two-line rows inside `Workers dinámicos` without enclosing boxes or trailing arrows:
- **Anatomy:** Left `22px` slot holding a `7px` live semantic status dot (idle `#52525b`, cancelled `#71717a`, completed `#34d399`, failed/blocked/cancelling `#f87171`, thinking/verifying/reviewing `#f59e0b` with soft amber ring, working/running_tool `#f2f2f5` with soft white ring; pulsing subtly `1 -> 0.72` only while active), followed by an `11px` uppercase `sans` domain role label (`0.04em` tracking, Muted Ink stepping up to Secondary Ink when active) stacked above the `12px` monospace task slug (ellipsis-truncated). Completed or idle workers omit redundant sublines; active or errored workers add one `11px` status detail line below.

### Signature Component: Two-Column Model & Account Popover
Unified `392px` (`min(392px, calc(100vw - 24px))`) floating selector opened from the topbar `Cuentas` button (revealing segmented `Líder | Revisor | Workers` target tabs in an Elevated Sub-Surface `#17171b` bar) or any agent's inline model trigger pill:
- **Anatomy:** Shadow-only Elevated Panel (`#1c1c21`, `14px` radius, `border: none`, `shadow-modal`) split into a `54px` Elevated Sub-Surface (`#17171b`) left provider/account icon rail (`38px × 38px` `9px`-radius buttons with multi-account numeric pills and `6px` amber attention dots ringed by `#17171b` + bottom `+` button) and a right column containing account title/actions, collapsible auth/quota drawer (monochrome quota pills), `36px` inset model search, scrollable radio-button model list (`16px` circular radio with `8px` crisp white active dot, borderless `rgba(255, 255, 255, 0.085)` selected row), and an Elevated Sub-Surface (`#17171b`) footer housing the reasoning-effort selector.

### Named Rules
**The Unboxed Reading Wall Rule.** Agent responses render directly on the `#0b0b0c` obsidian canvas with no surrounding card or border; only the engineer's own turns sit inside borderless `#1b1b1f` `16px`-radius bubbles to separate prompts from multi-agent output.

## Do's and Don'ts

### Do:
- **Do** preserve the pure monochrome obsidian-and-carbon tonal ladder (`#0b0b0c` canvas, `#0f0f11` shell, `#141417` resting controls, `#17171b` subordinate elevated bands/rails, `#1c1c21` floating panels) with zero hue-tinted surfaces.
- **Do** enforce the Semantic-Only Color Rule: use crisp white (`#f2f2f5`) and neutral washes (`rgba(255, 255, 255, 0.085)`) for primary actions, selection, and metadata badges (`git`, `team`, quota pills), reserving `#34d399`, `#f59e0b`, `#f87171`, and diff greens/reds solely for operational status dots, diffs, auth warnings, and destructive hover/error feedback.
- **Do** keep active sidebar rows, user turns, resting danger pills, and floating overlays free of decorative borders and trailing arrows — using tonal wash on active rows, a leading `6px` red dot on resting danger pills, and pure-black shadows (`shadow-float`, `shadow-modal`) on overlays.
- **Do** align conversation turns and the floating `18px`-radius composer within the shared `70ch` centered reading column, keeping the chat header seamless (`border-bottom: 1px solid transparent`) and anchoring the mobile drawer below the `42px` topbar.
- **Do** use tabular monospace (`font-variant-numeric: tabular-nums`) for model IDs, dynamic worker task slugs, token counts, timestamps, relay telemetry, and numeric policy inputs.
- **Do** maintain WCAG AA contrast (`>= 4.5:1`), visible `2px solid rgba(242, 242, 245, 0.72)` `:focus-visible` outlines, screen-reader-accessible status text (e.g. `sr-only` `#connText`), `prefers-reduced-motion: reduce`, Spanish domain terminology (`#equipo`, `Equipo fijo`, `Workers dinámicos`, `Plantilla workers`, `Líder`, `Revisor`, `Cuentas`, `Diff`, `Proyectos`), and 100% offline self-contained inline SVGs.

### Don't:
- **Don't** introduce colored/blue/indigo shell backgrounds, colored brand accents, green non-status badges, or active row outlines/chevrons into the monochrome chrome.
- **Don't** add hairline ghost borders around floating overlays (modals, model/account popover, mention autocomplete, toasts, scroll-to-bottom button, mobile drawer); reserve `1px` seams for docked shell boundaries and recessed content wells.
- **Don't** box agent messages into cards or bubbles; let markdown prose, blockquotes, and fenced code wells rest cleanly on `#0b0b0c`.
- **Don't** load external fonts, CDNs, icon font packs, or build-time CSS frameworks; everything must render offline under `default-src 'self'` and `font-src 'self'`.
- **Don't** run theatrical or aggressive animations on UI chrome; restrict pulsing to subtle `1 -> 0.72` opacity on live in-flight status dots and loading skeletons, and keep state transitions within `120ms`–`180ms`.
- **Don't** place `#8c8c98` muted text on bright selected elevated rows (`>= #25252b`) where contrast drops below `4.5:1`; step muted sub-labels up to `#a8a8b3` on active states.
