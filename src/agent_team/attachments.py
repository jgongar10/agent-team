"""Zero-dependency storage and parsing helpers for chat attachments.

Attachments live under ``<repo>/.agent-team/uploads``.  Every upload is stored
with a random identifier, a sanitized filename, and a JSON sidecar containing
the metadata needed to serve it later through the local Web UI.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import mimetypes
import os
import re
import tempfile
import uuid
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
MAX_ATTACHMENTS_PER_MESSAGE = 10
MAX_INLINE_TEXT_CHARS = 8000

ALLOWED_IMAGE_MIMES = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/gif"}
)

#: Extensions that are always treated as text, even when ``mimetypes`` does not
#: know about them (or guesses something unhelpful).
TEXT_EXTENSIONS = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".rst",
        ".py",
        ".pyi",
        ".js",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".jsx",
        ".json",
        ".jsonl",
        ".toml",
        ".yaml",
        ".yml",
        ".css",
        ".scss",
        ".sass",
        ".less",
        ".html",
        ".htm",
        ".xml",
        ".csv",
        ".tsv",
        ".sh",
        ".bash",
        ".zsh",
        ".fish",
        ".sql",
        ".rs",
        ".go",
        ".java",
        ".kt",
        ".kts",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".cxx",
        ".hpp",
        ".cs",
        ".rb",
        ".php",
        ".pl",
        ".lua",
        ".swift",
        ".m",
        ".mm",
        ".r",
        ".dart",
        ".ex",
        ".exs",
        ".erl",
        ".hrl",
        ".clj",
        ".cljs",
        ".scala",
        ".vue",
        ".svelte",
        ".astro",
        ".log",
        ".diff",
        ".patch",
        ".svg",
        ".ini",
        ".cfg",
        ".conf",
        ".env",
        ".properties",
        ".gradle",
        ".tex",
        ".bib",
        ".org",
        ".adoc",
    }
)

_TEXT_APPLICATION_MIMES = frozenset(
    {
        "application/ecmascript",
        "application/graphql",
        "application/javascript",
        "application/json",
        "application/ld+json",
        "application/sql",
        "application/toml",
        "application/typescript",
        "application/x-httpd-php",
        "application/x-javascript",
        "application/x-latex",
        "application/x-perl",
        "application/x-python",
        "application/x-ruby",
        "application/x-sh",
        "application/x-shellscript",
        "application/x-toml",
        "application/x-typescript",
        "application/x-yaml",
        "application/xhtml+xml",
        "application/xml",
        "application/yaml",
    }
)

_MIME_ALIASES = {
    "image/jpg": "image/jpeg",
    "image/pjpeg": "image/jpeg",
    "text/x-markdown": "text/markdown",
}

_ATTACHMENT_ID_RE = re.compile(r"^att-[0-9a-f]{12}$")
_UNSAFE_FILENAME_RE = re.compile(r"[^\w.-]+", re.UNICODE)
_DOT_RUN_RE = re.compile(r"\.{2,}")
_FILENAME_MAX_CHARS = 120


class AttachmentTooLargeError(ValueError):
    """Raised when an uploaded attachment exceeds the configured size limit."""


def uploads_dir(repo_root: Path) -> Path:
    """Return the directory where attachment files and sidecars are stored."""
    return Path(repo_root) / ".agent-team" / "uploads"


def _normalize_mime(mime_type: str) -> str:
    value = str(mime_type or "").strip().lower()
    if ";" in value:
        value = value.split(";", 1)[0].strip()
    return _MIME_ALIASES.get(value, value)


def _guess_mime(filename: str) -> str:
    guessed, _encoding = mimetypes.guess_type(str(filename or ""))
    return _normalize_mime(guessed or "")


def _basename(filename: str) -> str:
    raw = str(filename or "").replace("\\", "/")
    return raw.rsplit("/", 1)[-1]


def sanitize_filename(name: str) -> str:
    """Return a safe, single-component filename with its extension preserved."""
    base = _basename(name).replace("\x00", "").strip()
    if not base:
        return "attachment"

    base = _UNSAFE_FILENAME_RE.sub("_", base)
    base = _DOT_RUN_RE.sub(".", base)
    base = base.strip("._")
    if not base:
        return "attachment"

    if len(base) > _FILENAME_MAX_CHARS:
        suffix = Path(base).suffix
        if len(suffix) >= _FILENAME_MAX_CHARS:
            base = base[:_FILENAME_MAX_CHARS]
        else:
            stem = base[: _FILENAME_MAX_CHARS - len(suffix)].rstrip("._")
            base = (stem or "attachment") + suffix
        base = base[:_FILENAME_MAX_CHARS].rstrip("._")

    return base or "attachment"


def classify_attachment(filename: str, mime_type: str = "") -> tuple[str, str]:
    """Return ``(normalized_mime, kind)`` where kind is image, text, or file.

    SVG is deliberately never reported as an image: the Web UI serves uploads
    from its own origin and inline SVG can execute scripts (XSS).
    """
    normalized = _normalize_mime(mime_type)
    guessed = _guess_mime(filename)
    if not normalized or normalized == "application/octet-stream" or "/" not in normalized:
        normalized = guessed or "application/octet-stream"

    suffix = Path(_basename(filename)).suffix.lower()
    is_svg = suffix == ".svg" or normalized == "image/svg+xml" or guessed == "image/svg+xml"

    if is_svg:
        # Normalize the reported type even if a client lied about the mime,
        # but keep an explicit textual type (for example text/plain).
        if (
            suffix == ".svg"
            and guessed == "image/svg+xml"
            and not normalized.startswith("text/")
        ):
            normalized = "image/svg+xml"
        kind = "text" if (suffix in TEXT_EXTENSIONS or normalized.startswith("text/")) else "file"
        return normalized, kind

    if normalized in ALLOWED_IMAGE_MIMES:
        return normalized, "image"

    if (
        suffix in TEXT_EXTENSIONS
        or normalized.startswith("text/")
        or normalized in _TEXT_APPLICATION_MIMES
        or normalized.endswith(("+json", "+xml"))
    ):
        return normalized, "text"

    return normalized, "file"


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    """Write ``data`` to ``target`` using a temporary file in the same directory."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    encoded = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(target, encoded)


def save_attachment(
    repo_root: Path,
    *,
    filename: str,
    content_bytes: bytes,
    mime_type: str = "",
) -> dict[str, Any]:
    """Persist an upload and its JSON sidecar, returning the metadata dict."""
    if not isinstance(content_bytes, (bytes, bytearray, memoryview)):
        raise ValueError("El contenido del adjunto debe ser bytes.")
    payload = bytes(content_bytes)
    if not payload:
        raise ValueError("El adjunto está vacío.")
    if len(payload) > MAX_ATTACHMENT_BYTES:
        raise AttachmentTooLargeError(
            f"El adjunto supera el límite de {MAX_ATTACHMENT_BYTES} bytes."
        )

    repo = Path(repo_root)
    attach_dir = uploads_dir(repo)
    safe_name = sanitize_filename(filename)
    normalized_mime, kind = classify_attachment(safe_name, mime_type)
    att_id = f"att-{uuid.uuid4().hex[:12]}"
    target = attach_dir / f"{att_id}-{safe_name}"

    _atomic_write_bytes(target, payload)

    rel_path = Path(os.path.relpath(target, repo)).as_posix()
    text_excerpt = ""
    if kind == "text":
        text_excerpt = payload.decode("utf-8", errors="replace")[:300]

    metadata: dict[str, Any] = {
        "id": att_id,
        "name": safe_name,
        "mime_type": normalized_mime,
        "size": len(payload),
        "kind": kind,
        "rel_path": rel_path,
        "url": f"/api/attachments/{att_id}",
        "sha256": hashlib.sha256(payload).hexdigest(),
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "text_excerpt": text_excerpt,
    }
    _atomic_write_json(attach_dir / f"{att_id}.meta.json", metadata)
    return metadata


def _valid_attachment_id(attachment_id: Any) -> str | None:
    if not isinstance(attachment_id, str):
        return None
    if not _ATTACHMENT_ID_RE.fullmatch(attachment_id):
        return None
    return attachment_id


def load_attachment_meta(repo_root: Path, attachment_id: str) -> dict[str, Any] | None:
    """Load the sidecar for ``attachment_id``, or ``None`` if unavailable."""
    att_id = _valid_attachment_id(attachment_id)
    if att_id is None:
        return None

    meta_path = uploads_dir(repo_root) / f"{att_id}.meta.json"
    try:
        raw = meta_path.read_text(encoding="utf-8")
        payload = json.loads(raw)
    except (OSError, ValueError):
        return None

    if not isinstance(payload, dict):
        return None
    stored_id = payload.get("id")
    if isinstance(stored_id, str) and stored_id != att_id:
        return None
    return payload


def resolve_attachment_path(
    repo_root: Path, attachment_id: str
) -> tuple[Path, dict[str, Any]] | None:
    """Resolve an attachment id to an existing file confined to the uploads dir."""
    meta = load_attachment_meta(repo_root, attachment_id)
    if meta is None:
        return None

    rel_path = meta.get("rel_path")
    if not isinstance(rel_path, (str, Path)) or not str(rel_path).strip():
        return None

    uploads_root = uploads_dir(repo_root).resolve()
    candidate = (Path(repo_root) / rel_path).resolve()
    try:
        candidate.relative_to(uploads_root)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    return candidate, meta


def resolve_attachments(
    repo_root: Path, attachment_refs: list[Any] | None
) -> list[dict[str, Any]]:
    """Resolve id strings (or dicts with an ``id``) into attachment metadata."""
    if attachment_refs is None:
        return []
    if isinstance(attachment_refs, (str, bytes, dict)):
        raise ValueError("Los adjuntos deben ser una lista de referencias.")

    try:
        refs = list(attachment_refs)
    except TypeError as exc:
        raise ValueError("Los adjuntos deben ser una lista de referencias.") from exc

    if len(refs) > MAX_ATTACHMENTS_PER_MESSAGE:
        raise ValueError(
            f"No se permiten más de {MAX_ATTACHMENTS_PER_MESSAGE} adjuntos por mensaje."
        )

    resolved: list[dict[str, Any]] = []
    seen: set[str] = set()
    for ref in refs:
        if isinstance(ref, str):
            raw_id = ref
        elif isinstance(ref, dict):
            raw_id = ref.get("id")
            if not isinstance(raw_id, str):
                raise ValueError("Cada referencia de adjunto debe incluir un id válido.")
        else:
            raise ValueError("Referencia de adjunto inválida.")

        att_id = _valid_attachment_id(raw_id)
        if att_id is None:
            raise ValueError(f"Identificador de adjunto inválido: {raw_id!r}")
        if att_id in seen:
            continue
        seen.add(att_id)

        meta = load_attachment_meta(repo_root, att_id)
        if meta is None:
            raise ValueError(f"Adjunto desconocido: {att_id}")
        resolved.append(meta)

    return resolved


def _display_name(value: Any) -> str:
    return " ".join(str(value if value is not None else "").splitlines()).strip()


def _path_from_metadata(repo_root: Path, meta: dict[str, Any]) -> Path | None:
    """Find a metadata dict's file without ever escaping the uploads directory."""
    rel_path = meta.get("rel_path")
    uploads_root = uploads_dir(repo_root).resolve()
    if isinstance(rel_path, (str, Path)) and str(rel_path).strip():
        candidate = (Path(repo_root) / rel_path).resolve()
        try:
            candidate.relative_to(uploads_root)
        except ValueError:
            candidate = None
        if candidate is not None and candidate.is_file():
            return candidate

    att_id = meta.get("id")
    if isinstance(att_id, str):
        resolved = resolve_attachment_path(repo_root, att_id)
        if resolved is not None:
            return resolved[0]
    return None


def _fenced(text: str) -> str:
    longest_run = max((len(match.group(0)) for match in re.finditer(r"`+", text)), default=0)
    fence = "`" * max(3, longest_run + 1)
    return f"{fence}text\n{text}\n{fence}"


def format_attachments_for_prompt(
    repo_root: Path,
    attachments: list[dict[str, Any]],
    *,
    max_text_chars: int = MAX_INLINE_TEXT_CHARS,
) -> str:
    """Render attachments as a Markdown section suitable for an agent prompt."""
    if not attachments:
        return ""

    try:
        remaining_text = max(0, int(max_text_chars))
    except (TypeError, ValueError):
        remaining_text = MAX_INLINE_TEXT_CHARS

    lines: list[str] = ["## Adjuntos del usuario", ""]
    for meta in attachments:
        if not isinstance(meta, dict):
            continue
        name = _display_name(meta.get("name", "attachment")) or "attachment"
        kind = (_display_name(meta.get("kind", "file")) or "file").lower()
        mime_type = _display_name(meta.get("mime_type", "application/octet-stream"))
        try:
            size = int(meta.get("size", 0) or 0)
        except (TypeError, ValueError):
            size = 0
        path = _path_from_metadata(repo_root, meta)

        lines.append(f"### {name}")
        lines.append(f"- Nombre: {name}")
        lines.append(f"- Tipo: {kind}")
        lines.append(f"- MIME: {mime_type}")
        lines.append(f"- Tamaño: {size} bytes")
        lines.append(f"- Ruta: {path if path is not None else '(archivo no disponible)'}")

        if kind == "text":
            if path is None:
                lines.append("- Contenido: (no disponible)")
            elif remaining_text <= 0:
                lines.append("- Contenido omitido: se alcanzó el límite de texto inline.")
            else:
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    lines.append("- Contenido: (no disponible)")
                else:
                    excerpt = text[:remaining_text]
                    remaining_text -= len(excerpt)
                    block = _fenced(excerpt)
                    if len(text) > len(excerpt):
                        block += "\n[... truncado ...]"
                    lines.append("")
                    lines.append(block)
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def build_image_data_uris(
    repo_root: Path,
    attachments: list[dict[str, Any]],
    *,
    max_images: int = 4,
    max_bytes_each: int = 4 * 1024 * 1024,
) -> list[dict[str, str]]:
    """Return base64 data URIs for supported image attachments."""
    if not attachments or max_images <= 0:
        return []

    images: list[dict[str, str]] = []
    for meta in attachments:
        if len(images) >= max_images:
            break
        if not isinstance(meta, dict):
            continue

        stored_kind = meta.get("kind")
        if stored_kind is not None and str(stored_kind).strip().lower() != "image":
            continue
        name = _display_name(meta.get("name", "attachment")) or "attachment"
        mime_type, kind = classify_attachment(name, str(meta.get("mime_type", "")))
        if kind != "image" or mime_type not in ALLOWED_IMAGE_MIMES:
            continue

        path = _path_from_metadata(repo_root, meta)
        if path is None:
            continue
        try:
            if path.stat().st_size > max_bytes_each:
                continue
            raw = path.read_bytes()
        except OSError:
            continue
        if len(raw) > max_bytes_each:
            continue

        encoded = base64.b64encode(raw).decode("ascii")
        images.append(
            {
                "id": str(meta.get("id", "")),
                "name": name,
                "mime_type": mime_type,
                "path": str(path),
                "base64": encoded,
                "data_uri": f"data:{mime_type};base64,{encoded}",
            }
        )

    return images


def parse_base64_upload(payload: dict[str, Any]) -> tuple[str, str, bytes]:
    """Parse a JSON base64 (or data-URL) upload into filename, mime, and bytes."""
    if not isinstance(payload, dict):
        raise ValueError("El payload del adjunto debe ser un objeto.")

    filename = payload.get("filename")
    if not isinstance(filename, str) or not filename.strip():
        filename = payload.get("name")
    if not isinstance(filename, str) or not filename.strip():
        raise ValueError("Falta el nombre del adjunto.")
    filename = filename.strip()

    raw_data: str | None = None
    for key in ("data_base64", "data_url", "content_base64"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            raw_data = value.strip()
            break
    if raw_data is None:
        raise ValueError("Falta el contenido base64 del adjunto.")

    header_mime = ""
    encoded = raw_data
    if encoded[:5].lower() == "data:":
        header, separator, encoded = encoded.partition(",")
        if not separator:
            raise ValueError("Data URL inválida: falta la coma separadora.")
        params = header[5:].split(";")
        header_mime = _normalize_mime(params[0])
        if not any(part.strip().lower() == "base64" for part in params[1:]):
            raise ValueError("La data URL debe estar codificada en base64.")
        encoded = encoded.strip()

    encoded = re.sub(r"\s+", "", encoded)
    if not encoded:
        raise ValueError("El adjunto está vacío.")

    padded = encoded + "=" * ((-len(encoded)) % 4)
    padding_chars = len(padded) - len(padded.rstrip("="))
    approximate_size = (len(padded) * 3) // 4 - padding_chars
    if approximate_size > MAX_ATTACHMENT_BYTES:
        raise AttachmentTooLargeError(
            f"El adjunto supera el límite de {MAX_ATTACHMENT_BYTES} bytes."
        )

    try:
        content = base64.b64decode(padded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Contenido base64 inválido.") from exc

    if not content:
        raise ValueError("El adjunto está vacío.")
    if len(content) > MAX_ATTACHMENT_BYTES:
        raise AttachmentTooLargeError(
            f"El adjunto supera el límite de {MAX_ATTACHMENT_BYTES} bytes."
        )

    supplied_mime = _normalize_mime(payload.get("mime_type", ""))
    if not supplied_mime or supplied_mime == "application/octet-stream" or "/" not in supplied_mime:
        chosen_mime = header_mime or supplied_mime or _guess_mime(filename)
    else:
        chosen_mime = supplied_mime
    normalized_mime, _kind = classify_attachment(filename, chosen_mime)
    return filename, normalized_mime, content


def parse_multipart_upload(
    content_type: str,
    body: bytes,
    *,
    max_files: int = MAX_ATTACHMENTS_PER_MESSAGE,
) -> list[tuple[str, str, bytes]]:
    """Parse a ``multipart/form-data`` body into ``(filename, mime, bytes)``."""
    header_value = str(content_type or "").strip()
    lowered = header_value.lower()
    media_type = lowered.split(";", 1)[0].strip()
    if media_type != "multipart/form-data":
        raise ValueError("La petición no es multipart/form-data.")
    if "boundary=" not in lowered:
        raise ValueError("Falta el boundary del multipart.")
    if not isinstance(body, (bytes, bytearray, memoryview)):
        raise ValueError("El cuerpo multipart debe ser bytes.")
    raw_body = bytes(body)
    if not raw_body:
        raise ValueError("El cuerpo multipart está vacío.")

    header = (
        f"Content-Type: {header_value}\r\n"
        "MIME-Version: 1.0\r\n"
        "\r\n"
    ).encode("utf-8", errors="replace")
    message = BytesParser(policy=policy.default).parsebytes(header + raw_body)
    if not message.is_multipart():
        raise ValueError("El cuerpo multipart no contiene partes.")

    files: list[tuple[str, str, bytes]] = []
    for part in message.walk():
        if part.is_multipart():
            continue
        filename = part.get_filename()
        if not filename:
            continue
        if len(files) >= max_files:
            raise ValueError(
                f"No se permiten más de {max_files} archivos por mensaje."
            )

        payload = part.get_payload(decode=True)
        if payload is None:
            payload = part.get_payload()
        if isinstance(payload, str):
            payload = payload.encode("utf-8", errors="replace")
        elif payload is None:
            payload = b""
        else:
            payload = bytes(payload)

        mime_type = _normalize_mime(part.get_content_type()) or "application/octet-stream"
        files.append((str(filename), mime_type, payload))

    return files
