(() => {
  "use strict";

  const {
    esc,
    formatTime,
    formatUnread,
    statusLabel,
    phaseLabel,
    isActiveStatus,
    formatDuration,
    formatEta,
    formatFileStats,
    computeLiveTiming,
    roleSlug,
    agentInitials,
    isTaskAgent,
    splitTaskLabel,
    renderMarkdown,
    renderInline,
    renderDiffLines,
    messageKind,
    taskChipClass,
    planProgress,
    EFFORT_LABELS,
    pickerRequiresDiscovery,
    pickerEffortLabel,
    pickerAvailableEfforts,
    pickerGroupForModel,
    pickerEffortForSpec,
    pickerResolveSelection,
    CHEVRON_UD_SVG,
    CHEVRON_RIGHT_SVG,
    REFRESH_SVG,
    PLUS_SVG,
    ARROW_LEFT_SVG,
    iconForProvider,
    effortFromSpec,
    executionRecoveryView,
    displayNameFor: helperDisplayNameFor,
    DEFAULT_TEAM_NAMES: helperDefaultTeamNames,
  } = window.AgentTeamUI;

  const DEFAULT_TEAM_NAMES =
    helperDefaultTeamNames && typeof helperDefaultTeamNames === "object"
      ? helperDefaultTeamNames
      : { team: "equipo", lead: "Líder", escalator: "Escalador" };
  const displayNameFor =
    typeof helperDisplayNameFor === "function"
      ? helperDisplayNameFor
      : (agentId, names) => {
          const key = String(agentId || "").trim();
          const source = names && typeof names === "object" ? names : DEFAULT_TEAM_NAMES;
          if (key === "lead") return String(source.lead || DEFAULT_TEAM_NAMES.lead);
          if (key === "escalator") return String(source.escalator || DEFAULT_TEAM_NAMES.escalator);
          return null;
        };

  const NEAR_BOTTOM_PX = 80;
  const COMPOSER_MAX_HEIGHT = 180;
  const AUTO_RELOAD_DELAY_MS = 1500;
  const AUTO_RELOAD_TOAST_MS = 4500;
  const MAX_ATTACHMENTS = 10;
  const MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024;
  const DEFAULT_VOICE_LANG = "es-ES";
  const AGENT_ACTIVITY_REMOVE_MS = 1200;
  const AGENT_ACTIVITY_TEXT = {
    thinking: (name) => `${name} está pensando…`,
    working: (name) => `${name} está trabajando…`,
    done: (name) => `${name} terminó`,
    error: (name) => `${name} tuvo un error`,
  };

  const state = {
    repoName: "",
    repoRoot: "",
    gitStatus: { branch: "", dirty: false, changed_count: 0 },
    runInProgress: false,
    configRequired: false,
    cancellable: false,
    runs: [],
    activeRunId: "",
    runningRunId: "",
    pendingResume: false,
    activeRun: null,
    runProgress: null,
    runStripExpanded: false,
    agents: {},
    workerTemplate: null,
    teamNames: { ...DEFAULT_TEAM_NAMES },
    teamNamesLoaded: false,
    teamMessages: [],
    activeChannel: "team", // "team" | "worker_template" | "agent:<id>"
    contextTarget: null, // { type: "team" } | { type: "agent", agentId }
    contextMenuAnchor: null,
    renameTarget: null,
    renameOpener: null,
    unreadByChannel: { team: 0 },
    liveStreams: {}, // `${channel}::${agentId}` -> { text }
    liveReasoningByAgent: {}, // agentId -> string
    expandedActivityByAgent: {}, // agentId -> bool
    clockTimer: null,
    diffTarget: null, // { type: "agent", agentId }
    rawDiff: "",
    forceScroll: false,
    suppressScrollButtonUntil: 0,
    eventSource: null,
    connection: "starting",
    connectionEpoch: 0,
    stateReadSeq: 0,
    stateAppliedSeq: 0,
    liveRevision: 0,
    connectionTimer: null,
    uncertainSend: null,
    autoReloadTimer: null,
    autoReloadNoticeEl: null,
    pendingAttachments: [], // { localId, status, fileName, size, kind, previewUrl, meta, error }
    pendingQueue: [], // queued chat tasks from /api/state + queue_update SSE
    queueExpanded: false,
    queueMessageStatuses: new Map(),
    sending: false,
    executionChannels: {},
    pendingCancels: new Set(),
    executionVersion: -1,
    usageAccounts: [],
  };

  let hoveredUsageAccountId = null;
  let usageHoverHideTimer = null;

  const els = {
    workbench: document.querySelector(".workbench"),
    sidebar: document.getElementById("sidebar"),
    drawerBackdrop: document.getElementById("drawerBackdrop"),
    toggleSidebarBtn: document.getElementById("toggleSidebarBtn"),
    repoName: document.getElementById("repoName"),
    projectPicker: document.getElementById("projectPicker"),
    projectPickerList: document.getElementById("projectPickerList"),
    projectPickerError: document.getElementById("projectPickerError"),
    closeProjectPicker: document.getElementById("closeProjectPicker"),
    openLocalProjectForm: document.getElementById("openLocalProjectForm"),
    openLocalProjectBtn: document.getElementById("openLocalProjectBtn"),
    localProjectPath: document.getElementById("localProjectPath"),
    openProjectFromGithubBtn: document.getElementById("openProjectFromGithubBtn"),
    usageRingsBar: document.getElementById("usageRingsBar"),
    settingsBtn: document.getElementById("settingsBtn"),
    usageHoverPopover: document.getElementById("usageHoverPopover"),
    teamChannelBtn: document.getElementById("teamChannelBtn"),
    teamChannelName: document.getElementById("teamChannelName"),
    teamUnread: document.getElementById("teamUnread"),
    baseAgentsList: document.getElementById("baseAgentsList"),
    taskGroup: document.getElementById("taskGroup"),
    taskAgentsCount: document.getElementById("taskAgentsCount"),
    workerTemplateBtn: document.getElementById("workerTemplateBtn"),
    workerTemplateSub: document.getElementById("workerTemplateSub"),
    agentContextMenu: document.getElementById("agentContextMenu"),
    renameOverlay: document.getElementById("renameOverlay"),
    renameForm: document.getElementById("renameForm"),
    renameInput: document.getElementById("renameInput"),
    renameCancel: document.getElementById("renameCancel"),
    taskAgentsList: document.getElementById("taskAgentsList"),
    chatTitle: document.getElementById("chatTitle"),
    resumeRunBtn: document.getElementById("resumeRunBtn"),
    executionRecovery: document.getElementById("executionRecovery"),
    executionRecoveryText: document.getElementById("executionRecoveryText"),
    acknowledgeSendBtn: document.getElementById("acknowledgeSendBtn"),
    agentDiffBtn: document.getElementById("agentDiffBtn"),
    memberConfigBar: document.getElementById("memberConfigBar"),
    memberModelPickerBtn: document.getElementById("memberModelPickerBtn"),
    memberTriggerIcon: document.getElementById("memberTriggerIcon"),
    memberTriggerModel: document.getElementById("memberTriggerModel"),
    memberTriggerEffort: document.getElementById("memberTriggerEffort"),
    memberRevPolicySelect: document.getElementById("memberRevPolicySelect"),
    runProgressStrip: document.getElementById("runProgressStrip"),
    runProgressToggle: document.getElementById("runProgressToggle"),
    runStripDot: document.getElementById("runStripDot"),
    runStripText: document.getElementById("runStripText"),
    runStripTime: document.getElementById("runStripTime"),
    runStripFill: document.getElementById("runStripFill"),
    runStripTasks: document.getElementById("runStripTasks"),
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
    agentActivity: document.getElementById("agent-activity"),
    mentionPopover: document.getElementById("mentionPopover"),
    composerForm: document.getElementById("composerForm"),
    teamConfigNotice: document.getElementById("teamConfigNotice"),
    configureTeamBtn: document.getElementById("configureTeamBtn"),
    composerInput: document.getElementById("composerInput"),
    composerAttachments: document.getElementById("composerAttachments"),
    queueTray: document.getElementById("queueTray"),
    queueSendBtn: document.getElementById("queueSendBtn"),
    dropOverlay: document.getElementById("dropOverlay"),
    composerAddBtn: document.getElementById("composerAddBtn"),
    composerAddMenu: document.getElementById("composerAddMenu"),
    menuAttachLocalBtn: document.getElementById("menuAttachLocalBtn"),
    attachmentInput: document.getElementById("attachmentInput"),
    voiceBtn: document.getElementById("voiceBtn"),
    voiceStatus: document.getElementById("voiceStatus"),
    sendBtn: document.getElementById("sendBtn"),
    imageLightbox: document.getElementById("imageLightbox"),
    lightboxImg: document.getElementById("lightboxImg"),
    lightboxCaption: document.getElementById("lightboxCaption"),
    lightboxDownload: document.getElementById("lightboxDownload"),
    lightboxClose: document.getElementById("lightboxClose"),
    githubRepoModal: document.getElementById("githubRepoModal"),
    githubRepoForm: document.getElementById("githubRepoForm"),
    githubRepoInput: document.getElementById("githubRepoInput"),
    githubRepoError: document.getElementById("githubRepoError"),
    githubRepoSubmitBtn: document.getElementById("githubRepoSubmitBtn"),
    closeGithubRepoModalBtn: document.getElementById("closeGithubRepoModalBtn"),
    cancelGithubRepoModalBtn: document.getElementById("cancelGithubRepoModalBtn"),
    modelAccountPopover: document.getElementById("modelAccountPopover"),
    popoverTargetBar: document.getElementById("popoverTargetBar"),
    leadTargetTab: document.getElementById("leadTargetTab"),
    openbotPopoverMount: document.getElementById("openbotPopoverMount"),
    diffModal: document.getElementById("diffModal"),
    diffModalTitle: document.getElementById("diffModalTitle"),
    diffModalSub: document.getElementById("diffModalSub"),
    diffViewer: document.getElementById("diffViewer"),
    copyDiffBtn: document.getElementById("copyDiffBtn"),
    refreshDiffBtn: document.getElementById("refreshDiffBtn"),
    closeDiffModalBtn: document.getElementById("closeDiffModalBtn"),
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
  const renderUsageRingsHtml =
    typeof uiHelpers.renderUsageRingsHtml === "function"
      ? uiHelpers.renderUsageRingsHtml
      : () => "";
  const renderUsagePopoverHtml =
    typeof uiHelpers.renderUsagePopoverHtml === "function"
      ? uiHelpers.renderUsagePopoverHtml
      : () => "";

  const mention = { open: false, items: [], index: 0, range: null, query: "" };

  function on(el, type, handler, opts) {
    if (el) el.addEventListener(type, handler, opts);
  }

  // ---------------------------------------------------------------- Toasts
  function toast(message, tone = "info", opts = {}) {
    if (!els.toastContainer) return null;
    const options = opts && typeof opts === "object" ? opts : {};
    const node = document.createElement("div");
    node.className = `toast toast-${tone}`;
    const text = document.createElement("span");
    text.className = "toast-text";
    text.textContent = String(message ?? "");
    node.appendChild(text);

    if (options.actionLabel && typeof options.onAction === "function") {
      const action = document.createElement("button");
      action.type = "button";
      action.className = "btn-ghost btn-compact toast-action";
      action.textContent = String(options.actionLabel);
      action.addEventListener("click", () => {
        node.remove();
        options.onAction();
      });
      node.appendChild(action);
    }

    els.toastContainer.appendChild(node);
    const duration = Number(options.duration);
    const ttl = Number.isFinite(duration) ? duration : 3800;
    if (ttl > 0) window.setTimeout(() => node.remove(), ttl);
    return node;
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

  // ---------------------------------------------------------------- Team names
  function unwrapTeamNames(source) {
    const payload = source && typeof source === "object" ? source : {};
    if (payload.team_names && typeof payload.team_names === "object") return payload.team_names;
    if (payload.names && typeof payload.names === "object") return payload.names;
    if (payload.state && typeof payload.state === "object") {
      if (payload.state.team_names && typeof payload.state.team_names === "object") {
        return payload.state.team_names;
      }
      if (payload.state.names && typeof payload.state.names === "object") {
        return payload.state.names;
      }
    }
    return payload;
  }

  function normalizeTeamNames(source) {
    const payload = unwrapTeamNames(source);
    const current = state.teamNames || DEFAULT_TEAM_NAMES;
    const pick = (raw, fallback) => {
      if (typeof raw !== "string") return fallback;
      const value = raw.trim().slice(0, 40);
      return value || fallback;
    };
    return {
      team: pick(payload.team ?? payload.team_name, current.team || DEFAULT_TEAM_NAMES.team),
      lead: pick(payload.lead ?? payload.lead_name, current.lead || DEFAULT_TEAM_NAMES.lead),
      escalator: pick(
        payload.escalator ?? payload.escalator_name,
        current.escalator || DEFAULT_TEAM_NAMES.escalator
      ),
    };
  }

  function syncTeamNamesControls() {
    const names = state.teamNames || DEFAULT_TEAM_NAMES;
    if (els.teamChannelName) els.teamChannelName.textContent = names.team;
    if (els.leadTargetTab) els.leadTargetTab.textContent = names.lead;
  }

  function applyTeamNames(source) {
    state.teamNames = normalizeTeamNames(source);
    state.teamNamesLoaded = true;
    syncTeamNamesControls();
    renderSidebar();
    renderMessages();
  }

  async function loadTeamNames() {
    try {
      const res = await fetch("/api/team/names");
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      applyTeamNames(data);
    } catch (_err) {
      if (!state.teamNamesLoaded) applyTeamNames(DEFAULT_TEAM_NAMES);
    }
  }

  // ---------------------------------------------------------------- Context menu & rename
  const CONTEXT_MENU_MARGIN = 8;
  let renameErrorEl = null;

  function ensureRenameError() {
    if (renameErrorEl && document.body.contains(renameErrorEl)) return renameErrorEl;
    if (!els.renameForm) return null;
    renameErrorEl = document.createElement("p");
    renameErrorEl.id = "renameError";
    renameErrorEl.className = "rename-error form-error hidden";
    renameErrorEl.setAttribute("role", "alert");
    els.renameForm.insertBefore(renameErrorEl, els.renameForm.firstChild);
    return renameErrorEl;
  }

  function currentNameForTarget(target) {
    if (!target) return "";
    if (target.type === "team") {
      return String((state.teamNames && state.teamNames.team) || DEFAULT_TEAM_NAMES.team);
    }
    const agent = state.agents[target.agentId];
    if (agent) return cleanAgentTitle(agent);
    return String(target.agentId || "");
  }

  function focusIfConnected(el) {
    if (el && document.contains(el) && typeof el.focus === "function") {
      el.focus();
      return true;
    }
    return false;
  }

  function openAgentContextMenu(target, x, y, anchorEl) {
    if (!els.agentContextMenu || !target) return;
    closeAgentContextMenu(false);
    state.contextTarget = target;
    state.contextMenuAnchor = anchorEl || null;
    const menu = els.agentContextMenu;
    menu.hidden = false;
    menu.style.left = "0px";
    menu.style.top = "0px";
    const rect = menu.getBoundingClientRect();
    const margin = CONTEXT_MENU_MARGIN;
    const maxLeft = Math.max(margin, window.innerWidth - rect.width - margin);
    const maxTop = Math.max(margin, window.innerHeight - rect.height - margin);
    menu.style.left = `${Math.min(Math.max(margin, x), maxLeft)}px`;
    menu.style.top = `${Math.min(Math.max(margin, y), maxTop)}px`;
    const firstItem = menu.querySelector(".context-menu-item");
    if (firstItem) firstItem.focus();
  }

  function closeAgentContextMenu(restoreFocus) {
    const wasOpen = Boolean(els.agentContextMenu && !els.agentContextMenu.hidden);
    if (els.agentContextMenu) els.agentContextMenu.hidden = true;
    state.contextTarget = null;
    const anchor = state.contextMenuAnchor;
    state.contextMenuAnchor = null;
    if (restoreFocus && wasOpen) focusIfConnected(anchor);
  }

  function openRenameDialog(target, openerEl) {
    if (!els.renameOverlay || !els.renameInput || !target) return;
    state.renameTarget = target;
    state.renameOpener = openerEl || null;
    const errorEl = ensureRenameError();
    if (errorEl) {
      errorEl.textContent = "";
      errorEl.classList.add("hidden");
    }
    els.renameInput.value = currentNameForTarget(target);
    els.renameInput.removeAttribute("aria-invalid");
    els.renameOverlay.hidden = false;
    window.requestAnimationFrame(() => {
      els.renameInput.focus();
      els.renameInput.select();
    });
  }

  function closeRenameDialog(restoreFocus) {
    const wasOpen = Boolean(els.renameOverlay && !els.renameOverlay.hidden);
    if (els.renameOverlay) els.renameOverlay.hidden = true;
    state.renameTarget = null;
    const opener = state.renameOpener;
    state.renameOpener = null;
    if (restoreFocus && wasOpen && !focusIfConnected(opener)) {
      focusIfConnected(els.teamChannelBtn);
    }
  }

  async function submitRename(ev) {
    ev.preventDefault();
    if (!els.renameInput) return;
    const target = state.renameTarget;
    if (!target) return;
    const value = String(els.renameInput.value || "").trim().slice(0, 40);
    const errorEl = ensureRenameError();
    if (errorEl) {
      errorEl.textContent = "";
      errorEl.classList.add("hidden");
    }
    els.renameInput.removeAttribute("aria-invalid");
    if (!value) {
      if (errorEl) {
        errorEl.textContent = "El nombre no puede estar vacío.";
        errorEl.classList.remove("hidden");
      }
      els.renameInput.setAttribute("aria-invalid", "true");
      els.renameInput.focus();
      return;
    }

    const payload = { save_scope: "project" };
    if (target.type === "team") payload.team = value;
    else if (target.agentId === "lead") payload.lead = value;
    else if (target.agentId === "escalator") payload.escalator = value;
    else payload.agents = { [target.agentId]: value };

    const submitBtn = els.renameForm ? els.renameForm.querySelector('button[type="submit"]') : null;
    if (submitBtn) submitBtn.disabled = true;
    try {
      const res = await fetch("/api/team/names", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      applyTeamNames(data);
      closeRenameDialog(true);
    } catch (err) {
      const message = err && err.message ? err.message : String(err);
      if (errorEl) {
        errorEl.textContent = message;
        errorEl.classList.remove("hidden");
      }
      els.renameInput.setAttribute("aria-invalid", "true");
      toast(message, "error");
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  }

  function handleContextMenuAction(ev) {
    const item = ev.target.closest('[data-action="rename"]');
    if (!item) return;
    const target = state.contextTarget;
    const anchor = state.contextMenuAnchor;
    closeAgentContextMenu(false);
    if (!target) return;
    openRenameDialog(target, anchor);
  }

  // ---------------------------------------------------------------- Drawer
  function syncSidebarAvailability() {
    if (!els.sidebar || !els.toggleSidebarBtn) return;
    const expanded = window.innerWidth <= 760
      ? els.sidebar.classList.contains("drawer-open")
      : !els.workbench.classList.contains("sidebar-collapsed");
    if (!expanded && els.sidebar.contains(document.activeElement)) els.toggleSidebarBtn.focus();
    els.sidebar.inert = !expanded;
    els.toggleSidebarBtn.setAttribute("aria-expanded", String(expanded));
  }

  function closeDrawers() {
    if (els.sidebar) els.sidebar.classList.remove("drawer-open");
    if (els.drawerBackdrop) {
      els.drawerBackdrop.classList.add("hidden");
      els.drawerBackdrop.setAttribute("aria-hidden", "true");
    }
    syncSidebarAvailability();
  }

  function toggleSidebarPane() {
    if (!els.workbench || !els.sidebar) return;
    closeModelPopover();
    if (window.innerWidth > 760) {
      els.workbench.classList.toggle("sidebar-collapsed");
      closeDrawers();
      return;
    }
    if (els.sidebar.classList.contains("drawer-open")) {
      closeDrawers();
      return;
    }
    els.sidebar.classList.add("drawer-open");
    if (els.drawerBackdrop) {
      els.drawerBackdrop.classList.remove("hidden");
      els.drawerBackdrop.setAttribute("aria-hidden", "false");
    }
    syncSidebarAvailability();
    els.teamChannelBtn?.focus({ preventScroll: true });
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
    const displayName = displayNameFor(ag.agent_id, state.teamNames);
    if (displayName) return displayName;
    if (ag.agent_id === "reviewer") return "Revisor";
    const raw = String(ag.label || ag.agent_id || "");
    if (isTaskAgent(ag)) return raw.replace(/^worker\s*·\s*/i, "").trim() || raw;
    return raw;
  }

  function formatAgentTimerParts(ag, detailed = false, nowMs = Date.now()) {
    const t = computeLiveTiming(ag, nowMs);
    if (t.isActive) {
      const elapsedStr = formatDuration(t.elapsedSec);
      const etaStr = formatEta(t.remainingSec, t.overtime, detailed ? "rest." : "");
      return {
        text: etaStr ? `${elapsedStr} · ${etaStr}` : elapsedStr,
        overtime: t.overtime,
        silentSec: t.silentSec,
        isActive: true,
      };
    }
    if (t.elapsedSec >= 0.5) {
      return {
        text: formatDuration(t.elapsedSec),
        overtime: false,
        silentSec: 0,
        isActive: false,
      };
    }
    return { text: "", overtime: false, silentSec: 0, isActive: false };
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
      if (status === "completed") {
        subLine = formatFileStats(ag.file_stats) || "";
      } else if (status === "idle") {
        const detail = String(ag.status_detail || "").trim();
        subLine = detail && detail !== "Listo" && detail !== "idle" ? detail : "";
      } else {
        subLine = ag.status_detail && ag.status_detail !== "Listo" ? ag.status_detail : statusLabel(status);
      }
    } else if (status !== "idle") {
      subLine = ag.status_detail && ag.status_detail !== "Listo" ? ag.status_detail : statusLabel(status);
    }

    const iconHtml = isTask
      ? `<span class="nav-icon" aria-hidden="true"><span class="status-dot ${esc(status)}"></span></span>`
      : `<span class="nav-icon nav-icon-role" aria-hidden="true">${ROLE_NAV_ICONS[roleSlug(ag.role)] || ROLE_NAV_ICONS.task}<span class="status-dot ${esc(status)}"></span></span>`;

    const fullTitle = cleanAgentTitle(ag);
    const timer = isTask ? formatAgentTimerParts(ag, false) : { text: "", overtime: false };
    const timerHtml = isTask
      ? `<span class="channel-time ${timer.overtime ? "overtime" : ""} ${timer.text ? "" : "hidden"}" data-agent-timer="${esc(ag.agent_id)}">${esc(timer.text)}</span>`
      : "";

    let labelHtml = `<span class="channel-name">${esc(fullTitle)}</span>`;
    if (isTask) {
      const split = splitTaskLabel(fullTitle);
      const slugLine = split.role
        ? `<span class="channel-worker-role">${esc(split.role)}</span><span class="channel-head-row"><span class="channel-worker-slug">${esc(split.slug)}</span>${timerHtml}</span>`
        : `<span class="channel-head-row"><span class="channel-worker-slug">${esc(split.slug)}</span>${timerHtml}</span>`;
      labelHtml = slugLine;
    }

    return `
      <button class="channel-row ${active ? "active" : ""}" data-channel="${esc(channel)}" data-agent-id="${esc(ag.agent_id)}" type="button" aria-haspopup="menu" ${active ? 'aria-current="page"' : ""} title="${esc(fullTitle)}${modelShort ? ` · ${esc(modelShort)}` : ""}">
        ${iconHtml}
        <span class="channel-main">
          ${labelHtml}
          ${subLine ? `<span class="channel-sub">${esc(subLine)}</span>` : ""}
        </span>
        <span class="unread-badge ${unread > 0 ? "" : "hidden"}">${esc(formatUnread(unread))}</span>
      </button>
    `;
  }

  function renderSidebar() {
    const unreadTeam = state.unreadByChannel.team || 0;
    const isTeamActive = state.activeChannel === "team";
    if (els.teamChannelName) els.teamChannelName.textContent = state.teamNames.team;
    els.teamChannelBtn.classList.toggle("active", isTeamActive);
    if (isTeamActive) els.teamChannelBtn.setAttribute("aria-current", "page");
    else els.teamChannelBtn.removeAttribute("aria-current");
    if (unreadTeam > 0 && !isTeamActive) {
      els.teamUnread.textContent = formatUnread(unreadTeam);
      els.teamUnread.classList.remove("hidden");
    } else {
      els.teamUnread.classList.add("hidden");
    }

    if (els.workerTemplateBtn) {
      const isWtActive = state.activeChannel === "worker_template";
      els.workerTemplateBtn.classList.toggle("active", isWtActive);
      if (isWtActive) els.workerTemplateBtn.setAttribute("aria-current", "page");
      else els.workerTemplateBtn.removeAttribute("aria-current");
      const wt = state.workerTemplate;
      if (wt && els.workerTemplateSub) {
        const modelLabel = cleanModelDisplayName(wt.model || wt.preset || wt.adapter || "");
        const eff = effortFromSpec(wt.model, wt.reasoning_effort);
        const effortTag = eff ? ` · ${EFFORT_LABELS[eff] || eff}` : "";
        els.workerTemplateSub.textContent = `${modelLabel}${effortTag} · ×${wt.max_parallel || 6}`;
      }
    }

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
        container.innerHTML = `<div class="empty-inline">${esc(emptyText)}</div>`;
        return;
      }
      container.innerHTML = list.map(renderAgentRow).join("");
      container.querySelectorAll(".channel-row").forEach((btn) => {
        btn.addEventListener("click", () => selectChannel(btn.dataset.channel));
        if (!btn.dataset.agentId) return;
        btn.addEventListener("contextmenu", (ev) => {
          ev.preventDefault();
          openAgentContextMenu(
            { type: "agent", agentId: btn.dataset.agentId },
            ev.clientX,
            ev.clientY,
            btn
          );
        });
      });
    };

    mount(base, els.baseAgentsList, "Sin agentes.");
    mount(tasks, els.taskAgentsList, "Sin workers activos.");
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
    if (!usage || typeof usage !== "object") return { short: "", detail: "" };
    const inTok = Number(usage.input_tokens ?? usage.prompt_tokens ?? 0);
    const outTok = Number(usage.output_tokens ?? usage.completion_tokens ?? 0);
    const thinkTok = Number(usage.thinking_tokens ?? usage.reasoning_tokens ?? 0);
    const total = inTok + outTok + thinkTok;
    if (!total) return { short: "", detail: "" };
    const short = total >= 1000 ? `${(total / 1000).toFixed(1).replace(/\.0$/, "")}k tok` : `${total} tok`;
    const parts = [`in:${inTok}`, `out:${outTok}`];
    if (thinkTok) parts.push(`think:${thinkTok}`);
    return { short, detail: parts.join(" · ") };
  }

  function renderDetailedRunSummaryCard(summary) {
    const run = state.runs.find((r) => r.run_id === summary.run_id);
    const status = { completed: "Ejecución completada", cancelled: "Ejecución cancelada",
      failed: "Ejecución fallida", interrupted: "Ejecución interrumpida" }[summary.status] || "Resultado de ejecución";
    const merged = run?.merged_to_branch || summary.merged_to_branch;
    const delivery = merged ? "Aplicado a " + merged
      : summary.has_diff ? "No aplicado · Rama de integración" : "Sin cambios aplicados";
    const verification = summary.verification;
    const checks = Array.isArray(verification?.checks) ? verification.checks : [];
    const passes = checks.filter((check) => check.passed).length;
    const checkLine = checks.length
      ? passes + "/" + checks.length + " comprobaciones ejecutadas superadas"
      : summary.checks_configured ? "Sin resultado de pruebas integradas" : "Sin pruebas configuradas";
    const count = Number(summary.file_count || 0);
    const fileNames = Array.isArray(summary.files) ? summary.files : [];
    return `<article class="msg-row system run-summary-card" aria-label="Resumen de ejecución">
      <strong>${esc(status)}</strong>
      <span class="run-summary-goal">${esc(summary.goal || "")}</span>
      <div class="run-summary-meta">
        <span>${esc(delivery)}</span>
        <span>${Number(summary.tasks_done || 0)}/${Number(summary.tasks_total || 0)} tareas · ${count} archivo(s)</span>
        <span>${esc(checkLine)}</span>
      </div>
      ${summary.error ? `<p class="run-summary-error">${esc(summary.error)}</p>` : ""}
      ${fileNames.length ? `<ul>${fileNames.map((file) => `<li><code>${esc(file)}</code></li>`).join("")}
        ${count > fileNames.length ? `<li>y ${count - fileNames.length} más</li>` : ""}</ul>` : ""}
      ${checks.length ? `<details><summary>Pruebas ejecutadas</summary><ul>
        ${checks.map((check) => `<li>${check.passed ? "✓" : check.timed_out ? "Timeout" : "Falló"}
          <code>${esc(check.command)}</code></li>`).join("")}</ul></details>` : ""}
      ${summary.has_diff && run?.integration_exists !== false
        ? `<button class="btn-ghost btn-compact" type="button" data-open-run-diff="${esc(summary.run_id)}">Ver diff completo</button>` : ""}
    </article>`;
  }

  function splitPlanContent(content) {
    const source = String(content || "");
    const lines = source.split(/\r?\n/);
    if (!lines.length) return { summary: "", body: source };
    const first = lines[0].trim();
    const match = first.match(/^(?:\*\*)?📋\s*Plan(?:\*\*)?:?\s*(.*)$/i);
    if (!match) return { summary: "", body: source };
    let summary = String(match[1] || "").trim();
    if (summary.endsWith("**")) summary = summary.slice(0, -2).trim();
    // The typed card header already repeats "📋 Plan" + summary, so drop the
    // echoed headline line while keeping the reply and task table intact.
    lines.shift();
    return { summary, body: lines.join("\n").replace(/^\s*\n/, "") };
  }

  function planTaskId(task) {
    if (!task || typeof task !== "object") return "";
    return String(task.id || task.task_id || "").trim();
  }

  function planTaskOutcome(planMsg, taskId, allMessages, planIndex) {
    if (!taskId) return "";
    const meta = planMsg.meta && typeof planMsg.meta === "object" ? planMsg.meta : {};
    const planRunId = String(meta.run_id || "").trim();
    const messages = Array.isArray(allMessages) ? allMessages : [];
    let outcome = "";
    for (let idx = planIndex + 1; idx < messages.length; idx += 1) {
      const candidate = messages[idx];
      const kind = messageKind(candidate);
      if (kind === "plan") break; // a new plan starts a new run history segment
      if (kind !== "task_update") continue;
      const cMeta = candidate && candidate.meta && typeof candidate.meta === "object" ? candidate.meta : {};
      if (String(cMeta.task_id || "").trim() !== taskId) continue;
      const updateRunId = String(cMeta.run_id || "").trim();
      if (planRunId && updateRunId && planRunId !== updateRunId) continue;
      const next = String(cMeta.outcome || "").trim().toLowerCase();
      if (next) outcome = next;
    }
    return outcome;
  }

  function renderPlanCard(msg, allMessages, msgIndex) {
    const meta = msg.meta && typeof msg.meta === "object" ? msg.meta : {};
    const split = splitPlanContent(msg.content);
    const summary = String(meta.plan_summary || "").trim() || split.summary;
    const bodyHtml = String(split.body || "").trim() ? renderMarkdown(split.body) : "";
    const tasks = Array.isArray(meta.tasks) ? meta.tasks.filter((task) => task && typeof task === "object") : [];
    const outcomes = tasks.map((task) => planTaskOutcome(msg, planTaskId(task), allMessages, msgIndex));
    const progress = planProgress(outcomes);
    const statusLabels = { pending: "pendiente", running: "en curso", done: "completada", failed: "con error" };

    const chipsHtml = tasks
      .map((task, idx) => {
        const taskId = planTaskId(task);
        const chipClass = taskChipClass(outcomes[idx]);
        const statusKey = chipClass.replace("task-chip--", "");
        const label = String(task.title || task.worker_role || taskId || "Tarea").trim();
        const role = String(task.worker_role || "").trim();
        const title = [taskId, role].filter(Boolean).join(" · ") || label;
        return `<span class="task-chip ${chipClass}" data-task-id="${esc(taskId)}" title="${esc(title)}" aria-label="${esc(`${taskId || label}: ${statusLabels[statusKey] || statusKey}`)}"><span class="task-chip-dot" aria-hidden="true"></span><span class="task-chip-label">${esc(label)}</span></span>`;
      })
      .join("");

    const progressClass =
      progress.total > 0 && progress.done === progress.total ? "plan-progress is-complete" : "plan-progress";

    return `
      <article class="msg-card msg-card--plan" data-run-id="${esc(meta.run_id || "")}">
        <header class="msg-card-head">
          <span class="msg-card-title">📋 Plan</span>
          <span class="${progressClass}">${progress.done}/${progress.total} completadas</span>
        </header>
        ${summary ? `<p class="msg-card-summary">${esc(summary)}</p>` : ""}
        ${chipsHtml ? `<div class="plan-tasks">${chipsHtml}</div>` : ""}
        ${bodyHtml ? `<div class="msg-body msg-card-body">${bodyHtml}</div>` : ""}
      </article>`;
  }

  function renderTaskUpdateRow(msg, msgIndex) {
    const meta = msg.meta && typeof msg.meta === "object" ? msg.meta : {};
    const summary = String(meta.summary || "").trim();
    const contentHtml = String(msg.content || "").trim() ? renderInline(esc(msg.content)) : "";
    const detailsHtml = summary
      ? `
        <details class="msg-details msg-details--compact" data-detail-key="task-update-${esc(msg.id || msgIndex)}">
          <summary><span class="details-chev" aria-hidden="true">${CHEVRON_RIGHT_SVG}</span><span>Detalle</span></summary>
          <div class="msg-details-content">${esc(summary)}</div>
        </details>`
      : "";
    return `
      <article class="msg-row msg-row--compact" data-task-id="${esc(meta.task_id || "")}" data-outcome="${esc(meta.outcome || "")}">
        <div class="msg-compact-line">${contentHtml}</div>
        ${detailsHtml}
      </article>`;
  }

  function renderRunSummaryCard(msg) {
    const content = String(msg.content || "").trim();
    const isOk = content.startsWith("🏁");
    return `
      <article class="msg-card msg-card--summary ${isOk ? "is-ok" : "is-warn"}">
        <div class="msg-body msg-card-body">${content ? renderMarkdown(content) : ""}</div>
        ${msg.meta?.run_summary ? renderDetailedRunSummaryCard(msg.meta.run_summary) : ""}
      </article>`;
  }

  function renderRunStatusLine(msg) {
    const contentHtml = String(msg.content || "").trim() ? renderInline(esc(msg.content)) : "";
    return `
      <article class="msg-row system msg-row--status">
        <div class="msg-body">${contentHtml}</div>
      </article>`;
  }

  function renderMessageRow(msg, allMessages = [], msgIndex = -1) {
    if (msg.meta?.run_summary && !msg.content) return renderDetailedRunSummaryCard(msg.meta.run_summary);
    const kind = messageKind(msg);
    if (kind === "plan") return renderPlanCard(msg, allMessages, msgIndex);
    if (kind === "task_update") return renderTaskUpdateRow(msg, msgIndex);
    if (kind === "run_summary") return renderRunSummaryCard(msg);
    if (kind === "run_status") return renderRunStatusLine(msg);

    const roleCls = msg.sender_role === "user" ? "user" : msg.sender_role === "system" ? "system" : "agent";
    const queueStatus = state.queueMessageStatuses.get(msg.id) ?? msg.meta?.queue_status ?? (msg.meta?.queued
      ? (state.pendingQueue.some((item) => item.id === msg.meta.queue_id) ? "queued" : "")
      : "");
    const queueLabel = { queued: "En cola", running: "En curso", cancelled: "Cancelado", sent: "Enviado", interrupted: "Interrumpido" }[queueStatus];
    const queueBadge = queueLabel
      ? '<span class="msg-queue-badge" data-queue-status="' + queueStatus + '">' + queueLabel + '</span>'
      : "";
    const tok = formatUsageSummary(msg.usage);
    const contentHtml = String(msg.content || "").trim() ? renderMarkdown(msg.content) : "";
    const attachmentsHtml = renderAttachmentsHtml(msg.attachments);
    let detailsHtml = "";
    if (msg.reasoning) {
      detailsHtml += `
        <details class="msg-details">
          <summary><span class="details-chev" aria-hidden="true">${CHEVRON_RIGHT_SVG}</span><span>Razonamiento</span></summary>
          <div class="msg-details-content">${esc(msg.reasoning)}</div>
        </details>`;
    }
    if (msg.tools && msg.tools.length) {
      const toolText = msg.tools
        .map((t) => `${t.name} [${t.state || "DONE"}]\nargs: ${JSON.stringify(t.parameters || {})}\n${t.output || ""}`)
        .join("\n---\n");
      detailsHtml += `
        <details class="msg-details">
          <summary><span class="details-chev" aria-hidden="true">${CHEVRON_RIGHT_SVG}</span><span>Herramientas · ${msg.tools.length}</span></summary>
          <div class="msg-details-content">${esc(toolText)}</div>
        </details>`;
    }
    const extra = detailsHtml ? `<div class="msg-extras">${detailsHtml}</div>` : "";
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
                ${tok.short ? `<span class="msg-tokens" title="${esc(tok.detail)}">${esc(tok.short)}</span>` : ""}
              </div>`
        }
        <div class="msg-body">${contentHtml}${attachmentsHtml}${queueBadge}</div>
        ${extra}
      </article>
    `;
  }

  // ---------------------------------------------------------------- Run Strip & Worker Progress
  function isRunStripActive(rp) {
    if (!rp) return false;
    const st = String(rp.status || "").toLowerCase();
    return ["planning", "running", "final_review", "cancelling"].includes(st);
  }

  function formatRunTimerText(rp, nowMs = Date.now()) {
    if (!rp) return { text: "", overtime: false };
    const startMs = rp.started_at ? Date.parse(rp.started_at) : NaN;
    const elapsedSec = Number.isFinite(startMs) ? Math.max(0, (nowMs - startMs) / 1000) : 0;
    const elapsedStr = elapsedSec >= 0.5 ? formatDuration(elapsedSec) : "";
    let rem = rp.estimated_remaining_seconds != null ? Number(rp.estimated_remaining_seconds) : null;
    let overtime = Boolean(rp.overtime);
    if (rem != null && Number.isFinite(rem)) {
      const snapMs = Number(rp._snapshotMs || 0);
      const drift = snapMs > 0 ? Math.max(0, (nowMs - snapMs) / 1000) : 0;
      rem = rem - drift;
      if (rem <= 0) {
        rem = null;
        overtime = true;
      }
    }
    const etaStr = formatEta(rem, overtime, "rest.");
    if (elapsedStr && etaStr) return { text: `${elapsedStr} · ${etaStr}`, overtime };
    return { text: etaStr || elapsedStr, overtime };
  }

  function renderRunStrip() {
    if (!els.runProgressStrip) return;
    const rp = state.runProgress;
    const visible = state.activeChannel === "team" && isRunStripActive(rp);
    els.runProgressStrip.classList.toggle("hidden", !visible);
    if (!visible) return;

    const phase = String(rp.phase || rp.status || "running").toLowerCase();
    const total = Number(rp.total_tasks || 0);
    const done = Number(rp.completed_tasks || 0);
    const running = Number(rp.running_tasks || 0);
    const tasks = Array.isArray(rp.tasks) ? rp.tasks : [];

    let dotCls = "working";
    let text = "";
    if (phase === "cancelling") {
      dotCls = "cancelling";
      text = "Deteniendo workers…";
    } else if (phase === "planning" || total === 0) {
      dotCls = "thinking";
      text = "Planificando tareas…";
    } else if (phase === "final_review") {
      dotCls = "reviewing";
      text = `Revisión final · ${done}/${total} tareas`;
    } else {
      const activeTasks = tasks.filter((t) => isActiveStatus(t.status));
      if (activeTasks.length === 1 && activeTasks[0].action) {
        text = `${done}/${total} tareas · ${activeTasks[0].action}`;
      } else if (running > 0) {
        text = `${done}/${total} tareas · ${running} en curso`;
      } else {
        text = `${done}/${total} tareas`;
      }
    }

    els.runStripDot.className = `status-dot ${dotCls}`;
    els.runStripText.textContent = text;

    const timer = formatRunTimerText(rp);
    els.runStripTime.textContent = timer.text;
    els.runStripTime.classList.toggle("overtime", timer.overtime);

    let pct = 6;
    if (total > 0) {
      pct = Math.max(4, Math.min(100, Math.round(((done + running * 0.35) / total) * 100)));
    }
    if (phase === "final_review") pct = 92;
    els.runStripFill.style.width = `${pct}%`;

    els.runProgressToggle.setAttribute("aria-expanded", state.runStripExpanded ? "true" : "false");
    els.runProgressStrip.classList.toggle("expanded", Boolean(state.runStripExpanded));
    els.runStripTasks.classList.toggle("hidden", !state.runStripExpanded || !tasks.length);

    if (state.runStripExpanded && tasks.length) {
      els.runStripTasks.innerHTML = tasks
        .map((t) => {
          const ag = state.agents[t.agent_id] || t;
          const tm = formatAgentTimerParts(ag, false);
          const sub =
            t.status === "completed"
              ? (formatFileStats({ file_count: t.file_count, additions: t.additions, deletions: t.deletions }) || "Completado")
              : t.waiting_on && t.waiting_on.length && t.status === "idle"
                ? `Esperando: ${t.waiting_on.join(", ")}`
                : (t.action || statusLabel(t.status));
          return `
            <button class="run-strip-task" data-jump-agent="${esc(t.agent_id)}" type="button">
              <span class="status-dot ${esc(t.status || "idle")}" aria-hidden="true"></span>
              <span class="run-strip-task-id">${esc(t.task_id)}</span>
              <span class="run-strip-task-action">${esc(sub)}</span>
              <span class="run-strip-task-time ${tm.overtime ? "overtime" : ""}" data-agent-timer="${esc(t.agent_id)}">${esc(tm.text)}</span>
            </button>`;
        })
        .join("");
    }
  }

  function hasWorkerProgress(ag) {
    if (!ag || !isTaskAgent(ag)) return false;
    return Boolean(
      isActiveStatus(ag.status) ||
      ag.started_at ||
      ag.finished_at ||
      (ag.activity_log && ag.activity_log.length) ||
      (ag.plan_steps && ag.plan_steps.length) ||
      (ag.attempts && ag.attempts.length) ||
      (ag.file_stats && ag.file_stats.file_count > 0) ||
      (ag.depends_on && ag.depends_on.length) ||
      (ag.status && ag.status !== "idle")
    );
  }

  function renderPhaseBreadcrumb(ag) {
    const phases = [{ key: "implementing", label: "Código" }];
    if (ag.has_verify || ag.phase === "verifying") phases.push({ key: "verifying", label: "Tests" });
    if (ag.per_task_review || ag.phase === "reviewing") phases.push({ key: "reviewing", label: "Revisión" });
    phases.push({ key: "merging", label: "Merge" });

    const order = { pending: -1, idle: -1, implementing: 0, working: 0, thinking: 0, running_tool: 0, verifying: 1, reviewing: 2, merging: 3, completed: 99 };
    const status = String(ag.status || "idle").toLowerCase();
    const curPhase = String(ag.phase || status).toLowerCase();
    const curRank = status === "completed" ? 99 : (order[curPhase] ?? order[status] ?? -1);
    const isTerminalErr = ["failed", "blocked", "cancelled"].includes(status);

    return `<div class="wp-phases">${phases
      .map((p) => {
        const rank = order[p.key];
        let cls = "pending";
        let glyph = "○";
        if (curRank > rank) { cls = "done"; glyph = "✓"; }
        else if (curRank === rank && !isTerminalErr) { cls = "active"; glyph = "●"; }
        return `<span class="wp-phase ${cls}"><span class="wp-phase-g" aria-hidden="true">${glyph}</span>${esc(p.label)}</span>`;
      })
      .join('<span class="wp-phase-sep" aria-hidden="true">›</span>')}</div>`;
  }

  function renderWorkerProgressBlock(ag, openDetailsSet) {
    const aid = ag.agent_id;
    const status = ag.status || "idle";
    const active = isActiveStatus(status);
    const timer = formatAgentTimerParts(ag, true);
    const phaseText = phaseLabel(ag.phase, status);
    const attemptTag = ag.attempt > 0 && ag.max_attempts > 1 ? ` · intento ${ag.attempt}/${ag.max_attempts}` : "";
    const showSilence = active && timer.silentSec >= 45;
    const silenceText = showSilence ? `sin salida hace ${formatDuration(timer.silentSec)}` : "";

    // 1. Plan steps (when agent reported checklist) OR minimalist phase breadcrumb
    let planHtml = "";
    const steps = Array.isArray(ag.plan_steps) ? ag.plan_steps : [];
    if (steps.length) {
      const doneCount = steps.filter((s) => s.status === "done").length;
      planHtml = `
        <div class="wp-plan">
          ${steps
            .slice(0, 8)
            .map((s) => {
              const st = s.status === "done" ? "done" : s.status === "in_progress" ? "active" : "pending";
              const glyph = st === "done" ? "✓" : st === "active" ? "●" : "○";
              return `<div class="wp-plan-step ${st}"><span class="wp-step-g" aria-hidden="true">${glyph}</span><span>${esc(s.title)}</span></div>`;
            })
            .join("")}
          ${steps.length > 8 ? `<div class="wp-muted-note">+${steps.length - 8} pasos más (${doneCount}/${steps.length})</div>` : ""}
        </div>`;
    } else {
      planHtml = renderPhaseBreadcrumb(ag);
    }

    // 2. Concise chronological activity ("qué ha hecho / qué hace")
    const rawLog = Array.isArray(ag.activity_log) ? ag.activity_log : [];
    const expanded = Boolean(state.expandedActivityByAgent[aid]);
    const visibleLog = expanded || rawLog.length <= 5 ? rawLog : rawLog.slice(-5);
    const hiddenCount = rawLog.length - visibleLog.length;

    const activityRows = visibleLog.map((item, idx) => {
      const okCls = item.ok === false ? "err" : "ok";
      const glyph = item.ok === false ? "✕" : "✓";
      const timeTag = item.timestamp ? `<span class="wp-act-time">${esc(formatTime(item.timestamp))}</span>` : "";
      const extraOut = [item.error, item.output].filter(Boolean).join("\n").trim();
      const dKey = `act:${aid}:${item.id || idx}`;
      if (extraOut) {
        const isOpen = openDetailsSet && openDetailsSet.has(dKey) ? " open" : "";
        return `
          <details class="wp-act-details" data-detail-key="${esc(dKey)}"${isOpen}>
            <summary class="wp-act-row ${okCls}">
              <span class="wp-act-g" aria-hidden="true">${glyph}</span>
              <span class="wp-act-text">${esc(item.summary || item.target || "Paso")}</span>
              ${timeTag}
            </summary>
            <pre class="wp-act-out">${esc(extraOut)}</pre>
          </details>`;
      }
      return `
        <div class="wp-act-row ${okCls}">
          <span class="wp-act-g" aria-hidden="true">${glyph}</span>
          <span class="wp-act-text">${esc(item.summary || item.target || "Paso")}</span>
          ${timeTag}
        </div>`;
    });

    // Current in-flight action line when active
    if (active && ag.status_detail) {
      const lastSummary = visibleLog.length ? String(visibleLog[visibleLog.length - 1].summary || "") : "";
      if (ag.status_detail !== lastSummary) {
        activityRows.push(`
          <div class="wp-act-row active">
            <span class="wp-act-g" aria-hidden="true">●</span>
            <span class="wp-act-text">${esc(ag.status_detail)}</span>
          </div>`);
      }
    } else if (!activityRows.length && ag.status_detail && ag.status_detail !== "Listo") {
      activityRows.push(`
        <div class="wp-act-row muted">
          <span class="wp-act-g" aria-hidden="true">○</span>
          <span class="wp-act-text">${esc(ag.status_detail)}</span>
        </div>`);
    }

    const activityHtml = activityRows.length
      ? `<div class="wp-activity">
          ${hiddenCount > 0 ? `<button class="wp-toggle-all" data-toggle-act="${esc(aid)}" type="button">Ver ${hiddenCount} anteriores</button>` : ""}
          ${expanded && rawLog.length > 5 ? `<button class="wp-toggle-all" data-toggle-act="${esc(aid)}" type="button">Mostrar recientes</button>` : ""}
          ${activityRows.join("")}
        </div>`
      : "";

    // 3. Files touched (compact clickable row -> Diff modal)
    let filesHtml = "";
    const fs = ag.file_stats;
    if (fs && Number(fs.file_count || 0) > 0) {
      const files = Array.isArray(fs.files) ? fs.files : [];
      const chips = files
        .slice(0, 4)
        .map((f) => {
          const shortName = String(f.path || "").split("/").slice(-2).join("/");
          return `<span class="wp-file-chip">${esc(shortName)} <span class="wp-add">+${Number(f.additions || 0)}</span><span class="wp-del">-${Number(f.deletions || 0)}</span></span>`;
        })
        .join("");
      const more = fs.file_count > 4 ? `<span class="wp-muted-note">+${fs.file_count - 4} más</span>` : "";
      filesHtml = `
        <button class="wp-files-btn" data-open-diff="${esc(aid)}" type="button" title="Ver diff completo">
          <span class="wp-files-label">Archivos</span>
          <span class="wp-files-list">${chips}${more}</span>
        </button>`;
    }

    // 4. Failed / retried attempts (only shown if retries or failures happened)
    let attemptsHtml = "";
    const atts = Array.isArray(ag.attempts) ? ag.attempts : [];
    const notableAtts = atts.filter((a) => a.status !== "passed");
    if (notableAtts.length) {
      const statusMap = {
        verify_failed: "falló verificación",
        review_rejected: "rechazado en revisión",
        adapter_error: "error de agente",
        merge_conflict: "conflicto de merge",
      };
      attemptsHtml = `
        <div class="wp-attempts">
          ${notableAtts
            .map((a) => {
              const stLabel = statusMap[a.status] || a.status;
              const dur = a.duration_seconds ? ` · ${formatDuration(a.duration_seconds)}` : "";
              const firstLine = String(a.summary || "").split("\n")[0].slice(0, 90);
              return `<div class="wp-attempt-row"><span>Intento ${esc(a.attempt)} · ${esc(stLabel)}${esc(dur)}</span>${firstLine ? `<span class="wp-attempt-sub">${esc(firstLine)}</span>` : ""}</div>`;
            })
            .join("")}
        </div>`;
    }

    // 5. Optional collapsed reasoning toggle (never expanded by default)
    let reasoningHtml = "";
    const savedReasoning = (ag.reasoning_log || []).map((r) => r.text || "").join("");
    const liveReasoning = state.liveReasoningByAgent[aid] || "";
    const fullReasoning = (savedReasoning || liveReasoning).trim();
    if (fullReasoning) {
      const rKey = `reason:${aid}`;
      const isOpen = openDetailsSet && openDetailsSet.has(rKey) ? " open" : "";
      reasoningHtml = `
        <details class="wp-reasoning" data-detail-key="${esc(rKey)}"${isOpen}>
          <summary><span class="details-chev" aria-hidden="true">${CHEVRON_RIGHT_SVG}</span><span>Pensamiento</span></summary>
          <div class="wp-reasoning-body">${esc(fullReasoning)}</div>
        </details>`;
    }

    return `
      <section class="worker-progress" aria-label="Progreso del worker">
        <div class="wp-head">
          <div class="wp-head-left">
            <span class="status-dot ${esc(status)}" aria-hidden="true"></span>
            <span class="wp-phase-title">${esc(phaseText)}${esc(attemptTag)}</span>
            <span class="wp-silence ${showSilence ? "" : "hidden"}" data-agent-silence="${esc(aid)}">${esc(silenceText)}</span>
          </div>
          <span class="wp-time ${timer.overtime ? "overtime" : ""} ${timer.text ? "" : "hidden"}" data-agent-timer-detail="${esc(aid)}">${esc(timer.text)}</span>
        </div>
        ${ag.task_title ? `<div class="wp-title">${esc(ag.task_title)}</div>` : ""}
        ${planHtml}
        ${activityHtml}
        ${filesHtml}
        ${attemptsHtml}
        ${reasoningHtml}
      </section>`;
  }

  function tickLiveTimers() {
    const nowMs = Date.now();
    let anyActive = Boolean(isRunStripActive(state.runProgress));

    Object.values(state.agents).forEach((ag) => {
      if (isActiveStatus(ag.status)) anyActive = true;
    });

    if (!anyActive) {
      if (state.clockTimer) {
        window.clearInterval(state.clockTimer);
        state.clockTimer = null;
      }
      return;
    }

    document.querySelectorAll("[data-agent-timer]").forEach((el) => {
      const ag = state.agents[el.dataset.agentTimer];
      if (!ag) return;
      const tm = formatAgentTimerParts(ag, false, nowMs);
      el.textContent = tm.text;
      el.classList.toggle("hidden", !tm.text);
      el.classList.toggle("overtime", tm.overtime);
    });

    document.querySelectorAll("[data-agent-timer-detail]").forEach((el) => {
      const ag = state.agents[el.dataset.agentTimerDetail];
      if (!ag) return;
      const tm = formatAgentTimerParts(ag, true, nowMs);
      el.textContent = tm.text;
      el.classList.toggle("hidden", !tm.text);
      el.classList.toggle("overtime", tm.overtime);
    });

    document.querySelectorAll("[data-agent-silence]").forEach((el) => {
      const ag = state.agents[el.dataset.agentSilence];
      if (!ag) return;
      const tm = formatAgentTimerParts(ag, true, nowMs);
      const show = tm.isActive && tm.silentSec >= 45;
      el.textContent = show ? `sin salida hace ${formatDuration(tm.silentSec)}` : "";
      el.classList.toggle("hidden", !show);
    });

    if (state.runProgress && isRunStripActive(state.runProgress) && els.runStripTime) {
      const rt = formatRunTimerText(state.runProgress, nowMs);
      els.runStripTime.textContent = rt.text;
      els.runStripTime.classList.toggle("overtime", rt.overtime);
    }
  }

  function syncLiveClock() {
    const anyActive =
      Boolean(isRunStripActive(state.runProgress)) ||
      Object.values(state.agents).some((ag) => isActiveStatus(ag.status));
    if (anyActive && !state.clockTimer) {
      state.clockTimer = window.setInterval(tickLiveTimers, 1000);
    } else if (!anyActive && state.clockTimer) {
      window.clearInterval(state.clockTimer);
      state.clockTimer = null;
    }
  }

  function renderMessages() {
    const streamEl = els.messageStream;
    if (!streamEl) return;

    const isTemplate = state.activeChannel === "worker_template";
    const isTeam = state.activeChannel === "team";

    els.workerTemplatePane.classList.toggle("hidden", !isTemplate);
    els.streamContainer.classList.toggle("hidden", isTemplate);
    els.composerWrap.classList.toggle("hidden", isTemplate);
    els.memberConfigBar.classList.toggle("hidden", isTeam);
    renderRunStrip();
    syncAgentActivityVisibility();

    if (isTemplate) {
      els.chatTitle.textContent = "Plantilla workers";
      els.agentDiffBtn.classList.add("hidden");
      return;
    }

    const openDetailsSet = new Set();
    streamEl.querySelectorAll("details[open][data-detail-key]").forEach((d) => {
      openDetailsSet.add(d.dataset.detailKey);
    });

    const stick = state.forceScroll || isNearBottom();
    state.forceScroll = false;
    const prevTop = streamEl.scrollTop;

    const teamChannelTitle = state.teamNames.team;
    let allMsgs = [];
    let emptyHeading = teamChannelTitle;
    let activeAgent = null;

    if (isTeam) {
      els.chatTitle.textContent = teamChannelTitle;
      els.composerInput.placeholder = "Escribe al equipo…";
      els.agentDiffBtn.classList.add("hidden");
      allMsgs = state.teamMessages;
    } else {
      const aid = state.activeChannel.slice("agent:".length);
      activeAgent = state.agents[aid] || null;
      emptyHeading = activeAgent ? cleanAgentTitle(activeAgent) : aid;
      els.chatTitle.textContent = emptyHeading;
      els.composerInput.placeholder = `Mensaje a ${emptyHeading}…`;
      els.agentDiffBtn.classList.toggle("hidden", !activeAgent);
      allMsgs = activeAgent ? activeAgent.direct_messages || [] : [];
    }

    const parts = [];
    if (!isTeam && activeAgent && hasWorkerProgress(activeAgent)) {
      parts.push(renderWorkerProgressBlock(activeAgent, openDetailsSet));
    }
    parts.push(...allMsgs.map((msg, idx) => renderMessageRow(msg, allMsgs, idx)));

    Object.entries(state.liveStreams).forEach(([key, live]) => {
      if (!key.startsWith(`${state.activeChannel}::`)) return;
      const aid = key.split("::")[1];
      const ag = state.agents[aid];
      if (ag && !isActiveStatus(ag.status)) return;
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
      const emptyCopy = isTeam
        ? "Describe un cambio para lanzar workers en worktrees aislados, o menciona @lead / @reviewer."
        : `Conversación directa con ${emptyHeading}. Cambia su modelo arriba o consulta su Diff.`;
      parts.push(`
        <div class="empty-state">
          <h3>${esc(emptyHeading)}</h3>
          <p>${esc(emptyCopy)}</p>
        </div>
      `);
    }

    streamEl.innerHTML = parts.join("");
    streamEl.scrollTop = stick ? streamEl.scrollHeight : prevTop;
    updateScrollButton();
    updateComposerControls();
  }

  // ---------------------------------------------------------------- Live agent activity
  const agentActivityTimers = {}; // agentId -> removal timeout id

  function agentActivityRow(agentId) {
    if (!els.agentActivity) return null;
    return (
      Array.from(els.agentActivity.querySelectorAll(".agent-activity-item")).find(
        (row) => row.dataset.agent === agentId
      ) || null
    );
  }

  function syncAgentActivityVisibility() {
    const container = els.agentActivity;
    if (!container) return;
    const paneHidden = state.activeChannel === "worker_template";
    const hasRows = Boolean(container.querySelector(".agent-activity-item"));
    container.classList.toggle("hidden", paneHidden || !hasRows);
  }

  function clearAgentActivity() {
    Object.keys(agentActivityTimers).forEach((agentId) => {
      window.clearTimeout(agentActivityTimers[agentId]);
      delete agentActivityTimers[agentId];
    });
    if (els.agentActivity) els.agentActivity.innerHTML = "";
    syncAgentActivityVisibility();
  }

  function agentActivityLabel(agentId, role) {
    const ag = state.agents[agentId];
    if (ag) {
      const title = cleanAgentTitle(ag);
      if (title) return title;
    }
    return displayNameFor(agentId, state.teamNames) || agentId || String(role || "Agente");
  }

  function applyAgentActivity(payload) {
    const container = els.agentActivity;
    if (!container) return;
    const p = payload && typeof payload === "object" ? payload : {};
    const agentId = String(p.agent || p.agent_id || "").trim();
    const activityState = String(p.state || "").trim().toLowerCase();
    if (
      !agentId ||
      !Object.prototype.hasOwnProperty.call(AGENT_ACTIVITY_TEXT, activityState)
    ) {
      return;
    }

    let row = agentActivityRow(agentId);
    if (!row) {
      row = document.createElement("div");
      row.className = "agent-activity-item";
      row.dataset.agent = agentId;
      const dot = document.createElement("span");
      dot.className = "agent-activity-dot";
      row.appendChild(dot);
      const label = document.createElement("span");
      label.className = "agent-activity-label";
      row.appendChild(label);
      container.appendChild(row);
    }

    row.dataset.state = activityState;
    row.classList.toggle("is-error", activityState === "error");
    row.classList.toggle("is-done", activityState === "done");
    const detail = String(p.detail || "").trim();
    row.title = detail;
    const label = row.querySelector(".agent-activity-label");
    if (label) label.textContent = AGENT_ACTIVITY_TEXT[activityState](agentActivityLabel(agentId, p.role));

    if (agentActivityTimers[agentId]) {
      window.clearTimeout(agentActivityTimers[agentId]);
      delete agentActivityTimers[agentId];
    }

    syncAgentActivityVisibility();

    if (activityState === "done" || activityState === "error") {
      agentActivityTimers[agentId] = window.setTimeout(() => {
        delete agentActivityTimers[agentId];
        const current = agentActivityRow(agentId);
        if (current) current.remove();
        syncAgentActivityVisibility();
      }, AGENT_ACTIVITY_REMOVE_MS);
    }
  }

  // ---------------------------------------------------------------- On-demand Diff modal & Worktree actions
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
    closeComposerAddMenu();
    state.activeChannel = channel;
    state.queueExpanded = false;
    state.forceScroll = true;
    state.unreadByChannel[channel] = 0;
    if (window.innerWidth <= 760) closeDrawers();
    renderSidebar();
    renderMessages();
    renderQueueTray();
    updateComposerControls();
    renderMemberTriggerPill();
    hydrateActiveConfigSurface(false);
  }

  function selectedPersistedRunStatus() {
    const id = state.activeRunId;
    if (!id) return "";
    const summary = state.runs.find((r) => r.run_id === id);
    const persisted = state.activeRun?.run_id === id ? state.activeRun : null;
    // The run list is read directly from disk. An in-memory selected run may lag it.
    return String(summary?.status || persisted?.status || "").toLowerCase();
  }

  function retryableRunId() {
    return state.connection === "ready" && state.activeChannel === "team" &&
      !state.configRequired && !state.runInProgress && !composerExecution("team").cancellable &&
      !state.pendingResume && !state.sending && !state.uncertainSend &&
      selectedPersistedRunStatus() === "failed" ? state.activeRunId : "";
  }

  function updateRunActionControls() {
    if (!els.executionRecovery) return;
    const channel = state.activeChannel;
    const execution = composerExecution(channel);
    const uncertainSend = !state.sending && Boolean(state.uncertainSend);
    const view = executionRecoveryView({
      connection: state.connection,
      cancelling: execution.cancelling || state.pendingCancels.has(channel),
      busy: execution.cancellable || (channel === "team" && state.runInProgress),
      runStatus: channel === "team" ? selectedPersistedRunStatus() : "",
      uncertainSend,
      pendingResume: channel === "team" && state.pendingResume,
    });
    els.executionRecovery.dataset.status = view.kind;
    if (els.executionRecoveryText.textContent !== view.label) els.executionRecoveryText.textContent = view.label;
    const canRetry = Boolean(retryableRunId()) && view.kind === "failed";
    els.resumeRunBtn.classList.toggle("hidden", !canRetry);
    els.resumeRunBtn.disabled = !canRetry;
    els.acknowledgeSendBtn.classList.toggle("hidden", state.connection !== "ready" || !uncertainSend);
  }

  // ---------------------------------------------------------------- Live usage rings
  const USAGE_HOVER_HIDE_MS = 160;
  const USAGE_VIEWPORT_MARGIN = 12;
  const USAGE_VIEWPORT_RIGHT_MARGIN = 24;

  function findUsageAccount(accountId) {
    const wanted = String(accountId == null ? "" : accountId);
    return (
      (state.usageAccounts || []).find(
        (account) => String((account && account.id) || "") === wanted
      ) || null
    );
  }

  function findUsageRingButton(accountId) {
    if (!els.usageRingsBar) return null;
    const wanted = String(accountId == null ? "" : accountId);
    return (
      Array.from(els.usageRingsBar.querySelectorAll(".usage-ring-btn")).find(
        (button) => String(button.dataset.accountId || "") === wanted
      ) || null
    );
  }

  function copySvgAttributes(target, source, skip) {
    for (const attr of Array.from(target.attributes)) {
      if (skip && skip.has(attr.name)) continue;
      if (!source.hasAttribute(attr.name)) target.removeAttribute(attr.name);
    }
    for (const attr of Array.from(source.attributes)) {
      if (skip && skip.has(attr.name)) continue;
      target.setAttribute(attr.name, attr.value);
    }
  }

  function svgAttrNumber(el, name) {
    if (!el || typeof el.getAttribute !== "function") return null;
    const raw = el.getAttribute(name);
    if (raw == null || raw === "") return null;
    const num = Number(raw);
    return Number.isFinite(num) ? num : null;
  }

  // Recompute the depletion offset from the freshly rendered circle instead of
  // assuming a fixed radius. Single rings use r=15.5 while dual OpenCode rings
  // use r=16 / r=12.2, so reusing a stale cached radius would leave the arc
  // visually out of sync with its percentage after an SSE usage_update. The
  // ratio comes from the fresh dasharray/dashoffset pair.
  function usageArcDashOffset(freshArc) {
    const radius = svgAttrNumber(freshArc, "r");
    const freshOffset = svgAttrNumber(freshArc, "stroke-dashoffset");
    const freshDash = svgAttrNumber(freshArc, "stroke-dasharray");
    if (radius == null || radius <= 0 || freshOffset == null) return freshOffset;
    const circumference = 2 * Math.PI * radius;
    if (freshDash == null || freshDash <= 0) return freshOffset;
    const remainingRatio = Math.min(1, Math.max(0, 1 - freshOffset / freshDash));
    const offset = circumference * (1 - remainingRatio);
    return Math.round(offset * 100) / 100;
  }

  function patchUsageRingButton(button, freshButton) {
    if (!button || !freshButton) return false;
    const oldTracks = button.querySelectorAll(".usage-ring-track");
    const newTracks = freshButton.querySelectorAll(".usage-ring-track");
    const oldArcs = button.querySelectorAll(".usage-ring-arc");
    const newArcs = freshButton.querySelectorAll(".usage-ring-arc");
    if (oldTracks.length !== newTracks.length || oldArcs.length !== newArcs.length) {
      return false;
    }

    button.className = freshButton.className;
    for (const attr of ["data-account-id", "data-provider", "aria-label"]) {
      const value = freshButton.getAttribute(attr);
      if (value == null) button.removeAttribute(attr);
      else button.setAttribute(attr, value);
    }

    oldTracks.forEach((track, index) => copySvgAttributes(track, newTracks[index]));
    oldArcs.forEach((arc, index) => {
      const freshArc = newArcs[index];
      const offset = usageArcDashOffset(freshArc);
      // Copy class/opacity/r/dasharray first so level-* updates and the live
      // circle radius are already in place before the offset transitions.
      copySvgAttributes(arc, freshArc, new Set(["stroke-dashoffset"]));
      // Set the offset last so the browser keeps the previous computed value and
      // animates the CSS transition instead of snapping to the new depletion.
      const nextOffset = offset == null ? freshArc.getAttribute("stroke-dashoffset") : String(offset);
      arc.setAttribute("stroke-dashoffset", nextOffset || "0");
    });
    return true;
  }

  function renderUsageRings() {
    const bar = els.usageRingsBar;
    if (!bar) return;
    const accounts = Array.isArray(state.usageAccounts) ? state.usageAccounts : [];
    if (!accounts.length) {
      bar.innerHTML = "";
      return;
    }

    const html = renderUsageRingsHtml(accounts);
    const existing = Array.from(bar.querySelectorAll(".usage-ring-btn"));
    const sameOrder =
      existing.length === accounts.length &&
      existing.every(
        (button, index) =>
          String(button.dataset.accountId || "") ===
          String((accounts[index] && accounts[index].id) || "")
      );
    if (!sameOrder) {
      bar.innerHTML = html;
      return;
    }

    const template = document.createElement("template");
    template.innerHTML = html;
    const freshButtons = Array.from(template.content.querySelectorAll(".usage-ring-btn"));
    const patched =
      freshButtons.length === existing.length &&
      existing.every((button, index) => patchUsageRingButton(button, freshButtons[index]));
    if (!patched) bar.innerHTML = html;
  }

  function cancelUsageHoverHide() {
    if (usageHoverHideTimer !== null) {
      window.clearTimeout(usageHoverHideTimer);
      usageHoverHideTimer = null;
    }
  }

  function positionUsageHoverPopover(anchorEl) {
    const popover = els.usageHoverPopover;
    if (!popover || !anchorEl) return;
    const rect = anchorEl.getBoundingClientRect();
    const width = popover.offsetWidth;
    const height = popover.offsetHeight;
    if (!width || !height) return;

    const gap = 8;
    const margin = USAGE_VIEWPORT_MARGIN;
    const rightMargin = USAGE_VIEWPORT_RIGHT_MARGIN;
    const maxLeft = Math.max(margin, window.innerWidth - width - rightMargin);
    let left = rect.left + rect.width / 2 - width / 2;
    left = Math.min(Math.max(margin, left), maxLeft);

    let top = rect.bottom + gap;
    if (top + height > window.innerHeight - margin) {
      const above = rect.top - height - gap;
      top = above >= margin ? above : Math.max(margin, window.innerHeight - height - margin);
    }

    popover.style.left = `${Math.round(left)}px`;
    popover.style.top = `${Math.round(top)}px`;
  }

  function showUsageHoverPopover(button) {
    const popover = els.usageHoverPopover;
    if (!popover || !button) return;
    const account = findUsageAccount(button.dataset.accountId);
    if (!account) return;

    cancelUsageHoverHide();
    hoveredUsageAccountId = String(button.dataset.accountId || "");
    popover.innerHTML = renderUsagePopoverHtml(account);
    popover.classList.remove("hidden");
    popover.classList.add("is-open");
    popover.setAttribute("aria-hidden", "false");
    positionUsageHoverPopover(button);
  }

  function hideUsageHoverPopover() {
    cancelUsageHoverHide();
    hoveredUsageAccountId = null;
    const popover = els.usageHoverPopover;
    if (!popover) return;
    popover.classList.add("hidden");
    popover.classList.remove("is-open");
    popover.setAttribute("aria-hidden", "true");
    popover.innerHTML = "";
  }

  function scheduleUsageHoverHide() {
    cancelUsageHoverHide();
    usageHoverHideTimer = window.setTimeout(() => {
      usageHoverHideTimer = null;
      hideUsageHoverPopover();
    }, USAGE_HOVER_HIDE_MS);
  }

  function usageRingFromEventTarget(target) {
    if (!target || typeof target.closest !== "function") return null;
    const button = target.closest(".usage-ring-btn");
    if (!button || !els.usageRingsBar || !els.usageRingsBar.contains(button)) return null;
    return button;
  }

  function applyUsageSnapshot(snapshot) {
    state.usageAccounts =
      snapshot && Array.isArray(snapshot.accounts) ? snapshot.accounts : [];
    renderUsageRings();

    if (hoveredUsageAccountId === null) return;
    const hoveredAccount = findUsageAccount(hoveredUsageAccountId);
    if (!hoveredAccount) {
      hideUsageHoverPopover();
      return;
    }
    if (!els.usageHoverPopover) return;
    if (els.usageHoverPopover.classList.contains("hidden")) return;
    els.usageHoverPopover.innerHTML = renderUsagePopoverHtml(hoveredAccount);
    const anchorEl = findUsageRingButton(hoveredUsageAccountId);
    if (anchorEl) positionUsageHoverPopover(anchorEl);
  }

  async function fetchUsage(refresh = false) {
    try {
      const res = await fetch(`/api/usage${refresh ? "?refresh=1" : ""}`);
      if (!res.ok) return null;
      const snapshot = await res.json();
      applyUsageSnapshot(snapshot);
      return snapshot;
    } catch (_err) {
      // Quiet: the rings simply keep their last known values.
      return null;
    }
  }

  function applyExecutionState(data) {
    const version = Number(data.execution_version ?? -1);
    if (version < state.executionVersion) return;
    state.executionVersion = version;
    state.cancellable = Boolean(data.cancellable);
    state.executionChannels = data.execution_channels || {};
    state.runningRunId = data.running_run_id || "";
  }

  function applyState(data) {
    const nowMs = Date.now();
    state.repoName = data.repo_name || "";
    const nextRoot = data.repo_root || "";
    const projectChanged = Boolean(nextRoot && nextRoot !== state.repoRoot);
    if (projectChanged) {
      persistComposerDraft();
      restoreComposerDraft(nextRoot);
    }
    if (state.repoRoot && nextRoot !== state.repoRoot) {
      state.executionVersion = -1;
      state.queueMessageStatuses.clear();
      state.queueExpanded = false;
    }
    state.repoRoot = nextRoot;
    state.gitStatus = data.git_status || { branch: "", dirty: false, changed_count: 0 };
    state.runInProgress = Boolean(data.run_in_progress);
    state.configRequired = Boolean(data.config_required);
    applyExecutionState(data);
    state.runs = data.runs || [];
    state.activeRunId = data.active_run_id || "";
    state.activeRun = data.active_run || null;
    state.runProgress = data.run_progress ? { ...data.run_progress, _snapshotMs: nowMs } : null;
    const incomingAgents = data.agents || {};
    Object.values(incomingAgents).forEach((ag) => { ag._etaSnapshotMs = nowMs; });
    state.agents = incomingAgents;
    state.workerTemplate = data.worker_template || null;
    const incomingTeamNames = data.team_names || data.names;
    if (incomingTeamNames && typeof incomingTeamNames === "object") {
      state.teamNames = normalizeTeamNames(incomingTeamNames);
      state.teamNamesLoaded = true;
    }
    state.teamMessages = data.team_messages || [];
    state.pendingQueue = Array.isArray(data.pending_queue) ? data.pending_queue : [];
    if (!state.unreadByChannel.team) state.unreadByChannel.team = 0;
    reconcileComposerSnapshot();
    if (projectChanged) renderComposerAttachments();

    if (els.repoName) {
      els.repoName.textContent = state.repoName || "…";
      els.repoName.title = state.repoRoot || "";
    }

    if (state.activeChannel.startsWith("agent:")) {
      const aid = state.activeChannel.slice("agent:".length);
      if (!state.agents[aid]) state.activeChannel = "team";
    }

    syncTeamNamesControls();
    renderSidebar();
    renderMessages();
    renderQueueTray();
    updateComposerControls();
    updateRunActionControls();
    syncLiveClock();
    if (data.usage && typeof data.usage === "object") applyUsageSnapshot(data.usage);
  }

  async function fetchState(options = {}) {
    const seq = ++state.stateReadSeq;
    const revision = state.liveRevision;
    const epoch = options.epoch ?? state.connectionEpoch;
    const res = await fetch("/api/state", { cache: "no-store", signal: AbortSignal.timeout(8000) });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (!data || typeof data.repo_root !== "string" || !data.repo_root || typeof data.run_in_progress !== "boolean") {
      throw new Error("Respuesta de estado inválida");
    }
    if (epoch !== state.connectionEpoch) return false;
    if (seq < state.stateAppliedSeq || revision !== state.liveRevision) return false;
    state.stateAppliedSeq = seq;
    if (options.epoch !== undefined) state.executionVersion = -1;
    applyState(data);
    return true;
  }

  function composerDraftKey(root) {
    return `agent-team:composer:v1:${root}`;
  }

  function persistComposerDraft() {
    if (!state.repoRoot || !els.composerInput) return;
    const text = els.composerInput.value;
    const attachments = state.pendingAttachments.map(({ localId, status, fileName, size, kind, meta }) => ({
      localId, status, fileName, size, kind, meta: status === "ready" ? meta : null,
    }));
    try {
      const key = composerDraftKey(state.repoRoot);
      if (text || attachments.length || state.uncertainSend) {
        window.sessionStorage.setItem(key, JSON.stringify({ text, attachments, send: state.uncertainSend }));
      } else {
        window.sessionStorage.removeItem(key);
      }
    } catch (_err) {
      // Storage may be disabled; the in-page draft survives an SSE reconnect regardless.
    }
  }

  function restoreComposerDraft(root) {
    let saved = null;
    try {
      saved = JSON.parse(window.sessionStorage.getItem(composerDraftKey(root)) || "null");
    } catch (_err) {}
    if (state.repoRoot || saved) {
      state.pendingAttachments.forEach(revokeAttachmentPreview);
      const items = Array.isArray(saved?.attachments) ? saved.attachments : [];
      state.pendingAttachments = items.filter((item) => item && typeof item.localId === "string").map((item) => {
        const ready = item.status === "ready" && Boolean(item.meta?.id);
        return {
          ...item,
          status: ready ? "ready" : "error",
          error: ready ? "" : "Vuelve a adjuntarlo para enviarlo.",
          previewUrl: ready && item.kind === "image" && isSafeAttachmentUrl(item.meta.url) ? item.meta.url : "",
        };
      });
      const send = saved?.send;
      state.uncertainSend = send && typeof send.id === "string" && typeof send.text === "string" &&
        typeof send.channel === "string" && Array.isArray(send.attachmentIds) ? send : null;
      if (state.repoRoot || !els.composerInput.value) els.composerInput.value = String(saved?.text || "");
      autoGrowComposer();
    }
  }

  function reconcileComposerMessage(message) {
    const attempted = state.uncertainSend;
    const meta = message?.meta;
    if (!attempted || message?.sender_role !== "user" || message.channel !== attempted.channel ||
        meta?.client_message_id !== attempted.id) return;
    state.uncertainSend = null;
    if (els.composerInput.value === attempted.text) {
      els.composerInput.value = "";
      autoGrowComposer();
    }
    const ids = new Set(attempted.attachmentIds);
    state.pendingAttachments = state.pendingAttachments.filter((item) => {
      if (!ids.has(item.meta?.id)) return true;
      revokeAttachmentPreview(item);
      return false;
    });
    renderComposerAttachments();
  }

  function reconcileComposerSnapshot() {
    const attempted = state.uncertainSend;
    if (!attempted) return;
    const messages = attempted.channel === "team" ? state.teamMessages
      : state.agents[attempted.channel.slice(6)]?.direct_messages || [];
    const acknowledged = messages.find((message) => message.meta?.client_message_id === attempted.id);
    if (acknowledged) reconcileComposerMessage(acknowledged);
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
    persistComposerDraft();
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

  function activeQueueChannel() {
    if (state.activeChannel === "team") return "team";
    if (state.activeChannel.startsWith("agent:")) return state.activeChannel;
    return "";
  }

  function defaultComposerPlaceholder() {
    if (state.activeChannel.startsWith("agent:")) {
      const aid = state.activeChannel.slice("agent:".length);
      const ag = state.agents[aid] || null;
      return `Mensaje a ${ag ? cleanAgentTitle(ag) : aid}…`;
    }
    return "Escribe al equipo…";
  }

  function updateComposerPlaceholder() {
    if (!els.composerInput) return;
    els.composerInput.placeholder = composerExecution().cancellable
      ? "Escribe otra tarea para dejarla en espera…"
      : defaultComposerPlaceholder();
  }

  function queueItemText(item) {
    return String((item && (item.preview || item.content)) || "")
      .replace(/\s+/g, " ")
      .trim();
  }

  function renderQueueTray() {
    const tray = els.queueTray;
    if (!tray) return;
    const channel = activeQueueChannel();
    const allItems = Array.isArray(state.pendingQueue) ? state.pendingQueue : [];
    const items = channel
      ? allItems.filter((item) => item && item.channel === channel)
      : [];
    if (!items.length) {
      state.queueExpanded = false;
      tray.classList.add("hidden");
      tray.innerHTML = "";
      return;
    }

    const rows = items
      .map((item, index) => {
        const text = queueItemText(item) || "Tarea sin texto";
        const attachments = Number(item.attachments_count || 0);
        const attachmentHtml =
          attachments > 0 ? `<span class="queue-item-att">📎 ${esc(attachments)}</span>` : "";
        return `
          <div class="queue-item">
            <span class="queue-item-pos">${index + 1}</span>
            <span class="queue-item-text">${esc(text)}</span>
            ${attachmentHtml}
            <button class="queue-item-remove" type="button" data-queue-remove="${esc(item.id)}" title="Quitar de la cola" aria-label="Quitar de la cola">×</button>
          </div>`;
      })
      .join("");

    tray.innerHTML = `
      <div class="queue-tray-head">
        <span class="queue-tray-title">En espera (${items.length})</span>
        <button class="queue-clear-btn" type="button" data-queue-toggle aria-expanded="${state.queueExpanded}">
          ${state.queueExpanded ? "Ocultar cola" : "Gestionar cola"}
        </button>
        <button class="queue-clear-btn" type="button" data-queue-clear>Vaciar cola</button>
      </div>
      <div class="queue-tray-list" ${state.queueExpanded ? "" : "hidden"}>${rows}</div>`;
    tray.classList.remove("hidden");
  }

  async function removeQueuedItem(itemId) {
    const id = String(itemId || "").trim();
    if (!id) return;
    try {
      const res = await fetch(`/api/queue/${encodeURIComponent(id)}`, { method: "DELETE" });
      const data = await res.json().catch(() => ({}));
      if (Array.isArray(data.queue)) {
        state.pendingQueue = data.queue;
        renderQueueTray();
      }
      if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
    } catch (err) {
      toast(`No se pudo quitar de la cola: ${err && err.message ? err.message : err}`, "error");
    }
  }

  async function clearActiveQueue() {
    const channel = activeQueueChannel();
    if (!channel) return;
    try {
      const res = await fetch(`/api/queue?channel=${encodeURIComponent(channel)}`, {
        method: "DELETE",
      });
      const data = await res.json().catch(() => ({}));
      const remaining = (Array.isArray(state.pendingQueue) ? state.pendingQueue : []).filter(
        (item) => !item || item.channel !== channel
      );
      if (Array.isArray(data.queue)) state.pendingQueue = [...remaining, ...data.queue];
      else state.pendingQueue = remaining;
      renderQueueTray();
      if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
    } catch (err) {
      toast(`No se pudo vaciar la cola: ${err && err.message ? err.message : err}`, "error");
    }
  }

  function composerExecution(channel = state.activeChannel) {
    return state.executionChannels[channel] || {};
  }

  async function cancelActiveExecution() {
    const channel = state.activeChannel;
    const { cancellable, cancelling } = composerExecution(channel);
    if (state.connection !== "ready" || !cancellable || cancelling || state.pendingCancels.has(channel)) return;
    const runId = channel === "team" ? state.runningRunId : "";
    const path = runId ? `/api/runs/${encodeURIComponent(runId)}/cancel` : "/api/cancel";
    state.pendingCancels.add(channel);
    updateComposerControls();
    try {
      const res = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ channel, clear_queue: false }),
        signal: AbortSignal.timeout(8000),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      if (!data.cancelled) toast("Ya no había una ejecución activa en ese destino.", "info");
    } catch (_err) {
      toast("No se pudo confirmar la cancelación. Consultando el estado del servidor…", "warning");
    } finally {
      // Keep the local pending marker until a fresh GET (or disconnect) takes over.
      await refreshConnectionState({ quiet: true });
      state.pendingCancels.delete(channel);
      updateComposerControls();
    }
  }

  function updateComposerControls() {
    if (!els.sendBtn) return;
    const uploading = state.pendingAttachments.some((item) => item.status === "uploading");
    const blocked = Boolean(state.configRequired);
    els.teamConfigNotice?.classList.toggle("hidden", !blocked);
    if (els.composerForm) els.composerForm.inert = blocked;
    const disconnected = Boolean(state.connection && state.connection !== "ready");
    const busy = Boolean(state.sending || state.uncertainSend) || uploading || blocked || disconnected;
    const execution = composerExecution();
    const executionActive = Boolean(execution.cancellable);
    const hasDraft =
      Boolean(els.composerInput && String(els.composerInput.value || "").trim()) ||
      state.pendingAttachments.length > 0;

    if (executionActive) {
      const cancelling = execution.cancelling || state.pendingCancels.has(state.activeChannel);
      const stopLabel = disconnected ? "Esperando conexión" : cancelling ? "Deteniendo…" : "Detener ejecución";
      els.sendBtn.classList.add("is-stop");
      els.sendBtn.classList.toggle("is-cancelling", cancelling);
      els.sendBtn.type = "button";
      els.sendBtn.dataset.mode = "stop";
      els.sendBtn.disabled = cancelling || disconnected;
      els.sendBtn.title = stopLabel;
      els.sendBtn.setAttribute("aria-label", stopLabel);
    } else {
      els.sendBtn.classList.remove("is-stop", "is-cancelling");
      els.sendBtn.type = "submit";
      els.sendBtn.dataset.mode = "send";
      els.sendBtn.disabled = busy;
      const sendLabel = disconnected
        ? "Esperando conexión"
        : state.uncertainSend && !state.sending
          ? "Revisa primero el envío anterior"
          : state.sending
            ? "Enviando…"
            : uploading ? "Esperando a que suban los adjuntos" : "Enviar";
      els.sendBtn.title = sendLabel;
      els.sendBtn.setAttribute("aria-label", sendLabel);
    }

    if (els.queueSendBtn) {
      const showQueue =
        executionActive &&
        hasDraft &&
        !busy &&
        state.activeChannel !== "worker_template";
      els.queueSendBtn.classList.toggle("hidden", !showQueue);
      els.queueSendBtn.disabled = busy;
    }

    updateComposerPlaceholder();
    updateRunActionControls();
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
    persistComposerDraft();
    updateComposerControls();
  }

  function removePendingAttachment(localId) {
    const index = state.pendingAttachments.findIndex((item) => item.localId === localId);
    if (index < 0) return;
    revokeAttachmentPreview(state.pendingAttachments[index]);
    state.pendingAttachments.splice(index, 1);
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
    if (state.connection !== "ready") {
      toast("Espera a que vuelva la conexión para añadir archivos.", "warning");
      return [];
    }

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
    const browserLang = typeof navigator !== "undefined" && navigator.language ? String(navigator.language) : "";
    const docLang =
      typeof document !== "undefined" && document.documentElement && document.documentElement.lang
        ? String(document.documentElement.lang)
        : "";
    return browserLang || docLang || DEFAULT_VOICE_LANG;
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

  function isComposerAddMenuOpen() {
    return Boolean(
      els.composerAddMenu &&
      !els.composerAddMenu.classList.contains("hidden") &&
      !els.composerAddMenu.hidden
    );
  }

  function openComposerAddMenu() {
    if (!els.composerAddMenu) return;
    els.composerAddMenu.classList.remove("hidden");
    els.composerAddMenu.hidden = false;
    if (els.composerAddBtn) els.composerAddBtn.setAttribute("aria-expanded", "true");
  }

  function closeComposerAddMenu() {
    if (els.composerAddMenu) {
      els.composerAddMenu.classList.add("hidden");
      els.composerAddMenu.hidden = true;
    }
    if (els.composerAddBtn) els.composerAddBtn.setAttribute("aria-expanded", "false");
  }

  function toggleComposerAddMenu() {
    if (isComposerAddMenuOpen()) closeComposerAddMenu();
    else openComposerAddMenu();
  }

  function initMultimodalComposer() {
    renderComposerAttachments();

    on(els.composerAddBtn, "click", (ev) => {
      ev.stopPropagation();
      toggleComposerAddMenu();
    });
    on(els.menuAttachLocalBtn, "click", () => {
      closeComposerAddMenu();
      if (els.attachmentInput) els.attachmentInput.click();
    });
    on(document, "click", (ev) => {
      if (!isComposerAddMenuOpen()) return;
      const target = ev.target;
      if (
        (els.composerAddMenu && els.composerAddMenu.contains(target)) ||
        (els.composerAddBtn && els.composerAddBtn.contains(target))
      ) {
        return;
      }
      closeComposerAddMenu();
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

  // ---------------------------------------------------------------- Auto-apply & live reload
  function composerHasUnsentDraft() {
    return Boolean(els.composerInput && String(els.composerInput.value || "").trim()) ||
      state.pendingAttachments.length > 0 || state.sending || Boolean(state.uncertainSend);
  }

  function shortCommitSha(value) {
    const sha = String(value || "").trim();
    return sha ? sha.slice(0, 7) : "";
  }

  function autoMergeBranch(payload) {
    const p = payload || {};
    return String(p.target_branch || p.merged_to_branch || p.branch || p.branch_to_push || "").trim();
  }

  function autoMergeSha(payload) {
    const p = payload || {};
    return shortCommitSha(p.commit_sha || p.merge_commit_sha || p.commit);
  }

  function autoApplyError(payload) {
    const raw = String((payload && (payload.error || payload.message)) || "").trim();
    if (!raw) return "";
    return raw.length > 160 ? `${raw.slice(0, 159)}…` : raw;
  }

  function cancelAutoReload() {
    if (state.autoReloadTimer) {
      window.clearTimeout(state.autoReloadTimer);
      state.autoReloadTimer = null;
    }
  }

  function clearAutoReloadNotice() {
    if (state.autoReloadNoticeEl) {
      state.autoReloadNoticeEl.remove();
      state.autoReloadNoticeEl = null;
    }
  }

  function showManualReloadNotice(payload, reason) {
    const branch = autoMergeBranch(payload);
    const sha = autoMergeSha(payload);
    const target = branch ? ` en ${branch}` : "";
    const suffix = sha ? ` (${sha})` : "";
    const detail =
      reason === "draft"
        ? "Tienes un borrador o un envío pendiente. Recarga cuando termines."
        : "Recarga cuando quieras para ver la interfaz actualizada.";
    cancelAutoReload();
    clearAutoReloadNotice();
    state.autoReloadNoticeEl = toast(`Cambios aplicados${target}${suffix}. ${detail}`, "warning", {
      duration: 0,
      actionLabel: "Recargar ahora",
      onAction: () => {
        state.autoReloadNoticeEl = null;
        window.location.reload();
      },
    });
  }

  function scheduleAutoReload(payload) {
    if (state.autoReloadTimer) return;
    if (composerHasUnsentDraft()) {
      showManualReloadNotice(payload, "draft");
      return;
    }
    state.autoReloadTimer = window.setTimeout(() => {
      state.autoReloadTimer = null;
      if (composerHasUnsentDraft()) {
        showManualReloadNotice(payload, "draft");
        return;
      }
      window.location.reload();
    }, AUTO_RELOAD_DELAY_MS);
  }

  function handleRunAutoMerged(payload) {
    const p = payload || {};
    const branch = autoMergeBranch(p);
    const sha = autoMergeSha(p);
    const target = branch ? ` en ${branch}` : "";
    const suffix = sha ? ` (${sha})` : "";
    fetchState().catch(() => {});
    if (composerHasUnsentDraft()) {
      showManualReloadNotice(p, "draft");
      return;
    }
    if (p.reload_recommended === false) {
      showManualReloadNotice(p, "manual");
      return;
    }
    if (state.autoReloadTimer) return;
    clearAutoReloadNotice();
    toast(`Cambios aplicados${target}${suffix}. Actualizando interfaz…`, "success", {
      duration: AUTO_RELOAD_TOAST_MS,
    });
    scheduleAutoReload(p);
  }

  function handleRunAutoMergeFailed(payload) {
    const p = payload || {};
    const branch = String(p.target_branch || p.integration_branch || "").trim();
    const where = branch ? ` en ${branch}` : "";
    const detail = autoApplyError(p);
    const message = detail
      ? `No se pudieron aplicar los cambios automáticamente${where}. ${detail}`
      : `No se pudieron aplicar los cambios automáticamente${where}. La rama de integración queda disponible para fusionarla manualmente.`;
    toast(message, "error", { duration: 6500 });
    fetchState().catch(() => {});
  }

  function handleRunAutoPushed(payload) {
    const p = payload || {};
    const branch = String(p.branch || p.branch_to_push || p.target_branch || "").trim();
    const remote = String(p.remote || "origin").trim() || "origin";
    toast(branch ? `Rama ${branch} publicada en ${remote}.` : `Rama publicada en ${remote}.`, "success");
    fetchState().catch(() => {});
  }

  function handleRunAutoPushFailed(payload) {
    const p = payload || {};
    const branch = String(p.branch || p.branch_to_push || p.target_branch || "").trim();
    const remote = String(p.remote || "").trim();
    const detail = autoApplyError(p);
    const remoteText = remote ? ` en ${remote}` : "";
    const message = detail
      ? `No se pudo publicar la rama${branch ? ` ${branch}` : ""}${remoteText}. ${detail}`
      : `No se pudo publicar la rama${branch ? ` ${branch}` : ""}${remoteText}.`;
    toast(message, "error", { duration: 6500 });
    fetchState().catch(() => {});
  }

  // ---------------------------------------------------------------- SSE
  function setConnection(status) {
    if (state.connection === status) return;
    state.connection = status;
    updateComposerControls();
  }

  function cancelConnectionTimer() {
    window.clearTimeout(state.connectionTimer);
    state.connectionTimer = null;
  }

  async function refreshConnectionState({ quiet = false } = {}) {
    const es = state.eventSource;
    if (!es || es.readyState !== 1) {
      setConnection("reconnecting");
      return false;
    }
    cancelConnectionTimer();
    const epoch = ++state.connectionEpoch;
    if (!quiet || state.connection !== "ready") setConnection("syncing");
    try {
      const updated = await fetchState({ epoch });
      if (epoch !== state.connectionEpoch || es !== state.eventSource) return false;
      if (!updated) {
        setConnection("syncing");
        state.connectionTimer = window.setTimeout(refreshConnectionState, 150);
        return false;
      }
      setConnection("ready");
      return true;
    } catch (_err) {
      if (epoch === state.connectionEpoch && es === state.eventSource) {
        setConnection("reconnecting");
        state.connectionTimer = window.setTimeout(refreshConnectionState, 1200);
      }
      return false;
    }
  }

  function connectSSE() {
    cancelConnectionTimer();
    state.connectionEpoch += 1;
    if (state.eventSource) {
      state.eventSource.close();
      setConnection("reconnecting");
    }
    const es = new EventSource("/api/events");
    state.eventSource = es;
    es.onopen = () => {
      if (es !== state.eventSource) return;
      if (state.connection === "reconnecting") {
        // The authoritative snapshot replaces completed turns; don't concatenate old partial text.
        state.liveStreams = {};
      }
      refreshConnectionState();
      fetchUsage(false);
    };
    es.onerror = () => {
      if (es !== state.eventSource) return;
      cancelConnectionTimer();
      state.connectionEpoch += 1;
      setConnection("reconnecting");
      // EventSource normally reconnects itself. CLOSED is terminal, e.g. after a failed HTTP handshake.
      if (es.readyState === 2) state.connectionTimer = window.setTimeout(connectSSE, 1500);
    };

    const handle = (type, fn) => {
      es.addEventListener(type, (ev) => {
        if (es !== state.eventSource) return;
        try { fn(JSON.parse(ev.data).payload || {}); } catch (_e) {}
      });
    };

    handle("agent_registered", (p) => {
      state.agents[p.agent_id] = { ...(state.agents[p.agent_id] || {}), ...p, _etaSnapshotMs: Date.now() };
      renderSidebar();
      if (state.activeChannel === `agent:${p.agent_id}`) renderMessages();
      updateComposerControls();
      syncLiveClock();
    });

    handle("agent_status", (p) => {
      const ag = state.agents[p.agent_id];
      if (!ag) return;
      ag.status = p.status;
      if (p.status_detail) ag.status_detail = p.status_detail;
      if (p.phase !== undefined) ag.phase = p.phase;
      if (p.attempt !== undefined) ag.attempt = p.attempt;
      if (p.max_attempts !== undefined) ag.max_attempts = p.max_attempts;
      if (p.started_at !== undefined) ag.started_at = p.started_at;
      if (p.phase_started_at !== undefined) ag.phase_started_at = p.phase_started_at;
      if (p.finished_at !== undefined) ag.finished_at = p.finished_at;
      if (p.last_activity_at !== undefined) ag.last_activity_at = p.last_activity_at;
      if (p.duration_seconds !== undefined) ag.duration_seconds = p.duration_seconds;
      if (p.expected_seconds !== undefined) ag.expected_seconds = p.expected_seconds;
      if (p.remaining_seconds !== undefined) ag.remaining_seconds = p.remaining_seconds;
      if (p.overtime !== undefined) ag.overtime = p.overtime;
      if (p.file_stats !== undefined) ag.file_stats = p.file_stats;
      if (p.usage) ag.usage = p.usage;
      if (!isActiveStatus(p.status)) {
        for (const key of Object.keys(state.liveStreams)) {
          if (key.endsWith("::" + p.agent_id)) delete state.liveStreams[key];
        }
        if (state.activeChannel === "team") renderMessages();
      }
      ag._etaSnapshotMs = Date.now();
      renderSidebar();
      updateRunActionControls();
      if (state.activeChannel === `agent:${p.agent_id}`) renderMessages();
      updateComposerControls();
      syncLiveClock();
    });

    handle("agent_tool", (p) => {
      const ag = state.agents[p.agent_id];
      if (!ag) return;
      ag.tool_log = ag.tool_log || [];
      ag.tool_log.push(p);
      if (ag.tool_log.length > 100) ag.tool_log = ag.tool_log.slice(-100);
      if (p.activity) {
        ag.activity_log = ag.activity_log || [];
        ag.activity_log.push(p.activity);
        if (ag.activity_log.length > 60) ag.activity_log = ag.activity_log.slice(-60);
      }
      if (Array.isArray(p.plan_steps)) ag.plan_steps = p.plan_steps;
      if (p.file_stats) ag.file_stats = p.file_stats;
      if (p.last_activity_at) ag.last_activity_at = p.last_activity_at;
      if (p.expected_seconds !== undefined) ag.expected_seconds = p.expected_seconds;
      if (p.remaining_seconds !== undefined) ag.remaining_seconds = p.remaining_seconds;
      if (p.overtime !== undefined) ag.overtime = p.overtime;
      ag._etaSnapshotMs = Date.now();
      renderSidebar();
      if (state.activeChannel === `agent:${p.agent_id}`) renderMessages();
      syncLiveClock();
    });

    handle("agent_activity", (p) => {
      // Two payload shapes share this event name: the per-agent bubble
      // (`agent`/`role`/`state`/`detail`/`ts`) and the activity-log entry
      // (`agent_id`/`entry`) consumed by the worker progress block.
      if (p && p.state) applyAgentActivity(p);
      const ag = state.agents[p.agent_id];
      if (!ag || !p.entry) return;
      ag.activity_log = ag.activity_log || [];
      ag.activity_log.push(p.entry);
      if (ag.activity_log.length > 60) ag.activity_log = ag.activity_log.slice(-60);
      if (p.entry.timestamp) ag.last_activity_at = p.entry.timestamp;
      if (state.activeChannel === `agent:${p.agent_id}`) renderMessages();
    });

    handle("agent_plan", (p) => {
      const ag = state.agents[p.agent_id];
      if (!ag || !Array.isArray(p.steps)) return;
      ag.plan_steps = p.steps;
      if (p.expected_seconds !== undefined) ag.expected_seconds = p.expected_seconds;
      if (p.remaining_seconds !== undefined) ag.remaining_seconds = p.remaining_seconds;
      if (p.overtime !== undefined) ag.overtime = p.overtime;
      if (p.last_activity_at) ag.last_activity_at = p.last_activity_at;
      ag._etaSnapshotMs = Date.now();
      renderSidebar();
      if (state.activeChannel === `agent:${p.agent_id}`) renderMessages();
    });

    handle("agent_reasoning", (p) => {
      const ag = state.agents[p.agent_id];
      if (!ag || !p.delta) return;
      state.liveReasoningByAgent[p.agent_id] = (state.liveReasoningByAgent[p.agent_id] || "") + p.delta;
      ag.last_activity_at = new Date().toISOString();
      if (state.activeChannel === `agent:${p.agent_id}`) {
        const body = els.messageStream.querySelector(".wp-reasoning[open] .wp-reasoning-body");
        if (body) body.textContent = state.liveReasoningByAgent[p.agent_id];
      }
    });

    handle("agent_heartbeat", (p) => {
      const ag = state.agents[p.agent_id];
      if (!ag) return;
      if (p.last_activity_at) ag.last_activity_at = p.last_activity_at;
    });

    handle("task_attempt", (p) => {
      const ag = state.agents[p.agent_id];
      if (!ag) return;
      if (Array.isArray(p.attempts)) ag.attempts = p.attempts;
      else if (p.attempt) {
        ag.attempts = ag.attempts || [];
        ag.attempts.push(p.attempt);
      }
      if (p.file_stats) ag.file_stats = p.file_stats;
      if (p.duration_seconds !== undefined) ag.duration_seconds = p.duration_seconds;
      renderSidebar();
      if (state.activeChannel === `agent:${p.agent_id}`) renderMessages();
    });

    handle("run_progress", (p) => {
      state.runProgress = { ...p, _snapshotMs: Date.now() };
      renderRunStrip();
      updateComposerControls();
      syncLiveClock();
    });

    handle("execution_state", (payload) => {
      state.liveRevision += 1;
      applyExecutionState(payload);
      if (state.connection === "ready") updateComposerControls();
      // The final run_status event can precede release of the cancellation lane.
      // Refresh after release so a completed or failed run does not stay "in progress".
      if (!payload.execution_channels?.team?.cancellable && state.runInProgress) fetchState().catch(() => {});
    });

    handle("queue_update", (payload) => {
      state.pendingQueue = Array.isArray(payload.queue) ? payload.queue : [];
      renderQueueTray();
      renderMessages();
    });

    handle("queue_message_status", (payload) => {
      state.queueMessageStatuses.set(payload.message_id, payload.status);
      if (state.queueMessageStatuses.size > 400) state.queueMessageStatuses.delete(state.queueMessageStatuses.keys().next().value);
      const channel = String(payload.channel || "");
      const messages = channel === "team" ? state.teamMessages
        : state.agents[channel.slice("agent:".length)]?.direct_messages;
      const msg = messages?.find((row) => row.id === payload.message_id);
      if (msg) msg.meta = { ...msg.meta, queue_status: payload.status };
      if (state.activeChannel === channel) renderMessages();
    });

    handle("agent_text", (p) => {
      const key = `${p.channel}::${p.agent_id}`;
      if (!state.liveStreams[key]) state.liveStreams[key] = { text: "" };
      state.liveStreams[key].text += p.delta || "";
      const ag = state.agents[p.agent_id];
      if (ag) ag.last_activity_at = new Date().toISOString();
      if (state.activeChannel === p.channel) renderMessages();
    });

    handle("chat_message", (msg) => {
      state.liveRevision += 1;
      reconcileComposerMessage(msg);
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

    handle("usage_update", (p) => {
      applyUsageSnapshot(p);
    });

    handle("run_status", (p) => {
      state.liveRevision += 1;
      const status = String(p.status || "").toLowerCase();
      if (["done", "completed", "cancelled", "failed", "error", "idle"].includes(status)) {
        clearAgentActivity();
      }
      updateComposerControls();
      if (state.connection === "ready" && !p.action) {
        if (status === "completed") toast("Cambios listos en worktrees", "success");
        else if (status === "cancelled") toast("Ejecución cancelada", "warning");
        else if (status === "failed" || status === "error") toast("Algunas tareas en worktrees fallaron", "error");
      }
      fetchState().catch(() => {});
      fetchUsage(false);
    });

    handle("run_auto_merged", handleRunAutoMerged);
    handle("run_auto_merge_failed", handleRunAutoMergeFailed);
    handle("run_auto_pushed", handleRunAutoPushed);
    handle("run_auto_push_failed", handleRunAutoPushFailed);

    handle("team_names_updated", (p) => {
      applyTeamNames(p);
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
      state.liveReasoningByAgent = {};
      state.expandedActivityByAgent = {};
      state.runStripExpanded = false;
      state.activeChannel = "team";
      state.unreadByChannel = { team: 0 };
      modelsState.discovered = {};
      clearAgentActivity();
      fetchState().catch(() => {}).then(() => connectSSE());
    });
  }

  // ---------------------------------------------------------------- Workspace refresh
  async function refreshWorkspaceAfterProjectSwitch(nextState) {
    state.liveStreams = {};
    state.liveReasoningByAgent = {};
    state.queueExpanded = false;
    state.expandedActivityByAgent = {};
    state.runStripExpanded = false;
    state.activeChannel = "team";
    state.unreadByChannel = { team: 0 };
    modelsState.discovered = {};
    clearAgentActivity();
    if (nextState) {
      applyState(nextState);
    } else {
      await fetchState();
    }
    connectSSE();
  }

  // ---------------------------------------------------------------- Project picker
  let projectSwitchPending = false;

  function setProjectError(message = "") {
    els.projectPickerError.textContent = message;
    els.projectPickerError.classList.toggle("hidden", !message);
  }

  function projectSwitchAllowed() {
    return !state.runInProgress && !state.cancellable && !state.sending && !state.pendingQueue.length;
  }

  async function openProjectPicker() {
    if (els.projectPicker.open) return;
    closeModelPopover();
    closeComposerAddMenu();
    els.projectPicker.showModal();
    setProjectError();
    els.projectPickerList.textContent = "Cargando proyectos…";
    try {
      const res = await fetch("/api/projects");
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "No se pudieron cargar los proyectos.");
      const projects = new Map();
      for (const entry of [...(data.siblings || []), ...(data.recent || [])]) {
        if (entry?.path && entry.path !== data.active?.path) projects.set(entry.path, entry);
      }
      const list = els.projectPickerList;
      list.replaceChildren();
      if (data.active?.name) {
        const current = document.createElement("p");
        current.textContent = "Proyecto actual: " + data.active.name;
        list.append(current);
      }
      for (const [path, entry] of projects) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn-ghost project-picker-row";
        btn.dataset.projectPath = path;
        btn.textContent = (entry.name || path) + " · " + path;
        list.append(btn);
      }
      if (!projects.size) {
        const note = document.createElement("p");
        note.textContent = "No hay otros proyectos recientes. Abre una carpeta o un repositorio de GitHub.";
        list.append(note);
      }
    } catch (err) {
      els.projectPickerList.textContent = "";
      setProjectError(err.message || String(err));
    }
  }

  async function openLocalProject(path) {
    if (!path || projectSwitchPending) return;
    if (!projectSwitchAllowed()) {
      setProjectError("Termina o detén la ejecución y revisa la cola antes de cambiar de proyecto.");
      return;
    }
    projectSwitchPending = true;
    els.openLocalProjectBtn.disabled = true;
    setProjectError();
    try {
      const res = await fetch("/api/projects/select", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "No se pudo abrir la carpeta.");
      els.projectPicker.close();
      await refreshWorkspaceAfterProjectSwitch(data.state);
      toast("Proyecto abierto: " + (data.project?.name || path), "success");
    } catch (err) {
      setProjectError(err.message || String(err));
    } finally {
      projectSwitchPending = false;
      els.openLocalProjectBtn.disabled = false;
    }
  }

  on(els.repoName, "click", openProjectPicker);
  on(els.closeProjectPicker, "click", () => els.projectPicker.close());
  on(els.projectPickerList, "click", (ev) => {
    const button = ev.target.closest("[data-project-path]");
    if (button) openLocalProject(button.dataset.projectPath);
  });
  on(els.openLocalProjectForm, "submit", (ev) => {
    ev.preventDefault();
    openLocalProject(els.localProjectPath.value.trim());
  });
  on(els.openProjectFromGithubBtn, "click", () => {
    if (!projectSwitchAllowed()) {
      setProjectError("Termina o detén la ejecución y revisa la cola antes de cambiar de proyecto.");
      return;
    }
    els.projectPicker.close();
    openGithubRepoModal();
  });

  // ---------------------------------------------------------------- GitHub Repo Modal
  let githubRepoSubmitting = false;

  function showGithubRepoError(msg) {
    if (!els.githubRepoError) return;
    els.githubRepoError.textContent = msg || "No se pudo clonar el repositorio.";
    els.githubRepoError.classList.remove("hidden");
    els.githubRepoError.hidden = false;
  }

  function hideGithubRepoError() {
    if (!els.githubRepoError) return;
    els.githubRepoError.textContent = "";
    els.githubRepoError.classList.add("hidden");
    els.githubRepoError.hidden = true;
  }

  function openGithubRepoModal() {
    hideGithubRepoError();
    if (els.githubRepoModal) {
      els.githubRepoModal.classList.remove("hidden");
      els.githubRepoModal.hidden = false;
    }
    if (els.githubRepoInput) els.githubRepoInput.focus();
  }

  function closeGithubRepoModal() {
    if (els.githubRepoModal) {
      els.githubRepoModal.classList.add("hidden");
      els.githubRepoModal.hidden = true;
    }
    hideGithubRepoError();
  }

  // ---------------------------------------------------------------- Wiring
  autoGrowComposer();

  syncSidebarAvailability();
  on(els.toggleSidebarBtn, "click", toggleSidebarPane);
  on(els.drawerBackdrop, "click", closeDrawers);
  on(els.teamChannelBtn, "click", () => selectChannel("team"));

  on(els.messageStream, "scroll", updateScrollButton, { passive: true });
  on(els.scrollToBottomBtn, "click", () => { state.suppressScrollButtonUntil = Date.now() + 700; scrollToBottom(true); });

  on(els.runProgressToggle, "click", () => {
    state.runStripExpanded = !state.runStripExpanded;
    renderRunStrip();
  });

  on(els.runStripTasks, "click", (ev) => {
    const btn = ev.target && ev.target.closest ? ev.target.closest("[data-jump-agent]") : null;
    if (!btn) return;
    selectChannel(`agent:${btn.dataset.jumpAgent}`);
  });

  on(els.messageStream, "click", (ev) => {
    const runBtn = ev.target?.closest?.("[data-open-run-diff]");
    if (runBtn) {
      openDiffModal({ type: "run", runId: runBtn.dataset.openRunDiff });
      return;
    }
    const diffBtn = ev.target && ev.target.closest ? ev.target.closest("[data-open-diff]") : null;
    if (diffBtn) {
      openDiffModal({ type: "agent", agentId: diffBtn.dataset.openDiff });
      return;
    }
    const actBtn = ev.target && ev.target.closest ? ev.target.closest("[data-toggle-act]") : null;
    if (actBtn) {
      const aid = actBtn.dataset.toggleAct;
      state.expandedActivityByAgent[aid] = !state.expandedActivityByAgent[aid];
      renderMessages();
      return;
    }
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

  on(els.composerInput, "input", () => {
    autoGrowComposer();
    persistComposerDraft();
    updateMentionPopover();
    updateComposerControls();
  });
  on(els.composerInput, "blur", () => window.setTimeout(hideMentionPopover, 120));
  on(els.mentionPopover, "mousedown", (ev) => {
    const btn = ev.target && ev.target.closest ? ev.target.closest(".mention-item") : null;
    if (!btn) return;
    ev.preventDefault();
    const item = mention.items[Number(btn.dataset.index)];
    if (item) insertMention(item);
  });

  on(els.sendBtn, "click", (event) => {
    if (!els.sendBtn || els.sendBtn.dataset.mode !== "stop") return;
    event.preventDefault();
    event.stopPropagation();
    cancelActiveExecution();
  });

  on(els.queueSendBtn, "click", () => {
    if (els.composerForm) els.composerForm.requestSubmit();
  });

  on(els.queueTray, "click", (ev) => {
    const target = ev.target;
    const removeBtn = target && target.closest ? target.closest("[data-queue-remove]") : null;
    if (removeBtn) {
      ev.preventDefault();
      removeQueuedItem(removeBtn.dataset.queueRemove || "");
      return;
    }
    const toggleBtn = target?.closest?.("[data-queue-toggle]");
    if (toggleBtn) {
      state.queueExpanded = !state.queueExpanded;
      renderQueueTray();
      els.queueTray.querySelector("[data-queue-toggle]")?.focus();
      return;
    }
    const clearBtn = target && target.closest ? target.closest("[data-queue-clear]") : null;
    if (clearBtn) {
      ev.preventDefault();
      clearActiveQueue();
    }
  });

  async function submitComposer(ev) {
    ev.preventDefault();
    if (state.connection !== "ready" || state.sending || state.uncertainSend || state.configRequired) return;

    const text = els.composerInput.value;
    const content = text.trim();
    const pending = state.pendingAttachments;
    if (pending.some((item) => item.status === "uploading")) {
      toast("Espera a que terminen de subirse los adjuntos antes de enviar.", "warning");
      return;
    }
    if (pending.some((item) => item.status === "error")) {
      toast("Quita los adjuntos con error o vuelve a adjuntarlos.", "warning");
      return;
    }
    const attachmentIds = pending.filter((item) => item.status === "ready" && item.meta?.id).map((a) => a.meta.id);
    if (!content && !attachmentIds.length) return;
    const channel = state.activeChannel;
    if (channel === "worker_template") return;

    stopDictation();
    hideMentionPopover();
    state.forceScroll = true;
    state.sending = true;
    const attempt = {
      id: globalThis.crypto?.randomUUID?.() || `chat-${Date.now()}-${Math.random().toString(36).slice(2)}`,
      channel, text, attachmentIds,
    };
    state.uncertainSend = attempt;
    persistComposerDraft();
    updateComposerControls();
    let refreshAfterSend = false;

    try {
      const url = channel === "team"
        ? "/api/chat/team"
        : `/api/chat/agent/${encodeURIComponent(channel.slice("agent:".length))}`;
      const body = {
        content,
        attachments: attachmentIds,
        client_message_id: attempt.id,
        ...(channel === "team" ? { allow_delegation: true, auto_execute: true } : {}),
      };
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(10000),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (res.status >= 400 && res.status < 500 && res.status !== 408 && state.uncertainSend === attempt) {
          state.uncertainSend = null;
          toast(`El servidor rechazó el envío: ${data.error || `HTTP ${res.status}`}`, "error");
          return;
        }
        throw new Error(data.error || `HTTP ${res.status}`);
      }
      // A stream event may already have confirmed this POST before its response arrives.
      reconcileComposerMessage(data.message);
      if (state.uncertainSend === attempt) throw new Error("Falta confirmación del mensaje");
      if (Array.isArray(data.queue)) {
        state.pendingQueue = data.queue;
        renderQueueTray();
      }
      if (data.queued === true) {
        toast("Tarea añadida a la cola de espera", "success");
      } else {
        refreshAfterSend = true;
      }
    } catch (_err) {
      // The server might have accepted the send before the connection dropped. Don't replay it.
      if (state.uncertainSend === attempt) {
        toast("El borrador se conserva. Buscando confirmación del envío…", "warning");
        refreshConnectionState();
      }
    } finally {
      state.sending = false;
      persistComposerDraft();
      updateComposerControls();
      if (refreshAfterSend) fetchState().catch(() => {});
    }
  }

  on(els.composerForm, "submit", submitComposer);
  on(els.acknowledgeSendBtn, "click", () => {
    if (state.connection !== "ready" || state.sending || !state.uncertainSend) return;
    state.uncertainSend = null;
    persistComposerDraft();
    updateComposerControls();
    els.composerInput.focus();
  });

  on(els.closeGithubRepoModalBtn, "click", closeGithubRepoModal);
  on(els.cancelGithubRepoModalBtn, "click", closeGithubRepoModal);
  on(els.githubRepoModal, "click", (ev) => { if (ev.target === els.githubRepoModal) closeGithubRepoModal(); });
  on(els.githubRepoForm, "submit", async (ev) => {
    ev.preventDefault();
    if (githubRepoSubmitting) return;
    const repo = (els.githubRepoInput ? els.githubRepoInput.value : "").trim();
    if (!repo) {
      showGithubRepoError("Introduce un repositorio de GitHub (URL o owner/repo).");
      if (els.githubRepoInput) els.githubRepoInput.focus();
      return;
    }

    hideGithubRepoError();
    githubRepoSubmitting = true;
    const submitBtn = els.githubRepoSubmitBtn;
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = "Clonando…";
    }

    try {
      const res = await fetch("/api/projects/github", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ repo, switch: true }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showGithubRepoError(data.error || `No se pudo clonar el repositorio (HTTP ${res.status}).`);
        return;
      }
      closeGithubRepoModal();
      if (els.githubRepoForm) els.githubRepoForm.reset();
      await refreshWorkspaceAfterProjectSwitch(data.state);
      const repoLabel =
        (data.project && (data.project.name || data.project.path)) ||
        data.repo_name ||
        data.name ||
        repo;
      toast(`Repositorio listo: ${repoLabel}`, "success");
    } catch (err) {
      showGithubRepoError(`Error de red: ${err && err.message ? err.message : err}`);
    } finally {
      githubRepoSubmitting = false;
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = "Añadir";
      }
    }
  });

  // ---------------------------------------------------------------- OpenBot-style Models & Accounts Panel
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

  function refreshUsageAfterAccountsChange() {
    // Account mutations make the old quota snapshot stale; ask the server for a
    // fresh one without blocking the picker. The result lands via applyUsageSnapshot.
    fetchUsage(true);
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
      refreshUsageAfterAccountsChange();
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
    const projectAtRequest = state.repoRoot;
    const qs = new URLSearchParams({
      adapter: acc.adapter || "cli",
      preset: acc.preset || "",
      account_id: acc.id || "",
      refresh: forceRefresh ? "1" : "0",
    });
    const res = await fetch(`/api/models/discover?${qs.toString()}`);
    const data = await res.json();
    if (res.ok && state.repoRoot === projectAtRequest) {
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
          <button class="ob-rail-add" type="button" title="Añadir cuenta o proveedor" aria-label="Añadir cuenta o proveedor">${PLUS_SVG}</button>
        </div>
        <div class="ob-main" data-accent="neutral">
          <div class="ob-browse-view">
            <div class="ob-head">
              <div class="ob-head-info">
                <div class="ob-title">Cargando…</div>
                <div class="ob-subtitle"></div>
              </div>
              <div class="ob-head-actions">
                <button class="ob-icon-btn ob-btn-refresh" type="button" title="Actualizar modelos y estado" aria-label="Actualizar modelos y estado">
                  ${REFRESH_SVG}
                </button>
                <button class="ob-icon-btn ob-btn-auth" type="button" title="Sesión y cuota" aria-label="Sesión y cuota">
                  <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="8" cy="5.5" r="2.5"/><path d="M3.2 13.2a4.8 4.8 0 0 1 9.6 0"/></svg>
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
      return pickerGroupForModel(acc, grouped, spec.model);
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
              ${isActive ? 'aria-current="true"' : ""}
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
            <button class="btn-ghost btn-compact" data-auth-action="check" type="button">${REFRESH_SVG}<span>Comprobar</span></button>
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
            <button class="btn-ghost btn-compact" data-auth-action="check" type="button">${REFRESH_SVG}<span>Comprobar</span></button>
            ${acc.can_delete ? '<button class="btn-ghost btn-compact btn-danger" data-auth-action="delete" type="button">Eliminar</button>' : ""}
          </div>`;
      } else if (acc.login_kind === "cli_oauth") {
        const loginLabel = acc.authenticated ? "Cambiar cuenta" : `Iniciar sesión en ${acc.provider_label}`;
        const loginCls = acc.authenticated ? "btn-ghost btn-compact" : "btn-primary btn-compact";
        controlsHtml = `
          <div class="ob-auth-actions">
            <button class="${loginCls}" data-auth-action="oauth" type="button" ${acc.installed ? "" : "disabled"}>${esc(loginLabel)}</button>
            <button class="btn-ghost btn-compact" data-auth-action="check" type="button">${REFRESH_SVG}<span>Comprobar</span></button>
            ${acc.can_delete ? '<button class="btn-ghost btn-compact btn-danger" data-auth-action="delete" type="button">Eliminar</button>' : ""}
          </div>`;
      } else if (acc.login_kind === "api_key" || (acc.provider === "antigravity" && !acc.is_default)) {
        controlsHtml = `
          <div class="ob-apikey-row">
            <input class="ob-apikey-input" type="password" autocomplete="off" placeholder="${esc(acc.api_key_env || "API_KEY")} (solo en memoria)…" />
            <button class="btn-primary btn-compact" data-auth-action="api_key" type="button">Aplicar</button>
          </div>
          <div class="ob-auth-actions">
            <button class="btn-ghost btn-compact" data-auth-action="check" type="button">${REFRESH_SVG}<span>Comprobar</span></button>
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
      const discoveredOnly = pickerRequiresDiscovery(acc);
      const availableEfforts = pickerAvailableEfforts(acc, selectedGroup);
      const curEffort = pickerEffortForSpec(acc, selectedGroup, spec);
      selEl.disabled = !acc || acc.adapter === "mock" || (discoveredOnly && availableEfforts.length === 1);
      selEl.innerHTML = availableEfforts
        .map((val) => `<option value="${esc(val)}">${esc(pickerEffortLabel(val))}</option>`)
        .join("");
      if (availableEfforts.includes(curEffort)) {
        selEl.value = curEffort;
      } else if (!discoveredOnly && availableEfforts.includes("high")) {
        selEl.value = "high";
      } else {
        selEl.value = availableEfforts[0] || "";
      }
    }

    function renderModelsList(acc) {
      const entry = modelsState.discovered[acc.id];
      const spec = activeSpec();
      if (!entry && picker.loadingAccountId === acc.id) {
        picker.dom.modelList.innerHTML = `
          <div class="ob-skeleton-list" role="status" aria-label="Cargando modelos">
            <div class="ob-skeleton-row"><span class="ob-skeleton-dot"></span><span class="ob-skeleton-bar"></span></div>
            <div class="ob-skeleton-row"><span class="ob-skeleton-dot"></span><span class="ob-skeleton-bar"></span></div>
            <div class="ob-skeleton-row"><span class="ob-skeleton-dot"></span><span class="ob-skeleton-bar"></span></div>
            <div class="ob-skeleton-row"><span class="ob-skeleton-dot"></span><span class="ob-skeleton-bar"></span></div>
          </div>`;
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

      // Retain manual IDs for providers without model-specific discovery requirements.
      const trimmedRaw = picker.searchQuery.trim();
      if (trimmedRaw && acc.adapter !== "mock" && !pickerRequiresDiscovery(acc) && !filtered.some((g) => g.default_id === trimmedRaw || g.key === trimmedRaw)) {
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
          const group = gKey === undefined ? null : grouped.find((g) => g.key === gKey);
          if (!group && customId === undefined) return;
          const fromDifferentModel = group !== selectedGroup;
          const chosenEffort = pickerRequiresDiscovery(acc) && fromDifferentModel
            ? ""
            : picker.dom.effortSelect.value;
          const selection = pickerResolveSelection(acc, group, customId, chosenEffort);

          if (opts.onApply) {
            opts.onApply({
              account_id: acc.id,
              adapter: acc.adapter,
              preset: acc.preset,
              ...selection,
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
          <button class="btn-ghost btn-compact ob-add-back" type="button">${ARROW_LEFT_SVG}<span>Volver</span></button>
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
            refreshUsageAfterAccountsChange();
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
          refreshUsageAfterAccountsChange();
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
          refreshUsageAfterAccountsChange();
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
        picker.dom.title.textContent = "Cuentas";
        picker.dom.subtitle.textContent = "Cargando perfiles…";
        picker.dom.modelList.innerHTML = `
          <div class="ob-skeleton-list" role="status" aria-label="Cargando cuentas">
            <div class="ob-skeleton-row"><span class="ob-skeleton-dot"></span><span class="ob-skeleton-bar"></span></div>
            <div class="ob-skeleton-row"><span class="ob-skeleton-dot"></span><span class="ob-skeleton-bar"></span></div>
            <div class="ob-skeleton-row"><span class="ob-skeleton-dot"></span><span class="ob-skeleton-bar"></span></div>
          </div>`;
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
      if (!selectedGroup) {
        const sameAcc =
          spec.account_id
            ? spec.account_id === acc.id
            : (spec.adapter === acc.adapter && (spec.preset || "") === (acc.preset || ""));
        if (!sameAcc || pickerRequiresDiscovery(acc)) return;
      }
      const selection = pickerRequiresDiscovery(acc)
        ? pickerResolveSelection(acc, selectedGroup, spec.model, newEffort)
        : {
          model: Object.keys(selectedGroup?.variants || {}).length
            ? selectedGroup.variants[newEffort] || selectedGroup.default_id
            : String(spec.model || "").trim(),
          reasoning_effort: newEffort,
        };
      if (opts.onApply) {
        opts.onApply({
          account_id: acc.id,
          adapter: acc.adapter,
          preset: acc.preset,
          ...selection,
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
          <div class="ob-empty ob-empty-error">
            <span>${esc(message || "Error al conectar con el servidor.")}</span>
            <button class="btn-ghost btn-compact ob-retry-btn" type="button">${REFRESH_SVG}<span>Reintentar</span></button>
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
    const scope = isTask ? "memory" : state.configRequired ? "project" : "global";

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
      const eff = selection.reasoning_effort ? ` (${pickerEffortLabel(selection.reasoning_effort)})` : "";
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
    const margin = 12;
    const gap = 8;
    const rect = anchorEl.getBoundingClientRect();
    const popW = Math.min(392, window.innerWidth - margin * 2);
    let left = rect.left;
    if (left + popW > window.innerWidth - margin) {
      left = Math.max(margin, rect.right - popW);
    }
    const popH = els.modelAccountPopover.offsetHeight || 480;
    let top = rect.bottom + gap;
    if (top + popH > window.innerHeight - margin) {
      const above = rect.top - popH - gap;
      top = above >= margin ? above : Math.max(margin, window.innerHeight - popH - margin);
    }
    els.modelAccountPopover.style.left = `${Math.round(left)}px`;
    els.modelAccountPopover.style.top = `${Math.round(Math.max(margin, top))}px`;
  }

  function syncPopoverTargetTabs() {
    els.popoverTargetBar.classList.toggle("hidden", !popoverState.showTargetTabs);
    els.popoverTargetBar.querySelectorAll(".ob-target-tab").forEach((btn) => {
      const isActive = btn.dataset.target === popoverState.targetId;
      btn.classList.toggle("active", isActive);
      btn.setAttribute("aria-selected", isActive ? "true" : "false");
    });
  }

  function syncModelPopoverAnchorState() {
    const anchorEl = popoverState.anchorEl;
    if (els.memberModelPickerBtn) {
      els.memberModelPickerBtn.setAttribute(
        "aria-expanded",
        anchorEl === els.memberModelPickerBtn ? "true" : "false"
      );
    }
    if (els.settingsBtn) {
      const isSettingsAnchor = anchorEl === els.settingsBtn;
      els.settingsBtn.setAttribute("aria-expanded", isSettingsAnchor ? "true" : "false");
      els.settingsBtn.classList.toggle("is-open", isSettingsAnchor);
    }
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

    syncModelPopoverAnchorState();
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
    syncModelPopoverAnchorState();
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
    const model = spec.model ?? fallbackModel;
    const effort = spec.reasoning_effort ?? fallbackEff;
    const effortAccount = { preset: spec.preset || fallbackPreset };
    const discoveredOnly = pickerRequiresDiscovery(effortAccount);
    const rows = acc ? modelsState.discovered[acc.id]?.grouped_models : null;
    const group = discoveredOnly && Array.isArray(rows)
      ? pickerGroupForModel(effortAccount, rows, model)
      : null;
    els.memberTriggerModel.textContent = group?.label || cleanModelDisplayName(model);

    const eff = pickerEffortForSpec(effortAccount, group, { model, reasoning_effort: effort });
    if (eff || discoveredOnly) {
      els.memberTriggerEffort.textContent = pickerEffortLabel(eff);
      els.memberTriggerEffort.classList.remove("hidden");
    } else {
      els.memberTriggerEffort.classList.add("hidden");
    }
  }

  async function hydrateActiveConfigSurface(force = false) {
    const channel = state.activeChannel;
    if (channel === "team") {
      modelsState.loadedChannel = channel;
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

  on(els.configureTeamBtn, "click", () => {
    openModelPopover(els.configureTeamBtn, "lead", false);
  });

  on(els.memberModelPickerBtn, "click", () => {
    const targetId = activeConfigTargetId();
    if (!targetId) return;
    openModelPopover(els.memberModelPickerBtn, targetId, false);
  });

  function defaultModelTargetId() {
    if (state.activeChannel === "worker_template") return "worker_template";
    if (state.activeChannel === "agent:reviewer") return "reviewer";
    return "lead";
  }

  on(els.usageRingsBar, "mouseover", (ev) => {
    const button = usageRingFromEventTarget(ev.target);
    if (!button) return;
    const accountId = String(button.dataset.accountId || "");
    if (
      hoveredUsageAccountId === accountId &&
      els.usageHoverPopover &&
      !els.usageHoverPopover.classList.contains("hidden")
    ) {
      cancelUsageHoverHide();
      return;
    }
    showUsageHoverPopover(button);
  });

  on(els.usageRingsBar, "mouseout", (ev) => {
    if (!usageRingFromEventTarget(ev.target)) return;
    if (usageRingFromEventTarget(ev.relatedTarget)) return;
    if (els.usageHoverPopover && els.usageHoverPopover.contains(ev.relatedTarget)) return;
    scheduleUsageHoverHide();
  });

  on(els.usageRingsBar, "focusin", (ev) => {
    const button = usageRingFromEventTarget(ev.target);
    if (button) showUsageHoverPopover(button);
  });

  on(els.usageRingsBar, "focusout", (ev) => {
    if (!usageRingFromEventTarget(ev.target)) return;
    if (usageRingFromEventTarget(ev.relatedTarget)) return;
    if (els.usageHoverPopover && els.usageHoverPopover.contains(ev.relatedTarget)) return;
    scheduleUsageHoverHide();
  });

  on(els.usageRingsBar, "click", (ev) => {
    const button = usageRingFromEventTarget(ev.target);
    if (!button) return;
    cancelUsageHoverHide();
    showUsageHoverPopover(button);
  });

  on(els.settingsBtn, "click", () => {
    hideUsageHoverPopover();
    openModelPopover(els.settingsBtn, defaultModelTargetId(), true);
  });

  on(els.usageHoverPopover, "mouseenter", cancelUsageHoverHide);
  on(els.usageHoverPopover, "mouseleave", (ev) => {
    if (usageRingFromEventTarget(ev.relatedTarget)) return;
    scheduleUsageHoverHide();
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

  on(els.teamChannelBtn, "contextmenu", (ev) => {
    ev.preventDefault();
    openAgentContextMenu({ type: "team" }, ev.clientX, ev.clientY, els.teamChannelBtn);
  });
  on(els.agentContextMenu, "click", handleContextMenuAction);
  on(els.renameForm, "submit", submitRename);
  on(els.renameCancel, "click", () => closeRenameDialog(true));
  on(els.renameOverlay, "mousedown", (ev) => {
    if (ev.target === els.renameOverlay) closeRenameDialog(true);
  });

  on(document, "mousedown", (ev) => {
    if (!els.agentContextMenu || els.agentContextMenu.hidden) return;
    if (els.agentContextMenu.contains(ev.target)) return;
    closeAgentContextMenu(false);
  });

  on(document, "mousedown", (ev) => {
    const target = ev.target;
    if (
      hoveredUsageAccountId !== null &&
      !(els.usageRingsBar && els.usageRingsBar.contains(target)) &&
      !(els.usageHoverPopover && els.usageHoverPopover.contains(target))
    ) {
      hideUsageHoverPopover();
    }
    if (!popoverState.open) return;
    if (
      els.modelAccountPopover.contains(target) ||
      (els.settingsBtn && els.settingsBtn.contains(target)) ||
      (els.usageRingsBar && els.usageRingsBar.contains(target)) ||
      els.memberModelPickerBtn.contains(target) ||
      els.configureTeamBtn?.contains(target)
    ) {
      return;
    }
    closeModelPopover();
  });

  on(window, "resize", () => {
    syncSidebarAvailability();
    if (popoverState.open && popoverState.anchorEl) positionPopover(popoverState.anchorEl);
    if (hoveredUsageAccountId !== null) {
      const anchorEl = findUsageRingButton(hoveredUsageAccountId);
      if (anchorEl) positionUsageHoverPopover(anchorEl);
    }
  });

  on(document, "keydown", (ev) => {
    if (ev.key !== "Escape") return;
    closeAgentContextMenu(true);
    closeRenameDialog(true);
    hideMentionPopover();
    closeComposerAddMenu();
    closeLightbox();
    closeDrawers();
    closeDiffModal();
    closeModelPopover();
    hideUsageHoverPopover();
    closeGithubRepoModal();
  });

  on(els.resumeRunBtn, "click", async () => {
    const runId = retryableRunId();
    if (!runId) return;
    state.pendingResume = true;
    updateRunActionControls();
    try {
      const res = await fetch(`/api/runs/${encodeURIComponent(runId)}/resume`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ require_failed: true }),
        signal: AbortSignal.timeout(8000),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      if (data.run_id !== runId || !data.resumed) throw new Error("Falta confirmación del servidor");
      toast("Reintento solicitado para la ejecución guardada.", "info");
    } catch (_err) {
      toast("No se pudo confirmar el reintento. Consultando el estado del servidor…", "warning");
    } finally {
      await refreshConnectionState({ quiet: true });
      state.pendingResume = false;
      updateRunActionControls();
    }
  });

  on(document, "visibilitychange", () => {
    if (document.visibilityState === "visible") fetchUsage(false);
  });
  on(window, "pagehide", persistComposerDraft);
  on(window, "offline", () => {
    cancelConnectionTimer();
    state.connectionEpoch += 1;
    setConnection("reconnecting");
  });
  on(window, "online", () => {
    if (state.eventSource?.readyState === 1) refreshConnectionState();
    else if (!state.eventSource || state.eventSource.readyState === 2) connectSSE();
  });

  initMultimodalComposer();

  loadTeamNames();

  connectSSE();
  ensureAccounts(false).catch(() => {});
  fetchUsage(false);
})();
