(() => {
  "use strict";

  const THEME_KEY = "agent-team-theme";
  const NEAR_BOTTOM_PX = 80;
  const COMPOSER_MAX_HEIGHT = 180;

  const state = {
    repoName: "",
    repoRoot: "",
    gitStatus: { branch: "", dirty: false, changed_count: 0 },
    runInProgress: false,
    runActionPending: false,
    runs: [],
    activeRunId: "",
    agents: {},
    workerTemplate: null,
    teamMessages: [],
    activeChannel: "team", // "team" | "worker_template" | "agent:<id>"
    unreadByChannel: { team: 0 },
    liveStreams: {}, // `${channel}::${agentId}` -> { text }
    agentQuery: "",
    messageQuery: "",
    diffTarget: null, // { type: "run", runId } | { type: "agent", agentId }
    rawDiff: "",
    forceScroll: false,
    suppressScrollButtonUntil: 0,
    eventSource: null,
  };

  const els = {
    workbench: document.querySelector(".workbench"),
    sidebar: document.getElementById("sidebar"),
    drawerBackdrop: document.getElementById("drawerBackdrop"),
    toggleSidebarBtn: document.getElementById("toggleSidebarBtn"),
    themeToggleBtn: document.getElementById("themeToggleBtn"),
    repoName: document.getElementById("repoName"),
    connPill: document.getElementById("connPill"),
    connText: document.getElementById("connText"),
    teamChannelBtn: document.getElementById("teamChannelBtn"),
    teamUnread: document.getElementById("teamUnread"),
    agentSearchInput: document.getElementById("agentSearchInput"),
    baseAgentsList: document.getElementById("baseAgentsList"),
    taskGroup: document.getElementById("taskGroup"),
    workerTemplateBtn: document.getElementById("workerTemplateBtn"),
    workerTemplateSub: document.getElementById("workerTemplateSub"),
    taskAgentsList: document.getElementById("taskAgentsList"),
    chatTitle: document.getElementById("chatTitle"),
    chatSubtitle: document.getElementById("chatSubtitle"),
    chatSearchInput: document.getElementById("chatSearchInput"),
    agentDiffBtn: document.getElementById("agentDiffBtn"),
    chatHeaderMeta: document.getElementById("chatHeaderMeta"),
    memberConfigBar: document.getElementById("memberConfigBar"),
    memberRevModeSelect: document.getElementById("memberRevModeSelect"),
    memberModelControls: document.getElementById("memberModelControls"),
    memberProviderSelect: document.getElementById("memberProviderSelect"),
    memberRefreshModelsBtn: document.getElementById("memberRefreshModelsBtn"),
    memberModelFilter: document.getElementById("memberModelFilter"),
    memberModelSelect: document.getElementById("memberModelSelect"),
    memberModelManual: document.getElementById("memberModelManual"),
    memberEffortSelect: document.getElementById("memberEffortSelect"),
    memberRevPolicySelect: document.getElementById("memberRevPolicySelect"),
    memberSaveScope: document.getElementById("memberSaveScope"),
    memberSaveBtn: document.getElementById("memberSaveBtn"),
    memberConfigHint: document.getElementById("memberConfigHint"),
    changesBar: document.getElementById("changesBar"),
    changesBarMeta: document.getElementById("changesBarMeta"),
    changesDiffBtn: document.getElementById("changesDiffBtn"),
    changesMergeBtn: document.getElementById("changesMergeBtn"),
    changesPrBtn: document.getElementById("changesPrBtn"),
    changesCleanupBtn: document.getElementById("changesCleanupBtn"),
    changesDiscardBtn: document.getElementById("changesDiscardBtn"),
    workerTemplatePane: document.getElementById("workerTemplatePane"),
    workerTemplateForm: document.getElementById("workerTemplateForm"),
    wtSameAsLead: document.getElementById("wtSameAsLead"),
    wtFieldsWrap: document.getElementById("wtFieldsWrap"),
    wtProviderSelect: document.getElementById("wtProviderSelect"),
    wtRefreshModelsBtn: document.getElementById("wtRefreshModelsBtn"),
    wtEffortSelect: document.getElementById("wtEffortSelect"),
    wtModelFilter: document.getElementById("wtModelFilter"),
    wtModelSelect: document.getElementById("wtModelSelect"),
    wtModelsSource: document.getElementById("wtModelsSource"),
    wtModelManual: document.getElementById("wtModelManual"),
    wtMaxParallel: document.getElementById("wtMaxParallel"),
    wtEscalateAfter: document.getElementById("wtEscalateAfter"),
    wtSaveScope: document.getElementById("wtSaveScope"),
    wtScoutEnabled: document.getElementById("wtScoutEnabled"),
    wtError: document.getElementById("wtError"),
    wtSaveBtn: document.getElementById("wtSaveBtn"),
    streamContainer: document.getElementById("streamContainer"),
    messageStream: document.getElementById("messageStream"),
    scrollToBottomBtn: document.getElementById("scrollToBottomBtn"),
    composerWrap: document.getElementById("composerWrap"),
    mentionPopover: document.getElementById("mentionPopover"),
    mentionBar: document.getElementById("mentionBar"),
    composerForm: document.getElementById("composerForm"),
    composerInput: document.getElementById("composerInput"),
    delegationToggleWrap: document.getElementById("delegationToggleWrap"),
    delegationToggle: document.getElementById("delegationToggle"),
    agyModalBtn: document.getElementById("agyModalBtn"),
    agyBtnDot: document.getElementById("agyBtnDot"),
    agyBtnText: document.getElementById("agyBtnText"),
    agyModal: document.getElementById("agyModal"),
    closeAgyModalBtn: document.getElementById("closeAgyModalBtn"),
    agyStatusBadge: document.getElementById("agyStatusBadge"),
    agyStatusDetail: document.getElementById("agyStatusDetail"),
    agyLoginBtn: document.getElementById("agyLoginBtn"),
    agyRefreshBtn: document.getElementById("agyRefreshBtn"),
    agyQuotaList: document.getElementById("agyQuotaList"),
    agyLoginNotice: document.getElementById("agyLoginNotice"),
    agyApiKeyInput: document.getElementById("agyApiKeyInput"),
    agyApiKeySaveBtn: document.getElementById("agyApiKeySaveBtn"),
    agyApiKeyClearBtn: document.getElementById("agyApiKeyClearBtn"),
    agyModalError: document.getElementById("agyModalError"),
    diffModal: document.getElementById("diffModal"),
    diffModalTitle: document.getElementById("diffModalTitle"),
    diffModalSub: document.getElementById("diffModalSub"),
    diffViewer: document.getElementById("diffViewer"),
    copyDiffBtn: document.getElementById("copyDiffBtn"),
    refreshDiffBtn: document.getElementById("refreshDiffBtn"),
    closeDiffModalBtn: document.getElementById("closeDiffModalBtn"),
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

  const mention = { open: false, items: [], index: 0, range: null, query: "" };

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
      blocked: "bloqueado",
    };
    return map[status] || status || "en espera";
  }

  function roleSlug(role) {
    return String(role || "agent").toLowerCase().replace(/[^a-z0-9_-]+/g, "-") || "agent";
  }

  function agentInitials(ag) {
    const src = String((ag && (ag.label || ag.agent_id)) || "?").replace(/^[@#]+/, "").trim();
    const words = src.split(/[\s_\-/.:]+/).filter(Boolean);
    if (!words.length) return "?";
    return words.length === 1 ? words[0].slice(0, 2).toUpperCase() : (words[0][0] + words[1][0]).toUpperCase();
  }

  function isTaskAgent(ag) {
    return Boolean(ag && (String(ag.agent_id || "").startsWith("task:") || ag.role === "task"));
  }

  function agentMatches(ag, query) {
    if (!query) return true;
    return [ag.agent_id, ag.label, ag.role, ag.model].filter(Boolean).join(" ").toLowerCase().includes(query);
  }

  // ---------------------------------------------------------------- Toasts
  function toast(message, tone = "info") {
    if (!els.toastContainer) return;
    const node = document.createElement("div");
    node.className = `toast toast-${tone}`;
    node.textContent = String(message ?? "");
    els.toastContainer.appendChild(node);
    window.setTimeout(() => node.remove(), 3800);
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
        area.style.position = "fixed";
        area.style.opacity = "0";
        document.body.appendChild(area);
        area.select();
        document.execCommand("copy");
        area.remove();
      }
      toast(okMessage || "Copiado al portapapeles", "success");
    } catch (err) {
      toast(`No se pudo copiar: ${err && err.message ? err.message : err}`, "error");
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
      try { window.localStorage.setItem(THEME_KEY, normalized); } catch (_e) {}
    }
    if (els.themeToggleBtn) {
      els.themeToggleBtn.textContent = normalized === "light" ? "☀️ Claro" : "🌙 Oscuro";
    }
  }

  function initTheme() {
    let saved = "";
    try { saved = window.localStorage.getItem(THEME_KEY) || ""; } catch (_e) {}
    applyTheme(saved === "light" ? "light" : "dark", false);
  }

  // ---------------------------------------------------------------- Drawer
  function closeDrawers() {
    if (els.sidebar) els.sidebar.classList.remove("drawer-open");
    if (els.drawerBackdrop) {
      els.drawerBackdrop.classList.add("hidden");
      els.drawerBackdrop.setAttribute("aria-hidden", "true");
    }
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
    if (willOpen && els.sidebar) {
      els.sidebar.classList.add("drawer-open");
      if (els.drawerBackdrop) {
        els.drawerBackdrop.classList.remove("hidden");
        els.drawerBackdrop.setAttribute("aria-hidden", "false");
      }
    }
  }

  // ---------------------------------------------------------------- Markdown
  function renderCodeBlock(block) {
    const lang = block && block.lang ? block.lang : "código";
    const rawCode = block && typeof block.code === "string" ? block.code : "";
    return `
      <div class="code-block-wrap">
        <div class="code-block-head">
          <span>${esc(lang)}</span>
          <button class="copy-code-btn" type="button">Copiar</button>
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
    const codeBlocks = [];
    const withPlaceholders = source.replace(
      /```([a-zA-Z0-9_+-]*)[ \t]*\r?\n([\s\S]*?)```/g,
      (_m, lang, code) => {
        const idx = codeBlocks.length;
        codeBlocks.push({ lang: lang || "", code: String(code).replace(/\r?\n$/, "") });
        return `\u0000CB${idx}\u0000`;
      }
    );
    const lines = esc(withPlaceholders).split(/\r?\n/);
    const html = [];
    let paragraph = [];
    let list = null;
    let quote = [];
    const flushP = () => {
      if (!paragraph.length) return;
      html.push(`<p>${renderInline(paragraph.join("\n")).replace(/\n/g, "<br>")}</p>`);
      paragraph = [];
    };
    const flushL = () => {
      if (!list) return;
      html.push(`<${list.type}>${list.items.map((i) => `<li>${renderInline(i)}</li>`).join("")}</${list.type}>`);
      list = null;
    };
    const flushQ = () => {
      if (!quote.length) return;
      html.push(`<blockquote>${quote.map((i) => `<p>${renderInline(i)}</p>`).join("")}</blockquote>`);
      quote = [];
    };
    const flushAll = () => { flushP(); flushL(); flushQ(); };

    for (const line of lines) {
      const trimmed = line.trim();
      if (!trimmed) { flushAll(); continue; }
      const cb = trimmed.match(/^\u0000CB(\d+)\u0000$/);
      if (cb) { flushAll(); html.push(renderCodeBlock(codeBlocks[Number(cb[1])])); continue; }
      const h = trimmed.match(/^(#{1,4})\s+(.*)$/);
      if (h) { flushAll(); html.push(`<h${h[1].length}>${renderInline(h[2])}</h${h[1].length}>`); continue; }
      const ul = line.match(/^\s*[-*+]\s+(.*)$/);
      if (ul) {
        flushP(); flushQ();
        if (!list || list.type !== "ul") { flushL(); list = { type: "ul", items: [] }; }
        list.items.push(ul[1]);
        continue;
      }
      const ol = line.match(/^\s*\d+[.)]\s+(.*)$/);
      if (ol) {
        flushP(); flushQ();
        if (!list || list.type !== "ol") { flushL(); list = { type: "ol", items: [] }; }
        list.items.push(ol[1]);
        continue;
      }
      const bq = line.match(/^\s*&gt;\s?(.*)$/);
      if (bq) { flushP(); flushL(); quote.push(bq[1]); continue; }
      flushL(); flushQ();
      paragraph.push(trimmed);
    }
    flushAll();
    return html.join("") || "<p></p>";
  }

  // ---------------------------------------------------------------- Sidebar & Worktree Changes Bar
  function activeRunEntry() {
    if (state.activeRunId) {
      const found = state.runs.find((r) => r.run_id === state.activeRunId);
      if (found) return found;
    }
    return state.runs.find((r) => r.integration_exists || Number(r.worktrees_count) > 0) || null;
  }

  function renderChangesBar() {
    if (!els.changesBar) return;
    const run = activeRunEntry();
    const hasSomething = Boolean(
      state.activeChannel !== "worker_template" &&
      run &&
      (run.integration_exists || Number(run.worktrees_count) > 0 || state.runInProgress)
    );
    if (!hasSomething) {
      els.changesBar.classList.add("hidden");
      return;
    }
    els.changesBar.classList.remove("hidden");

    const branch = String(run.integration_branch || "");
    const worktrees = Number(run.worktrees_count) || 0;
    const busy = Boolean(state.runActionPending || state.runInProgress);
    const hasBranch = Boolean(run.integration_exists);

    const parts = [];
    if (state.runInProgress) parts.push("trabajando en paralelo…");
    if (branch) parts.push(`<code>${esc(branch)}</code>`);
    parts.push(`${worktrees} worktree${worktrees === 1 ? "" : "s"}`);
    if (hasBranch && state.gitStatus && state.gitStatus.dirty) {
      const count = Number(state.gitStatus.changed_count) || 0;
      const curBranch = state.gitStatus.branch || "HEAD";
      parts.push(`<span class="changes-dirty-badge">⚠️ ${count} cambio(s) sin commitear en ${esc(curBranch)}</span>`);
    }
    if (run.pr_url) parts.push(`<a class="changes-bar-link" href="${esc(run.pr_url)}" target="_blank" rel="noopener">Ver PR</a>`);
    els.changesBarMeta.innerHTML = parts.join(" · ");

    els.changesDiffBtn.disabled = !hasBranch;
    els.changesMergeBtn.disabled = !hasBranch || busy;
    els.changesPrBtn.disabled = !hasBranch || busy;
    els.changesCleanupBtn.disabled = busy || worktrees === 0;
    els.changesDiscardBtn.disabled = busy || (!hasBranch && worktrees === 0);
  }

  function renderAgentRow(ag) {
    const channel = `agent:${ag.agent_id}`;
    const active = state.activeChannel === channel;
    const unread = state.unreadByChannel[channel] || 0;
    const status = ag.status || "idle";
    const slug = roleSlug(ag.role);
    const sub = ag.status_detail || statusLabel(status);
    const effortTag = ag.reasoning_effort ? ` (${ag.reasoning_effort})` : "";
    return `
      <button class="channel-row ${active ? "active" : ""}" data-channel="${esc(channel)}" type="button">
        <span class="agent-avatar-wrap" aria-hidden="true">
          <span class="agent-avatar role-${esc(slug)}">${esc(agentInitials(ag))}</span>
          <span class="status-dot ${esc(status)}"></span>
        </span>
        <span class="channel-main">
          <span class="channel-name">${esc(ag.label || ag.agent_id)}</span>
          <span class="channel-sub">${esc(sub)} · ${esc(ag.model || "")}${esc(effortTag)}</span>
        </span>
        <span class="unread-badge ${unread > 0 ? "" : "hidden"}">${esc(formatUnread(unread))}</span>
      </button>
    `;
  }

  function renderSidebar() {
    const unreadTeam = state.unreadByChannel.team || 0;
    els.teamChannelBtn.classList.toggle("active", state.activeChannel === "team");
    if (unreadTeam > 0 && state.activeChannel !== "team") {
      els.teamUnread.textContent = formatUnread(unreadTeam);
      els.teamUnread.classList.remove("hidden");
    } else {
      els.teamUnread.classList.add("hidden");
    }

    // Worker template pinned row (always visible under Workers dinámicos!)
    if (els.workerTemplateBtn) {
      els.workerTemplateBtn.classList.toggle("active", state.activeChannel === "worker_template");
      const wt = state.workerTemplate;
      if (wt && els.workerTemplateSub) {
        const modelLabel = wt.same_as_lead
          ? "igual al líder"
          : (wt.model || wt.preset || wt.adapter || "(default)");
        const effortTag = wt.reasoning_effort ? ` (${wt.reasoning_effort})` : "";
        els.workerTemplateSub.textContent = `${modelLabel}${effortTag} · ×${wt.max_parallel || 6}`;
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

    const mount = (list, container, emptyText) => {
      if (!list.length) {
        container.innerHTML = `<div class="empty-inline">${esc(query ? `Sin resultados para «${query}».` : emptyText)}</div>`;
        return;
      }
      container.innerHTML = list.map(renderAgentRow).join("");
      container.querySelectorAll(".channel-row").forEach((btn) => {
        btn.addEventListener("click", () => selectChannel(btn.dataset.channel));
      });
    };

    mount(base, els.baseAgentsList, "Sin agentes fijos.");
    mount(tasks, els.taskAgentsList, "El líder creará los workers aquí al pedir una tarea.");
    renderChangesBar();
  }

  function renderMentionBar() {
    if (state.activeChannel !== "team") {
      els.mentionBar.classList.add("hidden");
      els.delegationToggleWrap.classList.add("hidden");
      return;
    }
    els.mentionBar.classList.remove("hidden");
    els.delegationToggleWrap.classList.remove("hidden");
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

  // ---------------------------------------------------------------- Messages
  function isNearBottom() {
    const el = els.messageStream;
    return !el || el.scrollHeight - el.scrollTop - el.clientHeight <= NEAR_BOTTOM_PX;
  }

  function updateScrollButton() {
    const el = els.messageStream;
    if (!els.scrollToBottomBtn || !el) return;
    if (Date.now() < state.suppressScrollButtonUntil) {
      els.scrollToBottomBtn.classList.add("hidden");
      return;
    }
    const overflow = el.scrollHeight > el.clientHeight + 4;
    els.scrollToBottomBtn.classList.toggle("hidden", !overflow || isNearBottom());
  }

  function scrollToBottom(smooth) {
    const el = els.messageStream;
    if (!el) return;
    if (smooth && typeof el.scrollTo === "function") el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    else el.scrollTop = el.scrollHeight;
    els.scrollToBottomBtn.classList.add("hidden");
  }

  function formatUsageSummary(usage) {
    if (!usage || typeof usage !== "object") return "";
    const inTok = usage.input_tokens ?? usage.prompt_tokens ?? 0;
    const outTok = usage.output_tokens ?? usage.completion_tokens ?? 0;
    const thinkTok = usage.thinking_tokens ?? usage.reasoning_tokens ?? 0;
    if (!inTok && !outTok && !thinkTok) return "";
    const parts = [`in:${inTok}`, `out:${outTok}`];
    if (thinkTok) parts.push(`think:${thinkTok}`);
    return parts.join(" · ");
  }

  function renderMessageRow(msg) {
    const roleCls = msg.sender_role === "user" ? "user" : msg.sender_role === "system" ? "system" : "agent";
    const tokSummary = formatUsageSummary(msg.usage);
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
        .map((t) => `${t.name} [${t.state || "DONE"}]\nargs: ${JSON.stringify(t.parameters || {})}\n${t.output || ""}`)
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
          ${msg.sender_id && msg.sender_id !== "user" ? `<span class="msg-handle">@${esc(msg.sender_id)}</span>` : ""}
          <span class="msg-time">${esc(formatTime(msg.timestamp))}</span>
          ${tokSummary ? `<span class="msg-tokens">${esc(tokSummary)}</span>` : ""}
        </div>
        <div class="msg-body">${renderMarkdown(msg.content)}</div>
        ${extra}
      </article>
    `;
  }

  function renderMessages() {
    const streamEl = els.messageStream;
    if (!streamEl) return;

    const isTemplate = state.activeChannel === "worker_template";
    const isTeam = state.activeChannel === "team";

    els.workerTemplatePane.classList.toggle("hidden", !isTemplate);
    els.streamContainer.classList.toggle("hidden", isTemplate);
    els.composerWrap.classList.toggle("hidden", isTemplate);
    els.chatSearchInput.classList.toggle("hidden", isTemplate);
    els.memberConfigBar.classList.toggle("hidden", isTeam || isTemplate);

    if (isTemplate) {
      els.chatTitle.textContent = "⚙ Plantilla de workers dinámicos";
      els.chatSubtitle.textContent = "Modelo, esfuerzo y paralelismo por defecto que heredará cada worker que cree el líder";
      els.agentDiffBtn.classList.add("hidden");
      const wt = state.workerTemplate;
      els.chatHeaderMeta.innerHTML = wt
        ? `<span class="meta-pill">hasta ${esc(wt.max_parallel || 6)} en paralelo</span>`
        : "";
      return;
    }

    const stick = state.forceScroll || isNearBottom();
    state.forceScroll = false;
    const prevTop = streamEl.scrollTop;

    let allMsgs = [];
    let baseMeta = "";

    if (isTeam) {
      els.chatTitle.textContent = "# equipo";
      els.chatSubtitle.textContent =
        "Pide cambios aquí y el equipo creará worktrees en paralelo automáticamente · usa @agente o @todos";
      els.composerInput.placeholder =
        "Pide lo que quieras construir o cambiar (worktrees automáticos) · usa @agente o @todos…";
      els.agentDiffBtn.classList.add("hidden");
      baseMeta = `<span class="meta-pill">${Object.keys(state.agents).length} agentes</span>`;
      allMsgs = state.teamMessages;
    } else {
      const aid = state.activeChannel.slice("agent:".length);
      const ag = state.agents[aid];
      const eff = ag && ag.reasoning_effort ? ` · esfuerzo ${ag.reasoning_effort}` : "";
      els.chatTitle.textContent = ag ? `@${ag.agent_id} · ${ag.label}` : aid;
      els.chatSubtitle.textContent = ag
        ? `${ag.preset} · ${ag.model}${eff} · rama ${ag.branch || "HEAD"}`
        : "";
      els.composerInput.placeholder = `Escribe directamente a @${aid} en su propio contexto y worktree…`;
      els.agentDiffBtn.classList.toggle("hidden", !ag);
      baseMeta = ag ? `<span class="meta-pill">${esc(statusLabel(ag.status))}</span>` : "";
      allMsgs = ag ? ag.direct_messages || [] : [];
    }

    const query = state.messageQuery.trim().toLowerCase();
    const msgs = query
      ? allMsgs.filter((m) => `${m.content || ""}\n${m.sender_label || ""}\n${m.sender_id || ""}`.toLowerCase().includes(query))
      : allMsgs;

    els.chatHeaderMeta.innerHTML = query
      ? `${baseMeta}<span class="meta-pill">${msgs.length}/${allMsgs.length}</span>`
      : baseMeta;

    const parts = msgs.map(renderMessageRow);

    Object.entries(state.liveStreams).forEach(([key, live]) => {
      if (!key.startsWith(`${state.activeChannel}::`)) return;
      const aid = key.split("::")[1];
      const ag = state.agents[aid];
      parts.push(`
        <article class="msg-row agent">
          <div class="msg-meta">
            <span class="msg-sender">${esc(ag ? ag.label : aid)}</span>
            <span class="msg-handle">@${esc(aid)}</span>
            <span class="msg-time">escribiendo…</span>
          </div>
          <div class="msg-body streaming-card">${renderMarkdown(live.text || "Pensando…")}</div>
        </article>
      `);
    });

    if (!parts.length) {
      parts.push(`
        <div class="empty-state">
          <h3>${isTeam ? "Equipo listo para trabajar" : "Chat directo 1 a 1"}</h3>
          <p>${
            isTeam
              ? "Pide cualquier cambio, feature o arreglo en este chat y el líder dividirá el trabajo en worktrees paralelos automáticamente. También puedes conversar normal o mencionar @agente / @todos."
              : "Conversación directa y persistente con este agente dentro de su rama y worktree."
          }</p>
        </div>
      `);
    }

    streamEl.innerHTML = parts.join("");
    streamEl.scrollTop = stick ? streamEl.scrollHeight : prevTop;
    updateScrollButton();
  }

  // ---------------------------------------------------------------- On-demand Diff modal & Worktree actions
  function renderDiffLines(diff) {
    return diff
      .split("\n")
      .map((line) => {
        const safe = esc(line);
        if (line.startsWith("diff --git")) return `<span class="diff-file">${safe}</span>`;
        if (line.startsWith("---") || line.startsWith("+++") || line.startsWith("index ")) return `<span class="diff-meta">${safe}</span>`;
        if (line.startsWith("@@")) return `<span class="diff-hunk">${safe}</span>`;
        if (line.startsWith("+")) return `<span class="diff-add">${safe}</span>`;
        if (line.startsWith("-")) return `<span class="diff-del">${safe}</span>`;
        return `<span>${safe}</span>`;
      })
      .join("\n");
  }

  async function loadCurrentDiffModal() {
    if (!state.diffTarget) return;
    els.diffViewer.textContent = "Cargando diff…";
    try {
      if (state.diffTarget.type === "run") {
        const res = await fetch(`/api/runs/${encodeURIComponent(state.diffTarget.runId)}/diff`);
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
        const diff = String(data.diff || "").trim();
        state.rawDiff = diff;
        const files = Array.isArray(data.files) ? data.files.length : 0;
        els.diffModalTitle.textContent = "Diff integrado de worktrees";
        els.diffModalSub.textContent = `${data.integration_branch || ""} · ${files} archivo(s)`;
        els.diffViewer.innerHTML = diff ? renderDiffLines(diff) : "(Sin cambios respecto a la rama base.)";
      } else {
        const aid = state.diffTarget.agentId;
        const res = await fetch(`/api/agents/${encodeURIComponent(aid)}/diff`);
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
        const diff = String(data.diff || "").trim();
        state.rawDiff = diff;
        els.diffModalTitle.textContent = `Diff de @${aid}`;
        const ag = state.agents[aid];
        els.diffModalSub.textContent = ag && ag.branch ? `rama: ${ag.branch}` : "";
        els.diffViewer.innerHTML = diff ? renderDiffLines(diff) : "(Sin cambios en este worktree.)";
      }
    } catch (err) {
      state.rawDiff = "";
      els.diffViewer.textContent = `Error al cargar diff: ${err && err.message ? err.message : err}`;
    }
  }

  function openDiffModal(target) {
    state.diffTarget = target;
    els.diffModal.classList.remove("hidden");
    loadCurrentDiffModal();
  }

  function closeDiffModal() {
    els.diffModal.classList.add("hidden");
  }

  async function postWorktreeAction(action, body) {
    const run = activeRunEntry();
    if (!run) throw new Error("No hay cambios en worktrees activos.");
    if (state.runActionPending) throw new Error("Ya hay una acción Git en curso.");
    state.runActionPending = true;
    renderChangesBar();
    try {
      const res = await fetch(`/api/runs/${encodeURIComponent(run.run_id)}/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
      });
      const data = await res.json().catch(() => ({}));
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
      renderChangesBar();
    }
  }

  async function mergeChanges() {
    const run = activeRunEntry();
    if (!run) return;
    const target = state.gitStatus.branch || "la rama actual";
    if (!window.confirm(`¿Aplicar los cambios de ${run.integration_branch} sobre ${target}?`)) return;
    try {
      const data = await postWorktreeAction("merge", { squash: false });
      toast(`Cambios aplicados en ${data.branch || target}`, "success");
      await fetchState();
    } catch (err) {
      toast(`No se pudo aplicar: ${err.message || err}`, "error");
    }
  }

  async function openChangesPr() {
    const run = activeRunEntry();
    if (!run) return;
    if (!window.confirm(`¿Crear una PR (draft) desde ${run.integration_branch}?`)) return;
    try {
      await postWorktreeAction("pr", { draft: true });
      toast("PR creada correctamente", "success");
      await fetchState();
    } catch (err) {
      toast(`No se pudo crear la PR: ${err.message || err}`, "error");
    }
  }

  async function cleanupChanges(discard) {
    const run = activeRunEntry();
    if (!run) return;
    const msg = discard
      ? "¿Descartar estos cambios? Se eliminarán los worktrees y las ramas temporales."
      : "¿Limpiar los worktrees temporales? Las ramas se conservan.";
    if (!window.confirm(msg)) return;
    try {
      const data = await postWorktreeAction("cleanup", { delete_branches: discard });
      toast(
        discard
          ? `Cambios descartados (${data.removed_worktrees || 0} worktrees eliminados)`
          : `Worktrees limpiados (${data.removed_worktrees || 0})`,
        "success"
      );
      await fetchState();
    } catch (err) {
      toast(`No se pudo limpiar: ${err.message || err}`, "error");
    }
  }

  // ---------------------------------------------------------------- Channels & State
  function selectChannel(channel) {
    state.activeChannel = channel;
    state.forceScroll = true;
    state.unreadByChannel[channel] = 0;
    if (window.innerWidth <= 760) closeDrawers();
    renderSidebar();
    renderMentionBar();
    renderMessages();
    hydrateActiveConfigSurface(false);
  }

  function applyState(data) {
    state.repoName = data.repo_name || "";
    state.repoRoot = data.repo_root || "";
    state.gitStatus = data.git_status || { branch: "", dirty: false, changed_count: 0 };
    state.runInProgress = Boolean(data.run_in_progress);
    state.runs = data.runs || [];
    state.activeRunId = data.active_run_id || "";
    state.agents = data.agents || {};
    state.workerTemplate = data.worker_template || null;
    state.teamMessages = data.team_messages || [];
    if (!state.unreadByChannel.team) state.unreadByChannel.team = 0;

    els.repoName.textContent = state.repoName;
    els.projectPickerBtn.title = state.repoRoot ? `Cambiar proyecto · ${state.repoRoot}` : "Cambiar proyecto";

    if (state.activeChannel.startsWith("agent:")) {
      const aid = state.activeChannel.slice("agent:".length);
      if (!state.agents[aid]) state.activeChannel = "team";
    }

    renderSidebar();
    renderMentionBar();
    renderMessages();
  }

  async function fetchState() {
    const res = await fetch("/api/state");
    applyState(await res.json());
  }

  // ---------------------------------------------------------------- Mention autocomplete
  function getMentionCandidates(query) {
    const q = String(query || "").toLowerCase();
    const entries = [{ handle: "todos", label: "Todos los agentes", role: "broadcast" }];
    Object.values(state.agents).forEach((ag) => {
      entries.push({ handle: String(ag.agent_id || ""), label: String(ag.label || ag.agent_id || ""), role: String(ag.role || "agent") });
    });
    const seen = new Set();
    return entries.filter((item) => {
      if (!item.handle || seen.has(item.handle)) return false;
      seen.add(item.handle);
      return !q || item.handle.toLowerCase().includes(q) || item.label.toLowerCase().includes(q);
    }).slice(0, 8);
  }

  function detectMentionContext() {
    const input = els.composerInput;
    if (!input) return null;
    const caret = input.selectionStart ?? input.value.length;
    const before = input.value.slice(0, caret);
    const match = before.match(/(^|[\s(])@([a-zA-Z0-9._:-]*)$/);
    if (!match) return null;
    return { query: match[2], start: before.length - match[2].length - 1, end: caret };
  }

  function hideMentionPopover() {
    mention.open = false;
    mention.items = [];
    mention.index = 0;
    mention.range = null;
    mention.query = "";
    els.mentionPopover.classList.add("hidden");
    els.mentionPopover.innerHTML = "";
  }

  function renderMentionPopover() {
    els.mentionPopover.innerHTML = mention.items
      .map((item, idx) => `
        <button class="mention-item ${idx === mention.index ? "active" : ""}" data-index="${idx}" type="button" role="option">
          <span class="mention-item-handle">@${esc(item.handle)}</span>
          <span class="mention-item-label">${esc(item.label)}</span>
          <span class="mention-item-role">${esc(item.role)}</span>
        </button>`)
      .join("");
    els.mentionPopover.classList.remove("hidden");
  }

  function updateMentionPopover() {
    const ctx = detectMentionContext();
    if (!ctx) { hideMentionPopover(); return; }
    const items = getMentionCandidates(ctx.query);
    if (!items.length) { hideMentionPopover(); return; }
    if (!mention.open || mention.query !== ctx.query) mention.index = 0;
    mention.open = true;
    mention.items = items;
    mention.range = { start: ctx.start, end: ctx.end };
    mention.query = ctx.query;
    renderMentionPopover();
  }

  function insertMention(item) {
    const input = els.composerInput;
    const range = mention.range || { start: input.value.length, end: input.value.length };
    const before = input.value.slice(0, range.start);
    const after = input.value.slice(range.end);
    const token = `@${item.handle} `;
    input.value = `${before}${token}${after}`;
    const caret = before.length + token.length;
    try { input.setSelectionRange(caret, caret); } catch (_e) {}
    hideMentionPopover();
    autoGrowComposer();
    input.focus();
  }

  function autoGrowComposer() {
    const input = els.composerInput;
    if (!input) return;
    input.style.height = "auto";
    input.style.height = `${Math.max(54, Math.min(input.scrollHeight + 2, COMPOSER_MAX_HEIGHT))}px`;
  }

  // ---------------------------------------------------------------- SSE
  function connectSSE() {
    if (state.eventSource) {
      state.eventSource.close();
      state.eventSource = null;
    }
    const es = new EventSource("/api/events");
    state.eventSource = es;
    es.onopen = () => {
      els.connPill.className = "conn-pill connected";
      els.connText.textContent = "Conectado";
    };
    es.onerror = () => {
      els.connPill.className = "conn-pill error";
      els.connText.textContent = "Reconectando…";
    };

    const handle = (type, fn) => {
      es.addEventListener(type, (ev) => {
        try { fn(JSON.parse(ev.data).payload || {}); } catch (_e) {}
      });
    };

    handle("agent_registered", (p) => {
      state.agents[p.agent_id] = { ...(state.agents[p.agent_id] || {}), ...p };
      renderSidebar();
      renderMentionBar();
    });

    handle("agent_status", (p) => {
      const ag = state.agents[p.agent_id];
      if (!ag) return;
      ag.status = p.status;
      ag.status_detail = p.status_detail || ag.status_detail;
      if (p.usage) ag.usage = p.usage;
      renderSidebar();
      if (state.activeChannel === `agent:${p.agent_id}`) renderMessages();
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
    });

    handle("run_status", (p) => {
      const status = String(p.status || "").toLowerCase();
      if (!p.action) {
        if (status === "completed") toast("Cambios listos en worktrees", "success");
        else if (status === "failed" || status === "error") toast("Algunas tareas en worktrees fallaron", "error");
      }
      fetchState().catch(() => {});
    });

    handle("config_updated", () => {
      modelsState.configView = null;
      fetchState()
        .then(() => hydrateActiveConfigSurface(true))
        .catch(() => {});
    });

    handle("project_changed", (p) => {
      if (p && p.repo_root && p.repo_root === state.repoRoot) {
        connectSSE();
        return;
      }
      state.liveStreams = {};
      state.activeChannel = "team";
      state.unreadByChannel = { team: 0 };
      fetchState().catch(() => {}).then(() => connectSSE());
    });
  }

  // ---------------------------------------------------------------- Project switcher
  const projectView = { browsePath: "", browseParent: "" };
  const showProjectError = (msg) => {
    els.projectModalError.textContent = msg || "No se pudo cambiar de proyecto.";
    els.projectModalError.classList.remove("hidden");
  };
  const hideProjectError = () => els.projectModalError.classList.add("hidden");

  function projectBadges(p) {
    const out = [];
    if (p.is_git) out.push('<span class="badge badge-git">git</span>');
    if (p.has_team_config) out.push('<span class="badge badge-team">team.toml</span>');
    return out.join("");
  }

  function renderProjectRows(container, list, emptyText) {
    if (!list || !list.length) {
      container.innerHTML = `<div class="empty-inline">${esc(emptyText)}</div>`;
      return;
    }
    container.innerHTML = list.map((p) => {
      const current = p.path === state.repoRoot;
      return `
        <button class="project-row ${current ? "current" : ""}" data-select="${esc(p.path)}" type="button" ${current ? "disabled" : ""}>
          <span class="project-row-main">
            <span class="project-row-name">${esc(p.name || p.path)}</span>
            <span class="project-row-path">${esc(p.path)}</span>
          </span>
          <span class="project-row-badges">${projectBadges(p)}${current ? '<span class="badge badge-current">activo</span>' : ""}</span>
        </button>`;
    }).join("");
    container.querySelectorAll("[data-select]").forEach((btn) => {
      btn.addEventListener("click", () => selectProject(btn.dataset.select));
    });
  }

  async function refreshProjectLists() {
    const res = await fetch("/api/projects");
    const data = await res.json();
    if (!res.ok) { showProjectError(data.error); return; }
    const active = data.active || {};
    els.activeProjectRow.innerHTML = `
      <div class="project-active-card">
        <span class="project-row-name">${esc(active.name || state.repoName)}</span>
        <span class="project-row-path">${esc(active.path || state.repoRoot)}</span>
        <span class="project-row-badges">${projectBadges(active)}</span>
      </div>`;
    renderProjectRows(els.recentProjectsList, data.recent || [], "Todavía no has abierto otros proyectos.");
    renderProjectRows(els.siblingProjectsList, data.siblings || [], "No se detectaron repos git hermanos.");
  }

  async function browseTo(path) {
    hideProjectError();
    els.browseList.innerHTML = '<div class="empty-inline">Cargando…</div>';
    try {
      const res = await fetch(`/api/projects/browse?path=${encodeURIComponent(path)}`);
      const data = await res.json();
      if (!res.ok) { showProjectError(data.error); return; }
      projectView.browsePath = data.path || path;
      projectView.browseParent = data.parent || "";
      els.browsePathLabel.textContent = data.path || path;
      els.browseUpBtn.disabled = !data.parent || data.parent === data.path;
      els.useBrowsePathBtn.disabled = !data.is_git;
      const entries = data.entries || [];
      els.browseList.innerHTML = entries.length
        ? entries.map((e) => `
          <div class="project-row browse-row">
            <button class="project-row-main" data-browse="${esc(e.path)}" type="button">
              <span class="project-row-name">${esc(e.name)}</span>
              <span class="project-row-path">${esc(e.path)}</span>
            </button>
            <span class="project-row-badges">${projectBadges(e)}</span>
            <button class="btn-ghost project-row-action" data-select="${esc(e.path)}" type="button" ${e.is_git ? "" : "disabled"}>Usar</button>
          </div>`).join("")
        : '<div class="empty-inline">Sin subcarpetas visibles.</div>';
      els.browseList.querySelectorAll("[data-browse]").forEach((b) => b.addEventListener("click", () => browseTo(b.dataset.browse)));
      els.browseList.querySelectorAll("[data-select]").forEach((b) => b.addEventListener("click", () => selectProject(b.dataset.select)));
    } catch (err) {
      showProjectError(`Error de red: ${err}`);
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
      if (!res.ok) { showProjectError(data.error); return; }
      els.projectModal.classList.add("hidden");
      state.liveStreams = {};
      state.activeChannel = "team";
      state.unreadByChannel = { team: 0 };
      if (data.state) applyState(data.state);
      connectSSE();
    } catch (err) {
      showProjectError(`Error de red: ${err}`);
    }
  }

  // ---------------------------------------------------------------- Wiring
  initTheme();
  autoGrowComposer();

  on(els.themeToggleBtn, "click", () => applyTheme(currentTheme() === "light" ? "dark" : "light", true));
  on(els.toggleSidebarBtn, "click", toggleSidebarPane);
  on(els.drawerBackdrop, "click", closeDrawers);
  on(els.teamChannelBtn, "click", () => selectChannel("team"));

  on(els.agentSearchInput, "input", () => { state.agentQuery = els.agentSearchInput.value || ""; renderSidebar(); });
  on(els.chatSearchInput, "input", () => { state.messageQuery = els.chatSearchInput.value || ""; renderMessages(); });
  on(els.messageStream, "scroll", updateScrollButton, { passive: true });
  on(els.scrollToBottomBtn, "click", () => { state.suppressScrollButtonUntil = Date.now() + 700; scrollToBottom(true); });

  on(els.messageStream, "click", (ev) => {
    const btn = ev.target && ev.target.closest ? ev.target.closest(".copy-code-btn") : null;
    if (!btn) return;
    const code = btn.closest(".code-block-wrap")?.querySelector("code")?.textContent || "";
    copyText(code, "Código copiado");
  });

  on(els.agentDiffBtn, "click", () => {
    if (state.activeChannel.startsWith("agent:")) {
      openDiffModal({ type: "agent", agentId: state.activeChannel.slice("agent:".length) });
    }
  });
  on(els.changesDiffBtn, "click", () => {
    const run = activeRunEntry();
    if (run) openDiffModal({ type: "run", runId: run.run_id });
  });
  on(els.changesMergeBtn, "click", mergeChanges);
  on(els.changesPrBtn, "click", openChangesPr);
  on(els.changesCleanupBtn, "click", () => cleanupChanges(false));
  on(els.changesDiscardBtn, "click", () => cleanupChanges(true));

  on(els.copyDiffBtn, "click", () => copyText(state.rawDiff, "Diff copiado"));
  on(els.refreshDiffBtn, "click", loadCurrentDiffModal);
  on(els.closeDiffModalBtn, "click", closeDiffModal);
  on(els.diffModal, "click", (ev) => { if (ev.target === els.diffModal) closeDiffModal(); });

  on(els.composerInput, "keydown", (ev) => {
    if (mention.open && mention.items.length) {
      if (ev.key === "ArrowDown") { ev.preventDefault(); mention.index = (mention.index + 1) % mention.items.length; renderMentionPopover(); return; }
      if (ev.key === "ArrowUp") { ev.preventDefault(); mention.index = (mention.index - 1 + mention.items.length) % mention.items.length; renderMentionPopover(); return; }
      if (ev.key === "Enter" || ev.key === "Tab") { ev.preventDefault(); insertMention(mention.items[mention.index]); return; }
      if (ev.key === "Escape") { ev.preventDefault(); hideMentionPopover(); return; }
    }
    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      els.composerForm.requestSubmit();
    }
  });

  on(els.composerInput, "input", () => { autoGrowComposer(); updateMentionPopover(); });
  on(els.composerInput, "blur", () => window.setTimeout(hideMentionPopover, 120));
  on(els.mentionPopover, "mousedown", (ev) => {
    const btn = ev.target && ev.target.closest ? ev.target.closest(".mention-item") : null;
    if (!btn) return;
    ev.preventDefault();
    const item = mention.items[Number(btn.dataset.index)];
    if (item) insertMention(item);
  });

  on(els.composerForm, "submit", async (ev) => {
    ev.preventDefault();
    const content = els.composerInput.value.trim();
    if (!content) return;
    const channel = state.activeChannel;
    els.composerInput.value = "";
    hideMentionPopover();
    autoGrowComposer();

    try {
      const url = channel === "team"
        ? "/api/chat/team"
        : `/api/chat/agent/${encodeURIComponent(channel.slice("agent:".length))}`;
      const body = channel === "team"
        ? { content, allow_delegation: Boolean(els.delegationToggle && els.delegationToggle.checked), auto_execute: true }
        : { content };
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        els.composerInput.value = content;
        autoGrowComposer();
        toast(`Error al enviar: ${errData.error || `HTTP ${res.status}`}`, "error");
      }
    } catch (err) {
      els.composerInput.value = content;
      autoGrowComposer();
      toast(`No se pudo enviar: ${err && err.message ? err.message : err}`, "error");
    }
  });

  on(els.projectPickerBtn, "click", () => {
    els.projectModal.classList.remove("hidden");
    hideProjectError();
    els.manualPathInput.value = "";
    refreshProjectLists().catch((e) => showProjectError(String(e)));
    browseTo(state.repoRoot || ".");
  });
  on(els.closeProjectModalBtn, "click", () => els.projectModal.classList.add("hidden"));
  on(els.cancelProjectModalBtn, "click", () => els.projectModal.classList.add("hidden"));
  on(els.projectModal, "click", (ev) => { if (ev.target === els.projectModal) els.projectModal.classList.add("hidden"); });
  on(els.browseUpBtn, "click", () => { if (projectView.browseParent) browseTo(projectView.browseParent); });
  on(els.useBrowsePathBtn, "click", () => { if (projectView.browsePath) selectProject(projectView.browsePath); });
  on(els.manualPathForm, "submit", (ev) => { ev.preventDefault(); const p = els.manualPathInput.value.trim(); if (p) browseTo(p); });

  // ---------------------------------------------------------------- Per-Member Model/Effort, Worker Template & agy Auth
  const modelsState = {
    configView: null,
    providers: [],
    discovered: {}, // "cli:antigravity" -> { source, models: [{id, label}] }
    loadedChannel: "",
    agyStatus: null,
    agyPollTimer: null,
    agyPollRemaining: 0,
  };

  function providerKeyOf(spec) {
    if (!spec) return "mock:mock";
    if (spec.adapter === "mock") return "mock:mock";
    return `${spec.adapter || "cli"}:${spec.preset || ""}`;
  }

  function splitProviderKey(key) {
    const idx = String(key || "").indexOf(":");
    if (idx < 0) return { adapter: "mock", preset: "" };
    return { adapter: key.slice(0, idx), preset: key.slice(idx + 1) };
  }

  async function ensureModelsConfig(force = false) {
    if (!force && modelsState.configView) return modelsState.configView;
    const res = await fetch("/api/models/config");
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    modelsState.configView = data;
    modelsState.providers = data.providers || [];
    return data;
  }

  function populateProviderSelect(selectEl, selectedKey) {
    const ready = modelsState.providers.filter((p) => p.available);
    const other = modelsState.providers.filter((p) => !p.available);
    const ordered = [...ready, ...other];
    const hasSelected = ordered.some((p) => p.key === selectedKey);
    const opts = ordered.map((p) => {
      const mark = p.available ? "✓" : "○";
      return `<option value="${esc(p.key)}">${mark} ${esc(p.label)} · ${esc(p.hint)}</option>`;
    });
    if (selectedKey && !hasSelected) {
      opts.unshift(`<option value="${esc(selectedKey)}">${esc(selectedKey)} (actual)</option>`);
    }
    selectEl.innerHTML = opts.join("");
    if (selectedKey) selectEl.value = selectedKey;
  }

  function renderModelSelectOptions(refs, desiredModel) {
    const key = refs.provider.value;
    const { adapter } = splitProviderKey(key);
    const current = desiredModel !== undefined ? String(desiredModel || "") : String(refs.select.value || "");

    if (adapter === "mock") {
      refs.select.innerHTML = '<option value="">(simulador local sin modelo)</option>';
      refs.select.disabled = true;
      refs.filter.disabled = true;
      refs.manual.disabled = true;
      refs.effort.disabled = true;
      if (refs.source) refs.source.textContent = "offline";
      return;
    }

    refs.select.disabled = false;
    refs.filter.disabled = false;
    refs.manual.disabled = false;
    refs.effort.disabled = false;

    const entry = modelsState.discovered[key];
    const allModels = entry ? entry.models || [] : [];
    const tokens = String(refs.filter.value || "").trim().toLowerCase().split(/\s+/).filter(Boolean);
    const filtered = tokens.length
      ? allModels.filter((m) => {
          const hay = `${m.id} ${m.label || ""}`.toLowerCase();
          return tokens.every((t) => hay.includes(t));
        })
      : allModels;

    const opts = [];
    if (adapter === "cli") {
      opts.push('<option value="">(modelo por defecto del CLI)</option>');
    }
    const ids = new Set(filtered.map((m) => m.id));
    if (current && current !== "(default CLI)" && !ids.has(current)) {
      opts.push(`<option value="${esc(current)}">${esc(current)} (actual)</option>`);
    }
    filtered.forEach((m) => {
      const txt = m.label && m.label !== m.id ? `${m.id} — ${m.label}` : m.id;
      opts.push(`<option value="${esc(m.id)}">${esc(txt)}</option>`);
    });
    if (!filtered.length && adapter === "http" && !current) {
      opts.push('<option value="">(escribe el ID manual)</option>');
    }
    refs.select.innerHTML = opts.join("");
    if (current && current !== "(default CLI)") {
      refs.select.value = current;
    } else if (adapter === "http" && filtered.length) {
      refs.select.value = filtered[0].id;
    }

    if (refs.source) {
      refs.source.textContent = entry
        ? (entry.source ? `${entry.source} · ${filtered.length}/${allModels.length}` : `${filtered.length} modelos`)
        : "cargando…";
    }
  }

  async function loadModelsInto(refs, desiredModel, forceRefresh = false) {
    const key = refs.provider.value;
    const { adapter, preset } = splitProviderKey(key);
    if (adapter === "mock") {
      renderModelSelectOptions(refs, "");
      return;
    }
    if (!forceRefresh && modelsState.discovered[key]) {
      renderModelSelectOptions(refs, desiredModel);
      return;
    }
    if (refs.source) refs.source.textContent = "cargando modelos…";
    try {
      const url = `/api/models/discover?adapter=${encodeURIComponent(adapter)}&preset=${encodeURIComponent(preset)}&refresh=${forceRefresh ? "1" : "0"}`;
      const res = await fetch(url);
      const data = await res.json();
      if (res.ok) modelsState.discovered[key] = data;
    } catch (_e) {}
    renderModelSelectOptions(refs, desiredModel);
  }

  const memberRefs = {
    provider: els.memberProviderSelect,
    filter: els.memberModelFilter,
    select: els.memberModelSelect,
    manual: els.memberModelManual,
    effort: els.memberEffortSelect,
    source: els.memberConfigHint,
  };

  const wtRefs = {
    provider: els.wtProviderSelect,
    filter: els.wtModelFilter,
    select: els.wtModelSelect,
    manual: els.wtModelManual,
    effort: els.wtEffortSelect,
    source: els.wtModelsSource,
  };

  function syncMemberReviewerControls() {
    const isReviewer = state.activeChannel === "agent:reviewer";
    const hideOwn = isReviewer && els.memberRevModeSelect.value !== "custom";
    els.memberModelControls.classList.toggle("hidden", hideOwn);
  }

  function syncWtVisibility() {
    els.wtFieldsWrap.classList.toggle("hidden", Boolean(els.wtSameAsLead.checked));
  }

  async function hydrateActiveConfigSurface(force = false) {
    const channel = state.activeChannel;
    if (channel === "team") {
      modelsState.loadedChannel = "team";
      return;
    }
    if (!force && modelsState.loadedChannel === channel) return;
    modelsState.loadedChannel = channel;

    let cfg;
    try {
      cfg = await ensureModelsConfig(force);
    } catch (err) {
      toast(`No se pudo cargar configuración de modelos: ${err.message || err}`, "error");
      return;
    }

    if (channel === "worker_template") {
      els.wtError.classList.add("hidden");
      const wt = (cfg.tiers && cfg.tiers.worker) || {};
      const pol = cfg.policies || {};
      populateProviderSelect(els.wtProviderSelect, providerKeyOf(wt));
      els.wtSameAsLead.checked = Boolean(wt.same_as_lead);
      els.wtModelFilter.value = "";
      els.wtModelManual.value = "";
      els.wtEffortSelect.value = wt.reasoning_effort || "";
      els.wtMaxParallel.value = String(pol.max_parallel ?? 6);
      els.wtEscalateAfter.value = String(pol.escalate_after ?? 3);
      els.wtScoutEnabled.checked = pol.scout_enabled !== false;
      els.wtSaveScope.value = cfg.config_scope || "global";
      syncWtVisibility();
      await loadModelsInto(wtRefs, wt.model || "");
      return;
    }

    if (channel.startsWith("agent:")) {
      const aid = channel.slice("agent:".length);
      const ag = state.agents[aid];
      if (!ag) return;

      const isReviewer = aid === "reviewer";
      const isTask = isTaskAgent(ag);
      const tierSpec =
        aid === "lead"
          ? cfg.tiers?.lead
          : isReviewer
            ? cfg.tiers?.reviewer
            : {
                adapter: ag.adapter,
                preset: ag.preset === ag.adapter ? "" : ag.preset,
                model: ag.model === "(default CLI)" ? "" : ag.model,
                reasoning_effort: ag.reasoning_effort || "",
              };

      els.memberRevModeSelect.classList.toggle("hidden", !isReviewer);
      els.memberRevPolicySelect.classList.toggle("hidden", !isReviewer);
      els.memberSaveScope.classList.toggle("hidden", isTask);

      if (isReviewer) {
        els.memberRevModeSelect.value = (cfg.tiers?.reviewer?.mode) || "custom";
        els.memberRevPolicySelect.value = cfg.policies?.review_mode || "auto";
      }
      if (!isTask) {
        els.memberSaveScope.value = cfg.config_scope || "global";
      }

      populateProviderSelect(els.memberProviderSelect, providerKeyOf(tierSpec));
      els.memberModelFilter.value = "";
      els.memberModelManual.value = "";
      els.memberEffortSelect.value = tierSpec?.reasoning_effort || "";
      syncMemberReviewerControls();
      await loadModelsInto(memberRefs, tierSpec?.model || "");
    }
  }

  async function submitMemberConfig(ev) {
    ev.preventDefault();
    if (!state.activeChannel.startsWith("agent:")) return;
    const aid = state.activeChannel.slice("agent:".length);
    const ag = state.agents[aid];
    if (!ag) return;

    const isReviewer = aid === "reviewer";
    const isTask = isTaskAgent(ag);
    const { adapter, preset } = splitProviderKey(els.memberProviderSelect.value);
    const model = els.memberModelManual.value.trim() || els.memberModelSelect.value.trim();
    const reasoning_effort = els.memberEffortSelect.value.trim();

    const payload = isReviewer && els.memberRevModeSelect.value !== "custom"
      ? {
          mode: els.memberRevModeSelect.value,
          review_mode: els.memberRevPolicySelect.value,
          save_scope: els.memberSaveScope.value,
        }
      : {
          adapter,
          preset,
          model,
          reasoning_effort,
          ...(isReviewer ? { mode: "custom", review_mode: els.memberRevPolicySelect.value } : {}),
          ...(!isTask ? { save_scope: els.memberSaveScope.value } : { save_scope: "memory" }),
        };

    els.memberSaveBtn.disabled = true;
    try {
      const res = await fetch(`/api/agents/${encodeURIComponent(aid)}/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      modelsState.configView = data.config || null;
      modelsState.loadedChannel = "";
      if (data.state) applyState(data.state);
      await hydrateActiveConfigSurface(false);
      const effMsg = reasoning_effort ? ` (${reasoning_effort})` : "";
      toast(
        data.saved_path
          ? `Actualizado @${aid}${effMsg} y guardado`
          : `Actualizado @${aid}${effMsg} en esta sesión`,
        "success"
      );
    } catch (err) {
      toast(`No se pudo aplicar: ${err.message || err}`, "error");
    } finally {
      els.memberSaveBtn.disabled = false;
    }
  }

  async function submitWorkerTemplate(ev) {
    ev.preventDefault();
    els.wtError.classList.add("hidden");
    els.wtSaveBtn.disabled = true;
    try {
      const { adapter, preset } = splitProviderKey(els.wtProviderSelect.value);
      const model = els.wtModelManual.value.trim() || els.wtModelSelect.value.trim();
      const reasoning_effort = els.wtEffortSelect.value.trim();
      const payload = {
        same_as_lead: Boolean(els.wtSameAsLead.checked),
        ...(els.wtSameAsLead.checked ? {} : { adapter, preset, model, reasoning_effort }),
        max_parallel: Number(els.wtMaxParallel.value) || 6,
        escalate_after: Number(els.wtEscalateAfter.value) || 0,
        scout_enabled: Boolean(els.wtScoutEnabled.checked),
        save_scope: els.wtSaveScope.value,
      };
      const res = await fetch("/api/agents/worker_template/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      modelsState.configView = data.config || null;
      modelsState.loadedChannel = "";
      if (data.state) applyState(data.state);
      await hydrateActiveConfigSurface(false);
      toast(
        data.saved_path
          ? `Plantilla de workers guardada en ${data.saved_path}`
          : "Plantilla de workers aplicada en esta sesión",
        "success"
      );
    } catch (err) {
      els.wtError.textContent = err.message || String(err);
      els.wtError.classList.remove("hidden");
    } finally {
      els.wtSaveBtn.disabled = false;
    }
  }

  // ---------------------------------------------------------------- agy Auth & Quota Modal
  function showAgyError(msg) {
    els.agyModalError.textContent = msg || "Error al operar con agy.";
    els.agyModalError.classList.remove("hidden");
  }
  function hideAgyError() {
    els.agyModalError.classList.add("hidden");
  }

  function stopAgyPoll() {
    if (modelsState.agyPollTimer) {
      window.clearInterval(modelsState.agyPollTimer);
      modelsState.agyPollTimer = null;
    }
    modelsState.agyPollRemaining = 0;
  }

  function closeAgyModal() {
    stopAgyPoll();
    els.agyModal.classList.add("hidden");
  }

  function renderAgyStatus(st) {
    modelsState.agyStatus = st;
    if (!st) return;

    if (!st.installed) {
      els.agyModalBtn.className = "agy-pill-btn error";
      els.agyBtnText.textContent = "agy (no instalado)";
      els.agyStatusBadge.className = "badge badge-err";
      els.agyStatusBadge.textContent = "No instalado";
      els.agyLoginBtn.disabled = true;
      els.agyLoginBtn.textContent = "Instala agy";
    } else if (st.authenticated) {
      els.agyModalBtn.className = "agy-pill-btn connected";
      els.agyBtnText.textContent = "agy";
      els.agyStatusBadge.className = "badge badge-ok";
      els.agyStatusBadge.textContent =
        st.auth_mode === "gemini_api_key"
          ? "✓ Gemini API Key"
          : st.auth_mode === "adc"
            ? "✓ Google Cloud ADC"
            : "✓ Sesión activa";
      els.agyLoginBtn.disabled = false;
      els.agyLoginBtn.className = "btn-ghost btn-compact";
      els.agyLoginBtn.textContent = "Cambiar cuenta en agy";
    } else {
      els.agyModalBtn.className = "agy-pill-btn warn";
      els.agyBtnText.textContent = "agy · Iniciar sesión";
      els.agyStatusBadge.className = "badge badge-warn";
      els.agyStatusBadge.textContent = "Sin sesión";
      els.agyLoginBtn.disabled = false;
      els.agyLoginBtn.className = "btn-primary btn-compact";
      els.agyLoginBtn.textContent = "Iniciar sesión en agy";
    }

    els.agyStatusDetail.textContent = st.detail || "";

    const quota = Array.isArray(st.quota) ? st.quota : [];
    if (quota.length) {
      els.agyQuotaList.innerHTML = quota
        .map((q) => {
          const shortWin = String(q.window || "").replace(/ Limit Remaining/i, "").trim();
          return `<span class="agy-quota-pill">${esc(q.group)} · ${esc(shortWin)}: <strong>${esc(q.remaining)}</strong></span>`;
        })
        .join("");
      els.agyQuotaList.classList.remove("hidden");
    } else {
      els.agyQuotaList.classList.add("hidden");
      els.agyQuotaList.innerHTML = "";
    }
  }

  async function refreshAgyStatus(forceRefresh = false) {
    els.agyStatusDetail.textContent = "Comprobando sesión de agy…";
    try {
      const res = await fetch(`/api/agy/status?refresh=${forceRefresh ? "1" : "0"}`);
      const data = await res.json();
      renderAgyStatus(data);
      if (forceRefresh && data.authenticated) {
        delete modelsState.discovered["cli:antigravity"];
        if (state.activeChannel === "worker_template" && els.wtProviderSelect.value === "cli:antigravity") {
          loadModelsInto(wtRefs, els.wtModelSelect.value, true);
        } else if (state.activeChannel.startsWith("agent:") && els.memberProviderSelect.value === "cli:antigravity") {
          loadModelsInto(memberRefs, els.memberModelSelect.value, true);
        }
      }
      return data;
    } catch (err) {
      els.agyStatusBadge.className = "badge badge-err";
      els.agyStatusBadge.textContent = "Error";
      els.agyStatusDetail.textContent = `No se pudo consultar agy: ${err}`;
      return null;
    }
  }

  function openAgyModal() {
    hideAgyError();
    els.agyLoginNotice.classList.add("hidden");
    els.agyModal.classList.remove("hidden");
    refreshAgyStatus(false);
  }

  async function startAgyLogin() {
    hideAgyError();
    const alreadyAuthed = Boolean(modelsState.agyStatus && modelsState.agyStatus.authenticated);
    els.agyLoginBtn.disabled = true;
    try {
      const res = await fetch("/api/agy/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: "oauth", switch_account: alreadyAuthed }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      els.agyLoginNotice.textContent = data.message || "Ventana de inicio de sesión lanzada.";
      els.agyLoginNotice.classList.remove("hidden");
      toast(data.launched ? "agy abierto para iniciar sesión" : "Ejecuta `agy` en una terminal", data.launched ? "info" : "warning");

      if (data.launched) {
        stopAgyPoll();
        modelsState.agyPollRemaining = 40;
        modelsState.agyPollTimer = window.setInterval(async () => {
          modelsState.agyPollRemaining -= 1;
          if (modelsState.agyPollRemaining <= 0 || els.agyModal.classList.contains("hidden")) {
            stopAgyPoll();
            return;
          }
          const st = await refreshAgyStatus(true);
          if (st && st.authenticated && !alreadyAuthed) {
            stopAgyPoll();
            els.agyLoginNotice.textContent = "✓ Sesión iniciada en agy y modelos actualizados.";
            toast("Sesión iniciada en agy", "success");
          }
        }, 3000);
      }
    } catch (err) {
      showAgyError(err.message || String(err));
    } finally {
      els.agyLoginBtn.disabled = false;
    }
  }

  async function updateAgyApiKeyMode(enable) {
    hideAgyError();
    try {
      const payload = enable
        ? { mode: "gemini_api_key", api_key: els.agyApiKeyInput.value.trim() }
        : { mode: "clear_api_key_mode" };
      const res = await fetch("/api/agy/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      els.agyApiKeyInput.value = "";
      if (data.status) renderAgyStatus(data.status);
      toast(enable ? "Modo Gemini API Key activado para agy" : "Modo Google OAuth restaurado para agy", "success");
    } catch (err) {
      showAgyError(err.message || String(err));
    }
  }

  on(els.workerTemplateBtn, "click", () => selectChannel("worker_template"));

  on(els.memberConfigBar, "submit", submitMemberConfig);
  on(els.memberRevModeSelect, "change", syncMemberReviewerControls);
  on(els.memberProviderSelect, "change", () => {
    els.memberModelFilter.value = "";
    els.memberModelManual.value = "";
    loadModelsInto(memberRefs, "", false);
  });
  on(els.memberRefreshModelsBtn, "click", () => loadModelsInto(memberRefs, els.memberModelSelect.value, true));
  on(els.memberModelFilter, "input", () => renderModelSelectOptions(memberRefs));

  on(els.workerTemplateForm, "submit", submitWorkerTemplate);
  on(els.wtSameAsLead, "change", syncWtVisibility);
  on(els.wtProviderSelect, "change", () => {
    els.wtModelFilter.value = "";
    els.wtModelManual.value = "";
    loadModelsInto(wtRefs, "", false);
  });
  on(els.wtRefreshModelsBtn, "click", () => loadModelsInto(wtRefs, els.wtModelSelect.value, true));
  on(els.wtModelFilter, "input", () => renderModelSelectOptions(wtRefs));

  on(els.agyModalBtn, "click", openAgyModal);
  on(els.closeAgyModalBtn, "click", closeAgyModal);
  on(els.agyModal, "click", (ev) => { if (ev.target === els.agyModal) closeAgyModal(); });
  on(els.agyLoginBtn, "click", startAgyLogin);
  on(els.agyRefreshBtn, "click", () => refreshAgyStatus(true));
  on(els.agyApiKeySaveBtn, "click", () => updateAgyApiKeyMode(true));
  on(els.agyApiKeyClearBtn, "click", () => updateAgyApiKeyMode(false));

  on(document, "keydown", (ev) => {
    if (ev.key !== "Escape") return;
    hideMentionPopover();
    closeDrawers();
    closeDiffModal();
    closeAgyModal();
    els.projectModal.classList.add("hidden");
  });

  fetchState()
    .catch((err) => { console.error(err); toast("No se pudo cargar el estado inicial", "error"); })
    .finally(() => {
      connectSSE();
      refreshAgyStatus(false).catch(() => {});
    });
})();
