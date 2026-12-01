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
    const opts = ['<option value="">Sesión en vivo</option>'];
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

  async function fetchState() {
    const res = await fetch("/api/state");
    const data = await res.json();
    state.repoName = data.repo_name || "";
    state.repoRoot = data.repo_root || "";
    state.preset = data.preset || "lead-workers";
    state.dryRun = Boolean(data.dry_run);
    state.runs = data.runs || [];
    state.activeRunId = data.active_run_id || "";
    state.agents = data.agents || {};
    state.teamMessages = data.team_messages || [];

    els.repoName.textContent = state.repoName;
    els.runPresetSelect.value = state.preset;
    els.runDryRunCheck.checked = state.dryRun;

    renderRunSelect();
    renderSidebar();
    renderMentionBar();
    renderMessages();
    renderInspector();
  }

  function connectSSE() {
    const es = new EventSource("/api/events");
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
    if (!rid) return;
    await fetch("/api/runs/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ run_id: rid }),
    });
    await fetchState();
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

  fetchState().then(connectSSE);
})();
