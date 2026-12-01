(() => {
  "use strict";

  const state = {
    repoName: "",
    repoRoot: "",
    preset: "lead-workers",
    dryRun: false,
    runs: [],
    activeRunId: "",
    agents: {},
    teamMessages: [],
    activeChannel: "team", // "team" or "agent:<id>"
    inspectedAgentId: "",
    activeTab: "reasoning",
    teamUnread: 0,
    liveStreams: {}, // key `${channel}::${agentId}` -> { text, reasoning, tools }
    eventSource: null,
  };

  const els = {
    repoName: document.getElementById("repoName"),
    runSelect: document.getElementById("runSelect"),
    connPill: document.getElementById("connPill"),
    connText: document.getElementById("connText"),
    teamChannelBtn: document.getElementById("teamChannelBtn"),
    teamUnread: document.getElementById("teamUnread"),
    baseAgentsList: document.getElementById("baseAgentsList"),
    taskAgentsList: document.getElementById("taskAgentsList"),
    chatTitle: document.getElementById("chatTitle"),
    chatSubtitle: document.getElementById("chatSubtitle"),
    chatHeaderMeta: document.getElementById("chatHeaderMeta"),
    messageStream: document.getElementById("messageStream"),
    mentionBar: document.getElementById("mentionBar"),
    composerForm: document.getElementById("composerForm"),
    composerInput: document.getElementById("composerInput"),
    delegationToggleWrap: document.getElementById("delegationToggleWrap"),
    delegationToggle: document.getElementById("delegationToggle"),
    inspectorAgentSelect: document.getElementById("inspectorAgentSelect"),
    inspectorMeta: document.getElementById("inspectorMeta"),
    reasoningList: document.getElementById("reasoningList"),
    toolsList: document.getElementById("toolsList"),
    tokenStats: document.getElementById("tokenStats"),
    contextMeta: document.getElementById("contextMeta"),
    contextBrief: document.getElementById("contextBrief"),
    diffBranchLabel: document.getElementById("diffBranchLabel"),
    diffViewer: document.getElementById("diffViewer"),
    refreshDiffBtn: document.getElementById("refreshDiffBtn"),
    openRunModalBtn: document.getElementById("openRunModalBtn"),
    runModal: document.getElementById("runModal"),
    closeRunModalBtn: document.getElementById("closeRunModalBtn"),
    cancelRunModalBtn: document.getElementById("cancelRunModalBtn"),
    startRunForm: document.getElementById("startRunForm"),
    runGoalInput: document.getElementById("runGoalInput"),
    runPresetSelect: document.getElementById("runPresetSelect"),
    runDryRunCheck: document.getElementById("runDryRunCheck"),
    runModalError: document.getElementById("runModalError"),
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
  };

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

  function renderMarkdown(raw) {
    const safe = esc(raw || "");
    const blocks = safe.split(/```(?:[a-zA-Z0-9_-]+)?\n([\s\S]*?)```/g);
    let html = "";
    for (let i = 0; i < blocks.length; i++) {
      if (i % 2 === 1) {
        html += `<pre><code>${blocks[i]}</code></pre>`;
      } else {
        const segment = blocks[i]
          .replace(/`([^`\n]+)`/g, "<code>$1</code>")
          .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
          .replace(/(^|\s)(@[a-zA-Z0-9._:-]+)/g, '$1<span class="mention-chip-inline">$2</span>')
          .split(/\n{2,}/)
          .map((p) => p.trim())
          .filter(Boolean)
          .map((p) => `<p>${p.replace(/\n/g, "<br>")}</p>`)
          .join("");
        html += segment;
      }
    }
    return html || "<p></p>";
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

  function renderSidebar() {
    els.teamChannelBtn.classList.toggle("active", state.activeChannel === "team");
    if (state.teamUnread > 0 && state.activeChannel !== "team") {
      els.teamUnread.textContent = String(state.teamUnread);
      els.teamUnread.classList.remove("hidden");
    } else {
      els.teamUnread.classList.add("hidden");
    }

    const base = [];
    const tasks = [];
    Object.values(state.agents).forEach((ag) => {
      if (ag.role === "task") tasks.push(ag);
      else base.push(ag);
    });

    const renderGroup = (list, container, emptyText) => {
      if (!list.length) {
        container.innerHTML = `<div class="empty-inline">${esc(emptyText)}</div>`;
        return;
      }
      container.innerHTML = list
        .map((ag) => {
          const active = state.activeChannel === `agent:${ag.agent_id}`;
          return `
            <button class="channel-row ${active ? "active" : ""}" data-channel="agent:${esc(ag.agent_id)}" type="button">
              <span class="status-dot ${esc(ag.status)}"></span>
              <span class="channel-main">
                <span class="channel-name">${esc(ag.label)}</span>
                <span class="channel-sub">${esc(ag.status_detail || statusLabel(ag.status))} · ${esc(ag.model)}</span>
              </span>
            </button>
          `;
        })
        .join("");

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
    els.inspectorAgentSelect.innerHTML = ids
      .map((id) => {
        const ag = state.agents[id];
        const sel = id === state.inspectedAgentId ? "selected" : "";
        return `<option value="${esc(id)}" ${sel}>@${esc(id)} (${esc(ag.label)})</option>`;
      })
      .join("");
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
        const token = btn.dataset.mention + " ";
        els.composerInput.value = (els.composerInput.value ? els.composerInput.value + " " : "") + token;
        els.composerInput.focus();
      });
    });
  }

  function renderMessages() {
    const isTeam = state.activeChannel === "team";
    let msgs = [];
    if (isTeam) {
      els.chatTitle.textContent = "# equipo";
      els.chatSubtitle.textContent = "Sin @mención responde y coordina el líder · usa @agente o @todos";
      els.chatHeaderMeta.innerHTML = `<span class="meta-pill">${Object.keys(state.agents).length} agentes</span>`;
      els.composerInput.placeholder = "Escribe en #equipo (sin mención coordina el líder, o usa @agente / @todos)…";
      msgs = state.teamMessages;
    } else {
      const aid = state.activeChannel.slice("agent:".length);
      const ag = state.agents[aid];
      els.chatTitle.textContent = ag ? `@${ag.agent_id} · ${ag.label}` : aid;
      els.chatSubtitle.textContent = ag
        ? `${ag.preset} · modelo ${ag.model} · rama ${ag.branch || "HEAD"}`
        : "";
      els.chatHeaderMeta.innerHTML = ag
        ? `<span class="meta-pill">${esc(statusLabel(ag.status))}</span>`
        : "";
      els.composerInput.placeholder = `Escribe directamente a @${aid} en su propio contexto y worktree…`;
      msgs = ag ? ag.direct_messages || [] : [];
    }

    const parts = [];
    if (!msgs.length) {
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
    } else {
      msgs.forEach((m) => {
        const roleCls = m.sender_role === "user" ? "user" : m.sender_role === "system" ? "system" : "agent";
        let extra = "";
        if (m.reasoning) {
          extra += `
            <details class="msg-details">
              <summary>Ver razonamiento (${m.reasoning.length} caracteres)</summary>
              <div class="msg-details-content">${esc(m.reasoning)}</div>
            </details>`;
        }
        if (m.tools && m.tools.length) {
          const toolText = m.tools
            .map((t) => `${t.name} [${t.state || "DONE"}]\nargs: ${JSON.stringify(t.parameters || {})}\n${t.output || ""}`)
            .join("\n---\n");
          extra += `
            <details class="msg-details">
              <summary>Ver herramientas (${m.tools.length})</summary>
              <div class="msg-details-content">${esc(toolText)}</div>
            </details>`;
        }
        parts.push(`
          <article class="msg-row ${roleCls}">
            <div class="msg-meta">
              <span class="msg-sender">${esc(m.sender_label)}</span>
              ${m.sender_id && m.sender_id !== "user" ? `<span class="msg-handle">@${esc(m.sender_id)}</span>` : ""}
              <span class="msg-time">${esc(formatTime(m.timestamp))}</span>
            </div>
            <div class="msg-body">${renderMarkdown(m.content)}</div>
            ${extra}
          </article>
        `);
      });
    }

    // Active live streaming bubbles for current channel
    Object.entries(state.liveStreams).forEach(([key, stream]) => {
      if (!key.startsWith(state.activeChannel + "::")) return;
      const aid = key.split("::")[1];
      const ag = state.agents[aid];
      parts.push(`
        <article class="msg-row agent">
          <div class="msg-meta">
            <span class="msg-sender">${esc(ag ? ag.label : aid)}</span>
            <span class="msg-handle">@${esc(aid)}</span>
            <span class="msg-time">escribiendo en vivo…</span>
          </div>
          <div class="msg-body streaming-card">${renderMarkdown(stream.text || "Pensando…")}</div>
        </article>
      `);
    });

    els.messageStream.innerHTML = parts.join("");
    els.messageStream.scrollTop = els.messageStream.scrollHeight;
  }

  function renderInspector() {
    const ag = state.agents[state.inspectedAgentId];
    if (!ag) {
      els.inspectorMeta.textContent = "Sin agente seleccionado.";
      return;
    }

    els.inspectorMeta.innerHTML = `
      <span class="status-dot ${esc(ag.status)}" style="margin-top:0"></span>
      <span>${esc(statusLabel(ag.status))} · ${esc(ag.status_detail || "")}</span>
    `;

    // Tab 1: Reasoning & Tools
    const rLog = ag.reasoning_log || [];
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

    const tLog = ag.tool_log || [];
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

    // Tab 2: Context
    const u = ag.usage || {};
    const inTok = u.input_tokens ?? u.prompt_tokens ?? 0;
    const outTok = u.output_tokens ?? u.completion_tokens ?? 0;
    const thinkTok = u.thinking_tokens ?? u.reasoning_tokens ?? 0;
    const cacheTok = u.cache_read_tokens ?? 0;
    els.tokenStats.innerHTML = [
      ["Input tokens", inTok],
      ["Output tokens", outTok],
      ["Thinking tokens", thinkTok],
      ["Cache read", cacheTok],
    ]
      .map(([k, v]) => `<div class="token-cell"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`)
      .join("");

    els.contextMeta.innerHTML = [
      ["Modelo", `${ag.preset} · ${ag.model}`],
      ["Rama", ag.branch || "HEAD"],
      ["Worktree", ag.worktree || state.repoRoot],
      ["Sesión CLI", ag.session_id || "(nueva sesión)"],
      ["Archivos objetivo", (ag.scope_files && ag.scope_files.length) ? ag.scope_files.join(", ") : "(todo el workspace)"],
    ]
      .map(([k, v]) => `<div class="kv-row"><span class="k">${esc(k)}</span><span class="v">${esc(v)}</span></div>`)
      .join("");

    els.contextBrief.textContent = ag.context_brief || "(Todavía no se ha enviado contexto a este agente.)";
    els.diffBranchLabel.textContent = ag.branch ? `rama: ${ag.branch}` : "";
  }

  async function loadDiff() {
    if (!state.inspectedAgentId) return;
    els.diffViewer.textContent = "Cargando diff…";
    try {
      const res = await fetch(`/api/agents/${encodeURIComponent(state.inspectedAgentId)}/diff`);
      const data = await res.json();
      const diff = (data.diff || "").trim();
      if (!diff) {
        els.diffViewer.textContent = "(Sin cambios en el worktree de este agente.)";
        return;
      }
      els.diffViewer.innerHTML = diff
        .split("\n")
        .map((line) => {
          const safe = esc(line);
          if (line.startsWith("+") && !line.startsWith("+++")) return `<span class="diff-add">${safe}</span>`;
          if (line.startsWith("-") && !line.startsWith("---")) return `<span class="diff-del">${safe}</span>`;
          if (line.startsWith("@@")) return `<span class="diff-hunk">${safe}</span>`;
          return `<span>${safe}</span>\n`;
        })
        .join("");
    } catch (err) {
      els.diffViewer.textContent = `Error al cargar diff: ${err}`;
    }
  }

  function renderRunSelect() {
    const opts = ['<option value="">Solo chat (sin ejecución cargada)</option>'];
    state.runs.forEach((r) => {
      const sel = r.run_id === state.activeRunId ? "selected" : "";
      opts.push(
        `<option value="${esc(r.run_id)}" ${sel}>${esc(r.run_id)} · ${esc(r.preset)} (${esc(r.status)}) — ${esc(r.goal.slice(0, 38))}</option>`
      );
    });
    els.runSelect.innerHTML = opts.join("");
  }

  function selectChannel(channel) {
    state.activeChannel = channel;
    if (channel === "team") {
      state.teamUnread = 0;
    } else if (channel.startsWith("agent:")) {
      state.inspectedAgentId = channel.slice("agent:".length);
      if (state.activeTab === "diff") loadDiff();
    }
    renderSidebar();
    renderMentionBar();
    renderMessages();
    renderInspector();
  }

  function applyState(data) {
    state.repoName = data.repo_name || "";
    state.repoRoot = data.repo_root || "";
    state.preset = data.preset || "lead-workers";
    state.dryRun = Boolean(data.dry_run);
    state.runs = data.runs || [];
    state.activeRunId = data.active_run_id || "";
    state.agents = data.agents || {};
    state.teamMessages = data.team_messages || [];

    els.repoName.textContent = state.repoName;
    els.projectPickerBtn.title = state.repoRoot
      ? `Cambiar proyecto · ${state.repoRoot}`
      : "Cambiar proyecto";
    els.runPresetSelect.value = state.preset;
    els.runDryRunCheck.checked = state.dryRun;

    renderRunSelect();
    renderSidebar();
    renderMentionBar();
    renderMessages();
    renderInspector();
  }

  async function fetchState() {
    const res = await fetch("/api/state");
    const data = await res.json();
    applyState(data);
  }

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
        try {
          const parsed = JSON.parse(ev.data);
          fn(parsed.payload || {}, parsed);
        } catch (_e) {}
      });
    };

    handle("agent_registered", (p) => {
      state.agents[p.agent_id] = { ...(state.agents[p.agent_id] || {}), ...p };
      renderSidebar();
      renderMentionBar();
      renderInspector();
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
        ag.reasoning_log.push({ turn_id: p.turn_id, text: p.delta || "", timestamp: new Date().toISOString() });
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
      delete state.liveStreams[`${msg.channel}::${msg.sender_id}`];
      if (msg.channel === "team") {
        if (!state.teamMessages.some((m) => m.id === msg.id)) {
          state.teamMessages.push(msg);
          if (state.activeChannel !== "team") state.teamUnread += 1;
        }
      } else if (msg.channel && msg.channel.startsWith("agent:")) {
        const aid = msg.channel.slice("agent:".length);
        const ag = state.agents[aid];
        if (ag) {
          ag.direct_messages = ag.direct_messages || [];
          if (!ag.direct_messages.some((m) => m.id === msg.id)) {
            ag.direct_messages.push(msg);
          }
        }
      }
      renderSidebar();
      if (state.activeChannel === msg.channel) renderMessages();
      if (state.inspectedAgentId === msg.sender_id) renderInspector();
    });

    handle("run_status", () => {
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
      state.teamUnread = 0;
      state.inspectedAgentId = "";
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
    state.teamUnread = 0;
    state.inspectedAgentId = "";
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

  // Event listeners
  els.teamChannelBtn.addEventListener("click", () => selectChannel("team"));

  els.inspectorAgentSelect.addEventListener("change", () => {
    state.inspectedAgentId = els.inspectorAgentSelect.value;
    renderInspector();
    if (state.activeTab === "diff") loadDiff();
  });

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeTab = btn.dataset.tab;
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
      ["reasoning", "context", "diff"].forEach((t) => {
        document.getElementById(`tab-${t}`).classList.toggle("hidden", t !== state.activeTab);
      });
      if (state.activeTab === "diff") loadDiff();
    });
  });

  els.refreshDiffBtn.addEventListener("click", () => loadDiff());

  els.composerInput.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      els.composerForm.requestSubmit();
    }
  });

  els.composerForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const content = els.composerInput.value.trim();
    if (!content) return;
    els.composerInput.value = "";
    try {
      if (state.activeChannel === "team") {
        await fetch("/api/chat/team", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ content, allow_delegation: els.delegationToggle.checked }),
        });
      } else {
        const aid = state.activeChannel.slice("agent:".length);
        await fetch(`/api/chat/agent/${encodeURIComponent(aid)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ content }),
        });
      }
    } catch (err) {
      console.error(err);
    }
  });

  els.runSelect.addEventListener("change", async () => {
    const rid = els.runSelect.value;
    let res;
    try {
      res = await fetch("/api/runs/select", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ run_id: rid }),
      });
    } catch (err) {
      console.error(err);
      els.runSelect.value = state.activeRunId;
      return;
    }
    if (!res.ok) {
      els.runSelect.value = state.activeRunId;
      return;
    }
    await fetchState();
    // If the open channel was a task from the previous run, fall back to #equipo.
    if (state.activeChannel.startsWith("agent:")) {
      const aid = state.activeChannel.slice("agent:".length);
      if (!state.agents[aid]) selectChannel("team");
    }
  });

  const closeModal = () => {
    els.runModal.classList.add("hidden");
    els.runModalError.classList.add("hidden");
  };
  els.openRunModalBtn.addEventListener("click", () => {
    els.runModal.classList.remove("hidden");
    els.runGoalInput.focus();
  });
  els.closeRunModalBtn.addEventListener("click", closeModal);
  els.cancelRunModalBtn.addEventListener("click", closeModal);
  els.runModal.addEventListener("click", (ev) => {
    if (ev.target === els.runModal) closeModal();
  });

  els.startRunForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const goal = els.runGoalInput.value.trim();
    if (!goal) return;
    const res = await fetch("/api/runs/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        goal,
        preset: els.runPresetSelect.value,
        dry_run: els.runDryRunCheck.checked,
      }),
    });
    const data = await res.json();
    if (!res.ok) {
      els.runModalError.textContent = data.error || "No se pudo iniciar la ejecución.";
      els.runModalError.classList.remove("hidden");
      return;
    }
    els.runGoalInput.value = "";
    closeModal();
    selectChannel("team");
  });

  // Project picker
  els.projectPickerBtn.addEventListener("click", openProjectModal);
  els.closeProjectModalBtn.addEventListener("click", closeProjectModal);
  els.cancelProjectModalBtn.addEventListener("click", closeProjectModal);
  els.projectModal.addEventListener("click", (ev) => {
    if (ev.target === els.projectModal) closeProjectModal();
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && !els.projectModal.classList.contains("hidden")) closeProjectModal();
  });
  els.browseUpBtn.addEventListener("click", () => {
    if (projectView.browseParent) browseTo(projectView.browseParent);
  });
  els.useBrowsePathBtn.addEventListener("click", () => {
    if (projectView.browsePath) selectProject(projectView.browsePath);
  });
  els.manualPathForm.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const path = els.manualPathInput.value.trim();
    if (path) browseTo(path);
  });

  fetchState().then(connectSSE);
})();
