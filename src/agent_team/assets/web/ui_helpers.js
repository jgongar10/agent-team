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

  // Kept as a short alias so existing callers can keep using esc().
  const esc = escapeHtml;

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
    // Reject control characters before checking the allow-listed prefixes.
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
    formatFileSize,
    // Compatibility alias used by earlier composer code.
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
