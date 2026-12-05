(() => {
  "use strict";

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  const esc = escapeHtml;

  const DEFAULT_TEAM_NAMES = {
    team: "equipo",
    lead: "Líder",
    escalator: "Escalador",
  };

  function displayNameFor(agentId, names) {
    const source = names && typeof names === "object" ? names : DEFAULT_TEAM_NAMES;
    const key = String(agentId || "").trim();
    if (key === "lead") return String(source.lead || DEFAULT_TEAM_NAMES.lead);
    if (key === "escalator") return String(source.escalator || DEFAULT_TEAM_NAMES.escalator);
    return null;
  }

  function messageKind(msg) {
    const meta = msg && typeof msg === "object" ? msg.meta : null;
    if (!meta || typeof meta !== "object") return "";
    return String(meta.kind || "").trim().toLowerCase();
  }

  function taskStatusKey(outcome) {
    let raw = outcome;
    if (raw && typeof raw === "object") {
      raw = raw.outcome ?? raw.status ?? raw.state ?? raw.chipClass ?? raw.className ?? "";
    }
    const key = String(raw ?? "").trim().toLowerCase();
    if (key === "done" || key === "completed" || key.includes("task-chip--done")) return "done";
    if (key === "failed" || key === "error" || key.includes("task-chip--failed")) return "failed";
    if (
      key === "started" ||
      key === "running" ||
      key === "escalated" ||
      key === "in_progress" ||
      key === "working" ||
      key.includes("task-chip--running")
    ) {
      return "running";
    }
    return "pending";
  }

  function taskChipClass(outcome) {
    return `task-chip--${taskStatusKey(outcome)}`;
  }

  function planProgress(tasksState) {
    let entries = [];
    if (Array.isArray(tasksState)) entries = tasksState;
    else if (tasksState && typeof tasksState === "object") entries = Object.values(tasksState);
    let done = 0;
    let total = 0;
    for (const entry of entries) {
      if (entry == null) continue;
      total += 1;
      if (taskStatusKey(entry) === "done") done += 1;
    }
    return { done, total };
  }

  function formatTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  }

  function formatUnread(count) {
    return Number(count) > 99 ? "99+" : String(Number(count) || 0);
  }

  function statusLabel(status) {
    const map = {
      idle: "en espera",
      pending: "en cola",
      thinking: "razonando",
      working: "trabajando",
      running_tool: "ejecutando",
      verifying: "verificando",
      reviewing: "revisando",
      merging: "integrando",
      completed: "completado",
      failed: "error",
      blocked: "bloqueado",
      cancelled: "cancelado",
      cancelling: "deteniendo…",
    };
    return map[status] || status || "en espera";
  }

  function phaseLabel(phase, status) {
    const map = {
      pending: "En cola",
      idle: "En espera",
      implementing: "Implementando",
      thinking: "Razonando",
      working: "Implementando",
      running_tool: "Implementando",
      verifying: "Verificando",
      reviewing: "Revisando",
      merging: "Integrando",
      completed: "Completado",
      failed: "Error",
      blocked: "Bloqueado",
      cancelled: "Cancelado",
    };
    const key = String(phase || status || "").toLowerCase();
    return map[key] || statusLabel(status);
  }

  function isActiveStatus(status) {
    return ["thinking", "working", "running_tool", "verifying", "reviewing"].includes(
      String(status || "").toLowerCase()
    );
  }

  function formatDuration(seconds) {
    const sec = Math.max(0, Math.round(Number(seconds) || 0));
    if (sec < 60) return `${sec}s`;
    const mins = Math.floor(sec / 60);
    const rem = sec % 60;
    if (mins < 60) return `${mins}:${String(rem).padStart(2, "0")}`;
    const hrs = Math.floor(mins / 60);
    const rmins = mins % 60;
    return `${hrs}h ${String(rmins).padStart(2, "0")}m`;
  }

  function formatEta(remainingSeconds, overtime, suffix = "") {
    if (overtime || remainingSeconds == null) return "";
    const sec = Math.round(Number(remainingSeconds));
    if (!Number.isFinite(sec) || sec <= 0) return "";
    let body = "";
    if (sec < 60) {
      body = `~${sec}s`;
    } else if (sec < 180) {
      const m = Math.floor(sec / 60);
      const r = Math.round((sec % 60) / 10) * 10;
      if (r >= 60) body = `~${m + 1}m`;
      else body = r > 0 ? `~${m}m ${r}s` : `~${m}m`;
    } else if (sec < 3600) {
      body = `~${Math.round(sec / 60)}m`;
    } else {
      const h = Math.floor(sec / 3600);
      const m = Math.round((sec % 3600) / 60);
      body = m > 0 ? `~${h}h ${m}m` : `~${h}h`;
    }
    return suffix ? `${body} ${suffix}` : body;
  }

  function formatFileStats(fileStats) {
    if (!fileStats || typeof fileStats !== "object") return "";
    const count = Number(fileStats.file_count || 0);
    if (count <= 0) return "";
    const adds = Number(fileStats.additions || 0);
    const dels = Number(fileStats.deletions || 0);
    const noun = count === 1 ? "archivo" : "archivos";
    return adds || dels ? `${count} ${noun} · +${adds}/-${dels}` : `${count} ${noun}`;
  }

  function parseIsoMs(iso) {
    if (!iso) return NaN;
    const ms = Date.parse(String(iso));
    return Number.isFinite(ms) ? ms : NaN;
  }

  function computeLiveTiming(item, nowMs = Date.now()) {
    const status = String((item && item.status) || "idle").toLowerCase();
    const active = isActiveStatus(status);
    const startMs = parseIsoMs(item && item.started_at);
    const endMs = parseIsoMs(item && item.finished_at);
    const lastActMs = parseIsoMs(item && item.last_activity_at);

    let elapsedSec = Number((item && item.duration_seconds) || 0);
    if (active && Number.isFinite(startMs)) {
      elapsedSec = Math.max(0, (nowMs - startMs) / 1000);
    } else if (!elapsedSec && Number.isFinite(startMs) && Number.isFinite(endMs) && endMs >= startMs) {
      elapsedSec = (endMs - startMs) / 1000;
    }

    let remainingSec = item && item.remaining_seconds != null ? Number(item.remaining_seconds) : null;
    let overtime = Boolean(item && item.overtime);
    if (active && remainingSec != null && Number.isFinite(remainingSec)) {
      const snapMs = Number((item && item._etaSnapshotMs) || 0);
      const driftSec = snapMs > 0 ? Math.max(0, (nowMs - snapMs) / 1000) : 0;
      const adjusted = remainingSec - driftSec;
      const expected = Number((item && item.expected_seconds) || 0);
      if (expected > 0 && elapsedSec > expected * 1.15) {
        remainingSec = null;
        overtime = true;
      } else if (adjusted <= 0) {
        remainingSec = null;
        overtime = true;
      } else {
        remainingSec = adjusted;
      }
    } else if (!active) {
      remainingSec = null;
      overtime = false;
    }

    const silentSec = active && Number.isFinite(lastActMs) ? Math.max(0, (nowMs - lastActMs) / 1000) : 0;
    return {
      isActive: active,
      elapsedSec,
      remainingSec,
      overtime,
      silentSec,
    };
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

  function splitTaskLabel(title) {
    const clean = String(title || "").trim();
    const parts = clean.split(/\s*·\s*/);
    if (parts.length >= 2 && parts[0] && parts.slice(1).join(" · ")) {
      return { role: parts[0].trim(), slug: parts.slice(1).join(" · ").trim() };
    }
    return { role: "", slug: clean };
  }

  function agentMatches(ag, query) {
    if (!query) return true;
    return [ag.agent_id, ag.label, ag.role, ag.model].filter(Boolean).join(" ").toLowerCase().includes(query);
  }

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

  function isTableSeparatorLine(line) {
    const compact = String(line || "").trim().replace(/^\|/, "").replace(/\|$/, "");
    if (!compact.includes("-")) return false;
    const cells = compact.split("|");
    return cells.length > 0 && cells.every((cell) => /^\s*:?-{3,}:?\s*$/.test(cell));
  }

  function renderTableBlock(rows) {
    const splitRow = (row) =>
      String(row || "")
        .trim()
        .replace(/^\|/, "")
        .replace(/\|$/, "")
        .split("|")
        .map((cell) => cell.trim());
    const header = splitRow(rows[0]);
    const body = rows.slice(2).map(splitRow);
    const headHtml = header.map((cell) => `<th>${renderInline(esc(cell))}</th>`).join("");
    const bodyHtml = body
      .map((row) => `<tr>${row.map((cell) => `<td>${renderInline(esc(cell))}</td>`).join("")}</tr>`)
      .join("");
    return `<div class="msg-table-wrap"><table class="msg-table"><thead><tr>${headHtml}</tr></thead><tbody>${bodyHtml}</tbody></table></div>`;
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
    const tableBlocks = [];
    const withTables = withPlaceholders.replace(
      /(?:^[ \t]*\|.*\|[ \t]*(?:\r?\n|$)){2,}/gm,
      (block) => {
        const rows = block.replace(/\r?\n$/, "").split(/\r?\n/);
        if (rows.length < 2 || !isTableSeparatorLine(rows[1])) return block;
        const idx = tableBlocks.length;
        tableBlocks.push(rows);
        return `\u0000TB${idx}\u0000`;
      }
    );
    const lines = esc(withTables).split(/\r?\n/);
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
      const tb = trimmed.match(/^\u0000TB(\d+)\u0000$/);
      if (tb) { flushAll(); html.push(renderTableBlock(tableBlocks[Number(tb[1])])); continue; }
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

  function renderDiffLines(diff) {
    return String(diff || "")
      .split("\n")
      .map((line) => {
        const safe = esc(line) || " ";
        if (line.startsWith("diff --git")) return `<span class="diff-line diff-file">${safe}</span>`;
        if (line.startsWith("---") || line.startsWith("+++") || line.startsWith("index ")) return `<span class="diff-line diff-meta">${safe}</span>`;
        if (line.startsWith("@@")) return `<span class="diff-line diff-hunk">${safe}</span>`;
        if (line.startsWith("+")) return `<span class="diff-line diff-add">${safe}</span>`;
        if (line.startsWith("-")) return `<span class="diff-line diff-del">${safe}</span>`;
        return `<span class="diff-line">${safe}</span>`;
      })
      .join("");
  }

  let providerIconUid = 0;

  const PROVIDER_ICONS = {
    claude:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><line x1="12" y1="3" x2="12" y2="21"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="5.6" y1="5.6" x2="18.4" y2="18.4"/><line x1="18.4" y1="5.6" x2="5.6" y2="18.4"/><line x1="7.5" y1="3.8" x2="16.5" y2="20.2"/><line x1="20.2" y1="7.5" x2="3.8" y2="16.5"/></svg>',
    codex:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"><circle cx="12" cy="12" r="3.1"/><path d="M12 3.2a4.3 4.3 0 0 1 4.1 3l2.9 1.7a4.3 4.3 0 0 1 1.4 5.8l-1.5 2.6a4.3 4.3 0 0 1-5.8 1.5l-1.1-.6"/><path d="M12 20.8a4.3 4.3 0 0 1-4.1-3L5 16.1a4.3 4.3 0 0 1-1.4-5.8l1.5-2.6a4.3 4.3 0 0 1 5.8-1.5l1.1.6"/><path d="M9.3 8.9l5.4-3.1M14.7 15.1l-5.4 3.1M9.3 15.1V8.9M14.7 8.9v6.2"/></svg>',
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
    minimal: "Mínimo",
    low: "Bajo",
    medium: "Medio",
    high: "Alto",
    xhigh: "Extra alto",
    max: "Máximo",
  };
  const ALL_EFFORTS = ["", "low", "medium", "high", "xhigh", "max"];

  const DISCOVERED_EFFORT_PRESETS = new Set(["opencode", "gemini", "antigravity"]);

  function pickerPreset(account) {
    return String(account?.preset || "").trim().toLowerCase();
  }

  function pickerEffortLabel(effort) {
    return Object.prototype.hasOwnProperty.call(EFFORT_LABELS, effort) ? EFFORT_LABELS[effort] : effort;
  }

  function pickerRequiresDiscovery(account) {
    return DISCOVERED_EFFORT_PRESETS.has(pickerPreset(account));
  }

  function pickerVariantId(group, effort) {
    const variants = group?.variants || {};
    const id = Object.prototype.hasOwnProperty.call(variants, effort) ? variants[effort] : "";
    return typeof id === "string" ? id.trim() : "";
  }

  function pickerAvailableEfforts(account, group) {
    if (!account || account.adapter === "mock") return [""];
    const advertised = Array.isArray(group?.efforts) ? group.efforts : [];
    if (!pickerRequiresDiscovery(account)) {
      return advertised.length ? advertised : ALL_EFFORTS;
    }
    const explicit = advertised.filter((effort) => typeof effort === "string" && effort.trim());
    if (pickerPreset(account) === "antigravity") {
      // The variant map, not a suffix guess or the generic menu, proves those IDs exist.
      const variants = Object.keys(group?.variants || {}).filter((effort) => effort && pickerVariantId(group, effort));
      return ["", ...new Set([...explicit.filter((effort) => variants.includes(effort)), ...variants])];
    }
    return ["", ...new Set(explicit)];
  }

  function pickerGroupForModel(account, rows, modelId) {
    const model = String(modelId || "").trim();
    const same = rows.find((row) =>
      row.default_id === model || Object.values(row.variants || {}).includes(model)
    ) || rows.find((row) => row.key === model);
    if (same || pickerPreset(account) !== "opencode") return same || null;
    const hash = model.lastIndexOf("#");
    if (hash < 1) return null;
    const baseId = model.slice(0, hash);
    return rows.find((row) => row.default_id === baseId) || null;
  }

  function pickerEffortForSpec(account, group, spec) {
    if (!pickerRequiresDiscovery(account)) return effortFromSpec(spec?.model, spec?.reasoning_effort);
    const stored = String(spec?.reasoning_effort || "").trim();
    if (stored) {
      return pickerAvailableEfforts(account, group).includes(stored) ? stored : "";
    }
    const model = String(spec?.model || "").trim();
    if (pickerPreset(account) === "opencode" && group?.default_id && model.startsWith(`${group.default_id}#`)) {
      const legacy = model.slice(group.default_id.length + 1);
      return pickerAvailableEfforts(account, group).includes(legacy) ? legacy : "";
    }
    // A non-default ID from an old Antigravity config can still identify a real variant.
    // The default ID plus a blank effort must remain Auto, even if its ID has a suffix.
    if (pickerPreset(account) === "antigravity" && spec?.model && spec.model !== group?.default_id) {
      return pickerAvailableEfforts(account, group).find((effort) =>
        effort && pickerVariantId(group, effort) === spec.model
      ) || "";
    }
    return "";
  }

  function pickerResolveSelection(account, group, customId, requestedEffort) {
    const effort = String(requestedEffort || "").trim();
    const available = pickerAvailableEfforts(account, group);
    const resolved = available.includes(effort) ? effort : "";
    if (!group) {
      return { model: String(customId || "").trim(), reasoning_effort: resolved };
    }
    if (pickerPreset(account) === "antigravity") {
      const variant = resolved && pickerVariantId(group, resolved);
      return {
        model: variant || group.default_id,
        reasoning_effort: variant ? resolved : "",
      };
    }
    if (pickerRequiresDiscovery(account)) {
      return { model: group.default_id, reasoning_effort: resolved };
    }
    if (Object.keys(group.variants || {}).length) {
      const variant = pickerVariantId(group, effort);
      return {
        model: variant || group.default_id,
        reasoning_effort: variant ? effort : effortFromSpec(group.default_id, ""),
      };
    }
    return { model: group.default_id, reasoning_effort: effort };
  }
  const CHEVRON_UD_SVG =
    '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="5 6 8 3 11 6"/><polyline points="5 10 8 13 11 10"/></svg>';
  const CHEVRON_RIGHT_SVG =
    '<svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 4 10 8 6 12"/></svg>';
  const REFRESH_SVG =
    '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M13 8a5 5 0 1 1-1.3-3.4L13 6"/><polyline points="13 2.5 13 6 9.5 6"/></svg>';
  const PLUS_SVG =
    '<svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" aria-hidden="true"><line x1="8" y1="3.2" x2="8" y2="12.8"/><line x1="3.2" y1="8" x2="12.8" y2="8"/></svg>';
  const ARROW_LEFT_SVG =
    '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="12.5" y1="8" x2="3.5" y2="8"/><polyline points="7 4.5 3.5 8 7 11.5"/></svg>';

  function iconForProvider(iconOrPreset) {
    const k = String(iconOrPreset || "").toLowerCase();
    if (k === "antigravity" || k === "gemini") return renderGeminiIconSvg(14);
    if (k === "opencode" || k === "open-code" || k === "open code") return renderOpenCodeIconSvg(14);
    if (k === "anthropic" || k === "claude") return PROVIDER_ICONS.claude;
    if (k === "openai" || k === "codex") return PROVIDER_ICONS.codex;
    return PROVIDER_ICONS[k] || PROVIDER_ICONS.mock;
  }

  const USAGE_LEVELS = ["ok", "warn", "critical", "muted"];

  function usagePercent(value) {
    if (value == null || value === "") return null;
    const raw = typeof value === "string" ? value.replace(/[%\s]/g, "") : value;
    const num = Number(raw);
    if (!Number.isFinite(num)) return null;
    return Math.min(100, Math.max(0, num));
  }

  function usageLevelFromRemaining(remaining) {
    const pct = usagePercent(remaining);
    if (pct == null) return "muted";
    if (pct <= 15) return "critical";
    if (pct <= 35) return "warn";
    return "ok";
  }

  function normalizeUsageLevel(level, remaining) {
    const key = String(level || "").trim().toLowerCase();
    return USAGE_LEVELS.includes(key) ? key : usageLevelFromRemaining(remaining);
  }

  function formatUsageWindowLabel(rawWindow) {
    const raw = String(rawWindow ?? "").trim();
    if (!raw) return "";
    const key = raw.toLowerCase().replace(/\s+/g, " ").replace(/[*_]+$/g, "").trim();
    if (/^(?:5|five)[\s-]*(?:h|hr|hrs|hour|hours|horas?)\b/.test(key)) return "5 horas";
    if (/^(?:weekly|semanal)\b/.test(key)) return "Semanal";
    if (/^7[\s-]*(?:d|day|days|d[ií]as?)\b/.test(key)) return "Semanal";
    return raw;
  }

  const USAGE_ISO_RESET_RE =
    /^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?(?:Z|[+-]\d{2}:?\d{2})?)?$/i;

  function formatUsageResetLabel(resetsAt, nowMs = Date.now()) {
    const raw = String(resetsAt ?? "").trim();
    if (!raw) return "";
    if (!USAGE_ISO_RESET_RE.test(raw)) return raw;
    const targetMs = Date.parse(raw);
    if (!Number.isFinite(targetMs)) return "";
    if (new Date(targetMs).getUTCFullYear() <= 1971) return "";
    const now = Number.isFinite(Number(nowMs)) ? Number(nowMs) : Date.now();
    const diffMs = targetMs - now;
    if (diffMs <= 0) return "";
    const totalMin = Math.max(1, Math.ceil(diffMs / 60000));
    const days = Math.floor(totalMin / 1440);
    const hours = Math.floor((totalMin % 1440) / 60);
    const mins = totalMin % 60;
    if (days > 0) return hours > 0 ? `${days} d ${hours} h` : `${days} d`;
    if (hours > 0) return mins > 0 ? `${hours} h ${mins} min` : `${hours} h`;
    return `${mins} min`;
  }

  function formatUsagePercent(value) {
    const pct = usagePercent(value);
    if (pct == null) return "";
    const rounded = Math.round(pct * 10) / 10;
    return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1);
  }

  function formatUsageCompact(value) {
    const num = Math.max(0, Number(value) || 0);
    if (num >= 1e6) return `${Math.round((num / 1e6) * 10) / 10}M`.replace(".0M", "M");
    if (num >= 1000) return `${Math.round((num / 1000) * 10) / 10}k`.replace(".0k", "k");
    return String(Math.round(num));
  }

  // Mirror usage_monitor._format_total_tokens so cached/legacy payloads and the
  // live backend always render the same worker token figure.
  function formatUsageTotalTokens(total) {
    const raw = Number(total);
    const value = Number.isFinite(raw) ? Math.max(0, Math.round(raw)) : 0;
    if (value < 1000) return `${value} tokens`;
    if (value < 999950) {
      const text = (value / 1000).toFixed(1).replace(/0+$/, "").replace(/\.$/, "");
      return `${text}k tokens`;
    }
    const text = (value / 1e6).toFixed(2).replace(/0+$/, "").replace(/\.$/, "");
    return `${text}M tokens`;
  }

  function formatSvgNumber(value) {
    return String(Math.round(Number(value) * 100) / 100);
  }

  function providerIconAttrs(px) {
    return `width="${px}" height="${px}" aria-hidden="true" focusable="false"`;
  }

  // Official Google Gemini sparkle (2025 four-color mark), 28x28 viewBox.
  // Each arm gets a radial wash anchored at its tip; a final blue wash keeps
  // the centre and right arm blue, matching Google's four-colour icon.
  const GEMINI_SPARKLE_PATH =
    "M14 28C14 26.0633 13.6267 24.2433 12.88 22.54C12.1567 20.8367 11.165 19.355 9.905 18.095C8.645 16.835 7.16333 15.8433 5.46 15.12C3.75667 14.3733 1.93667 14 0 14C1.93667 14 3.75667 13.6383 5.46 12.915C7.16333 12.1683 8.645 11.165 9.905 9.905C11.165 8.645 12.1567 7.16333 12.88 5.46C13.6267 3.75667 14 1.93667 14 0C14 1.93667 14.3617 3.75667 15.085 5.46C15.8317 7.16333 16.835 8.645 18.095 9.905C19.355 11.165 20.8367 12.1683 22.54 12.915C24.2433 13.6383 26.0633 14 28 14C26.0633 14 24.2433 14.3733 22.54 15.12C20.8367 15.8433 19.355 16.835 18.095 18.095C16.835 19.355 15.8317 20.8367 15.085 22.54C14.3617 24.2433 14 26.0633 14 28Z";

  // Official opencode.ai brand mark, canonical 4:5 portrait geometry. The
  // hollow frame surrounds a recessed lower block; the upper slot stays open.
  const OPENCODE_FRAME_PATH = "M24 8H8V32H24V8ZM32 40H0V0H32V40Z";
  const OPENCODE_INNER_PATH = "M24 32H8V16H24V32Z";

  function geminiArmGradient(id, cx, cy, radius, color) {
    return (
      `<radialGradient id="${id}" gradientUnits="userSpaceOnUse" cx="${cx}" cy="${cy}" r="${radius}">` +
      `<stop stop-color="${color}"/><stop offset=".6" stop-color="${color}"/><stop offset="1" stop-color="${color}" stop-opacity="0"/>` +
      `</radialGradient>`
    );
  }

  function renderGeminiIconSvg(px) {
    const uid = ++providerIconUid;
    const redId = `gemini-gradient-${uid}-red`;
    const yellowId = `gemini-gradient-${uid}-yellow`;
    const greenId = `gemini-gradient-${uid}-green`;
    const blueId = `gemini-gradient-${uid}-blue`;
    return (
      `<svg ${providerIconAttrs(px)} viewBox="0 0 28 28" fill="none" preserveAspectRatio="xMidYMid meet" class="provider-icon-svg provider-icon-gemini" shape-rendering="geometricPrecision">` +
      `<defs>` +
      geminiArmGradient(redId, 14, 0, 13, "#FA4442") +
      geminiArmGradient(yellowId, 0, 14, 13, "#F9BD12") +
      geminiArmGradient(greenId, 14, 28, 13, "#09BA61") +
      geminiArmGradient(blueId, 28, 14, 18, "#3186FF") +
      `</defs>` +
      `<path d="${GEMINI_SPARKLE_PATH}" fill="#3186FF"/>` +
      `<path d="${GEMINI_SPARKLE_PATH}" fill="url(#${redId})"/>` +
      `<path d="${GEMINI_SPARKLE_PATH}" fill="url(#${yellowId})"/>` +
      `<path d="${GEMINI_SPARKLE_PATH}" fill="url(#${greenId})"/>` +
      `<path d="${GEMINI_SPARKLE_PATH}" fill="url(#${blueId})"/>` +
      `</svg>`
    );
  }

  function renderOpenCodeIconSvg(px) {
    return `<svg ${providerIconAttrs(px)} viewBox="0 0 32 40" fill="none" preserveAspectRatio="xMidYMid meet" class="provider-icon-svg provider-icon-opencode" shape-rendering="geometricPrecision"><path d="${OPENCODE_FRAME_PATH}" fill="#EEEEEE"/><path d="${OPENCODE_INNER_PATH}" fill="#4B4B4B"/></svg>`;
  }

  function renderProviderIconSvg(icon, size = 14) {
    const numeric = Number(size);
    const px = Number.isFinite(numeric) && numeric > 0 ? Math.round(numeric * 10) / 10 : 14;
    const key = String(icon || "").trim().toLowerCase();

    if (key === "gemini" || key === "antigravity") return renderGeminiIconSvg(px);
    if (key === "opencode" || key === "open-code" || key === "open code") return renderOpenCodeIconSvg(px);
    if (key === "gauge" || key === "usage" || key === "dial") {
      return `<svg ${providerIconAttrs(px)} viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" class="provider-icon-svg provider-icon-gauge"><path d="M4.2 18.2a8.9 8.9 0 1 1 15.6 0"/><path d="M12 13.6l3.6-3.6"/><circle cx="12" cy="14.2" r="1.3" fill="currentColor" stroke="none"/></svg>`;
    }

    const base = iconForProvider(key);
    return base.replace("<svg ", `<svg ${providerIconAttrs(px)} `);
  }

  function usageAccountIcon(account) {
    const icon = String((account && account.icon) || "").trim().toLowerCase();
    if (icon) return icon;
    const provider = String((account && account.provider) || "").trim().toLowerCase();
    return provider === "opencode" ? "opencode" : "gemini";
  }

  function usageAccountIsGemini(account) {
    const acc = account && typeof account === "object" ? account : {};
    const provider = String(acc.provider || "").trim().toLowerCase();
    return provider === "antigravity" || usageAccountIcon(acc) === "gemini";
  }

  function isFiveHourUsageRing(ring) {
    const entry = ring && typeof ring === "object" ? ring : {};
    const id = String(entry.id || "").trim().toLowerCase();
    if (id === "5h" || id.startsWith("5h_")) return true;
    const label = String(entry.label || entry.raw_window || "").trim().toLowerCase();
    return /^(?:5|five)[\s-]*(?:h|hr|hrs|hour|hours|horas?)\b/.test(label);
  }

  function preferredGeminiUsageRing(rings) {
    const list = Array.isArray(rings) ? rings : [];
    for (const ring of list) {
      if (ring && typeof ring === "object" && isFiveHourUsageRing(ring)) return ring;
    }
    return list.length ? list[0] : null;
  }

  function usageProviderLabel(provider) {
    const key = String(provider || "").trim().toLowerCase();
    const map = {
      antigravity: "Gemini",
      gemini: "Gemini",
      opencode: "OpenCode",
      claude: "Claude",
      anthropic: "Claude",
      codex: "OpenAI",
      openai: "OpenAI",
      ollama: "Ollama",
      openrouter: "OpenRouter",
      aider: "Aider",
    };
    return map[key] || (key ? key.charAt(0).toUpperCase() + key.slice(1) : "Cuenta");
  }

  function usageAccountTitle(account) {
    const acc = account && typeof account === "object" ? account : {};
    const explicit = String(acc.label || "").trim();
    if (explicit) return explicit;
    const providerLabel = usageProviderLabel(acc.provider);
    const name = String(acc.account_name || acc.account_label || "").trim();
    if (name) {
      return name.toLowerCase().includes(providerLabel.toLowerCase()) ? name : `${providerLabel} · ${name}`;
    }
    const title = String(acc.title || "").trim();
    return title || providerLabel;
  }

  function usageRingCircle(ring, radius, strokeWidth) {
    const entry = ring && typeof ring === "object" ? ring : {};
    const pct = usagePercent(entry.remaining);
    const level = normalizeUsageLevel(entry.level, pct);
    const circumference = 2 * Math.PI * radius;
    const visible = pct == null ? 0 : pct;
    const offset = circumference * (1 - visible / 100);
    const hidden = pct == null || pct <= 0;
    const ringId = entry.id ? ` data-ring-id="${esc(entry.id)}"` : "";
    return (
      `<circle class="usage-ring-track" cx="18" cy="18" r="${radius}" fill="none" stroke-width="${strokeWidth}"${ringId}/>` +
      `<circle class="usage-ring-arc level-${level}" cx="18" cy="18" r="${radius}" fill="none" stroke-width="${strokeWidth}" stroke-linecap="round" transform="rotate(-90 18 18)" stroke-dasharray="${formatSvgNumber(circumference)}" stroke-dashoffset="${formatSvgNumber(offset)}"${ringId}${hidden ? ' opacity="0"' : ""}/>`
    );
  }

  function renderUsageRingSvg(account) {
    const acc = account && typeof account === "object" ? account : {};
    const rings = Array.isArray(acc.rings) ? acc.rings : [];
    // Gemini always mirrors OpenCode's single-ring, large-icon geometry. Cached
    // snapshots from older backends may still carry two rings; collapse them to
    // the five-hour window (the short-term limit users watch most) instead of
    // shrinking the icon, falling back to the first window when it is absent.
    const gemini = usageAccountIsGemini(acc);
    const icon = usageAccountIcon(acc);
    const opencode = !gemini && icon === "opencode";
    const dual = !gemini && rings.length >= 2;
    const specs = dual
      ? [
          { ring: rings[0], radius: 16, strokeWidth: 2.4 },
          { ring: rings[1], radius: 12.2, strokeWidth: 2.4 },
        ]
      : [
          {
            ring: gemini ? preferredGeminiUsageRing(rings) : rings[0] || null,
            radius: 15.5,
            strokeWidth: 2.4,
          },
        ];
    // A filled square frame reads heavier than the concave Gemini sparkle in
    // the same box, so OpenCode gets a smaller box inside the identical ring.
    const iconSize = dual ? 16 : opencode ? 14 : 18;
    const iconOffset = (36 - iconSize) / 2;
    const circles = specs
      .map((spec) => usageRingCircle(spec.ring, spec.radius, spec.strokeWidth))
      .join("");
    return `<svg class="usage-ring-svg" width="34" height="34" viewBox="0 0 36 36" fill="none" aria-hidden="true" focusable="false" shape-rendering="geometricPrecision">${circles}<g transform="translate(${iconOffset} ${iconOffset})">${renderProviderIconSvg(icon, iconSize)}</g></svg>`;
  }

  function usageRingAriaLabel(account) {
    const acc = account && typeof account === "object" ? account : {};
    const title = usageAccountTitle(acc);
    const rings = Array.isArray(acc.rings) ? acc.rings : [];
    const details = [];
    for (const ring of rings) {
      if (!ring || typeof ring !== "object") continue;
      const pct = usagePercent(ring.remaining);
      if (pct == null) continue;
      const label = formatUsageWindowLabel(ring.label || ring.raw_window || "");
      details.push(`${label ? `${label} ` : ""}${formatUsagePercent(pct)} % restante`);
    }
    if (details.length) return `Uso de ${title}: ${details.join(", ")}`;
    const status = String(acc.status_label || acc.detail || "").trim();
    return status ? `Uso de ${title}: ${status}` : `Uso de ${title}`;
  }

  function renderUsageRingsHtml(accounts) {
    if (!Array.isArray(accounts) || accounts.length === 0) return "";
    const buttons = [];
    for (const account of accounts) {
      if (!account || typeof account !== "object") continue;
      const classes = ["usage-ring-btn"];
      if (account.live && account.live.active) classes.push("is-active");
      if (!account.authenticated) classes.push("is-muted");
      const accountId = String(account.id || "");
      const provider = String(account.provider || "");
      buttons.push(
        `<button type="button" class="${classes.join(" ")}" data-account-id="${esc(accountId)}" data-provider="${esc(provider)}" aria-label="${esc(usageRingAriaLabel(account))}">${renderUsageRingSvg(account)}</button>`
      );
    }
    return buttons.join("");
  }

  function usageGroupWindows(group) {
    if (!group || typeof group !== "object") return [];
    if (Array.isArray(group.windows)) return group.windows;
    if (Array.isArray(group.rows)) return group.rows;
    if (Array.isArray(group.items)) return group.items;
    return [];
  }

  function usageGroupTitle(group) {
    const grp = group && typeof group === "object" ? group : {};
    return String(grp.name || grp.title || grp.label || grp.group || "").trim() || "Uso";
  }

  // Antigravity reports the combined quota group as "Claude and GPT models"
  // (older cached snapshots may still say "Claude and GPT" or "Claude & GPT").
  // The UI now presents that account only as Claude, so collapse every such
  // combined label here rather than relying on the backend snapshot format.
  function formatUsageGroupLabel(rawGroup) {
    const raw = String(rawGroup ?? "").trim().replace(/\s+/g, " ");
    if (!raw) return "";
    const key = raw.toLowerCase();
    if (key.replace(/[-_\s]+/g, " ") === "opencode relay") return "opencode-relay";
    const mentionsClaude = /\bclaude\b/.test(key) || /\banthropic\b/.test(key);
    const mentionsGpt = key.includes("gpt") || /\bopenai\b/.test(key) || /\bcodex\b/.test(key);
    if (mentionsClaude && mentionsGpt) return "Claude";
    return raw;
  }

  function usageWindowStatus(account, win) {
    const w = win && typeof win === "object" ? win : {};
    const acc = account && typeof account === "object" ? account : {};
    return String(w.status || w.status_label || w.detail || acc.status_label || acc.detail || "Sin datos").trim() || "Sin datos";
  }

  function usageLiveTokens(live) {
    if (!live || typeof live !== "object") return 0;
    const explicit = Number(live.total_tokens ?? live.tokens);
    if (Number.isFinite(explicit) && explicit > 0) return explicit;
    return ["input_tokens", "output_tokens", "thinking_tokens"].reduce((sum, key) => {
      const value = Number(live[key]);
      return sum + (Number.isFinite(value) && value > 0 ? value : 0);
    }, 0);
  }

  function hasUsageLiveInfo(live) {
    if (!live || typeof live !== "object") return false;
    const requests = Number(live.requests);
    if (Number.isFinite(requests) && requests > 0) return true;
    if (usageLiveTokens(live) > 0) return true;
    if (String(live.relay_session || "").trim()) return true;
    if (live.relay_used != null && Number.isFinite(Number(live.relay_used))) return true;
    if (live.relay_remaining != null && Number.isFinite(Number(live.relay_remaining))) return true;
    return Boolean(live.active);
  }

  function usageLiveSummary(live) {
    const parts = [];
    const requests = Number(live && live.requests);
    if (Number.isFinite(requests) && requests > 0) parts.push(`${formatUsageCompact(requests)} req`);
    const tokens = usageLiveTokens(live);
    if (tokens > 0) parts.push(`${formatUsageCompact(tokens)} tok`);
    const session = String((live && live.relay_session) || "").trim();
    if (session) parts.push(`sesión ${session}`);
    const used = live && live.relay_used != null && Number.isFinite(Number(live.relay_used)) ? Number(live.relay_used) : null;
    const limit = live && live.relay_limit != null && Number.isFinite(Number(live.relay_limit)) ? Number(live.relay_limit) : null;
    if (used != null && limit != null) parts.push(`relay ${used}/${limit}`);
    else if (used != null) parts.push(`relay ${used}`);
    if (!parts.length) parts.push("sesión activa");
    return `En vivo: ${parts.join(" · ")}`;
  }

  function opencodeWorkerTokensText(groups, live) {
    const windows = [];
    for (const group of Array.isArray(groups) ? groups : []) {
      for (const rawWindow of usageGroupWindows(group)) {
        const win = rawWindow && typeof rawWindow === "object" ? rawWindow : { label: rawWindow };
        const label = String(win.label || win.raw_window || win.window || "");
        windows.push({ win, tokenLabel: /tokens?/i.test(label) });
      }
    }
    // Token-labelled windows always win over unrelated legacy rows.
    windows.sort((a, b) => Number(b.tokenLabel) - Number(a.tokenLabel));

    for (const entry of windows) {
      const text = String(entry.win.value_text ?? "").trim();
      if (text) return text;
    }
    for (const entry of windows) {
      const rawTotal = entry.win.total_tokens;
      if (rawTotal == null || rawTotal === "") continue;
      const total = Number(rawTotal);
      if (Number.isFinite(total)) return formatUsageTotalTokens(total);
    }

    const liveInfo = live && typeof live === "object" ? live : {};
    const rawWorker = liveInfo.worker_tokens;
    if (rawWorker != null && rawWorker !== "") {
      const worker = Number(rawWorker);
      if (Number.isFinite(worker)) return formatUsageTotalTokens(worker);
    }
    const summed = ["input_tokens", "output_tokens", "thinking_tokens"].reduce((sum, key) => {
      const value = Number(liveInfo[key]);
      return sum + (Number.isFinite(value) ? value : 0);
    }, 0);
    return formatUsageTotalTokens(summed);
  }

  function renderUsagePopoverHtml(account) {
    const acc = account && typeof account === "object" ? account : {};
    const icon = usageAccountIcon(acc);
    const isOpenCode = String(acc.provider || "").trim().toLowerCase() === "opencode" || icon === "opencode";
    let title = usageAccountTitle(acc);
    if (isOpenCode) {
      // Cached account labels may still carry the legacy "Principal" role
      // suffix; OpenCode is presented with a single clean heading.
      title = title.replace(/\s*·\s*Principal\s*$/i, "").trim();
      if (!title || /^principal$/i.test(title)) title = "OpenCode";
    }
    const groups = Array.isArray(acc.groups) ? acc.groups : [];
    let body;

    if (isOpenCode) {
      // OpenCode always exposes a single aggregated worker-token metric. Older
      // cached payloads may still carry Sesión/Peticiones rows (or omit the
      // metric entirely); ignore them and never fall back to the connection
      // status ("Conectada"), which is not a token count.
      const tokensText = opencodeWorkerTokensText(groups, acc.live);
      body =
        `<div class="usage-popover-group"><div class="usage-popover-group-title">opencode-relay</div>` +
        `<div class="usage-popover-metric-row"><span class="usage-popover-window">Tokens workers</span>` +
        `<span class="usage-popover-metric-val">${esc(tokensText)}</span></div></div>`;
    } else {
      const rows = [];
      for (const group of groups) {
        const windows = usageGroupWindows(group);
        const items = [];
        for (const rawWindow of windows) {
          const win = rawWindow && typeof rawWindow === "object" ? rawWindow : { label: rawWindow };
          const label = formatUsageWindowLabel(win.label || win.raw_window || win.window || "");
          // Metric-only windows (for example the total worker tokens of the
          // opencode-relay) carry a text value and no quota, so they must not
          // render an empty progress bar.
          if (win.metric_only === true || (win.remaining == null && win.value_text)) {
            const valueText = String(win.value_text ?? "").trim() || usageWindowStatus(acc, win);
            items.push(
              `<div class="usage-popover-metric-row"><span class="usage-popover-window">${esc(label)}</span><span class="usage-popover-metric-val">${esc(valueText)}</span></div>`
            );
            continue;
          }
          const pct = usagePercent(win.remaining);
          const level = normalizeUsageLevel(win.level, pct);
          const pctText = pct == null ? usageWindowStatus(acc, win) : `${formatUsagePercent(pct)} % restante`;
          const width = pct == null ? 0 : pct;
          const reset = formatUsageResetLabel(win.resets_at || win.reset || "");
          items.push(
            `<div class="usage-popover-row"><span class="usage-popover-window">${esc(label)}</span><div class="usage-bar-track"><div class="usage-bar-fill level-${level}" style="width: ${formatUsagePercent(width)}%"></div></div><span class="usage-popover-pct level-${level}">${esc(pctText)}</span><span class="usage-popover-reset">${esc(reset)}</span></div>`
          );
        }
        rows.push(
          `<div class="usage-popover-group"><div class="usage-popover-group-title">${esc(formatUsageGroupLabel(usageGroupTitle(group)))}</div>${items.join("")}</div>`
        );
      }
      body = rows.length
        ? rows.join("")
        : `<div class="usage-popover-empty">${esc(acc.detail || acc.status_label || "Sin datos de uso disponibles.")}</div>`;
    }

    let live = "";
    // OpenCode shows the relay panel with the aggregated worker tokens only;
    // the request/breakdown footer would duplicate that information.
    if (!isOpenCode && hasUsageLiveInfo(acc.live)) {
      live = `<div class="usage-popover-live">${esc(usageLiveSummary(acc.live))}</div>`;
    }

    return (
      `<div class="usage-popover-head">${renderProviderIconSvg("gauge", 14)}<span>Uso</span></div>` +
      `<div class="usage-popover-account"><span class="usage-popover-account-icon">${renderProviderIconSvg(icon, 18)}</span><span class="usage-popover-account-title" title="${esc(title)}">${esc(title)}</span></div>` +
      body +
      live
    );
  }

  function executionRecoveryView(input) {
    const { connection, cancelling, busy, runStatus, uncertainSend, pendingResume } = input;
    if (connection === "starting") return { kind: "connecting", label: "Conectando…" };
    if (connection === "reconnecting") return { kind: "connecting", label: "Reconectando… El borrador se conserva." };
    if (connection === "syncing") return { kind: "connecting", label: "Sincronizando el estado del servidor…" };
    if (cancelling) return { kind: "cancelling", label: "Deteniendo la ejecución…" };
    if (uncertainSend) return { kind: "warning", label: "No se confirmó el envío. Revisa la conversación antes de volver a enviarlo." };
    if (pendingResume) return { kind: "running", label: "Solicitando el reintento…" };
    if (busy) return { kind: "running", label: "Ejecución en curso" };
    if (runStatus === "failed") return { kind: "failed", label: "La ejecución falló" };
    if (runStatus === "cancelled") return { kind: "idle", label: "Ejecución cancelada" };
    if (["running", "planning", "final_review", "cancelling", "interrupted"].includes(runStatus)) {
      return { kind: "warning", label: "La ejecución guardada ya no está activa" };
    }
    return { kind: "idle", label: "Listo" };
  }

  function effortFromSpec(modelId, effortVal) {
    const eff = String(effortVal || "").trim().toLowerCase();
    if (eff) return eff;
    const m = String(modelId || "").match(/-(low|medium|high|xhigh|max)$/i);
    return m ? m[1].toLowerCase() : "";
  }

  function formatFileSize(bytes) {
    const value = Number(bytes);
    if (!Number.isFinite(value) || value <= 0) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB"];
    let size = value;
    let unit = 0;
    while (size >= 1024 && unit < units.length - 1) {
      size /= 1024;
      unit += 1;
    }
    const rounded = unit === 0 ? Math.round(size) : Math.round(size * 10) / 10;
    return `${Number.isInteger(rounded) ? rounded : rounded.toFixed(1)} ${units[unit]}`;
  }

  function isSafeAttachmentUrl(rawUrl) {
    const url = String(rawUrl ?? "").trim();
    if (!url) return false;
    if (/[\u0000-\u001f\u007f]/.test(url)) return false;
    const lower = url.toLowerCase();
    return (
      url.startsWith("/api/attachments/") ||
      lower.startsWith("blob:") ||
      lower.startsWith("data:image/")
    );
  }

  function attachmentName(attachment) {
    return String(
      attachment.name ||
        attachment.filename ||
        attachment.file_name ||
        attachment.original_name ||
        "adjunto"
    );
  }

  function attachmentSize(attachment) {
    return attachment.size ?? attachment.size_bytes ?? attachment.bytes ?? 0;
  }

  function attachmentKindFromMime(mime, filename) {
    const mimeType = String(mime || "").toLowerCase();
    if (mimeType.startsWith("image/")) return "image";
    const name = String(filename || "");
    if (/\.(apng|avif|bmp|gif|heic|heif|ico|jpe?g|png|svg|webp)$/i.test(name)) {
      return "image";
    }
    return "file";
  }

  function attachmentKind(attachment, name) {
    const explicit = String(attachment.kind || "").trim().toLowerCase();
    if (explicit) return explicit;
    return attachmentKindFromMime(
      attachment.mime_type || attachment.mimeType || attachment.type,
      name
    );
  }

  function attachmentExtension(name) {
    const match = String(name).match(/\.([a-z0-9]{1,8})$/i);
    return match ? match[1].toUpperCase() : "FILE";
  }

  function renderAttachmentsHtml(attachments) {
    if (!Array.isArray(attachments) || attachments.length === 0) return "";

    const items = [];
    for (const attachment of attachments) {
      if (!attachment || typeof attachment !== "object") continue;
      const url = String(
        attachment.url || attachment.download_url || attachment.href || ""
      ).trim();
      if (!isSafeAttachmentUrl(url)) continue;

      const name = attachmentName(attachment);
      const safeUrl = escapeHtml(url);
      const safeName = escapeHtml(name);
      const kind = attachmentKind(attachment, name);

      if (kind === "image") {
        items.push(
          `<figure class="msg-attachment-image"><button type="button" class="attachment-image-btn" data-lightbox-src="${safeUrl}" data-lightbox-name="${safeName}"><img src="${safeUrl}" alt="${safeName}" loading="lazy"></button></figure>`
        );
        continue;
      }

      const extension = escapeHtml(attachmentExtension(name));
      const size = escapeHtml(formatFileSize(attachmentSize(attachment)));
      items.push(
        `<a class="msg-attachment-file" href="${safeUrl}" download="${safeName}"><span class="msg-attachment-ext">${extension}</span><span class="msg-attachment-name">${safeName}</span><span class="msg-attachment-size">${size}</span></a>`
      );
    }

    if (items.length === 0) return "";
    return `<div class="msg-attachments">${items.join("")}</div>`;
  }

  const api = {
    escapeHtml,
    esc,
    DEFAULT_TEAM_NAMES,
    displayNameFor,
    messageKind,
    taskChipClass,
    planProgress,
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
    agentMatches,
    renderCodeBlock,
    renderInline,
    renderMarkdown,
    renderDiffLines,
    PROVIDER_ICONS,
    EFFORT_LABELS,
    ALL_EFFORTS,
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
    usageLevelFromRemaining,
    formatUsageWindowLabel,
    formatUsageGroupLabel,
    formatUsageTotalTokens,
    formatUsageResetLabel,
    renderProviderIconSvg,
    renderUsageRingSvg,
    renderUsageRingsHtml,
    renderUsagePopoverHtml,
    effortFromSpec,
    executionRecoveryView,
    formatFileSize,
    formatBytes: formatFileSize,
    isSafeAttachmentUrl,
    attachmentKindFromMime,
    renderAttachmentsHtml,
  };

  if (typeof window !== "undefined") {
    window.AgentTeamUI = Object.assign({}, window.AgentTeamUI || {}, api);
  }
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})();
