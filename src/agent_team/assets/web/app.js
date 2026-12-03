(() => {
  "use strict";

  const NEAR_BOTTOM_PX = 80;
  const COMPOSER_MAX_HEIGHT = 180;
  const MAX_ATTACHMENTS = 10;
  const MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024;
  const VOICE_LANG_STORAGE_KEY = "agent_team_voice_lang";
  const DEFAULT_VOICE_LANG = "es-ES";

  const state = {
    repoName: "",
    repoRoot: "",
    gitStatus: { branch: "", dirty: false, changed_count: 0 },
    runInProgress: false,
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
    diffTarget: null, // { type: "agent", agentId }
    rawDiff: "",
    forceScroll: false,
    suppressScrollButtonUntil: 0,
    eventSource: null,
    pendingAttachments: [], // { localId, status, fileName, size, kind, previewUrl, meta, error }
    sending: false,
  };

  const els = {
    workbench: document.querySelector(".workbench"),
    sidebar: document.getElementById("sidebar"),
    drawerBackdrop: document.getElementById("drawerBackdrop"),
    toggleSidebarBtn: document.getElementById("toggleSidebarBtn"),
    repoName: document.getElementById("repoName"),
    connPill: document.getElementById("connPill"),
    connText: document.getElementById("connText"),
    teamChannelBtn: document.getElementById("teamChannelBtn"),
    teamUnread: document.getElementById("teamUnread"),
    agentSearchInput: document.getElementById("agentSearchInput"),
    baseAgentsList: document.getElementById("baseAgentsList"),
    taskGroup: document.getElementById("taskGroup"),
    taskAgentsCount: document.getElementById("taskAgentsCount"),
    workerTemplateBtn: document.getElementById("workerTemplateBtn"),
    workerTemplateSub: document.getElementById("workerTemplateSub"),
    taskAgentsList: document.getElementById("taskAgentsList"),
    chatTitle: document.getElementById("chatTitle"),
    chatSearchInput: document.getElementById("chatSearchInput"),
    agentDiffBtn: document.getElementById("agentDiffBtn"),
    memberConfigBar: document.getElementById("memberConfigBar"),
    memberModelPickerBtn: document.getElementById("memberModelPickerBtn"),
    memberTriggerIcon: document.getElementById("memberTriggerIcon"),
    memberTriggerModel: document.getElementById("memberTriggerModel"),
    memberTriggerEffort: document.getElementById("memberTriggerEffort"),
    memberRevPolicySelect: document.getElementById("memberRevPolicySelect"),
    workerTemplatePane: document.getElementById("workerTemplatePane"),
    workerTemplateForm: document.getElementById("workerTemplateForm"),
    wtMaxParallel: document.getElementById("wtMaxParallel"),
    wtEscalateAfter: document.getElementById("wtEscalateAfter"),
    wtScoutEnabled: document.getElementById("wtScoutEnabled"),
    wtError: document.getElementById("wtError"),
    wtSaveBtn: document.getElementById("wtSaveBtn"),
    streamContainer: document.getElementById("streamContainer"),
    messageStream: document.getElementById("messageStream"),
    scrollToBottomBtn: document.getElementById("scrollToBottomBtn"),
    composerWrap: document.getElementById("composerWrap"),
    chatPane: document.querySelector(".chat-pane"),
    mentionPopover: document.getElementById("mentionPopover"),
    composerForm: document.getElementById("composerForm"),
    composerInput: document.getElementById("composerInput"),
    composerAttachments: document.getElementById("composerAttachments"),
    dropOverlay: document.getElementById("dropOverlay"),
    photoBtn: document.getElementById("photoBtn"),
    photoInput: document.getElementById("photoInput"),
    attachBtn: document.getElementById("attachBtn"),
    attachmentInput: document.getElementById("attachmentInput"),
    voiceBtn: document.getElementById("voiceBtn"),
    voiceLang: document.getElementById("voiceLang"),
    voiceStatus: document.getElementById("voiceStatus"),
    sendBtn: document.getElementById("sendBtn"),
    imageLightbox: document.getElementById("imageLightbox"),
    lightboxImg: document.getElementById("lightboxImg"),
    lightboxCaption: document.getElementById("lightboxCaption"),
    lightboxDownload: document.getElementById("lightboxDownload"),
    lightboxClose: document.getElementById("lightboxClose"),
    delegationToggleWrap: document.getElementById("delegationToggleWrap"),
    delegationToggle: document.getElementById("delegationToggle"),
    accountsBtn: document.getElementById("accountsBtn"),
    accountsBtnDot: document.getElementById("accountsBtnDot"),
    accountsBtnText: document.getElementById("accountsBtnText"),
    modelAccountPopover: document.getElementById("modelAccountPopover"),
    popoverTargetBar: document.getElementById("popoverTargetBar"),
    openbotPopoverMount: document.getElementById("openbotPopoverMount"),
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

  // UI helpers are loaded before app.js by index.html. Keep safe fallbacks so a
  // missing helper file never breaks the chat surface.
  const uiHelpers = window.AgentTeamUI || {};
  const renderAttachmentsHtml =
    typeof uiHelpers.renderAttachmentsHtml === "function"
      ? uiHelpers.renderAttachmentsHtml
      : () => "";
  const formatFileSize =
    typeof uiHelpers.formatFileSize === "function"
      ? uiHelpers.formatFileSize
      : (bytes) => {
          const value = Number(bytes);
          if (!Number.isFinite(value) || value <= 0) return "0 B";
          const units = ["B", "KB", "MB", "GB", "TB"];
          let size = value;
          let unit = 0;
          while (size >= 1024 && unit < units.length - 1) {
            size /= 1024;
            unit += 1;
          }
          return `${Math.round(size * 10) / 10} ${units[unit]}`;
        };
  const attachmentKindFromMime =
    typeof uiHelpers.attachmentKindFromMime === "function"
      ? uiHelpers.attachmentKindFromMime
      : (mime, filename) => {
          if (String(mime || "").toLowerCase().startsWith("image/")) return "image";
          return /\.(apng|avif|bmp|gif|heic|heif|ico|jpe?g|png|svg|webp)$/i.test(
            String(filename || "")
          )
            ? "image"
            : "file";
        };
  const isSafeAttachmentUrl =
    typeof uiHelpers.isSafeAttachmentUrl === "function"
      ? uiHelpers.isSafeAttachmentUrl
      : (rawUrl) => {
          const url = String(rawUrl || "").trim();
          if (!url || /[\u0000-\u001f\u007f]/.test(url)) return false;
          return (
            url.startsWith("/api/attachments/") ||
            url.toLowerCase().startsWith("blob:") ||
            url.toLowerCase().startsWith("data:image/")
          );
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
    closeModelPopover();
    if (window.innerWidth > 760) {
      const collapsed = els.workbench.classList.toggle("sidebar-collapsed");
      if (els.toggleSidebarBtn) els.toggleSidebarBtn.setAttribute("aria-pressed", collapsed ? "true" : "false");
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

  // ---------------------------------------------------------------- Sidebar
  const ROLE_NAV_ICONS = {
    lead: '<svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><polygon points="8 2 13.5 8 8 14 2.5 8 8 2"/></svg>',
    reviewer: '<svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M8 2.2l5 2v3.6c0 3.2-2.1 5.4-5 6.4-2.9-1-5-3.2-5-6.4V4.2l5-2z"/><polyline points="5.8 8.2 7.3 9.7 10.4 6.6"/></svg>',
    escalator: '<svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M8 2.2l5 2v3.6c0 3.2-2.1 5.4-5 6.4-2.9-1-5-3.2-5-6.4V4.2l5-2z"/></svg>',
    task: '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="4.5 5.5 7.5 8 4.5 10.5"/><line x1="9" y1="10.5" x2="12" y2="10.5"/></svg>',
  };

  function cleanAgentTitle(ag) {
    if (!ag) return "";
    if (ag.agent_id === "lead") return "Líder";
    if (ag.agent_id === "reviewer") return "Revisor";
    const raw = String(ag.label || ag.agent_id || "");
    if (isTaskAgent(ag)) return raw.replace(/^worker\s*·\s*/i, "").trim() || raw;
    return raw;
  }

  function renderAgentRow(ag) {
    const channel = `agent:${ag.agent_id}`;
    const active = state.activeChannel === channel;
    const unread = state.unreadByChannel[channel] || 0;
    const status = ag.status || "idle";
    const isTask = isTaskAgent(ag);
    const modelShort = cleanModelDisplayName(ag.model);
    const eff = effortFromSpec(ag.model, ag.reasoning_effort);
    const effTag = eff ? ` · ${EFFORT_LABELS[eff] || eff}` : "";
    let subLine = `${modelShort}${effTag}`;
    if (isTask) {
      const liveText = status === "idle" ? modelShort : (ag.status_detail && ag.status_detail !== "Listo" ? ag.status_detail : statusLabel(status));
      subLine = status === "completed" ? `hecho · ${modelShort}` : liveText;
    } else if (status !== "idle") {
      subLine = ag.status_detail && ag.status_detail !== "Listo" ? ag.status_detail : statusLabel(status);
    }

    const iconHtml = isTask
      ? `<span class="nav-icon" aria-hidden="true"><span class="status-dot ${esc(status)}"></span></span>`
      : `<span class="nav-icon nav-icon-role" aria-hidden="true">${ROLE_NAV_ICONS[roleSlug(ag.role)] || ROLE_NAV_ICONS.task}<span class="status-dot ${esc(status)}"></span></span>`;

    return `
      <button class="channel-row ${active ? "active" : ""}" data-channel="${esc(channel)}" type="button">
        ${iconHtml}
        <span class="channel-main">
          <span class="channel-name">${esc(cleanAgentTitle(ag))}</span>
          <span class="channel-sub">${esc(subLine)}</span>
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

    if (els.workerTemplateBtn) {
      els.workerTemplateBtn.classList.toggle("active", state.activeChannel === "worker_template");
      const wt = state.workerTemplate;
      if (wt && els.workerTemplateSub) {
        const modelLabel = cleanModelDisplayName(wt.model || wt.preset || wt.adapter || "");
        const eff = effortFromSpec(wt.model, wt.reasoning_effort);
        const effortTag = eff ? ` · ${EFFORT_LABELS[eff] || eff}` : "";
        els.workerTemplateSub.textContent = `${modelLabel}${effortTag} · ×${wt.max_parallel || 6}`;
      }
    }

    const query = state.agentQuery.trim().toLowerCase();
    const base = [];
    const tasks = [];
    let totalTasks = 0;
    let activeTasks = 0;
    const activeStatuses = new Set(["thinking", "working", "running_tool", "verifying", "reviewing"]);
    Object.values(state.agents).forEach((ag) => {
      if (isTaskAgent(ag)) {
        totalTasks += 1;
        if (activeStatuses.has(ag.status)) activeTasks += 1;
      }
      if (!agentMatches(ag, query)) return;
      if (isTaskAgent(ag)) tasks.push(ag);
      else base.push(ag);
    });

    if (els.taskAgentsCount) {
      if (totalTasks > 0) {
        els.taskAgentsCount.textContent = activeTasks > 0 ? `${activeTasks}/${totalTasks}` : String(totalTasks);
        els.taskAgentsCount.classList.toggle("active", activeTasks > 0);
        els.taskAgentsCount.classList.remove("hidden");
      } else {
        els.taskAgentsCount.classList.add("hidden");
      }
    }

    const mount = (list, container, emptyText) => {
      if (!list.length) {
        container.innerHTML = `<div class="empty-inline">${esc(query ? "Sin resultados." : emptyText)}</div>`;
        return;
      }
      container.innerHTML = list.map(renderAgentRow).join("");
      container.querySelectorAll(".channel-row").forEach((btn) => {
        btn.addEventListener("click", () => selectChannel(btn.dataset.channel));
      });
    };

    mount(base, els.baseAgentsList, "Sin agentes.");
    mount(tasks, els.taskAgentsList, "Sin workers activos.");
  }

  function renderMentionBar() {
    els.delegationToggleWrap.classList.toggle("hidden", state.activeChannel !== "team");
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
    const contentHtml = String(msg.content || "").trim() ? renderMarkdown(msg.content) : "";
    const attachmentsHtml = renderAttachmentsHtml(msg.attachments);
    let extra = "";
    if (msg.reasoning) {
      extra += `
        <details class="msg-details">
          <summary>Razonamiento</summary>
          <div class="msg-details-content">${esc(msg.reasoning)}</div>
        </details>`;
    }
    if (msg.tools && msg.tools.length) {
      const toolText = msg.tools
        .map((t) => `${t.name} [${t.state || "DONE"}]\nargs: ${JSON.stringify(t.parameters || {})}\n${t.output || ""}`)
        .join("\n---\n");
      extra += `
        <details class="msg-details">
          <summary>Herramientas (${msg.tools.length})</summary>
          <div class="msg-details-content">${esc(toolText)}</div>
        </details>`;
    }
    if (roleCls === "system") {
      return `
        <article class="msg-row system">
          <div class="msg-body">${contentHtml}${attachmentsHtml}</div>
        </article>`;
    }
    return `
      <article class="msg-row ${roleCls}">
        ${
          roleCls === "user"
            ? ""
            : `<div class="msg-meta">
                <span class="msg-sender">${esc(msg.sender_label)}</span>
                <span class="msg-time">${esc(formatTime(msg.timestamp))}</span>
                ${tokSummary ? `<span class="msg-tokens">${esc(tokSummary)}</span>` : ""}
              </div>`
        }
        <div class="msg-body">${contentHtml}${attachmentsHtml}</div>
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
    els.memberConfigBar.classList.toggle("hidden", isTeam);

    if (isTemplate) {
      els.chatTitle.textContent = "Plantilla workers";
      els.agentDiffBtn.classList.add("hidden");
      return;
    }

    const stick = state.forceScroll || isNearBottom();
    state.forceScroll = false;
    const prevTop = streamEl.scrollTop;

    let allMsgs = [];
    let emptyHeading = "# equipo";

    if (isTeam) {
      els.chatTitle.textContent = "# equipo";
      els.composerInput.placeholder = "Escribe al equipo…";
      els.agentDiffBtn.classList.add("hidden");
      allMsgs = state.teamMessages;
    } else {
      const aid = state.activeChannel.slice("agent:".length);
      const ag = state.agents[aid];
      emptyHeading = ag ? cleanAgentTitle(ag) : aid;
      els.chatTitle.textContent = emptyHeading;
      els.composerInput.placeholder = `Mensaje a ${emptyHeading}…`;
      els.agentDiffBtn.classList.toggle("hidden", !ag);
      allMsgs = ag ? ag.direct_messages || [] : [];
    }

    const query = state.messageQuery.trim().toLowerCase();
    const msgs = query
      ? allMsgs.filter((m) => `${m.content || ""}\n${m.sender_label || ""}\n${m.sender_id || ""}`.toLowerCase().includes(query))
      : allMsgs;

    const parts = msgs.map(renderMessageRow);

    Object.entries(state.liveStreams).forEach(([key, live]) => {
      if (!key.startsWith(`${state.activeChannel}::`)) return;
      const aid = key.split("::")[1];
      const ag = state.agents[aid];
      parts.push(`
        <article class="msg-row agent">
          <div class="msg-meta">
            <span class="msg-sender">${esc(ag ? cleanAgentTitle(ag) : aid)}</span>
            <span class="msg-time">escribiendo…</span>
          </div>
          <div class="msg-body streaming-card">${renderMarkdown(live.text || "…")}</div>
        </article>
      `);
    });

    if (!parts.length) {
      parts.push(`
        <div class="empty-state">
          <h3>${esc(emptyHeading)}</h3>
          <p>${isTeam ? "Describe qué quieres construir o cambiar." : "Chat directo."}</p>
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

  // ---------------------------------------------------------------- Channels & State
  function selectChannel(channel) {
    closeModelPopover();
    state.activeChannel = channel;
    state.forceScroll = true;
    state.unreadByChannel[channel] = 0;
    if (window.innerWidth <= 760) closeDrawers();
    renderSidebar();
    renderMentionBar();
    renderMessages();
    renderMemberTriggerPill();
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
    const nextHeight = Math.max(24, Math.min(input.scrollHeight, COMPOSER_MAX_HEIGHT));
    input.style.height = `${nextHeight}px`;
    input.style.overflowY = input.scrollHeight > COMPOSER_MAX_HEIGHT ? "auto" : "hidden";
  }

  // ---------------------------------------------------------------- Attachments, drag & drop, lightbox & voice
  const voice = {
    recognition: null,
    listening: false,
    errorShown: false,
  };
  let dropDepth = 0;

  function attachmentExtension(name) {
    const match = String(name || "").match(/\.([a-z0-9]{1,8})$/i);
    return match ? match[1].toUpperCase() : "FILE";
  }

  function newAttachmentLocalId() {
    return `att-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  }

  function revokeAttachmentPreview(item) {
    if (!item || !item.previewUrl) return;
    try {
      URL.revokeObjectURL(item.previewUrl);
    } catch (_err) {
      // The browser may already have revoked it while unloading the page.
    }
    item.previewUrl = "";
  }

  function updateComposerControls() {
    if (!els.sendBtn) return;
    const uploading = state.pendingAttachments.some((item) => item.status === "uploading");
    els.sendBtn.disabled = Boolean(state.sending) || uploading;
    els.sendBtn.title = state.sending
      ? "Enviando…"
      : uploading
        ? "Esperando a que suban los adjuntos"
        : "Enviar";
  }

  function renderComposerAttachments() {
    const box = els.composerAttachments;
    if (!box) return;
    const items = state.pendingAttachments;
    box.hidden = items.length === 0;
    box.innerHTML = items
      .map((item) => {
        const name = esc(item.fileName || "adjunto");
        const statusClass =
          item.status === "uploading" ? " is-uploading" : item.status === "error" ? " is-error" : " is-ready";
        let detail = "";
        if (item.status === "uploading") {
          detail = '<span class="composer-attachment-loading">Subiendo…</span>';
        } else if (item.status === "error") {
          const error = esc(item.error || "Error al subir");
          detail = `<span class="composer-attachment-error" title="${error}">${error}</span>`;
        } else {
          detail = `<span class="composer-attachment-size">${esc(formatFileSize(item.size))}</span>`;
        }

        let thumb = `<span class="composer-attachment-thumb" aria-hidden="true">${esc(attachmentExtension(item.fileName))}</span>`;
        if (item.kind === "image" && item.previewUrl) {
          thumb = `<img class="composer-attachment-thumb" src="${esc(item.previewUrl)}" alt="${name}" />`;
        }

        return `
          <div class="composer-attachment-chip${statusClass}" data-local-id="${esc(item.localId)}">
            ${thumb}
            <span class="composer-attachment-meta">
              <span class="composer-attachment-name">${name}</span>
              ${detail}
            </span>
            <button type="button" class="composer-attachment-remove" data-remove-attachment="${esc(item.localId)}" aria-label="Quitar ${name}" title="Quitar adjunto">×</button>
          </div>`;
      })
      .join("");
    updateComposerControls();
  }

  function removePendingAttachment(localId) {
    const index = state.pendingAttachments.findIndex((item) => item.localId === localId);
    if (index < 0) return;
    revokeAttachmentPreview(state.pendingAttachments[index]);
    state.pendingAttachments.splice(index, 1);
    renderComposerAttachments();
  }

  function clearPendingAttachments() {
    state.pendingAttachments.forEach(revokeAttachmentPreview);
    state.pendingAttachments = [];
    renderComposerAttachments();
  }

  function makePendingAttachment(file) {
    const fileName = String(file.name || "adjunto");
    const kind = attachmentKindFromMime(file.type, fileName);
    let previewUrl = "";
    if (kind === "image") {
      try {
        previewUrl = URL.createObjectURL(file);
      } catch (_err) {
        previewUrl = "";
      }
    }
    return {
      localId: newAttachmentLocalId(),
      status: "uploading",
      fileName,
      size: Number(file.size) || 0,
      kind,
      previewUrl,
      meta: null,
      error: "",
      file,
    };
  }

  async function uploadFiles(fileList) {
    const files = Array.from(fileList || []).filter(Boolean);
    if (!files.length) return [];

    const available = MAX_ATTACHMENTS - state.pendingAttachments.length;
    if (available <= 0) {
      toast(`Puedes adjuntar un máximo de ${MAX_ATTACHMENTS} archivos por mensaje.`, "warning");
      return [];
    }
    let candidates = files;
    if (files.length > available) {
      toast(`Solo se adjuntarán ${available} archivo(s): el máximo es ${MAX_ATTACHMENTS}.`, "warning");
      candidates = files.slice(0, available);
    }

    const batch = [];
    for (const file of candidates) {
      const name = String(file.name || "adjunto");
      if (!Number.isFinite(file.size) || file.size <= 0) {
        toast(`«${name}» está vacío y no se adjuntó.`, "warning");
        continue;
      }
      if (file.size > MAX_ATTACHMENT_BYTES) {
        toast(`«${name}» supera el límite de 10 MB.`, "warning");
        continue;
      }
      const item = makePendingAttachment(file);
      state.pendingAttachments.push(item);
      batch.push(item);
    }
    if (!batch.length) {
      renderComposerAttachments();
      return [];
    }
    renderComposerAttachments();

    try {
      const form = new FormData();
      batch.forEach((item) => form.append("files", item.file, item.fileName));
      const res = await fetch("/api/attachments", { method: "POST", body: form });
      const data = (await res.json().catch(() => ({}))) || {};
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      const metas = Array.isArray(data.attachments)
        ? data.attachments
        : data.attachment && typeof data.attachment === "object"
          ? [data.attachment]
          : [];
      if (!metas.length) throw new Error("El servidor no devolvió los adjuntos.");

      batch.forEach((item, index) => {
        if (!state.pendingAttachments.includes(item)) return; // Removed while uploading.
        const meta = metas[index];
        if (!meta || !meta.id) {
          item.status = "error";
          item.error = "Respuesta inválida del servidor";
          return;
        }
        item.meta = {
          id: String(meta.id),
          url: String(meta.url || ""),
          name: String(meta.name || item.fileName),
          size: Number(meta.size ?? item.size) || item.size,
          kind: String(meta.kind || item.kind),
          mime_type: String(meta.mime_type || meta.mimeType || ""),
        };
        item.status = "ready";
        item.error = "";
        item.fileName = item.meta.name;
        item.size = item.meta.size;
        item.kind = item.meta.kind;
      });
    } catch (err) {
      const message = err && err.message ? err.message : String(err);
      batch.forEach((item) => {
        if (!state.pendingAttachments.includes(item)) return;
        item.status = "error";
        item.error = message;
      });
      toast(`No se pudieron subir los adjuntos: ${message}`, "error");
    } finally {
      renderComposerAttachments();
    }
    return batch;
  }

  function dataTransferHasFiles(ev) {
    const dt = ev && ev.dataTransfer;
    if (!dt) return false;
    if (dt.files && dt.files.length) return true;
    return dt.types ? Array.from(dt.types).includes("Files") : false;
  }

  function setDropOverlay(visible) {
    if (els.dropOverlay) els.dropOverlay.hidden = !visible;
  }

  function wireDropZone(el) {
    if (!el) return;
    on(el, "dragenter", (ev) => {
      if (!dataTransferHasFiles(ev)) return;
      ev.preventDefault();
      dropDepth += 1;
      setDropOverlay(true);
    });
    on(el, "dragover", (ev) => {
      if (!dataTransferHasFiles(ev)) return;
      ev.preventDefault();
      if (ev.dataTransfer) ev.dataTransfer.dropEffect = "copy";
      setDropOverlay(true);
    });
    on(el, "dragleave", () => {
      dropDepth = Math.max(0, dropDepth - 1);
      if (!dropDepth) setDropOverlay(false);
    });
    on(el, "drop", (ev) => {
      if (!dataTransferHasFiles(ev)) return;
      ev.preventDefault();
      ev.stopPropagation();
      dropDepth = 0;
      setDropOverlay(false);
      uploadFiles(ev.dataTransfer.files).catch((err) => {
        toast(`No se pudieron adjuntar los archivos: ${err && err.message ? err.message : err}`, "error");
      });
    });
  }

  function filesFromClipboard(event) {
    const clipboardData = event && event.clipboardData;
    if (!clipboardData) return [];
    const files = [];
    const items = clipboardData.items ? Array.from(clipboardData.items) : [];
    items.forEach((item) => {
      if (item.kind !== "file") return;
      const file = item.getAsFile ? item.getAsFile() : null;
      if (file) files.push(file);
    });
    if (!files.length && clipboardData.files) files.push(...Array.from(clipboardData.files));
    return files;
  }

  function openLightbox(src, name) {
    const url = String(src || "").trim();
    if (!url || !isSafeAttachmentUrl(url) || !els.imageLightbox || !els.lightboxImg) return;
    const label = String(name || "Imagen");
    els.lightboxImg.src = url;
    els.lightboxImg.alt = label;
    if (els.lightboxCaption) els.lightboxCaption.textContent = label;
    if (els.lightboxDownload) {
      els.lightboxDownload.href = url;
      els.lightboxDownload.setAttribute("download", label);
    }
    els.imageLightbox.hidden = false;
    try {
      if (els.lightboxClose) els.lightboxClose.focus();
    } catch (_err) {
      // Focus is a progressive enhancement only.
    }
  }

  function closeLightbox() {
    if (!els.imageLightbox || els.imageLightbox.hidden) return;
    els.imageLightbox.hidden = true;
    if (els.lightboxImg) {
      els.lightboxImg.removeAttribute("src");
      els.lightboxImg.alt = "";
    }
    if (els.lightboxCaption) els.lightboxCaption.textContent = "";
    if (els.lightboxDownload) {
      els.lightboxDownload.removeAttribute("href");
      els.lightboxDownload.removeAttribute("download");
    }
  }

  function getVoiceLang() {
    const value = els.voiceLang && els.voiceLang.value ? String(els.voiceLang.value) : "";
    return value || DEFAULT_VOICE_LANG;
  }

  function showVoiceStatus(message, options = {}) {
    if (!els.voiceStatus) return;
    const text = String(message || "");
    if (!text) {
      els.voiceStatus.hidden = true;
      els.voiceStatus.innerHTML = "";
      return;
    }
    els.voiceStatus.hidden = false;
    const pulse = options && options.pulse ? '<span class="voice-pulse" aria-hidden="true"></span>' : "";
    els.voiceStatus.innerHTML = `${pulse}<span class="voice-status-text">${esc(text)}</span>`;
  }

  function syncVoiceButton() {
    if (!els.voiceBtn) return;
    els.voiceBtn.classList.toggle("is-recording", voice.listening);
    els.voiceBtn.setAttribute("aria-pressed", voice.listening ? "true" : "false");
  }

  function appendDictationText(rawText) {
    const text = String(rawText || "").replace(/\s+/g, " ").trim();
    if (!text || !els.composerInput) return;
    const input = els.composerInput;
    const current = input.value;
    const separator = current && !/\s$/.test(current) ? " " : "";
    input.value = `${current}${separator}${text}`;
    try {
      input.setSelectionRange(input.value.length, input.value.length);
    } catch (_err) {
      // Selection APIs are not available in every embedded browser.
    }
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function stopDictation(options = {}) {
    const rec = voice.recognition;
    voice.recognition = null;
    voice.listening = false;
    voice.errorShown = false;
    if (rec) {
      rec.onresult = null;
      rec.onerror = null;
      rec.onend = null;
      try {
        rec.stop();
      } catch (_err) {
        // Recognition may already be stopped by the browser.
      }
    }
    syncVoiceButton();
    if (!options.keepStatus) showVoiceStatus("");
  }

  function startDictation() {
    if (voice.listening) return;
    const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!Recognition) {
      showVoiceStatus("El dictado por voz no está disponible en este navegador.");
      return;
    }

    let rec;
    try {
      rec = new Recognition();
    } catch (err) {
      showVoiceStatus(`No se pudo iniciar el dictado: ${err && err.message ? err.message : err}`);
      return;
    }

    voice.recognition = rec;
    voice.listening = true;
    voice.errorShown = false;
    rec.continuous = true;
    rec.interimResults = true;
    rec.maxAlternatives = 1;
    rec.lang = getVoiceLang();

    rec.onresult = (event) => {
      if (voice.recognition !== rec) return;
      const results = event && event.results ? event.results : [];
      const start = Number.isInteger(event && event.resultIndex) ? event.resultIndex : 0;
      let interim = "";
      for (let index = start; index < results.length; index += 1) {
        const result = results[index];
        const alternative = result && result[0];
        if (!alternative) continue;
        if (result.isFinal) appendDictationText(alternative.transcript || "");
        else interim += alternative.transcript || "";
      }
      const cleanInterim = interim.trim();
      if (cleanInterim) showVoiceStatus(`Escuchando: ${cleanInterim}`, { pulse: true });
      else showVoiceStatus("Escuchando…", { pulse: true });
    };

    rec.onerror = (event) => {
      if (voice.recognition !== rec) return;
      const code = event && event.error ? String(event.error) : "";
      if (code === "aborted") return; // Expected when the user or browser stops recognition.
      let message = "";
      if (code === "not-allowed" || code === "service-not-allowed") {
        message = "Permiso de micrófono denegado. Habilítalo en el navegador para dictar.";
      } else if (code === "audio-capture") {
        message = "No se detectó ningún micrófono disponible.";
      } else if (code === "network") {
        message = "El servicio de dictado no está disponible (sin conexión).";
      } else if (code === "no-speech") {
        message = "No se detectó voz. Pulsa el micrófono e inténtalo de nuevo.";
      } else {
        message = "No se pudo completar el dictado. Inténtalo de nuevo.";
      }
      voice.listening = false;
      voice.errorShown = true;
      syncVoiceButton();
      showVoiceStatus(message);
      try {
        rec.stop();
      } catch (_err) {
        // Some implementations stop themselves before onerror fires.
      }
    };

    rec.onend = () => {
      if (voice.recognition !== rec) return;
      voice.recognition = null;
      voice.listening = false;
      syncVoiceButton();
      if (!voice.errorShown) showVoiceStatus("");
    };

    syncVoiceButton();
    showVoiceStatus("Escuchando…", { pulse: true });
    try {
      rec.start();
    } catch (err) {
      voice.recognition = null;
      voice.listening = false;
      syncVoiceButton();
      showVoiceStatus(`No se pudo iniciar el dictado: ${err && err.message ? err.message : err}`);
    }
  }

  function initVoiceLanguage() {
    if (!els.voiceLang) return;
    let stored = "";
    try {
      stored = window.localStorage.getItem(VOICE_LANG_STORAGE_KEY) || "";
    } catch (_err) {
      stored = "";
    }
    const options = Array.from(els.voiceLang.options || []).map((option) => option.value);
    const initial = options.includes(stored) ? stored : DEFAULT_VOICE_LANG;
    if (options.includes(initial)) els.voiceLang.value = initial;
    try {
      window.localStorage.setItem(VOICE_LANG_STORAGE_KEY, els.voiceLang.value || initial);
    } catch (_err) {
      // Private browsing may reject localStorage writes.
    }
  }

  function initMultimodalComposer() {
    initVoiceLanguage();
    renderComposerAttachments();

    on(els.photoBtn, "click", () => {
      if (els.photoInput) els.photoInput.click();
    });
    on(els.photoInput, "change", () => {
      const files = Array.from(els.photoInput.files || []);
      els.photoInput.value = "";
      uploadFiles(files).catch((err) => {
        toast(`No se pudieron adjuntar las fotos: ${err && err.message ? err.message : err}`, "error");
      });
    });
    on(els.attachBtn, "click", () => {
      if (els.attachmentInput) els.attachmentInput.click();
    });
    on(els.attachmentInput, "change", () => {
      const files = Array.from(els.attachmentInput.files || []);
      els.attachmentInput.value = "";
      uploadFiles(files).catch((err) => {
        toast(`No se pudieron adjuntar los archivos: ${err && err.message ? err.message : err}`, "error");
      });
    });

    on(els.composerAttachments, "click", (ev) => {
      const button = ev.target && ev.target.closest ? ev.target.closest("[data-remove-attachment]") : null;
      if (!button) return;
      removePendingAttachment(button.dataset.removeAttachment || "");
    });

    wireDropZone(els.composerWrap);
    wireDropZone(els.chatPane);

    on(els.composerInput, "paste", (ev) => {
      const files = filesFromClipboard(ev);
      if (!files.length) return; // Preserve normal text paste.
      ev.preventDefault();
      uploadFiles(files).catch((err) => {
        toast(`No se pudieron adjuntar los archivos pegados: ${err && err.message ? err.message : err}`, "error");
      });
    });

    on(els.voiceBtn, "click", () => {
      if (voice.listening) stopDictation();
      else startDictation();
    });
    on(els.voiceLang, "change", () => {
      try {
        window.localStorage.setItem(VOICE_LANG_STORAGE_KEY, getVoiceLang());
      } catch (_err) {
        // Private browsing may reject localStorage writes.
      }
      if (voice.recognition) {
        try {
          voice.recognition.lang = getVoiceLang();
        } catch (_err) {
          // Some browsers expose a read-only lang implementation.
        }
      }
    });

    on(els.messageStream, "click", (ev) => {
      const button = ev.target && ev.target.closest ? ev.target.closest(".attachment-image-btn") : null;
      if (!button) return;
      ev.preventDefault();
      openLightbox(button.dataset.lightboxSrc || "", button.dataset.lightboxName || "");
    });
    on(els.lightboxClose, "click", closeLightbox);
    on(els.imageLightbox, "click", (ev) => {
      const target = ev.target;
      if (target === els.imageLightbox || (target && target.closest && target.closest("[data-lightbox-close]"))) {
        closeLightbox();
      }
    });

    on(document, "dragover", (ev) => {
      if (dataTransferHasFiles(ev)) ev.preventDefault();
    });
    on(document, "drop", (ev) => {
      if (dataTransferHasFiles(ev)) ev.preventDefault();
    });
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
      els.connText.textContent = "En línea";
    };
    es.onerror = () => {
      els.connPill.className = "conn-pill error";
      els.connText.textContent = "Reconectando";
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
  autoGrowComposer();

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
    if (state.sending) return;

    const content = els.composerInput.value.trim();
    const pending = state.pendingAttachments;
    if (pending.some((item) => item.status === "uploading")) {
      toast("Espera a que terminen de subirse los adjuntos antes de enviar.", "warning");
      return;
    }

    const readyAttachments = pending.filter((item) => item.status === "ready" && item.meta && item.meta.id);
    if (!content && !readyAttachments.length) {
      if (pending.some((item) => item.status === "error")) {
        toast("Quita los adjuntos con error o vuelve a intentarlo.", "warning");
      }
      return;
    }

    const channel = state.activeChannel;
    if (channel === "worker_template") return;

    stopDictation();
    els.composerInput.value = "";
    hideMentionPopover();
    autoGrowComposer();
    state.sending = true;
    updateComposerControls();

    try {
      const url = channel === "team"
        ? "/api/chat/team"
        : `/api/chat/agent/${encodeURIComponent(channel.slice("agent:".length))}`;
      const body = channel === "team"
        ? {
            content,
            attachments: readyAttachments.map((a) => a.meta.id),
            allow_delegation: Boolean(els.delegationToggle && els.delegationToggle.checked),
            auto_execute: true,
          }
        : { content, attachments: readyAttachments.map((a) => a.meta.id) };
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
        return;
      }
      clearPendingAttachments();
    } catch (err) {
      els.composerInput.value = content;
      autoGrowComposer();
      toast(`No se pudo enviar: ${err && err.message ? err.message : err}`, "error");
    } finally {
      state.sending = false;
      updateComposerControls();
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

  // ---------------------------------------------------------------- OpenBot-style Models & Accounts Panel
  const PROVIDER_ICONS = {
    claude:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><line x1="12" y1="3" x2="12" y2="21"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="5.6" y1="5.6" x2="18.4" y2="18.4"/><line x1="18.4" y1="5.6" x2="5.6" y2="18.4"/><line x1="7.5" y1="3.8" x2="16.5" y2="20.2"/><line x1="20.2" y1="7.5" x2="3.8" y2="16.5"/></svg>',
    codex:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"><circle cx="12" cy="12" r="3.1"/><path d="M12 3.2a4.3 4.3 0 0 1 4.1 3l2.9 1.7a4.3 4.3 0 0 1 1.4 5.8l-1.5 2.6a4.3 4.3 0 0 1-5.8 1.5l-1.1-.6"/><path d="M12 20.8a4.3 4.3 0 0 1-4.1-3L5 16.1a4.3 4.3 0 0 1-1.4-5.8l1.5-2.6a4.3 4.3 0 0 1 5.8-1.5l1.1.6"/><path d="M9.3 8.9l5.4-3.1M14.7 15.1l-5.4 3.1M9.3 15.1V8.9M14.7 8.9v6.2"/></svg>',
    opencode:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><rect x="5" y="4" width="14" height="16" rx="2"/><rect x="9.2" y="8.5" width="5.6" height="6.8" rx="0.8" fill="currentColor" stroke="none"/></svg>',
    gemini:
      '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 2.2c.5 4.8 4.4 8.7 9.2 9.2-4.8.5-8.7 4.4-9.2 9.2-.5-4.8-4.4-8.7-9.2-9.2 4.8-.5 8.7-4.4 9.2-9.2z"/></svg>',
    ollama:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"><path d="M12 3l7.5 4.3v9.4L12 21l-7.5-4.3V7.3L12 3z"/><path d="M12 12l7.5-4.7M12 12v9M12 12L4.5 7.3"/></svg>',
    openrouter:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="12" r="2.2" fill="currentColor"/><circle cx="17.5" cy="6.5" r="2.2" fill="currentColor"/><circle cx="17.5" cy="17.5" r="2.2" fill="currentColor"/><path d="M8.2 11.1L15.3 7.4M8.2 12.9l7.1 3.7"/></svg>',
    aider:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="5 8 10 12 5 16"/><line x1="12" y1="16" x2="19" y2="16"/></svg>',
    mock:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="7"/><path d="M9.5 12h5M12 9.5v5"/></svg>',
  };

  const EFFORT_LABELS = {
    "": "Auto",
    low: "Bajo",
    medium: "Medio",
    high: "Alto",
    xhigh: "Extra alto",
    max: "Máximo",
  };
  const ALL_EFFORTS = ["", "low", "medium", "high", "xhigh", "max"];
  const CHEVRON_UD_SVG =
    '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="5 6 8 3 11 6"/><polyline points="5 10 8 13 11 10"/></svg>';

  function iconForProvider(iconOrPreset) {
    const k = String(iconOrPreset || "").toLowerCase();
    if (k === "antigravity" || k === "gemini") return PROVIDER_ICONS.gemini;
    if (k === "anthropic" || k === "claude") return PROVIDER_ICONS.claude;
    if (k === "openai" || k === "codex") return PROVIDER_ICONS.codex;
    return PROVIDER_ICONS[k] || PROVIDER_ICONS.mock;
  }

  function cleanModelDisplayName(modelId) {
    const raw = String(modelId || "").trim();
    if (!raw || raw === "(default CLI)") return "Auto";
    for (const entry of Object.values(modelsState.discovered)) {
      const grouped = entry && entry.grouped_models;
      if (!Array.isArray(grouped)) continue;
      for (const g of grouped) {
        if (g.key === raw || g.default_id === raw || Object.values(g.variants || {}).includes(raw)) {
          return g.label || raw;
        }
      }
    }
    if (raw.includes("/")) return raw.split("/", 2)[1] || raw;
    return raw.replace(/-(low|medium|high|xhigh|max)$/i, "");
  }

  function effortFromSpec(modelId, effortVal) {
    const eff = String(effortVal || "").trim().toLowerCase();
    if (eff) return eff;
    const m = String(modelId || "").match(/-(low|medium|high|xhigh|max)$/i);
    return m ? m[1].toLowerCase() : "";
  }

  const modelsState = {
    configView: null,
    accounts: [],
    providersCatalog: [],
    accountsPromise: null,
    discovered: {}, // account_id -> { adapter, preset, source, models, grouped_models }
    loadedChannel: "",
    loginPollTimer: null,
    loginPollRemaining: 0,
    loginPollAccountId: "",
  };

  function stopAccountLoginPoll() {
    if (modelsState.loginPollTimer) {
      window.clearInterval(modelsState.loginPollTimer);
      modelsState.loginPollTimer = null;
    }
    modelsState.loginPollRemaining = 0;
    modelsState.loginPollAccountId = "";
  }

  async function ensureModelsConfig(force = false) {
    if (!force && modelsState.configView) return modelsState.configView;
    const res = await fetch("/api/models/config");
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    modelsState.configView = data;
    return data;
  }

  function updateTopbarAccountsBadge() {
    if (!els.accountsBtn) return;
    const accs = modelsState.accounts || [];
    if (!accs.length) return;
    const authed = accs.filter((a) => a.authenticated && a.provider !== "mock");
    if (authed.length > 0) {
      els.accountsBtn.className = "accounts-pill-btn connected";
      els.accountsBtnText.textContent = "Cuentas";
    } else {
      els.accountsBtn.className = "accounts-pill-btn warn";
      els.accountsBtnText.textContent = "Sin sesión";
    }
  }

  async function ensureAccounts(force = false) {
    if (!force && modelsState.accounts.length) return modelsState.accounts;
    if (!force && modelsState.accountsPromise) return modelsState.accountsPromise;
    const req = (async () => {
      const res = await fetch(`/api/accounts?refresh=${force ? "1" : "0"}`);
      const data = await res.json().catch(() => ({}));
      if (res.status === 404) {
        const err = new Error("Servidor desactualizado (falta /api/accounts). Reinicia `agent-team ui` con Ctrl+C y vuelve a lanzarlo.");
        err.status = 404;
        throw err;
      }
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      modelsState.accounts = data.accounts || [];
      modelsState.providersCatalog = data.providers || [];
      updateTopbarAccountsBadge();
      return modelsState.accounts;
    })();
    modelsState.accountsPromise = req;
    try {
      return await req;
    } finally {
      if (modelsState.accountsPromise === req) modelsState.accountsPromise = null;
    }
  }

  async function discoverForAccount(acc, forceRefresh = false) {
    if (!acc) return null;
    if (acc.adapter === "mock") {
      const mockPayload = {
        adapter: "mock",
        preset: "",
        account_id: acc.id,
        source: "offline",
        models: [],
        grouped_models: [
          { key: "", label: "Simulador local (sin tokens)", sub: "mock", default_id: "", variants: {}, efforts: [] },
        ],
      };
      modelsState.discovered[acc.id] = mockPayload;
      return mockPayload;
    }
    if (!forceRefresh && modelsState.discovered[acc.id]) {
      return modelsState.discovered[acc.id];
    }
    const qs = new URLSearchParams({
      adapter: acc.adapter || "cli",
      preset: acc.preset || "",
      account_id: acc.id || "",
      refresh: forceRefresh ? "1" : "0",
    });
    const res = await fetch(`/api/models/discover?${qs.toString()}`);
    const data = await res.json();
    if (res.ok) {
      modelsState.discovered[acc.id] = data;
      return data;
    }
    return null;
  }

  function findAccountBySpec(spec) {
    const accs = modelsState.accounts || [];
    if (!accs.length) return null;
    if (spec && spec.account_id) {
      const exact = accs.find((a) => a.id === spec.account_id);
      if (exact) return exact;
    }
    if (spec) {
      const adapter = spec.adapter || "cli";
      const preset = spec.preset || "";
      const byPreset = accs.find((a) => a.adapter === adapter && a.preset === preset);
      if (byPreset) return byPreset;
    }
    return accs.find((a) => a.authenticated) || accs[0];
  }

  function getSpecForTarget(targetId) {
    const cfg = modelsState.configView;
    if (targetId === "lead") {
      return (cfg && cfg.tiers && cfg.tiers.lead) || state.agents.lead || {};
    }
    if (targetId === "reviewer") {
      return (cfg && cfg.tiers && cfg.tiers.reviewer) || state.agents.reviewer || {};
    }
    if (targetId === "worker_template") {
      return (cfg && cfg.tiers && cfg.tiers.worker) || state.workerTemplate || {};
    }
    const ag = state.agents[targetId];
    if (ag) {
      return {
        adapter: ag.adapter,
        preset: ag.preset === ag.adapter ? "" : ag.preset,
        account_id: ag.account_id || "",
        model: ag.model === "(default CLI)" ? "" : ag.model,
        reasoning_effort: ag.reasoning_effort || "",
      };
    }
    return {};
  }

  // Reusable OpenBot Two-Column Model & Account Picker Component
  function createOpenBotPicker(mountEl, opts) {
    const picker = {
      selectedAccountId: "",
      searchQuery: "",
      addMode: false,
      addProvider: "opencode",
      authExpandedFor: {}, // account_id -> bool
      notices: {}, // account_id -> string
      loadingAccountId: "",
      dom: {},
    };

    // Build stable DOM skeleton once so typing in search NEVER loses focus
    mountEl.innerHTML = `
      <div class="ob-panel">
        <div class="ob-rail">
          <div class="ob-rail-list"></div>
          <button class="ob-rail-add" type="button" title="Añadir cuenta o proveedor" aria-label="Añadir cuenta o proveedor">+</button>
        </div>
        <div class="ob-main" data-accent="neutral">
          <div class="ob-browse-view" style="display:flex;flex-direction:column;flex:1;min-height:0;">
            <div class="ob-head">
              <div class="ob-head-info">
                <div class="ob-title">Cargando…</div>
                <div class="ob-subtitle"></div>
              </div>
              <div class="ob-head-actions">
                <button class="ob-icon-btn ob-btn-refresh" type="button" title="Actualizar modelos y estado">
                  <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M13 8a5 5 0 1 1-1.3-3.4L13 6"/><polyline points="13 2.5 13 6 9.5 6"/></svg>
                </button>
                <button class="ob-icon-btn ob-btn-auth" type="button" title="Sesión y cuota">
                  <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="5.5" r="2.5"/><path d="M3.2 13.2a4.8 4.8 0 0 1 9.6 0"/></svg>
                </button>
              </div>
            </div>
            <div class="ob-auth-slot"></div>
            <div class="ob-search-wrap">
              <input class="ob-search" type="search" placeholder="Buscar modelos" aria-label="Buscar modelos" />
            </div>
            <div class="ob-model-list" role="radiogroup" aria-label="Modelos disponibles"></div>
            <div class="ob-footer">
              <span class="ob-footer-label">Esfuerzo</span>
              <div class="ob-effort-wrap">
                <select class="ob-effort-select" aria-label="Esfuerzo de razonamiento"></select>
                <span class="ob-effort-chev" aria-hidden="true">${CHEVRON_UD_SVG}</span>
              </div>
            </div>
          </div>
          <div class="ob-add-view hidden"></div>
        </div>
      </div>
    `;

    picker.dom = {
      railList: mountEl.querySelector(".ob-rail-list"),
      railAdd: mountEl.querySelector(".ob-rail-add"),
      main: mountEl.querySelector(".ob-main"),
      browseView: mountEl.querySelector(".ob-browse-view"),
      title: mountEl.querySelector(".ob-title"),
      subtitle: mountEl.querySelector(".ob-subtitle"),
      refreshBtn: mountEl.querySelector(".ob-btn-refresh"),
      authToggleBtn: mountEl.querySelector(".ob-btn-auth"),
      authSlot: mountEl.querySelector(".ob-auth-slot"),
      searchInput: mountEl.querySelector(".ob-search"),
      modelList: mountEl.querySelector(".ob-model-list"),
      effortSelect: mountEl.querySelector(".ob-effort-select"),
      addView: mountEl.querySelector(".ob-add-view"),
    };

    function currentAccount() {
      const accs = modelsState.accounts || [];
      return accs.find((a) => a.id === picker.selectedAccountId) || accs[0] || null;
    }

    function activeSpec() {
      return (opts.getTargetSpec && opts.getTargetSpec()) || {};
    }

    function matchSelectedGroup(acc, grouped, spec) {
      if (!acc || !spec) return null;
      const sameAccount =
        spec.account_id
          ? spec.account_id === acc.id
          : (spec.adapter === acc.adapter && (spec.preset || "") === (acc.preset || ""));
      if (!sameAccount) return null;
      const curModel = String(spec.model || "").trim();
      for (const g of grouped) {
        if (g.default_id === curModel || g.key === curModel) return g;
        if (g.variants && Object.values(g.variants).includes(curModel)) return g;
      }
      return null;
    }

    function renderRail() {
      const accs = modelsState.accounts || [];
      picker.dom.railList.innerHTML = accs
        .map((acc) => {
          const isActive = !picker.addMode && acc.id === picker.selectedAccountId;
          const badgeNum =
            acc.provider_count > 1
              ? `<span class="ob-rail-num">${esc(acc.account_number)}</span>`
              : "";
          const warnDot = acc.needs_attention ? '<span class="ob-rail-dot" title="Requiere inicio de sesión o API Key"></span>' : "";
          const tip = `${acc.title} — ${acc.status_label}`;
          return `
            <button
              class="ob-rail-item accent-${esc(acc.accent || "neutral")} ${isActive ? "active" : ""}"
              data-acc-id="${esc(acc.id)}"
              type="button"
              title="${esc(tip)}"
              aria-label="${esc(tip)}"
            >
              ${iconForProvider(acc.icon || acc.provider)}
              ${warnDot}
              ${badgeNum}
            </button>`;
        })
        .join("");

      picker.dom.railAdd.classList.toggle("active", picker.addMode);

      picker.dom.railList.querySelectorAll(".ob-rail-item").forEach((btn) => {
        btn.addEventListener("click", () => {
          picker.addMode = false;
          picker.selectedAccountId = btn.dataset.accId;
          picker.searchQuery = "";
          picker.dom.searchInput.value = "";
          renderAll();
          loadAccountModels(false);
        });
      });
    }

    function renderAuthDrawer(acc) {
      const expanded = !acc.authenticated || Boolean(picker.authExpandedFor[acc.id]);
      picker.dom.authToggleBtn.classList.toggle("active", Boolean(picker.authExpandedFor[acc.id]));
      if (!expanded || acc.provider === "mock") {
        picker.dom.authSlot.innerHTML = "";
        return;
      }

      const notice = picker.notices[acc.id] || "";
      const quotaHtml =
        Array.isArray(acc.quota) && acc.quota.length
          ? `<div class="ob-quota-row">${acc.quota
              .map((q) => {
                const win = String(q.window || "").replace(/ Limit Remaining/i, "").trim();
                return `<span class="ob-quota-pill">${esc(q.group)} · ${esc(win)}: <strong>${esc(q.remaining)}</strong></span>`;
              })
              .join("")}</div>`
          : "";

      let controlsHtml = "";
      if (acc.provider === "antigravity" && acc.is_default) {
        const loginLabel = acc.authenticated ? "Cambiar cuenta (/logout)" : "Iniciar sesión en agy";
        const loginCls = acc.authenticated ? "btn-ghost btn-compact" : "btn-primary btn-compact";
        controlsHtml = `
          <div class="ob-auth-actions">
            <button class="${loginCls}" data-auth-action="oauth" type="button" ${acc.installed ? "" : "disabled"}>${esc(loginLabel)}</button>
            <button class="btn-ghost btn-compact" data-auth-action="check" type="button">↻ Comprobar</button>
          </div>
          <div class="ob-apikey-row">
            <input class="ob-apikey-input" type="password" autocomplete="off" placeholder="O usa GEMINI_API_KEY (solo sesión)…" />
            <button class="btn-ghost btn-compact" data-auth-action="agy_key" type="button">API Key</button>
            ${acc.auth_mode === "gemini_api_key" ? '<button class="btn-ghost btn-compact" data-auth-action="agy_oauth_mode" type="button">OAuth</button>' : ""}
          </div>`;
      } else if (acc.provider === "opencode") {
        const loginLabel = acc.authenticated ? "Conectar proveedor" : "Iniciar sesión en OpenCode";
        const loginCls = acc.authenticated ? "btn-ghost btn-compact" : "btn-primary btn-compact";
        controlsHtml = `
          <div class="ob-auth-actions">
            <button class="${loginCls}" data-auth-action="opencode_login" type="button" ${acc.installed ? "" : "disabled"}>${esc(loginLabel)}</button>
            ${acc.authenticated ? '<button class="btn-ghost btn-compact" data-auth-action="opencode_switch" type="button">Cambiar cuenta</button>' : ""}
            <button class="btn-ghost btn-compact" data-auth-action="check" type="button">↻ Comprobar</button>
            ${acc.can_delete ? '<button class="btn-ghost btn-compact btn-danger" data-auth-action="delete" type="button">Eliminar</button>' : ""}
          </div>`;
      } else if (acc.login_kind === "cli_oauth") {
        const loginLabel = acc.authenticated ? "Cambiar cuenta" : `Iniciar sesión en ${acc.provider_label}`;
        const loginCls = acc.authenticated ? "btn-ghost btn-compact" : "btn-primary btn-compact";
        controlsHtml = `
          <div class="ob-auth-actions">
            <button class="${loginCls}" data-auth-action="oauth" type="button" ${acc.installed ? "" : "disabled"}>${esc(loginLabel)}</button>
            <button class="btn-ghost btn-compact" data-auth-action="check" type="button">↻ Comprobar</button>
            ${acc.can_delete ? '<button class="btn-ghost btn-compact btn-danger" data-auth-action="delete" type="button">Eliminar</button>' : ""}
          </div>`;
      } else if (acc.login_kind === "api_key" || (acc.provider === "antigravity" && !acc.is_default)) {
        controlsHtml = `
          <div class="ob-apikey-row">
            <input class="ob-apikey-input" type="password" autocomplete="off" placeholder="${esc(acc.api_key_env || "API_KEY")} (solo en memoria)…" />
            <button class="btn-primary btn-compact" data-auth-action="api_key" type="button">Aplicar</button>
          </div>
          <div class="ob-auth-actions">
            <button class="btn-ghost btn-compact" data-auth-action="check" type="button">↻ Comprobar</button>
            ${acc.can_delete ? '<button class="btn-ghost btn-compact btn-danger" data-auth-action="delete" type="button">Eliminar</button>' : ""}
          </div>`;
      } else if (acc.can_delete) {
        controlsHtml = `
          <div class="ob-auth-actions">
            <button class="btn-ghost btn-compact btn-danger" data-auth-action="delete" type="button">Eliminar cuenta</button>
          </div>`;
      }

      picker.dom.authSlot.innerHTML = `
        <div class="ob-auth-drawer ${acc.authenticated ? "" : "warn"}">
          <div class="ob-auth-detail">${esc(acc.detail || acc.status_label)}</div>
          ${quotaHtml}
          ${controlsHtml}
          ${notice ? `<div class="ob-notice">${esc(notice)}</div>` : ""}
        </div>`;

      const apiInput = picker.dom.authSlot.querySelector(".ob-apikey-input");
      picker.dom.authSlot.querySelectorAll("[data-auth-action]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const action = btn.dataset.authAction;
          if (action === "check") {
            await refreshAccountsAndModels(acc.id);
            return;
          }
          if (action === "delete") {
            await deleteAccountFromPicker(acc.id);
            return;
          }
          if (action === "oauth") {
            await triggerAccountLogin(acc, { mode: "oauth", switch_account: Boolean(acc.authenticated) });
            return;
          }
          if (action === "opencode_login") {
            await triggerAccountLogin(acc, { mode: "oauth", switch_account: false });
            return;
          }
          if (action === "opencode_switch") {
            await triggerAccountLogin(acc, { mode: "switch", switch_account: true });
            return;
          }
          if (action === "agy_key") {
            const key = apiInput ? apiInput.value.trim() : "";
            await triggerAccountLogin(acc, { mode: "gemini_api_key", api_key: key });
            return;
          }
          if (action === "agy_oauth_mode") {
            await triggerAccountLogin(acc, { mode: "clear_api_key_mode" });
            return;
          }
          if (action === "api_key") {
            const key = apiInput ? apiInput.value.trim() : "";
            await triggerAccountLogin(acc, { mode: "api_key", api_key: key });
          }
        });
      });
    }

    function renderEffortFooter(acc, selectedGroup) {
      const spec = activeSpec();
      const selEl = picker.dom.effortSelect;
      if (!acc || acc.adapter === "mock") {
        selEl.innerHTML = '<option value="">Auto</option>';
        selEl.disabled = true;
        return;
      }
      selEl.disabled = false;
      const availableEfforts =
        selectedGroup && Array.isArray(selectedGroup.efforts) && selectedGroup.efforts.length
          ? selectedGroup.efforts
          : ALL_EFFORTS;
      const curEffort = effortFromSpec(spec.model, spec.reasoning_effort);
      selEl.innerHTML = availableEfforts
        .map((val) => `<option value="${esc(val)}">${esc(EFFORT_LABELS[val] || val)}</option>`)
        .join("");
      if (availableEfforts.includes(curEffort)) {
        selEl.value = curEffort;
      } else if (availableEfforts.includes("high")) {
        selEl.value = "high";
      } else {
        selEl.value = availableEfforts[0] || "";
      }
    }

    function renderModelsList(acc) {
      const entry = modelsState.discovered[acc.id];
      const spec = activeSpec();
      if (!entry && picker.loadingAccountId === acc.id) {
        picker.dom.modelList.innerHTML = '<div class="ob-empty">Cargando modelos…</div>';
        renderEffortFooter(acc, null);
        return;
      }
      const grouped = entry && Array.isArray(entry.grouped_models) ? entry.grouped_models : [];
      const selectedGroup = matchSelectedGroup(acc, grouped, spec);
      renderEffortFooter(acc, selectedGroup);

      const query = picker.searchQuery.trim().toLowerCase();
      const tokens = query ? query.split(/\s+/).filter(Boolean) : [];
      const filtered = tokens.length
        ? grouped.filter((g) => {
            const hay = `${g.label || ""} ${g.key || ""} ${g.default_id || ""}`.toLowerCase();
            return tokens.every((t) => hay.includes(t));
          })
        : grouped;

      const sameAcc =
        spec.account_id
          ? spec.account_id === acc.id
          : (spec.adapter === acc.adapter && (spec.preset || "") === (acc.preset || ""));
      const currentRawModel = sameAcc ? String(spec.model || "").trim() : "";

      const rows = filtered.map((g) => {
        const isSel = Boolean(
          selectedGroup
            ? selectedGroup.key === g.key
            : (sameAcc && currentRawModel && (g.default_id === currentRawModel || g.key === currentRawModel))
        );
        const subHtml = g.sub ? `<span class="ob-model-sub">${esc(g.sub)}</span>` : "";
        return `
          <button
            class="ob-model-row ${isSel ? "selected" : ""}"
            data-group-key="${esc(g.key)}"
            type="button"
            role="radio"
            aria-checked="${isSel ? "true" : "false"}"
          >
            <span class="ob-radio" aria-hidden="true"></span>
            <span class="ob-model-text">
              <span class="ob-model-label">${esc(g.label || g.default_id)}</span>
              ${subHtml}
            </span>
          </button>`;
      });

      // Keep custom model selected visible if not in discovered list
      if (sameAcc && currentRawModel && !selectedGroup && !tokens.length) {
        rows.unshift(`
          <button class="ob-model-row selected" data-custom-id="${esc(currentRawModel)}" type="button" role="radio" aria-checked="true">
            <span class="ob-radio" aria-hidden="true"></span>
            <span class="ob-model-text">
              <span class="ob-model-label">${esc(currentRawModel)}</span>
              <span class="ob-model-sub">modelo actual</span>
            </span>
          </button>`);
      }

      // Allow selecting typed manual model ID cleanly if user typed something custom
      const trimmedRaw = picker.searchQuery.trim();
      if (trimmedRaw && acc.adapter !== "mock" && !filtered.some((g) => g.default_id === trimmedRaw || g.key === trimmedRaw)) {
        rows.push(`
          <button class="ob-model-row" data-custom-id="${esc(trimmedRaw)}" type="button" role="radio" aria-checked="false">
            <span class="ob-radio" aria-hidden="true"></span>
            <span class="ob-model-text">
              <span class="ob-model-label">Usar «${esc(trimmedRaw)}»</span>
              <span class="ob-model-sub">ID de modelo manual</span>
            </span>
          </button>`);
      }

      if (!rows.length) {
        picker.dom.modelList.innerHTML = `<div class="ob-empty">${
          query ? `Sin modelos para «${esc(picker.searchQuery)}».` : "No se encontraron modelos en esta cuenta."
        }</div>`;
        return;
      }

      picker.dom.modelList.innerHTML = rows.join("");
      picker.dom.modelList.querySelectorAll(".ob-model-row").forEach((btn) => {
        btn.addEventListener("click", () => {
          const gKey = btn.dataset.groupKey;
          const customId = btn.dataset.customId;
          const chosenEffort = String(picker.dom.effortSelect.value || "").trim();
          let resolvedModel = customId !== undefined ? customId : "";
          let resolvedEffort = chosenEffort;

          if (gKey !== undefined) {
            const g = grouped.find((item) => item.key === gKey);
            if (g) {
              if (g.variants && Object.keys(g.variants).length) {
                if (chosenEffort && g.variants[chosenEffort]) {
                  resolvedModel = g.variants[chosenEffort];
                  resolvedEffort = chosenEffort;
                } else {
                  resolvedModel = g.default_id;
                  resolvedEffort = effortFromSpec(g.default_id, "");
                }
              } else {
                resolvedModel = g.default_id;
              }
            }
          }

          if (opts.onApply) {
            opts.onApply({
              account_id: acc.id,
              adapter: acc.adapter,
              preset: acc.preset,
              model: resolvedModel,
              reasoning_effort: resolvedEffort,
              api_base: acc.api_base || "",
              api_key_env: acc.api_key_env || "",
            });
          }
        });
      });
    }

    function renderAddAccountView() {
      const catalog = modelsState.providersCatalog || [];
      const chosen = catalog.find((p) => p.provider === picker.addProvider) || catalog[0];
      if (chosen) picker.addProvider = chosen.provider;

      const tiles = catalog
        .map(
          (p) => `
          <button class="ob-prov-tile ${p.provider === picker.addProvider ? "active" : ""}" data-add-prov="${esc(p.provider)}" type="button">
            ${iconForProvider(p.icon || p.provider)}
            <span>${esc(p.label)}</span>
          </button>`
        )
        .join("");

      let extraFields = "";
      let note = "";
      if (chosen) {
        if (chosen.supports_multi_oauth) {
          note = `Se creará un perfil aislado oficial para ${chosen.label} y podrás iniciar sesión con otra cuenta sin afectar la principal.`;
          extraFields = `
            <label class="checkbox-inline">
              <input class="ob-add-launch" type="checkbox" checked />
              <span>Abrir inicio de sesión oficial al crear</span>
            </label>`;
        } else if (chosen.provider === "antigravity") {
          note =
            "Tu cuenta OAuth principal de `agy` queda intacta. Las cuentas adicionales de Antigravity usan el modo oficial `agy --settings` con su propia `GEMINI_API_KEY` (solo en memoria).";
          extraFields = `
            <label class="tier-field">
              <span>Variable de entorno (opcional)</span>
              <input class="field-input ob-add-env" type="text" placeholder="GEMINI_API_KEY_2" spellcheck="false" />
            </label>
            <label class="tier-field">
              <span>Gemini API Key (solo sesión, nunca se guarda en disco)</span>
              <input class="field-input ob-add-key" type="password" autocomplete="off" placeholder="AIza…" />
            </label>`;
        } else if (chosen.provider === "ollama") {
          note = "Conecta un servidor Ollama local o remoto en tu red.";
          extraFields = `
            <label class="tier-field">
              <span>URL de la API</span>
              <input class="field-input ob-add-base" type="text" value="http://127.0.0.1:11434/v1" spellcheck="false" />
            </label>`;
        } else if (chosen.login_kind === "api_key") {
          note = `Añade otra cuenta de ${chosen.label}. La API Key se mantiene solo en memoria para esta sesión.`;
          extraFields = `
            <label class="tier-field">
              <span>Variable de entorno (opcional)</span>
              <input class="field-input ob-add-env" type="text" placeholder="${esc((chosen.api_key_env || "API_KEY") + "_2")}" spellcheck="false" />
            </label>
            <label class="tier-field">
              <span>API Key (opcional, solo sesión)</span>
              <input class="field-input ob-add-key" type="password" autocomplete="off" placeholder="sk-…" />
            </label>
            <label class="tier-field">
              <span>URL base (opcional)</span>
              <input class="field-input ob-add-base" type="text" placeholder="${esc(chosen.api_base || "")}" spellcheck="false" />
            </label>`;
        }
      }

      picker.dom.addView.innerHTML = `
        <div class="ob-add-head">
          <span class="ob-add-title">Añadir cuenta</span>
          <button class="btn-ghost btn-compact ob-add-back" type="button">← Volver</button>
        </div>
        <div class="ob-provider-grid">${tiles}</div>
        <form class="ob-add-fields">
          <label class="tier-field">
            <span>Nombre de la cuenta</span>
            <input class="field-input ob-add-label" type="text" placeholder="Ej. Personal 2, Trabajo, Cuenta 2…" />
          </label>
          <label class="tier-field">
            <span>Correo o nota (opcional)</span>
            <input class="field-input ob-add-sub" type="text" placeholder="usuario@dominio.com" />
          </label>
          ${extraFields}
          ${note ? `<div class="ob-add-note">${esc(note)}</div>` : ""}
          <div class="form-error ob-add-err hidden"></div>
          <div class="ob-add-actions">
            <button class="btn-ghost btn-compact ob-add-cancel" type="button">Cancelar</button>
            <button class="btn-primary btn-compact ob-add-submit" type="submit">Crear cuenta</button>
          </div>
        </form>
      `;

      picker.dom.addView.querySelectorAll("[data-add-prov]").forEach((btn) => {
        btn.addEventListener("click", () => {
          picker.addProvider = btn.dataset.addProv;
          renderAddAccountView();
        });
      });

      const closeAdd = () => {
        picker.addMode = false;
        renderAll();
      };
      picker.dom.addView.querySelector(".ob-add-back")?.addEventListener("click", closeAdd);
      picker.dom.addView.querySelector(".ob-add-cancel")?.addEventListener("click", closeAdd);

      picker.dom.addView.querySelector(".ob-add-fields")?.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const form = ev.currentTarget;
        const errBox = form.querySelector(".ob-add-err");
        const submitBtn = form.querySelector(".ob-add-submit");
        errBox.classList.add("hidden");
        submitBtn.disabled = true;
        try {
          const payload = {
            provider: picker.addProvider,
            label: form.querySelector(".ob-add-label")?.value.trim() || "",
            subtitle: form.querySelector(".ob-add-sub")?.value.trim() || "",
            api_key_env: form.querySelector(".ob-add-env")?.value.trim() || "",
            api_key: form.querySelector(".ob-add-key")?.value.trim() || "",
            api_base: form.querySelector(".ob-add-base")?.value.trim() || "",
          };
          const launchAfter = Boolean(form.querySelector(".ob-add-launch")?.checked);
          const res = await fetch("/api/accounts", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          const data = await res.json();
          if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
          if (data.accounts_view) {
            modelsState.accounts = data.accounts_view.accounts || [];
            modelsState.providersCatalog = data.accounts_view.providers || [];
            updateTopbarAccountsBadge();
          }
          const created = data.account;
          picker.addMode = false;
          if (created && created.id) {
            picker.selectedAccountId = created.id;
          }
          syncAllPickers();
          toast(`Cuenta «${created ? created.title : payload.provider}» añadida`, "success");
          if (created && launchAfter && created.login_kind === "cli_oauth") {
            await triggerAccountLogin(created, { mode: "oauth", switch_account: false });
          } else {
            await loadAccountModels(true);
          }
        } catch (err) {
          errBox.textContent = err.message || String(err);
          errBox.classList.remove("hidden");
        } finally {
          submitBtn.disabled = false;
        }
      });
    }

    async function triggerAccountLogin(acc, payload) {
      try {
        const res = await fetch(`/api/accounts/${encodeURIComponent(acc.id)}/login`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
        picker.notices[acc.id] = data.message || "Acción completada.";
        if (data.accounts_view) {
          modelsState.accounts = data.accounts_view.accounts || [];
          modelsState.providersCatalog = data.accounts_view.providers || [];
          updateTopbarAccountsBadge();
          delete modelsState.discovered[acc.id];
          syncAllPickers();
          await loadAccountModels(true);
          toast(data.message || "Cuenta actualizada", "success");
          return;
        }
        renderAll();
        toast(data.launched ? `Abierto login de ${acc.provider_label}` : (data.message || "Revisa la terminal"), data.launched ? "info" : "warning");

        if (data.launched) {
          const wasAuthed = Boolean(acc.authenticated);
          stopAccountLoginPoll();
          modelsState.loginPollAccountId = acc.id;
          modelsState.loginPollRemaining = 40;
          modelsState.loginPollTimer = window.setInterval(async () => {
            modelsState.loginPollRemaining -= 1;
            if (modelsState.loginPollRemaining <= 0) {
              stopAccountLoginPoll();
              return;
            }
            try {
              await ensureAccounts(true);
              const fresh = modelsState.accounts.find((a) => a.id === acc.id);
              if (fresh && fresh.authenticated && !wasAuthed) {
                stopAccountLoginPoll();
                picker.notices[acc.id] = `✓ Sesión iniciada en ${fresh.title}.`;
                delete modelsState.discovered[acc.id];
                syncAllPickers();
                await loadAccountModels(true);
                toast(`Sesión iniciada en ${fresh.title}`, "success");
              } else {
                syncAllPickers();
              }
            } catch (_e) {}
          }, 3000);
        }
      } catch (err) {
        picker.notices[acc.id] = `Error: ${err.message || err}`;
        renderAll();
        toast(`Error al iniciar sesión: ${err.message || err}`, "error");
      }
    }

    async function deleteAccountFromPicker(accountId) {
      try {
        const res = await fetch(`/api/accounts/${encodeURIComponent(accountId)}/delete`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
        if (data.accounts_view) {
          modelsState.accounts = data.accounts_view.accounts || [];
          modelsState.providersCatalog = data.accounts_view.providers || [];
          updateTopbarAccountsBadge();
        }
        delete modelsState.discovered[accountId];
        picker.selectedAccountId = (modelsState.accounts[0] && modelsState.accounts[0].id) || "";
        syncAllPickers();
        toast("Cuenta eliminada", "info");
      } catch (err) {
        toast(`No se pudo eliminar: ${err.message || err}`, "error");
      }
    }

    async function refreshAccountsAndModels(accountId) {
      try {
        await ensureAccounts(true);
        if (accountId) delete modelsState.discovered[accountId];
        syncAllPickers();
        await loadAccountModels(true);
      } catch (err) {
        toast(`No se pudo actualizar: ${err.message || err}`, "error");
      }
    }

    async function loadAccountModels(forceRefresh = false) {
      const acc = currentAccount();
      if (!acc) return;
      if (!forceRefresh && modelsState.discovered[acc.id]) {
        renderModelsList(acc);
        return;
      }
      picker.loadingAccountId = acc.id;
      renderModelsList(acc);
      try {
        await discoverForAccount(acc, forceRefresh);
      } catch (_e) {
      } finally {
        if (picker.loadingAccountId === acc.id) picker.loadingAccountId = "";
        const fresh = currentAccount();
        if (fresh && fresh.id === acc.id) renderModelsList(fresh);
        renderMemberTriggerPill();
      }
    }

    function renderAll() {
      const accs = modelsState.accounts || [];
      if (!picker.selectedAccountId || !accs.some((a) => a.id === picker.selectedAccountId)) {
        const matched = findAccountBySpec(activeSpec());
        picker.selectedAccountId = matched ? matched.id : (accs[0] ? accs[0].id : "");
      }
      renderRail();

      if (picker.addMode) {
        picker.dom.main.dataset.accent = "neutral";
        picker.dom.browseView.classList.add("hidden");
        picker.dom.addView.classList.remove("hidden");
        renderAddAccountView();
        return;
      }

      picker.dom.addView.classList.add("hidden");
      picker.dom.browseView.classList.remove("hidden");

      const acc = currentAccount();
      if (!acc) {
        picker.dom.title.textContent = "Sin cuentas";
        picker.dom.subtitle.textContent = "";
        picker.dom.modelList.innerHTML = '<div class="ob-empty">Cargando cuentas…</div>';
        return;
      }

      picker.dom.main.dataset.accent = acc.accent || "neutral";
      picker.dom.title.textContent = acc.title;
      picker.dom.subtitle.textContent = acc.subtitle || acc.status_label || "";
      renderAuthDrawer(acc);
      renderModelsList(acc);
    }

    // Wire static controls inside skeleton
    on(picker.dom.railAdd, "click", () => {
      const acc = currentAccount();
      if (acc && acc.provider !== "mock") picker.addProvider = acc.provider;
      picker.addMode = !picker.addMode;
      renderAll();
    });

    on(picker.dom.refreshBtn, "click", () => {
      const acc = currentAccount();
      if (acc) refreshAccountsAndModels(acc.id);
    });

    on(picker.dom.authToggleBtn, "click", () => {
      const acc = currentAccount();
      if (!acc) return;
      picker.authExpandedFor[acc.id] = !picker.authExpandedFor[acc.id];
      renderAuthDrawer(acc);
    });

    on(picker.dom.searchInput, "input", () => {
      picker.searchQuery = picker.dom.searchInput.value || "";
      const acc = currentAccount();
      if (acc) renderModelsList(acc);
    });

    on(picker.dom.effortSelect, "change", () => {
      const acc = currentAccount();
      if (!acc || acc.adapter === "mock") return;
      const newEffort = String(picker.dom.effortSelect.value || "").trim();
      const spec = activeSpec();
      const entry = modelsState.discovered[acc.id];
      const grouped = entry && Array.isArray(entry.grouped_models) ? entry.grouped_models : [];
      const selectedGroup = matchSelectedGroup(acc, grouped, spec);
      let modelToSend = String(spec.model || "").trim();
      if (selectedGroup && selectedGroup.variants && Object.keys(selectedGroup.variants).length) {
        modelToSend = selectedGroup.variants[newEffort] || selectedGroup.default_id;
      } else if (!selectedGroup) {
        // Effort changed on a different account than currently active -> pick its first model or wait
        const sameAcc =
          spec.account_id
            ? spec.account_id === acc.id
            : (spec.adapter === acc.adapter && (spec.preset || "") === (acc.preset || ""));
        if (!sameAcc) return;
      }
      if (opts.onApply) {
        opts.onApply({
          account_id: acc.id,
          adapter: acc.adapter,
          preset: acc.preset,
          model: modelToSend,
          reasoning_effort: newEffort,
          api_base: acc.api_base || "",
          api_key_env: acc.api_key_env || "",
        });
      }
    });

    return {
      syncToSpec(forceDiscover = false) {
        picker.addMode = false;
        const matched = findAccountBySpec(activeSpec());
        if (matched) picker.selectedAccountId = matched.id;
        picker.searchQuery = "";
        picker.dom.searchInput.value = "";
        renderAll();
        loadAccountModels(forceDiscover);
      },
      render() {
        renderAll();
      },
      showError(message, onRetry) {
        picker.addMode = false;
        picker.dom.addView.classList.add("hidden");
        picker.dom.browseView.classList.remove("hidden");
        picker.dom.main.dataset.accent = "neutral";
        picker.dom.title.textContent = "No se pudieron cargar las cuentas";
        picker.dom.subtitle.textContent = "Comprueba que el servidor esté actualizado";
        picker.dom.authSlot.innerHTML = "";
        picker.dom.modelList.innerHTML = `
          <div class="ob-empty" style="display:flex;flex-direction:column;align-items:center;gap:10px;text-align:center;">
            <span>${esc(message || "Error al conectar con el servidor.")}</span>
            <button class="btn-ghost btn-compact ob-retry-btn" type="button">↻ Reintentar</button>
          </div>`;
        picker.dom.modelList.querySelector(".ob-retry-btn")?.addEventListener("click", () => {
          picker.dom.title.textContent = "Cargando…";
          picker.dom.modelList.innerHTML = '<div class="ob-empty">Cargando cuentas…</div>';
          if (onRetry) onRetry();
        });
      },
    };
  }

  // Apply model/account/effort changes cleanly (always saved globally across projects)
  async function applyModelSelection(targetId, selection) {
    const isReviewer = targetId === "reviewer";
    const isWt = targetId === "worker_template";
    const isTask = targetId.startsWith("task:");
    const scope = isTask ? "memory" : "global";

    const payload = {
      account_id: selection.account_id || "",
      adapter: selection.adapter,
      preset: selection.preset || "",
      model: selection.model || "",
      reasoning_effort: selection.reasoning_effort || "",
      ...(selection.api_base ? { api_base: selection.api_base } : {}),
      ...(selection.api_key_env ? { api_key_env: selection.api_key_env } : {}),
      ...(isReviewer ? { mode: "custom", review_mode: els.memberRevPolicySelect.value || "auto" } : {}),
      ...(isWt ? { same_as_lead: false } : {}),
      save_scope: scope,
    };

    try {
      const res = await fetch(`/api/agents/${encodeURIComponent(targetId)}/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      modelsState.configView = data.config || null;
      modelsState.loadedChannel = "";
      if (data.state) applyState(data.state);
      renderMemberTriggerPill();
      syncAllPickers();
      const targetName = targetId === "worker_template" ? "Plantilla workers" : `@${targetId}`;
      const prettyModel = cleanModelDisplayName(selection.model);
      const eff = selection.reasoning_effort ? ` (${EFFORT_LABELS[selection.reasoning_effort] || selection.reasoning_effort})` : "";
      toast(`${targetName} → ${prettyModel}${eff}`, "success");
    } catch (err) {
      toast(`No se pudo aplicar: ${err.message || err}`, "error");
    }
  }

  // Popover state & single unified OpenBot picker instance
  const popoverState = {
    open: false,
    anchorEl: null,
    targetId: "lead",
    showTargetTabs: false,
  };

  const popoverPicker = createOpenBotPicker(els.openbotPopoverMount, {
    getTargetSpec: () => getSpecForTarget(popoverState.targetId),
    onApply: (sel) => applyModelSelection(popoverState.targetId, sel),
  });

  function syncAllPickers() {
    if (popoverState.open) popoverPicker.render();
    renderMemberTriggerPill();
  }

  function positionPopover(anchorEl) {
    if (!anchorEl || !els.modelAccountPopover) return;
    const rect = anchorEl.getBoundingClientRect();
    const popW = Math.min(392, window.innerWidth - 24);
    let left = rect.left;
    if (left + popW > window.innerWidth - 12) {
      left = Math.max(12, rect.right - popW);
    }
    const top = Math.min(rect.bottom + 8, Math.max(12, window.innerHeight - 480));
    els.modelAccountPopover.style.left = `${Math.round(left)}px`;
    els.modelAccountPopover.style.top = `${Math.round(Math.max(12, top))}px`;
  }

  function syncPopoverTargetTabs() {
    els.popoverTargetBar.classList.toggle("hidden", !popoverState.showTargetTabs);
    els.popoverTargetBar.querySelectorAll(".ob-target-tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.target === popoverState.targetId);
    });
  }

  async function openModelPopover(anchorEl, targetId, showTargetTabs = false) {
    // Toggle off if clicking the same open anchor
    if (popoverState.open && popoverState.anchorEl === anchorEl) {
      closeModelPopover();
      return;
    }
    popoverState.open = true;
    popoverState.anchorEl = anchorEl;
    popoverState.targetId = targetId;
    popoverState.showTargetTabs = showTargetTabs;

    els.accountsBtn.setAttribute("aria-expanded", anchorEl === els.accountsBtn ? "true" : "false");
    els.memberModelPickerBtn.setAttribute("aria-expanded", anchorEl === els.memberModelPickerBtn ? "true" : "false");

    syncPopoverTargetTabs();
    els.modelAccountPopover.classList.remove("hidden");
    positionPopover(anchorEl);

    if (modelsState.accounts.length && modelsState.configView) {
      popoverPicker.syncToSpec(false);
    }

    const loadPopover = async (force = false) => {
      try {
        await Promise.all([ensureModelsConfig(force), ensureAccounts(force)]);
        popoverPicker.syncToSpec(false);
      } catch (err) {
        const msg = err && err.message ? err.message : String(err);
        popoverPicker.showError(msg, () => loadPopover(true));
        toast(msg, "error");
      }
    };
    await loadPopover(false);
  }

  function closeModelPopover() {
    if (!popoverState.open) return;
    popoverState.open = false;
    popoverState.anchorEl = null;
    els.modelAccountPopover.classList.add("hidden");
    els.accountsBtn.setAttribute("aria-expanded", "false");
    els.memberModelPickerBtn.setAttribute("aria-expanded", "false");
  }

  function activeConfigTargetId() {
    if (state.activeChannel === "worker_template") return "worker_template";
    if (state.activeChannel.startsWith("agent:")) return state.activeChannel.slice("agent:".length);
    return "";
  }

  function renderMemberTriggerPill() {
    const targetId = activeConfigTargetId();
    if (!targetId) return;

    const cfg = modelsState.configView;
    const isTemplate = targetId === "worker_template";
    const isReviewer = targetId === "reviewer";
    const ag = !isTemplate ? state.agents[targetId] : null;
    if (!isTemplate && !ag) return;
    const isTask = Boolean(ag && isTaskAgent(ag));

    const spec = getSpecForTarget(targetId);
    const acc = findAccountBySpec(spec);

    // Identical OpenBot model pill across Líder, Revisor, Plantilla workers & task:*
    els.memberModelPickerBtn.classList.remove("hidden");
    els.memberRevPolicySelect.classList.toggle("hidden", !isReviewer);

    if (isReviewer && cfg) {
      els.memberRevPolicySelect.value = (cfg.policies && cfg.policies.review_mode) || "auto";
    }

    const fallbackPreset = isTemplate ? (state.workerTemplate?.preset || state.workerTemplate?.adapter) : (ag.preset || ag.adapter);
    const fallbackModel = isTemplate ? (state.workerTemplate?.model || "") : (ag.model || "");
    const fallbackEff = isTemplate ? (state.workerTemplate?.reasoning_effort || "") : (ag.reasoning_effort || "");

    const iconKey = (acc && (acc.icon || acc.provider)) || spec.preset || fallbackPreset;
    els.memberTriggerIcon.innerHTML = iconForProvider(iconKey);
    els.memberTriggerModel.textContent = cleanModelDisplayName(spec.model || fallbackModel);

    const eff = effortFromSpec(spec.model || fallbackModel, spec.reasoning_effort || fallbackEff);
    if (eff) {
      els.memberTriggerEffort.textContent = EFFORT_LABELS[eff] || eff;
      els.memberTriggerEffort.classList.remove("hidden");
    } else {
      els.memberTriggerEffort.classList.add("hidden");
    }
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
      [cfg] = await Promise.all([ensureModelsConfig(force), ensureAccounts(false)]);
    } catch (err) {
      const msg = err && err.message ? err.message : String(err);
      toast(`No se pudo cargar configuración de modelos: ${msg}`, "error");
      return;
    }

    const targetId = activeConfigTargetId();
    if (channel === "worker_template") {
      els.wtError.classList.add("hidden");
      const pol = cfg.policies || {};
      els.wtMaxParallel.value = String(pol.max_parallel ?? 6);
      els.wtEscalateAfter.value = String(pol.escalate_after ?? 3);
      els.wtScoutEnabled.checked = pol.scout_enabled !== false;
    }

    renderMemberTriggerPill();
    if (targetId) {
      const acc = findAccountBySpec(getSpecForTarget(targetId));
      if (acc) {
        discoverForAccount(acc, false)
          .then(() => renderMemberTriggerPill())
          .catch(() => {});
      }
    }
  }

  async function applyReviewerInlinePolicy() {
    if (state.activeChannel !== "agent:reviewer") return;
    const review_mode = els.memberRevPolicySelect.value;
    try {
      const res = await fetch("/api/agents/reviewer/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ review_mode, save_scope: "global" }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      modelsState.configView = data.config || null;
      if (data.state) applyState(data.state);
      renderMemberTriggerPill();
      toast("Política de @reviewer actualizada", "success");
    } catch (err) {
      toast(`No se pudo actualizar @reviewer: ${err.message || err}`, "error");
    }
  }

  async function submitWorkerTemplatePolicies(ev) {
    ev.preventDefault();
    els.wtError.classList.add("hidden");
    els.wtSaveBtn.disabled = true;
    try {
      const payload = {
        max_parallel: Number(els.wtMaxParallel.value) || 6,
        escalate_after: Number(els.wtEscalateAfter.value) || 0,
        scout_enabled: Boolean(els.wtScoutEnabled.checked),
        save_scope: "global",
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
          : "Políticas de workers aplicadas en esta sesión",
        "success"
      );
    } catch (err) {
      els.wtError.textContent = err.message || String(err);
      els.wtError.classList.remove("hidden");
    } finally {
      els.wtSaveBtn.disabled = false;
    }
  }

  // Event wiring for OpenBot Model & Account Picker
  on(els.workerTemplateBtn, "click", () => selectChannel("worker_template"));

  on(els.memberModelPickerBtn, "click", () => {
    const targetId = activeConfigTargetId();
    if (!targetId) return;
    openModelPopover(els.memberModelPickerBtn, targetId, false);
  });

  on(els.accountsBtn, "click", () => {
    const defaultTarget =
      state.activeChannel === "worker_template"
        ? "worker_template"
        : state.activeChannel === "agent:reviewer"
          ? "reviewer"
          : "lead";
    openModelPopover(els.accountsBtn, defaultTarget, true);
  });

  els.popoverTargetBar.querySelectorAll(".ob-target-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      popoverState.targetId = btn.dataset.target;
      syncPopoverTargetTabs();
      popoverPicker.syncToSpec(false);
    });
  });

  on(els.memberRevPolicySelect, "change", applyReviewerInlinePolicy);
  on(els.workerTemplateForm, "submit", submitWorkerTemplatePolicies);

  on(document, "mousedown", (ev) => {
    if (!popoverState.open) return;
    const target = ev.target;
    if (
      els.modelAccountPopover.contains(target) ||
      els.accountsBtn.contains(target) ||
      els.memberModelPickerBtn.contains(target)
    ) {
      return;
    }
    closeModelPopover();
  });

  on(window, "resize", () => {
    if (popoverState.open && popoverState.anchorEl) positionPopover(popoverState.anchorEl);
  });

  on(document, "keydown", (ev) => {
    if (ev.key !== "Escape") return;
    hideMentionPopover();
    closeLightbox();
    closeDrawers();
    closeDiffModal();
    closeModelPopover();
    els.projectModal.classList.add("hidden");
  });

  initMultimodalComposer();

  fetchState()
    .catch((err) => { console.error(err); toast("No se pudo cargar el estado inicial", "error"); })
    .finally(() => {
      connectSSE();
      ensureAccounts(false).catch(() => {});
    });
})();
