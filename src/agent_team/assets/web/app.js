(() => {
  "use strict";

  const THEME_KEY = "agent-team-theme";
  const NEAR_BOTTOM_PX = 80;
  const COMPOSER_MAX_HEIGHT = 180;

  const state = {
    repoName: "",
    repoRoot: "",
    preset: "lead-workers",
    dryRun: false,
    gitStatus: { branch: "", dirty: false, changed_count: 0 },
    runInProgress: false,
    runActionPending: false,
    runs: [],
    activeRunId: "",
    agents: {},
    teamMessages: [],
    activeChannel: "team", // "team" or "agent:<id>"
    inspectedAgentId: "",
    activeTab: "reasoning",
    diffMode: "agent", // "agent" | "run"
    unreadByChannel: { team: 0 },
    liveStreams: {}, // key `${channel}::${agentId}` -> { text }
    agentQuery: "",
    messageQuery: "",
    rawDiff: "",
    forceScroll: false,
    suppressScrollButtonUntil: 0,
    eventSource: null,
  };

  const els = {
    workbench: document.querySelector(".workbench"),
    sidebar: document.getElementById("sidebar"),
    inspector: document.getElementById("inspector"),
    drawerBackdrop: document.getElementById("drawerBackdrop"),
    toggleSidebarBtn: document.getElementById("toggleSidebarBtn"),
    toggleInspectorBtn: document.getElementById("toggleInspectorBtn"),
    themeToggleBtn: document.getElementById("themeToggleBtn"),
    repoName: document.getElementById("repoName"),
    runSelect: document.getElementById("runSelect"),
    connPill: document.getElementById("connPill"),
    connText: document.getElementById("connText"),
    teamChannelBtn: document.getElementById("teamChannelBtn"),
    teamUnread: document.getElementById("teamUnread"),
    agentSearchInput: document.getElementById("agentSearchInput"),
    activeRunBanner: document.getElementById("activeRunBanner"),
    baseAgentsList: document.getElementById("baseAgentsList"),
    taskAgentsList: document.getElementById("taskAgentsList"),
    chatTitle: document.getElementById("chatTitle"),
    chatSubtitle: document.getElementById("chatSubtitle"),
    chatSearchInput: document.getElementById("chatSearchInput"),
    chatHeaderMeta: document.getElementById("chatHeaderMeta"),
    messageStream: document.getElementById("messageStream"),
    scrollToBottomBtn: document.getElementById("scrollToBottomBtn"),
    mentionPopover: document.getElementById("mentionPopover"),
    mentionBar: document.getElementById("mentionBar"),
    composerForm: document.getElementById("composerForm"),
    composerInput: document.getElementById("composerInput"),
    delegationToggleWrap: document.getElementById("delegationToggleWrap"),
    delegationToggle: document.getElementById("delegationToggle"),
    inspectorAgentSelect: document.getElementById("inspectorAgentSelect"),
    inspectorMeta: document.getElementById("inspectorMeta"),
    reasoningCountBadge: document.getElementById("reasoningCountBadge"),
    toolsCountBadge: document.getElementById("toolsCountBadge"),
    reasoningList: document.getElementById("reasoningList"),
    toolsList: document.getElementById("toolsList"),
    tokenStats: document.getElementById("tokenStats"),
    contextMeta: document.getElementById("contextMeta"),
    contextBrief: document.getElementById("contextBrief"),
    diffBranchLabel: document.getElementById("diffBranchLabel"),
    diffViewer: document.getElementById("diffViewer"),
    refreshDiffBtn: document.getElementById("refreshDiffBtn"),
    copyDiffBtn: document.getElementById("copyDiffBtn"),
    openRunModalBtn: document.getElementById("openRunModalBtn"),
    runModal: document.getElementById("runModal"),
    closeRunModalBtn: document.getElementById("closeRunModalBtn"),
    cancelRunModalBtn: document.getElementById("cancelRunModalBtn"),
    startRunForm: document.getElementById("startRunForm"),
    runGoalInput: document.getElementById("runGoalInput"),
    runPresetSelect: document.getElementById("runPresetSelect"),
    runDryRunCheck: document.getElementById("runDryRunCheck"),
    runModalError: document.getElementById("runModalError"),
    runDirtyWarning: document.getElementById("runDirtyWarning"),
    runActionsBar: document.getElementById("runActionsBar"),
    runActionsMeta: document.getElementById("runActionsMeta"),
    runDiffBtn: document.getElementById("runDiffBtn"),
    runMergeBtn: document.getElementById("runMergeBtn"),
    runPrBtn: document.getElementById("runPrBtn"),
    runCleanupBtn: document.getElementById("runCleanupBtn"),
    runDiscardBtn: document.getElementById("runDiscardBtn"),
    projectPickerBtn: document.getElementById("projectPickerBtn"),
    projectModal: document.getElementById("projectModal"),
    closeProjectModalBtn: document.getElementById("closeProjectModalBtn"),
    cancelProjectModalBtn: document.getElementById("cancelProjectModalBtn"),
    activeProjectRow: document.getElementById("activeProjectRow"),
    recentProjectsList: document.getElementById("recentProjectsList"),
    siblingProjectsList: document.getElementById("siblingProjectsList"),
    browseUpBtn: document.getElementById("browseUpBtn"),
    browsePathLabel: document.getElementById("browsePathLabel"),
    browseList: document.getElementById("browseList"),
    manualPathForm: document.getElementById("manualPathForm"),
    manualPathInput: document.getElementById("manualPathInput"),
    useBrowsePathBtn: document.getElementById("useBrowsePathBtn"),
    projectModalError: document.getElementById("projectModalError"),
    toastContainer: document.getElementById("toastContainer"),
  };

  const mention = {
    open: false,
    items: [],
    index: 0,
    range: null,
    query: "",
  };

  function on(el, type, handler, opts) {
    if (el) el.addEventListener(type, handler, opts);
  }

  function esc(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function formatTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function formatUnread(count) {
    return Number(count) > 99 ? "99+" : String(Number(count) || 0);
  }

  function statusLabel(status) {
    const map = {
      idle: "en espera",
      thinking: "razonando",
      working: "trabajando",
      running_tool: "ejecutando herramienta",
      verifying: "verificando tests",
      reviewing: "revisando",
      completed: "completado",
      failed: "error",
      error: "error",
      blocked: "bloqueado",
      running: "en ejecución",
      pending: "pendiente",
      cancelled: "cancelada",
    };
    return map[status] || status || "en espera";
  }

  function runStatusClass(status) {
    const value = String(status || "").toLowerCase();
    if (["failed", "error", "cancelled"].includes(value)) return "failed";
    if (["completed", "success"].includes(value)) return "completed";
    if (["blocked", "paused"].includes(value)) return "blocked";
    return "running";
  }

  function roleSlug(role) {
    const slug = String(role || "agent")
      .toLowerCase()
      .replace(/[^a-z0-9_-]+/g, "-")
      .replace(/^-+|-+$/g, "");
    return slug || "agent";
  }

  function agentInitials(ag) {
    const source = String((ag && (ag.label || ag.agent_id)) || "?")
      .replace(/^[@#]+/, "")
      .trim();
    const words = source.split(/[\s_\-/.:]+/).filter(Boolean);
    if (!words.length) return "?";
    if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
    return (words[0][0] + words[1][0]).toUpperCase();
  }

  function isTaskAgent(ag) {
    if (!ag) return false;
    return String(ag.agent_id || "").startsWith("task:") || ag.role === "task";
  }

  function agentMatches(ag, query) {
    if (!query) return true;
    const haystack = [ag.agent_id, ag.label, ag.role, ag.model]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return haystack.includes(query);
  }

  // ---------------------------------------------------------------- Toasts

  function toast(message, tone = "info") {
    const container = els.toastContainer;
    if (!container) return;
    const node = document.createElement("div");
    node.className = `toast toast-${tone}`;
    node.textContent = String(message ?? "");
    container.appendChild(node);
    if (typeof window.requestAnimationFrame === "function") {
      window.requestAnimationFrame(() => node.classList.add("show"));
    } else {
      node.classList.add("show");
    }
    window.setTimeout(() => {
      node.classList.remove("show");
      window.setTimeout(() => node.remove(), 260);
    }, 3600);
  }

  async function copyText(text, okMessage) {
    const value = String(text ?? "");
    if (!value) {
      toast("No hay nada que copiar", "warning");
      return;
    }
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(value);
      } else {
        const area = document.createElement("textarea");
        area.value = value;
        area.setAttribute("readonly", "");
        area.style.position = "fixed";
        area.style.opacity = "0";
        document.body.appendChild(area);
        area.select();
        document.execCommand("copy");
        area.remove();
      }
      toast(okMessage || "Copiado al portapapeles", "success");
    } catch (err) {
      const detail = err && err.message ? err.message : String(err);
      toast(`No se pudo copiar: ${detail}`, "error");
    }
  }

  // ---------------------------------------------------------------- Theme

  function currentTheme() {
    return document.documentElement.dataset.theme === "light" ? "light" : "dark";
  }

  function applyTheme(theme, persist = true) {
    const normalized = theme === "light" ? "light" : "dark";
    document.documentElement.dataset.theme = normalized;
    if (persist) {
      try {
        window.localStorage.setItem(THEME_KEY, normalized);
      } catch (_e) {
        /* localStorage may be unavailable (private mode / file://) */
      }
    }
    if (els.themeToggleBtn) {
      const isLight = normalized === "light";
      els.themeToggleBtn.textContent = isLight ? "☀️ Claro" : "🌙 Oscuro";
      els.themeToggleBtn.setAttribute(
        "aria-label",
        isLight ? "Cambiar a tema oscuro" : "Cambiar a tema claro"
      );
      els.themeToggleBtn.title = isLight
        ? "Tema actual: claro · cambiar a oscuro"
        : "Tema actual: oscuro · cambiar a claro";
    }
  }

  function initTheme() {
    let saved = "";
    try {
      saved = window.localStorage.getItem(THEME_KEY) || "";
    } catch (_e) {
      saved = "";
    }
    applyTheme(saved === "light" ? "light" : "dark", false);
  }

  // ------------------------------------------------------- Pane toggles / drawers

  function syncDrawerBackdrop() {
    if (!els.drawerBackdrop) return;
    const open = Boolean(
      (els.sidebar && els.sidebar.classList.contains("drawer-open")) ||
        (els.inspector && els.inspector.classList.contains("drawer-open"))
    );
    els.drawerBackdrop.classList.toggle("hidden", !open);
    els.drawerBackdrop.setAttribute("aria-hidden", open ? "false" : "true");
  }

  function closeDrawers() {
    if (els.sidebar) els.sidebar.classList.remove("drawer-open");
    if (els.inspector) els.inspector.classList.remove("drawer-open");
    syncDrawerBackdrop();
  }

  function toggleSidebarPane() {
    if (!els.workbench) return;
    if (window.innerWidth > 760) {
      els.workbench.classList.toggle("sidebar-collapsed");
      closeDrawers();
      return;
    }
    const willOpen = Boolean(els.sidebar && !els.sidebar.classList.contains("drawer-open"));
    closeDrawers();
    if (willOpen && els.sidebar) els.sidebar.classList.add("drawer-open");
    syncDrawerBackdrop();
  }

  function toggleInspectorPane() {
    if (!els.workbench) return;
    if (window.innerWidth > 1080) {
      els.workbench.classList.toggle("inspector-collapsed");
      closeDrawers();
      return;
    }
    const willOpen = Boolean(els.inspector && !els.inspector.classList.contains("drawer-open"));
    closeDrawers();
    if (willOpen && els.inspector) els.inspector.classList.add("drawer-open");
    syncDrawerBackdrop();
  }

  function handleViewportChange() {
    if (window.innerWidth > 760 && els.sidebar) els.sidebar.classList.remove("drawer-open");
    if (window.innerWidth > 1080 && els.inspector) els.inspector.classList.remove("drawer-open");
    syncDrawerBackdrop();
  }

  // ---------------------------------------------------------------- Markdown

  function renderCodeBlock(block) {
    const lang = block && block.lang ? block.lang : "código";
    const rawCode = block && typeof block.code === "string" ? block.code : "";
    return `
      <div class="code-block-wrap">
        <div class="code-block-head">
          <span>${esc(lang)}</span>
          <button class="copy-code-btn" type="button" aria-label="Copiar bloque de código">Copiar</button>
        </div>
        <pre><code>${esc(rawCode)}</code></pre>
      </div>`;
  }

  function renderInline(input) {
    const stash = [];
    let text = String(input ?? "");

    text = text.replace(/`([^`\n]+)`/g, (_m, code) => {
      const token = `\u0000I${stash.length}\u0000`;
      stash.push(`<code>${code}</code>`);
      return token;
    });

    text = text.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_m, label, url) => {
      const token = `\u0000I${stash.length}\u0000`;
      stash.push(`<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`);
      return token;
    });

    text = text.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
    text = text.replace(/~~([^~\n]+)~~/g, "<del>$1</del>");
    text = text.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
    text = text.replace(
      /(^|[\s(])@([a-zA-Z0-9_:-]+(?:\.[a-zA-Z0-9_:-]+)*)/g,
      '$1<span class="mention-chip-inline">@$2</span>'
    );

    return text.replace(/\u0000I(\d+)\u0000/g, (_m, idx) => stash[Number(idx)] || "");
  }

  function renderMarkdown(raw) {
    const source = String(raw ?? "");
    if (!source.trim()) return "<p></p>";

    // Extract fenced code blocks BEFORE escaping so their raw text is preserved.
    const codeBlocks = [];
    const withPlaceholders = source.replace(
      /```([a-zA-Z0-9_+-]*)[ \t]*\r?\n([\s\S]*?)```/g,
      (_m, lang, code) => {
        const idx = codeBlocks.length;
        codeBlocks.push({ lang: lang || "", code: String(code).replace(/\r?\n$/, "") });
        return `\u0000CB${idx}\u0000`;
      }
    );

    // Escape first: every subsequent transformation only adds whitelisted tags.
    const safe = esc(withPlaceholders);
    const lines = safe.split(/\r?\n/);
    const html = [];
    let paragraph = [];
    let list = null; // { type: "ul" | "ol", items: [] }
    let quote = [];

    const flushParagraph = () => {
      if (!paragraph.length) return;
      const body = renderInline(paragraph.join("\n")).replace(/\n/g, "<br>");
      html.push(`<p>${body}</p>`);
      paragraph = [];
    };
    const flushList = () => {
      if (!list) return;
      const tag = list.type === "ol" ? "ol" : "ul";
      const items = list.items.map((item) => `<li>${renderInline(item)}</li>`).join("");
      html.push(`<${tag}>${items}</${tag}>`);
      list = null;
    };
    const flushQuote = () => {
      if (!quote.length) return;
      const body = quote.map((item) => `<p>${renderInline(item)}</p>`).join("");
      html.push(`<blockquote>${body}</blockquote>`);
      quote = [];
    };
    const flushAll = () => {
      flushParagraph();
      flushList();
      flushQuote();
    };

    for (const line of lines) {
      const trimmed = line.trim();

      if (!trimmed) {
        flushAll();
        continue;
      }

      const codeMatch = trimmed.match(/^\u0000CB(\d+)\u0000$/);
      if (codeMatch) {
        flushAll();
        html.push(renderCodeBlock(codeBlocks[Number(codeMatch[1])] || ""));
        continue;
      }

      const heading = trimmed.match(/^(#{1,4})\s+(.*)$/);
      if (heading) {
        flushAll();
        const level = heading[1].length;
        html.push(`<h${level}>${renderInline(heading[2])}</h${level}>`);
        continue;
      }

      const unordered = line.match(/^\s*[-*+]\s+(.*)$/);
      if (unordered) {
        flushParagraph();
        flushQuote();
        if (!list || list.type !== "ul") {
          flushList();
          list = { type: "ul", items: [] };
        }
        list.items.push(unordered[1]);
        continue;
      }

      const ordered = line.match(/^\s*\d+[.)]\s+(.*)$/);
      if (ordered) {
        flushParagraph();
        flushQuote();
        if (!list || list.type !== "ol") {
          flushList();
          list = { type: "ol", items: [] };
        }
        list.items.push(ordered[1]);
        continue;
      }

      const blockquote = line.match(/^\s*&gt;\s?(.*)$/);
      if (blockquote) {
        flushParagraph();
        flushList();
        quote.push(blockquote[1]);
        continue;
      }

      flushList();
      flushQuote();
      paragraph.push(trimmed);
    }

    flushAll();
    return html.join("") || "<p></p>";
  }

  // ---------------------------------------------------------------- Sidebar

  function renderActiveRunBanner() {
    const banner = els.activeRunBanner;
    if (!banner) return;

    const run = state.runs.find((r) => r.run_id === state.activeRunId);
    if (!run) {
      banner.classList.add("hidden");
      banner.innerHTML = "";
      return;
    }

    const taskAgents = Object.values(state.agents).filter(isTaskAgent);
    const total = taskAgents.length || Number(run.tasks_total) || 0;
    const done = taskAgents.length
      ? taskAgents.filter((ag) => ag.status === "completed").length
      : Number(run.tasks_done) || 0;
    const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
    const goal = String(run.goal || "").replace(/\s+/g, " ").trim();
    const snippet = goal.length > 110 ? `${goal.slice(0, 109).trimEnd()}…` : goal;

    banner.classList.remove("hidden");
    banner.innerHTML = `
      <div class="run-banner-head">
        <span class="run-banner-title">${esc(run.preset || state.preset)}</span>
        <span class="run-status-badge ${runStatusClass(run.status)}">${esc(statusLabel(run.status))}</span>
      </div>
      <p class="run-banner-goal" title="${esc(goal)}">${esc(snippet || "Sin objetivo registrado")}</p>
      <div class="run-progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}">
        <div class="run-progress-fill" style="width:${pct}%"></div>
      </div>
      <div class="run-banner-meta"><span>${done}/${total} tareas completadas</span><span>${pct}%</span></div>
    `;
  }

  function renderAgentRow(ag) {
    const channel = `agent:${ag.agent_id}`;
    const active = state.activeChannel === channel;
    const unread = state.unreadByChannel[channel] || 0;
    const status = ag.status || "idle";
    const slug = roleSlug(ag.role);
    const sub = ag.status_detail || statusLabel(status);
    return `
      <button class="channel-row ${active ? "active" : ""} role-${esc(slug)}" data-channel="${esc(channel)}" type="button" title="${esc(
        ag.label || ag.agent_id
      )} · ${esc(statusLabel(status))}">
        <span class="agent-avatar-wrap" aria-hidden="true">
          <span class="agent-avatar role-${esc(slug)}">${esc(agentInitials(ag))}</span>
          <span class="status-dot ${esc(status)}"></span>
        </span>
        <span class="channel-main">
          <span class="channel-name">${esc(ag.label || ag.agent_id)}</span>
          <span class="channel-sub">${esc(sub)} · ${esc(ag.model || "")}</span>
        </span>
        <span class="unread-badge ${unread > 0 ? "" : "hidden"}">${esc(formatUnread(unread))}</span>
      </button>
    `;
  }

  function renderSidebar() {
    const unreadTeam = state.unreadByChannel.team || 0;
    if (els.teamChannelBtn) {
      els.teamChannelBtn.classList.toggle("active", state.activeChannel === "team");
    }
    if (els.teamUnread) {
      if (unreadTeam > 0 && state.activeChannel !== "team") {
        els.teamUnread.textContent = formatUnread(unreadTeam);
        els.teamUnread.classList.remove("hidden");
      } else {
        els.teamUnread.classList.add("hidden");
      }
    }

    const query = state.agentQuery.trim().toLowerCase();
    const base = [];
    const tasks = [];
    Object.values(state.agents).forEach((ag) => {
      if (!agentMatches(ag, query)) return;
      if (isTaskAgent(ag)) tasks.push(ag);
      else base.push(ag);
    });

    const renderGroup = (list, container, emptyText) => {
      if (!container) return;
      if (!list.length) {
        const text = query ? `Ningún agente coincide con «${query}».` : emptyText;
        container.innerHTML = `<div class="empty-inline">${esc(text)}</div>`;
        return;
      }
      container.innerHTML = list.map(renderAgentRow).join("");
      container.querySelectorAll(".channel-row").forEach((btn) => {
        btn.addEventListener("click", () => selectChannel(btn.dataset.channel));
      });
    };

    renderGroup(base, els.baseAgentsList, "Sin agentes configurados.");
    renderGroup(tasks, els.taskAgentsList, "Lanza una ejecución para ver tareas paralelas aquí.");

    // Sync inspector dropdown
    const ids = Object.keys(state.agents);
    if (!state.inspectedAgentId || !state.agents[state.inspectedAgentId]) {
      state.inspectedAgentId = ids[0] || "";
    }
    if (els.inspectorAgentSelect) {
      els.inspectorAgentSelect.innerHTML = ids
        .map((id) => {
          const ag = state.agents[id];
          const sel = id === state.inspectedAgentId ? "selected" : "";
          return `<option value="${esc(id)}" ${sel}>@${esc(id)} (${esc(
            ag.label || ag.agent_id || id
          )})</option>`;
        })
        .join("");
    }

    renderActiveRunBanner();
    renderRunActions();
  }

  function activeRunEntry() {
    return state.runs.find((r) => r.run_id === state.activeRunId) || null;
  }

  function renderRunActions() {
    const bar = els.runActionsBar;
    if (!bar) return;
    const run = activeRunEntry();
    if (!run) {
      bar.classList.add("hidden");
      return;
    }
    bar.classList.remove("hidden");

    const branch = String(run.integration_branch || "");
    const worktrees = Number(run.worktrees_count) || 0;
    const busy = Boolean(
      state.runActionPending || (state.runInProgress && run.run_id === state.activeRunId)
    );
    const hasBranch = Boolean(run.integration_exists);

    const meta = [];
    if (branch) meta.push(`<code>${esc(branch)}</code>`);
    meta.push(`${worktrees} worktree${worktrees === 1 ? "" : "s"}`);
    if (run.pr_url) {
      meta.push(
        `<a class="run-actions-link" href="${esc(run.pr_url)}" target="_blank" rel="noopener">PR</a>`
      );
    }
    if (!hasBranch) meta.push('<span class="run-actions-warn">rama no disponible</span>');
    if (els.runActionsMeta) {
      els.runActionsMeta.innerHTML = meta.join('<span class="run-actions-sep">·</span>');
    }

    const disabled = (el, value) => {
      if (el) el.disabled = value;
    };
    disabled(els.runDiffBtn, !hasBranch);
    disabled(els.runMergeBtn, !hasBranch || busy);
    disabled(els.runPrBtn, !hasBranch || busy);
    disabled(els.runCleanupBtn, busy || worktrees === 0);
    disabled(els.runDiscardBtn, busy || (!hasBranch && worktrees === 0));
  }

  function renderRunDirtyWarning() {
    const el = els.runDirtyWarning;
    if (!el) return;
    const gs = state.gitStatus || {};
    const count = Number(gs.changed_count) || 0;
    if (!gs.dirty) {
      el.classList.add("hidden");
      el.innerHTML = "";
      return;
    }
    const branch = gs.branch ? ` en <code>${esc(gs.branch)}</code>` : "";
    el.innerHTML = `⚠️ Tienes <strong>${count}</strong> archivo(s) sin commitear${branch}. La ejecución partirá del último commit (<code>HEAD</code>).`;
    el.classList.remove("hidden");
  }

  function renderMentionBar() {
    if (!els.mentionBar) return;
    if (state.activeChannel !== "team") {
      els.mentionBar.classList.add("hidden");
      if (els.delegationToggleWrap) els.delegationToggleWrap.classList.add("hidden");
      return;
    }
    els.mentionBar.classList.remove("hidden");
    if (els.delegationToggleWrap) els.delegationToggleWrap.classList.remove("hidden");

    const chips = ["todos", ...Object.keys(state.agents)];
    els.mentionBar.innerHTML = chips
      .map((id) => `<button class="mention-btn" data-mention="@${esc(id)}" type="button">@${esc(id)}</button>`)
      .join("");
    els.mentionBar.querySelectorAll(".mention-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const token = `${btn.dataset.mention} `;
        els.composerInput.value = (els.composerInput.value ? `${els.composerInput.value} ` : "") + token;
        hideMentionPopover();
        autoGrowComposer();
        els.composerInput.focus();
      });
    });
  }

  // ---------------------------------------------------------------- Chat stream

  function isNearBottom() {
    const el = els.messageStream;
    if (!el) return true;
    return el.scrollHeight - el.scrollTop - el.clientHeight <= NEAR_BOTTOM_PX;
  }

  function updateScrollButton() {
    const btn = els.scrollToBottomBtn;
    const el = els.messageStream;
    if (!btn || !el) return;
    if (Date.now() < state.suppressScrollButtonUntil) {
      btn.classList.add("hidden");
      return;
    }
    const overflow = el.scrollHeight > el.clientHeight + 4;
    btn.classList.toggle("hidden", !overflow || isNearBottom());
  }

  function scrollToBottom(smooth) {
    const el = els.messageStream;
    if (!el) return;
    if (smooth && typeof el.scrollTo === "function") {
      el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    } else {
      el.scrollTop = el.scrollHeight;
    }
    if (els.scrollToBottomBtn) els.scrollToBottomBtn.classList.add("hidden");
  }

  function messageMatches(msg, query) {
    if (!query) return true;
    const haystack = `${msg.content || ""}\n${msg.sender_label || ""}\n${msg.sender_id || ""}`.toLowerCase();
    return haystack.includes(query);
  }

  function renderMessageRow(msg) {
    const roleCls =
      msg.sender_role === "user" ? "user" : msg.sender_role === "system" ? "system" : "agent";
    let extra = "";
    if (msg.reasoning) {
      extra += `
        <details class="msg-details">
          <summary>Ver razonamiento (${esc(msg.reasoning.length)} caracteres)</summary>
          <div class="msg-details-content">${esc(msg.reasoning)}</div>
        </details>`;
    }
    if (msg.tools && msg.tools.length) {
      const toolText = msg.tools
        .map(
          (t) =>
            `${t.name} [${t.state || "DONE"}]\nargs: ${JSON.stringify(t.parameters || {})}\n${t.output || ""}`
        )
        .join("\n---\n");
      extra += `
        <details class="msg-details">
          <summary>Ver herramientas (${msg.tools.length})</summary>
          <div class="msg-details-content">${esc(toolText)}</div>
        </details>`;
    }
    return `
      <article class="msg-row ${roleCls}">
        <div class="msg-meta">
          <span class="msg-sender">${esc(msg.sender_label)}</span>
          ${
            msg.sender_id && msg.sender_id !== "user"
              ? `<span class="msg-handle">@${esc(msg.sender_id)}</span>`
              : ""
          }
          <span class="msg-time">${esc(formatTime(msg.timestamp))}</span>
        </div>
        <div class="msg-body">${renderMarkdown(msg.content)}</div>
        ${extra}
      </article>
    `;
  }

  function renderMessages() {
    const streamEl = els.messageStream;
    if (!streamEl) return;

    const stick = state.forceScroll || isNearBottom();
    state.forceScroll = false;
    const previousScrollTop = streamEl.scrollTop;

    const isTeam = state.activeChannel === "team";
    let allMsgs = [];
    let baseMeta = "";

    if (isTeam) {
      if (els.chatTitle) els.chatTitle.textContent = "# equipo";
      if (els.chatSubtitle) {
        els.chatSubtitle.textContent =
          "Sin @mención responde y coordina el líder · usa @agente o @todos";
      }
      if (els.composerInput) {
        els.composerInput.placeholder =
          "Escribe en #equipo (sin mención coordina el líder, o usa @agente / @todos)…";
      }
      baseMeta = `<span class="meta-pill">${Object.keys(state.agents).length} agentes</span>`;
      allMsgs = state.teamMessages;
    } else {
      const aid = state.activeChannel.slice("agent:".length);
      const ag = state.agents[aid];
      if (els.chatTitle) {
        els.chatTitle.textContent = ag ? `@${ag.agent_id} · ${ag.label}` : aid;
      }
      if (els.chatSubtitle) {
        els.chatSubtitle.textContent = ag
          ? `${ag.preset} · modelo ${ag.model} · rama ${ag.branch || "HEAD"}`
          : "";
      }
      if (els.composerInput) {
        els.composerInput.placeholder = `Escribe directamente a @${aid} en su propio contexto y worktree…`;
      }
      baseMeta = ag ? `<span class="meta-pill">${esc(statusLabel(ag.status))}</span>` : "";
      allMsgs = ag ? ag.direct_messages || [] : [];
    }

    const query = state.messageQuery.trim().toLowerCase();
    const msgs = query ? allMsgs.filter((msg) => messageMatches(msg, query)) : allMsgs.slice();

    if (els.chatHeaderMeta) {
      els.chatHeaderMeta.innerHTML = query
        ? `${baseMeta}<span class="meta-pill">${msgs.length}/${allMsgs.length} mensajes</span>`
        : baseMeta;
    }

    const parts = [];
    msgs.forEach((msg) => parts.push(renderMessageRow(msg)));

    // Active live streaming bubbles for current channel
    Object.entries(state.liveStreams).forEach(([key, live]) => {
      if (!key.startsWith(`${state.activeChannel}::`)) return;
      if (query && !String(live.text || "").toLowerCase().includes(query)) return;
      const aid = key.split("::")[1];
      const ag = state.agents[aid];
      parts.push(`
        <article class="msg-row agent">
          <div class="msg-meta">
            <span class="msg-sender">${esc(ag ? ag.label : aid)}</span>
            <span class="msg-handle">@${esc(aid)}</span>
            <span class="msg-time">escribiendo en vivo…</span>
          </div>
          <div class="msg-body streaming-card">${renderMarkdown(live.text || "Pensando…")}</div>
        </article>
      `);
    });

    if (!parts.length) {
      if (query && allMsgs.length) {
        parts.push(`
          <div class="empty-state">
            <h3>Sin resultados</h3>
            <p>Ningún mensaje coincide con «${esc(state.messageQuery.trim())}».</p>
          </div>
        `);
      } else {
        parts.push(`
          <div class="empty-state">
            <h3>${isTeam ? "Sala del equipo lista" : "Chat directo 1 a 1"}</h3>
            <p>${
              isTeam
                ? "Escribe un mensaje para coordinar con el líder, usa @todos para hablar con todo el equipo a la vez, o pulsa «Nueva ejecución» arriba para lanzar tareas paralelas en worktrees."
                : "Aquí mantienes una conversación privada y persistente con este agente dentro de su rama y contexto."
            }</p>
          </div>
        `);
      }
    }

    streamEl.innerHTML = parts.join("");
    if (stick) {
      streamEl.scrollTop = streamEl.scrollHeight;
    } else {
      streamEl.scrollTop = previousScrollTop;
    }
    updateScrollButton();
  }

  // ---------------------------------------------------------------- Inspector

  function setCountBadge(el, count) {
    if (!el) return;
    el.textContent = String(count || 0);
    el.classList.toggle("hidden", !count);
  }

  function renderInspector() {
    const ag = state.agents[state.inspectedAgentId];
    if (!ag) {
      if (els.inspectorMeta) els.inspectorMeta.textContent = "Sin agente seleccionado.";
      setCountBadge(els.reasoningCountBadge, 0);
      setCountBadge(els.toolsCountBadge, 0);
      return;
    }

    if (els.inspectorMeta) {
      els.inspectorMeta.innerHTML = `
        <span class="status-dot ${esc(ag.status)}" style="margin-top:0"></span>
        <span>${esc(statusLabel(ag.status))} · ${esc(ag.status_detail || "")}</span>
      `;
    }

    // Tab 1: Reasoning & Tools
    const rLog = ag.reasoning_log || [];
    const tLog = ag.tool_log || [];
    setCountBadge(els.reasoningCountBadge, rLog.length);
    setCountBadge(els.toolsCountBadge, tLog.length);

    if (els.reasoningList) {
      els.reasoningList.innerHTML = rLog.length
        ? rLog
            .slice()
            .reverse()
            .map(
              (r) => `
            <div class="trace-item">
              <div class="trace-item-head"><span>pensamiento</span><span>${esc(formatTime(r.timestamp))}</span></div>
              <pre>${esc(r.text)}</pre>
            </div>`
            )
            .join("")
        : `<div class="empty-inline">Aún no hay bloques de razonamiento registrados para @${esc(ag.agent_id)}.</div>`;
    }

    if (els.toolsList) {
      els.toolsList.innerHTML = tLog.length
        ? tLog
            .slice()
            .reverse()
            .map(
              (t) => `
            <div class="trace-item">
              <div class="trace-item-head"><span>${esc(t.name)}</span><span>${esc(t.state || "DONE")}</span></div>
              <pre>${esc(JSON.stringify(t.parameters || {}, null, 2))}${t.output ? "\n\n" + esc(t.output) : ""}</pre>
            </div>`
            )
            .join("")
        : `<div class="empty-inline">Sin herramientas ejecutadas todavía.</div>`;
    }

    // Tab 2: Context
    const u = ag.usage || {};
    const inTok = u.input_tokens ?? u.prompt_tokens ?? 0;
    const outTok = u.output_tokens ?? u.completion_tokens ?? 0;
    const thinkTok = u.thinking_tokens ?? u.reasoning_tokens ?? 0;
    const cacheTok = u.cache_read_tokens ?? 0;
    if (els.tokenStats) {
      els.tokenStats.innerHTML = [
        ["Input tokens", inTok],
        ["Output tokens", outTok],
        ["Thinking tokens", thinkTok],
        ["Cache read", cacheTok],
      ]
        .map(([k, v]) => `<div class="token-cell"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`)
        .join("");
    }

    if (els.contextMeta) {
      els.contextMeta.innerHTML = [
        ["Modelo", `${ag.preset} · ${ag.model}`],
        ["Rama", ag.branch || "HEAD"],
        ["Worktree", ag.worktree || state.repoRoot],
        ["Sesión CLI", ag.session_id || "(nueva sesión)"],
        ["Archivos objetivo", ag.scope_files && ag.scope_files.length ? ag.scope_files.join(", ") : "(todo el workspace)"],
      ]
        .map(([k, v]) => `<div class="kv-row"><span class="k">${esc(k)}</span><span class="v">${esc(v)}</span></div>`)
        .join("");
    }

    if (els.contextBrief) {
      els.contextBrief.textContent =
        ag.context_brief || "(Todavía no se ha enviado contexto a este agente.)";
    }
    if (els.diffBranchLabel && state.diffMode !== "run") {
      els.diffBranchLabel.textContent = ag.branch ? `rama: ${ag.branch}` : "";
    }
  }

  function renderDiffLines(diff) {
    return diff
      .split("\n")
      .map((line) => {
        const safe = esc(line);
        if (line.startsWith("diff --git")) return `<span class="diff-file">${safe}</span>`;
        if (line.startsWith("---") || line.startsWith("+++") || line.startsWith("index ")) {
          return `<span class="diff-meta">${safe}</span>`;
        }
        if (line.startsWith("@@")) return `<span class="diff-hunk">${safe}</span>`;
        if (line.startsWith("+")) return `<span class="diff-add">${safe}</span>`;
        if (line.startsWith("-")) return `<span class="diff-del">${safe}</span>`;
        return `<span>${safe}</span>`;
      })
      .join("\n");
  }

  async function loadRunDiff() {
    const run = activeRunEntry();
    if (!run || !els.diffViewer) {
      toast("Selecciona una ejecución para ver su diff integrado", "warning");
      return;
    }
    els.diffViewer.textContent = "Cargando diff integrado…";
    try {
      const res = await fetch(`/api/runs/${encodeURIComponent(run.run_id)}/diff`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      const diff = String(data.diff || "").trim();
      state.rawDiff = diff;
      const files = Array.isArray(data.files) ? data.files.length : 0;
      if (els.diffBranchLabel) {
        const base = String(data.base_sha || "").slice(0, 8);
        els.diffBranchLabel.textContent = `integración: ${data.integration_branch || "—"} · ${files} archivo(s) · base ${base}`;
      }
      if (!diff) {
        els.diffViewer.textContent = "(La rama de integración no tiene cambios respecto a la base.)";
        return;
      }
      els.diffViewer.innerHTML = renderDiffLines(diff);
    } catch (err) {
      state.rawDiff = "";
      els.diffViewer.textContent = `Error al cargar el diff integrado: ${err}`;
      toast("No se pudo cargar el diff integrado de la ejecución", "error");
    }
  }

  async function loadDiff() {
    if (state.diffMode === "run") {
      await loadRunDiff();
      return;
    }
    if (!state.inspectedAgentId || !els.diffViewer) return;
    els.diffViewer.textContent = "Cargando diff…";
    try {
      const res = await fetch(`/api/agents/${encodeURIComponent(state.inspectedAgentId)}/diff`);
      const data = await res.json();
      const diff = (data.diff || "").trim();
      state.rawDiff = diff;
      if (!diff) {
        els.diffViewer.textContent = "(Sin cambios en el worktree de este agente.)";
        return;
      }
      els.diffViewer.innerHTML = renderDiffLines(diff);
    } catch (err) {
      state.rawDiff = "";
      els.diffViewer.textContent = `Error al cargar diff: ${err}`;
      toast("No se pudo cargar el diff del agente", "error");
    }
  }

  // ---------------------------------------------------------------- Run select

  function renderRunSelect() {
    if (!els.runSelect) return;
    const opts = ['<option value="">Solo chat (sin ejecución cargada)</option>'];
    state.runs.forEach((r) => {
      const sel = r.run_id === state.activeRunId ? "selected" : "";
      opts.push(
        `<option value="${esc(r.run_id)}" ${sel}>${esc(r.run_id)} · ${esc(r.preset)} (${esc(
          r.status
        )}) — ${esc(String(r.goal || "").slice(0, 38))}</option>`
      );
    });
    els.runSelect.innerHTML = opts.join("");
  }

  // ---------------------------------------------------------------- Run actions

  function activateTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      const active = btn.dataset.tab === tab;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    ["reasoning", "context", "diff"].forEach((name) => {
      const panel = document.getElementById(`tab-${name}`);
      if (panel) panel.classList.toggle("hidden", name !== tab);
    });
    if (tab === "diff") loadDiff();
  }

  async function postRunAction(action, body) {
    const run = activeRunEntry();
    if (!run) throw new Error("No hay una ejecución seleccionada.");
    if (state.runActionPending) throw new Error("Ya hay una acción Git en curso.");
    state.runActionPending = true;
    renderRunActions();
    try {
      const res = await fetch(`/api/runs/${encodeURIComponent(run.run_id)}/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
      });
      let data = {};
      try {
        data = await res.json();
      } catch (_e) {
        data = {};
      }
      if (!res.ok) {
        let detail = data.error || `HTTP ${res.status}`;
        if (Array.isArray(data.conflicted_files) && data.conflicted_files.length) {
          detail += ` (${data.conflicted_files.join(", ")})`;
        }
        throw new Error(detail);
      }
      return data;
    } finally {
      state.runActionPending = false;
      renderRunActions();
    }
  }

  function showRunDiff() {
    const run = activeRunEntry();
    if (!run) {
      toast("Selecciona una ejecución para ver su diff integrado", "warning");
      return;
    }
    if (!run.integration_exists) {
      toast("La rama de integración ya no existe (worktrees/ramas limpiados)", "warning");
      return;
    }
    state.diffMode = "run";
    activateTab("diff");
  }

  function refreshDiffAfterRunAction() {
    state.diffMode = "agent";
    if (state.activeTab === "diff") loadDiff();
  }

  async function mergeActiveRun() {
    const run = activeRunEntry();
    if (!run) return;
    const target = state.gitStatus.branch || "la rama actual";
    if (!window.confirm(`¿Aplicar ${run.integration_branch} sobre ${target}?`)) return;
    try {
      const data = await postRunAction("merge", { squash: false });
      toast(`Ejecución aplicada en ${data.branch || target}`, "success");
      await fetchState();
      refreshDiffAfterRunAction();
    } catch (err) {
      toast(`No se pudo aplicar la ejecución: ${err.message || err}`, "error");
    }
  }

  async function openActiveRunPr() {
    const run = activeRunEntry();
    if (!run) return;
    if (!window.confirm(`¿Crear una PR (draft) desde ${run.integration_branch}?`)) return;
    try {
      await postRunAction("pr", { draft: true });
      toast("PR creada correctamente (enlace en la barra de ejecución)", "success");
      await fetchState();
    } catch (err) {
      toast(`No se pudo crear la PR: ${err.message || err}`, "error");
    }
  }

  async function cleanupActiveRun(discard) {
    const run = activeRunEntry();
    if (!run) return;
    const message = discard
      ? "¿Descartar esta ejecución? Se eliminarán sus worktrees y sus ramas; el historial (run.json) se conserva."
      : "¿Limpiar los worktrees de esta ejecución? Las ramas se conservan.";
    if (!window.confirm(message)) return;
    try {
      const data = await postRunAction("cleanup", { delete_branches: discard });
      const worktrees = Number(data.removed_worktrees) || 0;
      const branches = Array.isArray(data.deleted_branches) ? data.deleted_branches.length : 0;
      toast(
        discard
          ? `Ejecución descartada: ${worktrees} worktree(s) y ${branches} rama(s) eliminados`
          : `Worktrees limpiados: ${worktrees} eliminado(s)`,
        "success"
      );
      await fetchState();
      refreshDiffAfterRunAction();
    } catch (err) {
      toast(`No se pudo limpiar la ejecución: ${err.message || err}`, "error");
    }
  }

  // ---------------------------------------------------------------- Channels

  function selectChannel(channel) {
    state.activeChannel = channel;
    state.forceScroll = true;
    state.unreadByChannel[channel] = 0;
    if (channel === "team") {
      state.unreadByChannel.team = 0;
    } else if (channel.startsWith("agent:")) {
      state.inspectedAgentId = channel.slice("agent:".length);
      state.diffMode = "agent";
      if (state.activeTab === "diff") loadDiff();
    }
    if (window.innerWidth <= 1080) closeDrawers();
    renderSidebar();
    renderMentionBar();
    renderMessages();
    renderInspector();
  }

  function applyState(data) {
    const previousRunId = state.activeRunId;
    state.repoName = data.repo_name || "";
    state.repoRoot = data.repo_root || "";
    state.preset = data.preset || "lead-workers";
    state.dryRun = Boolean(data.dry_run);
    state.gitStatus = data.git_status || { branch: "", dirty: false, changed_count: 0 };
    state.runInProgress = Boolean(data.run_in_progress);
    state.runs = data.runs || [];
    state.activeRunId = data.active_run_id || "";
    state.agents = data.agents || {};
    state.teamMessages = data.team_messages || [];
    if (previousRunId !== state.activeRunId) state.diffMode = "agent";
    if (!state.unreadByChannel.team) state.unreadByChannel.team = 0;

    if (els.repoName) els.repoName.textContent = state.repoName;
    if (els.projectPickerBtn) {
      els.projectPickerBtn.title = state.repoRoot
        ? `Cambiar proyecto · ${state.repoRoot}`
        : "Cambiar proyecto";
    }
    if (els.runPresetSelect) els.runPresetSelect.value = state.preset;
    if (els.runDryRunCheck) els.runDryRunCheck.checked = state.dryRun;

    renderRunSelect();
    renderSidebar();
    renderMentionBar();
    renderMessages();
    renderInspector();
    renderRunDirtyWarning();
  }

  async function fetchState() {
    const res = await fetch("/api/state");
    const data = await res.json();
    applyState(data);
  }

  // ---------------------------------------------------------------- Mention autocomplete

  function getMentionCandidates(query) {
    const q = String(query || "").toLowerCase();
    const entries = [{ handle: "todos", label: "Todos los agentes", role: "broadcast" }];
    Object.values(state.agents).forEach((ag) => {
      entries.push({
        handle: String(ag.agent_id || ""),
        label: String(ag.label || ag.agent_id || ""),
        role: String(ag.role || "agent"),
      });
    });

    const seen = new Set();
    return entries
      .filter((item) => {
        if (!item.handle || seen.has(item.handle)) return false;
        seen.add(item.handle);
        if (!q) return true;
        return (
          item.handle.toLowerCase().includes(q) || item.label.toLowerCase().includes(q)
        );
      })
      .slice(0, 8);
  }

  function detectMentionContext() {
    const input = els.composerInput;
    if (!input) return null;
    const caret = input.selectionStart ?? input.value.length;
    const before = input.value.slice(0, caret);
    const match = before.match(/(^|[\s(])@([a-zA-Z0-9._:-]*)$/);
    if (!match) return null;
    const query = match[2];
    return { query, start: before.length - query.length - 1, end: caret };
  }

  function hideMentionPopover() {
    mention.open = false;
    mention.items = [];
    mention.index = 0;
    mention.range = null;
    mention.query = "";
    if (els.mentionPopover) {
      els.mentionPopover.classList.add("hidden");
      els.mentionPopover.innerHTML = "";
    }
  }

  function renderMentionPopover() {
    const popover = els.mentionPopover;
    if (!popover) return;
    popover.innerHTML = mention.items
      .map((item, idx) => {
        const selected = idx === mention.index;
        return `
          <button class="mention-item ${selected ? "active" : ""}" data-index="${idx}" type="button" role="option" aria-selected="${selected}">
            <span class="mention-item-handle">@${esc(item.handle)}</span>
            <span class="mention-item-label">${esc(item.label)}</span>
            <span class="mention-item-role">${esc(item.role)}</span>
          </button>
        `;
      })
      .join("");
    popover.classList.remove("hidden");
    const active = popover.querySelector(".mention-item.active");
    if (active && typeof active.scrollIntoView === "function") {
      active.scrollIntoView({ block: "nearest" });
    }
  }

  function updateMentionPopover() {
    if (!els.mentionPopover) return;
    const ctx = detectMentionContext();
    if (!ctx) {
      hideMentionPopover();
      return;
    }
    const items = getMentionCandidates(ctx.query);
    if (!items.length) {
      hideMentionPopover();
      return;
    }
    if (!mention.open || mention.query !== ctx.query) mention.index = 0;
    mention.open = true;
    mention.items = items;
    mention.range = { start: ctx.start, end: ctx.end };
    mention.query = ctx.query;
    if (mention.index >= items.length) mention.index = 0;
    renderMentionPopover();
  }

  function insertMention(item) {
    if (!item || !els.composerInput) return;
    const input = els.composerInput;
    const range = mention.range || { start: input.value.length, end: input.value.length };
    const value = input.value;
    const before = value.slice(0, range.start);
    const after = value.slice(range.end);
    const token = `@${item.handle} `;
    input.value = `${before}${token}${after}`;
    const caret = before.length + token.length;
    try {
      input.setSelectionRange(caret, caret);
    } catch (_e) {
      /* ignore */
    }
    hideMentionPopover();
    autoGrowComposer();
    input.focus();
  }

  function autoGrowComposer() {
    const input = els.composerInput;
    if (!input) return;
    const style = window.getComputedStyle(input);
    const lineHeight = parseFloat(style.lineHeight) || 20;
    const padding = (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0);
    const border =
      (parseFloat(style.borderTopWidth) || 0) + (parseFloat(style.borderBottomWidth) || 0);
    const minHeight = Math.round(lineHeight * 2 + padding + border);

    input.style.height = "auto";
    const wanted = Math.max(
      minHeight,
      Math.min(input.scrollHeight + border, COMPOSER_MAX_HEIGHT)
    );
    input.style.height = `${wanted}px`;
    input.style.overflowY = input.scrollHeight + border > COMPOSER_MAX_HEIGHT ? "auto" : "hidden";
  }

  function restoreDraft(draft) {
    if (!els.composerInput) return;
    if (!els.composerInput.value.trim()) {
      els.composerInput.value = draft;
      autoGrowComposer();
    }
    els.composerInput.focus();
  }

  // ---------------------------------------------------------------- SSE

  // ---------------------------------------------------------------- SSE

  function connectSSE() {
    if (state.eventSource) {
      state.eventSource.close();
      state.eventSource = null;
    }
    const es = new EventSource("/api/events");
    state.eventSource = es;
    es.onopen = () => {
      if (els.connPill) els.connPill.className = "conn-pill connected";
      if (els.connText) els.connText.textContent = "Conectado";
    };
    es.onerror = () => {
      if (els.connPill) els.connPill.className = "conn-pill error";
      if (els.connText) els.connText.textContent = "Reconectando…";
    };

    const handle = (type, fn) => {
      es.addEventListener(type, (ev) => {
        try {
          const parsed = JSON.parse(ev.data);
          fn(parsed.payload || {}, parsed);
        } catch (_e) {
          /* ignore malformed events */
        }
      });
    };

    handle("agent_registered", (p) => {
      state.agents[p.agent_id] = { ...(state.agents[p.agent_id] || {}), ...p };
      renderSidebar();
      renderMentionBar();
      if (state.inspectedAgentId === p.agent_id) renderInspector();
    });

    handle("agent_status", (p) => {
      const ag = state.agents[p.agent_id];
      if (!ag) return;
      ag.status = p.status;
      ag.status_detail = p.status_detail || ag.status_detail;
      if (p.usage) ag.usage = p.usage;
      renderSidebar();
      if (state.activeChannel === `agent:${p.agent_id}`) renderMessages();
      if (state.inspectedAgentId === p.agent_id) renderInspector();
    });

    handle("agent_context", (p) => {
      const ag = state.agents[p.agent_id];
      if (!ag) return;
      ag.context_brief = p.context_brief || ag.context_brief;
      ag.scope_files = p.scope_files || ag.scope_files;
      ag.branch = p.branch || ag.branch;
      ag.worktree = p.worktree || ag.worktree;
      if (p.usage) ag.usage = p.usage;
      if (state.inspectedAgentId === p.agent_id) renderInspector();
    });

    handle("agent_reasoning", (p) => {
      const ag = state.agents[p.agent_id];
      if (!ag) return;
      ag.reasoning_log = ag.reasoning_log || [];
      const last = ag.reasoning_log[ag.reasoning_log.length - 1];
      if (last && last.turn_id === p.turn_id) {
        last.text += p.delta || "";
      } else {
        ag.reasoning_log.push({
          turn_id: p.turn_id,
          text: p.delta || "",
          timestamp: new Date().toISOString(),
        });
      }
      if (state.inspectedAgentId === p.agent_id) renderInspector();
    });

    handle("agent_tool", (p) => {
      const ag = state.agents[p.agent_id];
      if (!ag) return;
      ag.tool_log = ag.tool_log || [];
      ag.tool_log.push(p);
      if (state.inspectedAgentId === p.agent_id) renderInspector();
    });

    handle("agent_text", (p) => {
      const key = `${p.channel}::${p.agent_id}`;
      if (!state.liveStreams[key]) state.liveStreams[key] = { text: "" };
      state.liveStreams[key].text += p.delta || "";
      if (state.activeChannel === p.channel) renderMessages();
    });

    handle("chat_message", (msg) => {
      const channel = msg.channel || "team";
      delete state.liveStreams[`${channel}::${msg.sender_id}`];

      let isNew = false;
      if (channel === "team") {
        if (!state.teamMessages.some((m) => m.id === msg.id)) {
          state.teamMessages.push(msg);
          isNew = true;
        }
      } else if (channel.startsWith("agent:")) {
        const aid = channel.slice("agent:".length);
        const ag = state.agents[aid];
        if (ag) {
          ag.direct_messages = ag.direct_messages || [];
          if (!ag.direct_messages.some((m) => m.id === msg.id)) {
            ag.direct_messages.push(msg);
            isNew = true;
          }
        }
      }

      if (isNew && state.activeChannel !== channel) {
        state.unreadByChannel[channel] = (state.unreadByChannel[channel] || 0) + 1;
      }

      renderSidebar();
      if (state.activeChannel === channel) renderMessages();
      if (state.inspectedAgentId === msg.sender_id) renderInspector();
    });

    handle("run_status", (p) => {
      const status = String(p.status || "").toLowerCase();
      const suffix = p.run_id ? ` ${p.run_id}` : "";
      if (p.action) {
        // Post-run actions (merge / pr / cleanup) already show their own toast.
        fetchState().catch(() => {});
        return;
      }
      if (status === "completed") {
        toast(`Ejecución${suffix} completada con éxito`, "success");
      } else if (status === "failed" || status === "error" || status === "cancelled") {
        toast(`Ejecución${suffix} ${status === "cancelled" ? "cancelada" : "fallida"}`, "error");
      }
      fetchState().catch(() => {});
    });

    handle("project_changed", (p) => {
      if (p && p.repo_root && p.repo_root === state.repoRoot) {
        // Same project, different bus instance: rebind the stream without reloading state.
        connectSSE();
        return;
      }
      // Another tab switched project: reload state and reconnect to the new hub bus.
      state.liveStreams = {};
      state.activeChannel = "team";
      state.unreadByChannel = { team: 0 };
      state.inspectedAgentId = "";
      state.diffMode = "agent";
      fetchState()
        .catch(() => {})
        .then(() => {
          refreshProjectDiff();
          connectSSE();
        });
    });
  }

  // ---------------------------------------------------------------- Projects

  const projectView = { browsePath: "", browseParent: "" };

  function showProjectError(message) {
    els.projectModalError.textContent = message || "No se pudo cambiar de proyecto.";
    els.projectModalError.classList.remove("hidden");
  }

  function hideProjectError() {
    els.projectModalError.classList.add("hidden");
  }

  function projectBadges(project) {
    const badges = [];
    if (project.is_git) badges.push('<span class="badge badge-git">git</span>');
    if (project.has_team_config) badges.push('<span class="badge badge-team">team.toml</span>');
    return badges.join("");
  }

  function renderProjectRows(container, projects, emptyText) {
    if (!projects || !projects.length) {
      container.innerHTML = `<div class="empty-inline">${esc(emptyText)}</div>`;
      return;
    }
    container.innerHTML = projects
      .map((project) => {
        const current = project.path === state.repoRoot;
        return `
          <button class="project-row ${current ? "current" : ""}" data-select="${esc(project.path)}" type="button" ${
          current ? "disabled" : ""
        }>
            <span class="project-row-main">
              <span class="project-row-name">${esc(project.name || project.path)}</span>
              <span class="project-row-path">${esc(project.path)}</span>
            </span>
            <span class="project-row-badges">
              ${projectBadges(project)}
              ${current ? '<span class="badge badge-current">activo</span>' : ""}
            </span>
          </button>`;
      })
      .join("");
    container.querySelectorAll("[data-select]").forEach((btn) => {
      btn.addEventListener("click", () => selectProject(btn.dataset.select));
    });
  }

  function renderBrowseRows(container, entries) {
    if (!entries || !entries.length) {
      container.innerHTML = '<div class="empty-inline">Esta carpeta no tiene subcarpetas visibles.</div>';
      return;
    }
    container.innerHTML = entries
      .map(
        (entry) => `
        <div class="project-row browse-row">
          <button class="project-row-main" data-browse="${esc(entry.path)}" type="button">
            <span class="project-row-name">${esc(entry.name)}</span>
            <span class="project-row-path">${esc(entry.path)}</span>
          </button>
          <span class="project-row-badges">${projectBadges(entry)}</span>
          <button class="btn-ghost project-row-action" data-select="${esc(entry.path)}" type="button" ${
          entry.is_git ? "" : "disabled"
        }>Usar</button>
        </div>`
      )
      .join("");
    container.querySelectorAll("[data-browse]").forEach((btn) => {
      btn.addEventListener("click", () => browseTo(btn.dataset.browse));
    });
    container.querySelectorAll("[data-select]").forEach((btn) => {
      btn.addEventListener("click", () => selectProject(btn.dataset.select));
    });
  }

  async function refreshProjectLists() {
    const res = await fetch("/api/projects");
    const data = await res.json();
    if (!res.ok) {
      showProjectError(data.error || "No se pudieron cargar los proyectos.");
      return;
    }
    const active = data.active || {};
    els.activeProjectRow.innerHTML = `
      <div class="project-active-card">
        <span class="project-row-name">${esc(active.name || state.repoName)}</span>
        <span class="project-row-path">${esc(active.path || state.repoRoot)}</span>
        <span class="project-row-badges">${projectBadges(active)}</span>
      </div>`;
    renderProjectRows(els.recentProjectsList, data.recent || [], "Todavía no has abierto otros proyectos.");
    renderProjectRows(
      els.siblingProjectsList,
      data.siblings || [],
      "No se detectaron repos git junto al proyecto actual."
    );
  }

  async function browseTo(path) {
    hideProjectError();
    const previous = els.browseList.innerHTML;
    els.browseList.innerHTML = '<div class="empty-inline">Cargando…</div>';
    try {
      const res = await fetch(`/api/projects/browse?path=${encodeURIComponent(path)}`);
      const data = await res.json();
      if (!res.ok) {
        els.browseList.innerHTML = previous;
        showProjectError(data.error || `No se pudo abrir ${path}.`);
        return;
      }
      projectView.browsePath = data.path || path;
      projectView.browseParent = data.parent || "";
      els.browsePathLabel.textContent = data.path || path;
      els.browsePathLabel.title = data.path || path;
      els.browseUpBtn.disabled = !data.parent || data.parent === data.path;
      els.useBrowsePathBtn.disabled = !data.is_git;
      els.useBrowsePathBtn.title = data.is_git
        ? ""
        : "La carpeta seleccionada no es un repositorio git.";
      renderBrowseRows(els.browseList, data.entries || []);
    } catch (err) {
      els.browseList.innerHTML = previous;
      showProjectError(`Error de red al explorar carpetas: ${err}`);
    }
  }

  async function selectProject(path) {
    hideProjectError();
    try {
      const res = await fetch("/api/projects/select", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path }),
      });
      const data = await res.json();
      if (!res.ok) {
        showProjectError(data.error || "No se pudo cambiar de proyecto.");
        return;
      }
      closeProjectModal();
      applyProjectSwitch(data.state || null);
    } catch (err) {
      showProjectError(`Error de red al cambiar de proyecto: ${err}`);
    }
  }

  function refreshProjectDiff() {
    if (state.activeTab !== "diff") return;
    if (!state.inspectedAgentId) {
      els.diffViewer.textContent = "";
      els.diffBranchLabel.textContent = "";
      return;
    }
    loadDiff();
  }

  function applyProjectSwitch(snapshot) {
    state.liveStreams = {};
    state.activeChannel = "team";
    state.unreadByChannel = { team: 0 };
    state.inspectedAgentId = "";
    state.diffMode = "agent";
    if (snapshot) applyState(snapshot);
    refreshProjectDiff();
    connectSSE();
  }

  function openProjectModal() {
    els.projectModal.classList.remove("hidden");
    hideProjectError();
    els.manualPathInput.value = "";
    refreshProjectLists().catch((err) =>
      showProjectError(`No se pudieron cargar los proyectos: ${err}`)
    );
    browseTo(state.repoRoot || ".");
  }

  function closeProjectModal() {
    els.projectModal.classList.add("hidden");
    hideProjectError();
  }

  // ---------------------------------------------------------------- Modal

  function closeModal() {
    if (els.runModal) els.runModal.classList.add("hidden");
    if (els.runModalError) els.runModalError.classList.add("hidden");
  }

  // ---------------------------------------------------------------- Wiring

  initTheme();
  autoGrowComposer();

  on(els.themeToggleBtn, "click", () => {
    applyTheme(currentTheme() === "light" ? "dark" : "light", true);
  });

  on(els.toggleSidebarBtn, "click", toggleSidebarPane);
  on(els.toggleInspectorBtn, "click", toggleInspectorPane);
  on(els.drawerBackdrop, "click", closeDrawers);

  on(els.agentSearchInput, "input", () => {
    state.agentQuery = els.agentSearchInput.value || "";
    renderSidebar();
  });

  on(els.chatSearchInput, "input", () => {
    state.messageQuery = els.chatSearchInput.value || "";
    renderMessages();
  });

  on(els.messageStream, "scroll", updateScrollButton, { passive: true });

  on(els.scrollToBottomBtn, "click", () => {
    state.suppressScrollButtonUntil = Date.now() + 700;
    scrollToBottom(true);
  });

  on(els.messageStream, "click", (ev) => {
    const target = ev.target;
    if (!target || typeof target.closest !== "function") return;
    const btn = target.closest(".copy-code-btn");
    if (!btn) return;
    const wrap = btn.closest(".code-block-wrap");
    const codeEl = wrap ? wrap.querySelector("code") : null;
    copyText(codeEl ? codeEl.textContent : "", "Código copiado al portapapeles");
  });

  on(els.teamChannelBtn, "click", () => selectChannel("team"));

  on(els.inspectorAgentSelect, "change", () => {
    state.inspectedAgentId = els.inspectorAgentSelect.value;
    state.diffMode = "agent";
    renderInspector();
    if (state.activeTab === "diff") loadDiff();
  });

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => activateTab(btn.dataset.tab));
  });

  on(els.refreshDiffBtn, "click", () => loadDiff());

  on(els.copyDiffBtn, "click", () => {
    if (!state.rawDiff) {
      toast("No hay diff para copiar", "warning");
      return;
    }
    copyText(state.rawDiff, "Diff copiado al portapapeles");
  });

  on(els.composerInput, "keydown", (ev) => {
    if (mention.open && mention.items.length) {
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        mention.index = (mention.index + 1) % mention.items.length;
        renderMentionPopover();
        return;
      }
      if (ev.key === "ArrowUp") {
        ev.preventDefault();
        mention.index = (mention.index - 1 + mention.items.length) % mention.items.length;
        renderMentionPopover();
        return;
      }
      if (ev.key === "Enter" || ev.key === "Tab") {
        ev.preventDefault();
        insertMention(mention.items[mention.index]);
        return;
      }
      if (ev.key === "Escape") {
        ev.preventDefault();
        hideMentionPopover();
        return;
      }
    }

    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      els.composerForm.requestSubmit();
    }
  });

  on(els.composerInput, "input", () => {
    autoGrowComposer();
    updateMentionPopover();
  });

  on(els.composerInput, "blur", () => {
    window.setTimeout(hideMentionPopover, 120);
  });

  on(els.mentionPopover, "mousedown", (ev) => {
    const target = ev.target;
    if (!target || typeof target.closest !== "function") return;
    const btn = target.closest(".mention-item");
    if (!btn) return;
    ev.preventDefault();
    const idx = Number(btn.dataset.index);
    if (Number.isFinite(idx) && mention.items[idx]) insertMention(mention.items[idx]);
  });

  on(els.composerForm, "submit", async (ev) => {
    ev.preventDefault();
    const content = els.composerInput.value.trim();
    if (!content) return;

    const channel = state.activeChannel;
    const aid = channel.startsWith("agent:") ? channel.slice("agent:".length) : "";

    els.composerInput.value = "";
    hideMentionPopover();
    autoGrowComposer();

    let res;
    try {
      if (channel === "team") {
        res = await fetch("/api/chat/team", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            content,
            allow_delegation: Boolean(els.delegationToggle && els.delegationToggle.checked),
          }),
        });
      } else {
        res = await fetch(`/api/chat/agent/${encodeURIComponent(aid)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ content }),
        });
      }
    } catch (err) {
      const detail = err && err.message ? err.message : String(err);
      restoreDraft(content);
      toast(`No se pudo enviar el mensaje: ${detail}`, "error");
      return;
    }

    if (!res || !res.ok) {
      let detail = res ? `HTTP ${res.status}` : "sin respuesta del servidor";
      try {
        if (res) {
          const data = await res.json();
          if (data && data.error) detail = data.error;
        }
      } catch (_e) {
        /* response is not JSON */
      }
      restoreDraft(content);
      toast(`Error al enviar: ${detail}`, "error");
    }
  });

  on(els.runSelect, "change", async () => {
    const rid = els.runSelect.value;
    try {
      const res = await fetch("/api/runs/select", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ run_id: rid }),
      });
      if (!res.ok) {
        els.runSelect.value = state.activeRunId;
        return;
      }
      await fetchState();
    } catch (err) {
      els.runSelect.value = state.activeRunId;
      toast(`No se pudo cargar la ejecución: ${err && err.message ? err.message : err}`, "error");
      return;
    }
    state.diffMode = "agent";
    if (state.activeTab === "diff") loadDiff();
    // If the open channel was a task from the previous run, fall back to #equipo.
    if (state.activeChannel.startsWith("agent:")) {
      const aid = state.activeChannel.slice("agent:".length);
      if (!state.agents[aid]) selectChannel("team");
    }
  });

  on(els.runDiffBtn, "click", showRunDiff);
  on(els.runMergeBtn, "click", mergeActiveRun);
  on(els.runPrBtn, "click", openActiveRunPr);
  on(els.runCleanupBtn, "click", () => cleanupActiveRun(false));
  on(els.runDiscardBtn, "click", () => cleanupActiveRun(true));

  on(els.openRunModalBtn, "click", () => {
    if (!els.runModal) return;
    renderRunDirtyWarning();
    els.runModal.classList.remove("hidden");
    if (els.runGoalInput) els.runGoalInput.focus();
    fetchState().catch(() => {});
  });
  on(els.closeRunModalBtn, "click", closeModal);
  on(els.cancelRunModalBtn, "click", closeModal);
  on(els.runModal, "click", (ev) => {
    if (ev.target === els.runModal) closeModal();
  });

  on(els.startRunForm, "submit", async (ev) => {
    ev.preventDefault();
    const goal = els.runGoalInput.value.trim();
    if (!goal) return;

    let res;
    try {
      res = await fetch("/api/runs/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          goal,
          preset: els.runPresetSelect.value,
          dry_run: els.runDryRunCheck.checked,
        }),
      });
    } catch (err) {
      if (els.runModalError) {
        els.runModalError.textContent = `No se pudo iniciar la ejecución: ${
          err && err.message ? err.message : err
        }`;
        els.runModalError.classList.remove("hidden");
      }
      return;
    }

    let data = {};
    try {
      data = await res.json();
    } catch (_e) {
      data = {};
    }

    if (!res.ok) {
      if (els.runModalError) {
        els.runModalError.textContent = data.error || "No se pudo iniciar la ejecución.";
        els.runModalError.classList.remove("hidden");
      }
      return;
    }

    els.runGoalInput.value = "";
    closeModal();
    selectChannel("team");
    toast("Ejecución lanzada", "success");
  });

  // Project picker
  on(els.projectPickerBtn, "click", openProjectModal);
  on(els.closeProjectModalBtn, "click", closeProjectModal);
  on(els.cancelProjectModalBtn, "click", closeProjectModal);
  on(els.projectModal, "click", (ev) => {
    if (ev.target === els.projectModal) closeProjectModal();
  });
  on(els.browseUpBtn, "click", () => {
    if (projectView.browseParent) browseTo(projectView.browseParent);
  });
  on(els.useBrowsePathBtn, "click", () => {
    if (projectView.browsePath) selectProject(projectView.browsePath);
  });
  on(els.manualPathForm, "submit", (ev) => {
    ev.preventDefault();
    const path = els.manualPathInput.value.trim();
    if (path) browseTo(path);
  });

  on(document, "click", (ev) => {
    if (!mention.open) return;
    const target = ev.target;
    if (els.composerInput && target === els.composerInput) return;
    if (els.mentionPopover && target instanceof Element && els.mentionPopover.contains(target)) return;
    hideMentionPopover();
  });

  on(document, "keydown", (ev) => {
    if (ev.key !== "Escape") return;
    hideMentionPopover();
    closeDrawers();
    if (els.runModal && !els.runModal.classList.contains("hidden")) closeModal();
    if (els.projectModal && !els.projectModal.classList.contains("hidden")) closeProjectModal();
  });

  on(window, "resize", handleViewportChange);

  fetchState()
    .catch((err) => {
      console.error(err);
      toast("No se pudo cargar el estado inicial del equipo", "error");
    })
    .finally(() => connectSSE());
})();
