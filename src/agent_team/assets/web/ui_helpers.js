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
    if (k === "antigravity" || k === "gemini") return PROVIDER_ICONS.gemini;
    if (k === "anthropic" || k === "claude") return PROVIDER_ICONS.claude;
    if (k === "openai" || k === "codex") return PROVIDER_ICONS.codex;
    return PROVIDER_ICONS[k] || PROVIDER_ICONS.mock;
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
    CHEVRON_UD_SVG,
    CHEVRON_RIGHT_SVG,
    REFRESH_SVG,
    PLUS_SVG,
    ARROW_LEFT_SVG,
    iconForProvider,
    effortFromSpec,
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
