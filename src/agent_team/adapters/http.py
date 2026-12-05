"""Zero-dependency HTTP adapter with multi-turn chat, SSE streaming, and reasoning extraction."""

from __future__ import annotations

import base64
import binascii
import http.client
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from agent_team.adapters.base import AdapterError, AgentAdapter, AgentRequest, AgentResponse
from agent_team.gemini_catalog import gemini_efforts
from agent_team.prompts import OutputParseError, extract_json_object

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
MAX_INLINE_IMAGE_BYTES = 4 * 1024 * 1024
_GEMINI_NATIVE_API_STYLES = {"gemini", "google", "google-gemini", "generativelanguage"}


class _RequestCancelled(Exception):
    pass


def _check_cancel(event: threading.Event | None) -> None:
    if event is not None and event.is_set():
        raise _RequestCancelled


@contextmanager
def _cancellable_opener(event: threading.Event | None):
    """Keep urllib's proxy/TLS handling but interrupt an in-flight socket on Stop."""
    if event is None:
        yield urllib.request.urlopen
        return

    _check_cancel(event)
    finished = threading.Event()
    lock = threading.Lock()
    sockets: list[socket.socket] = []

    def connect(*args, **kwargs):
        _check_cancel(event)
        sock = socket.create_connection(*args, **kwargs)
        try:
            with lock:
                _check_cancel(event)
                # Retain a handle even if TLS wraps the socket or urllib hands
                # it off to a response and closes the original connection.
                sockets.append(sock.dup())
        except BaseException:
            sock.close()
            raise
        return sock

    class HTTPConnection(http.client.HTTPConnection):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._create_connection = connect

    class HTTPSConnection(http.client.HTTPSConnection):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._create_connection = connect

    class HTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, request):
            return self.do_open(HTTPConnection, request)

    class HTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, request):
            return self.do_open(HTTPSConnection, request, context=self._context)

    def interrupt():
        while not finished.is_set():
            if event.wait(0.05):
                with lock:
                    for sock in sockets:
                        with suppress(OSError):
                            sock.shutdown(socket.SHUT_RDWR)
                return

    opener = urllib.request.build_opener(HTTPHandler(), HTTPSHandler())
    watcher = threading.Thread(target=interrupt, name="agent-team-http-cancel", daemon=True)
    watcher.start()
    try:
        try:
            yield opener.open
        finally:
            # Socket shutdown can manifest as EOF, partial JSON, or an I/O
            # exception. All are cancellation if Stop was requested.
            _check_cancel(event)
    finally:
        finished.set()
        with lock:
            for sock in sockets:
                sock.close()


def _retry_delay(attempt: int, cancel_event: threading.Event | None) -> None:
    delay = 1.5 * (attempt + 1)
    if cancel_event is None:
        time.sleep(delay)
    else:
        cancel_event.wait(delay)
        _check_cancel(cancel_event)


def apply_file_mutations(
    workdir: Path, payload: dict[str, Any], *, cancel_event: threading.Event | None = None
) -> list[str]:
    """Safely apply JSON-specified file writes/deletes strictly within `workdir`."""
    files = payload.get("files")
    if not isinstance(files, list):
        raise AdapterError("HTTP worker response JSON missing required 'files' list.")

    root = workdir.resolve()
    touched: list[str] = []
    for idx, entry in enumerate(files, start=1):
        _check_cancel(cancel_event)
        if not isinstance(entry, dict):
            raise AdapterError(f"File mutation #{idx} is not an object.")
        rel_path = str(entry.get("path", "")).strip()
        action = str(entry.get("action", "write")).strip().lower()
        if not rel_path:
            raise AdapterError(f"File mutation #{idx} has an empty 'path'.")
        if Path(rel_path).is_absolute():
            raise AdapterError(f"Refusing absolute path in file mutation: {rel_path!r}")

        target = (root / rel_path).resolve()
        try:
            rel_checked = target.relative_to(root)
        except ValueError as exc:
            raise AdapterError(f"Path traversal blocked in file mutation: {rel_path!r}") from exc

        if ".git" in rel_checked.parts or ".agent-team" in rel_checked.parts:
            raise AdapterError(f"Refusing to mutate protected metadata path: {rel_path!r}")

        if action == "write":
            content = str(entry.get("content", ""))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            touched.append(f"write:{rel_checked.as_posix()}")
        elif action == "delete":
            if target.exists() and target.is_file():
                target.unlink()
                touched.append(f"delete:{rel_checked.as_posix()}")
        else:
            raise AdapterError(f"Unsupported file mutation action {action!r} for {rel_path!r}.")

    return touched


class HTTPAdapter(AgentAdapter):
    """Calls OpenAI-compatible or native Anthropic HTTP APIs using Python stdlib."""

    @property
    def uses_http_file_protocol(self) -> bool:
        return True

    def _resolve_api_key(self) -> str | None:
        if not self.spec.api_key_env:
            return None
        key = os.environ.get(self.spec.api_key_env, "").strip()
        if not key:
            raise AdapterError(
                f"Environment variable '{self.spec.api_key_env}' is not set "
                f"for HTTP agent '{self.spec.name}'."
            )
        return key

    @staticmethod
    def _normalize_mime_type(value: Any) -> str:
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        if not isinstance(value, str):
            return ""
        return value.split(";", 1)[0].strip().lower()

    @staticmethod
    def _split_data_uri(value: str) -> tuple[str, str]:
        """Return (media_type, base64_payload) from a data URI or raw base64 text."""
        raw = value.strip()
        media_type = ""
        if raw.lower().startswith("data:"):
            header, separator, payload = raw.partition(",")
            if not separator:
                return "", ""
            params = header[5:].split(";")
            media_type = params[0].strip().lower() if params else ""
            if not any(part.strip().lower() == "base64" for part in params[1:]):
                return "", ""
            raw = payload
        return media_type, "".join(raw.split())

    @staticmethod
    def _canonical_base64(payload: str) -> str | None:
        """Validate and normalize a base64 payload, enforcing the inline size cap."""
        if not payload:
            return None
        max_encoded_chars = (MAX_INLINE_IMAGE_BYTES * 4 // 3) + 4
        if len(payload) > max_encoded_chars:
            return None
        try:
            data = base64.b64decode(payload, validate=True)
        except (binascii.Error, ValueError):
            try:
                urlsafe = payload.translate(str.maketrans("-_", "+/"))
                data = base64.b64decode(urlsafe, validate=True)
            except (binascii.Error, ValueError):
                return None
        if not data or len(data) > MAX_INLINE_IMAGE_BYTES:
            return None
        return base64.b64encode(data).decode("ascii")

    @staticmethod
    def _read_attachment_file(request: AgentRequest, raw_path: str) -> str | None:
        """Read a local image file and return canonical base64, or None when unsafe/unreadable."""
        raw_path = raw_path.strip()
        if not raw_path or "\x00" in raw_path:
            return None

        normalized = raw_path.replace("\\", "/")
        candidate = Path(normalized).expanduser()
        if not candidate.is_absolute():
            if ".." in Path(normalized).parts:
                return None
            candidate = Path(request.workdir).expanduser() / candidate
            if not candidate.exists() and normalized.startswith("uploads/"):
                candidate = Path(request.workdir).expanduser() / ".agent-team" / normalized

        try:
            resolved = candidate.resolve()
            if not resolved.is_file():
                return None
            with resolved.open("rb") as handle:
                data = handle.read(MAX_INLINE_IMAGE_BYTES + 1)
        except (OSError, RuntimeError, ValueError):
            return None
        if not data or len(data) > MAX_INLINE_IMAGE_BYTES:
            return None
        return base64.b64encode(data).decode("ascii")

    def _collect_image_attachments(self, request: AgentRequest) -> list[dict[str, str]]:
        """Return inline-ready image payloads, silently skipping non-images or bad entries."""
        images: list[dict[str, str]] = []
        for attachment in request.attachments or []:
            if not isinstance(attachment, dict):
                continue
            try:
                mime_type = self._normalize_mime_type(
                    attachment.get("mime_type")
                    or attachment.get("mime")
                    or attachment.get("content_type")
                )
                if not mime_type.startswith("image/"):
                    continue

                encoded: str | None = None
                for key in ("data_uri", "base64"):
                    value = attachment.get(key)
                    if isinstance(value, bytes):
                        value = value.decode("ascii", errors="ignore")
                    if not isinstance(value, str) or not value.strip():
                        continue
                    uri_mime, payload = self._split_data_uri(value)
                    encoded = self._canonical_base64(payload)
                    if encoded is not None:
                        if uri_mime.startswith("image/"):
                            mime_type = uri_mime
                        break

                if encoded is None:
                    raw_path = (
                        attachment.get("path")
                        or attachment.get("abs_path")
                        or attachment.get("rel_path")
                    )
                    if isinstance(raw_path, os.PathLike):
                        raw_path = os.fspath(raw_path)
                    if isinstance(raw_path, str) and raw_path.strip():
                        encoded = self._read_attachment_file(request, raw_path)

                if encoded is None:
                    continue
                if mime_type == "image/jpg":
                    mime_type = "image/jpeg"
                images.append(
                    {
                        "mime_type": mime_type,
                        "base64": encoded,
                        "data_uri": f"data:{mime_type};base64,{encoded}",
                    }
                )
            except (OSError, TypeError, ValueError):
                continue
        return images

    @staticmethod
    def _format_user_content(
        text: str,
        images: list[dict[str, str]],
        *,
        anthropic: bool,
    ) -> str | list[dict[str, Any]]:
        if not images:
            return text
        if anthropic:
            return [
                *[
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": image["mime_type"],
                            "data": image["base64"],
                        },
                    }
                    for image in images
                ],
                {"type": "text", "text": text},
            ]
        return [
            {"type": "text", "text": text},
            *[
                {"type": "image_url", "image_url": {"url": image["data_uri"]}}
                for image in images
            ],
        ]

    def _attach_images_to_final_user_message(
        self,
        messages: list[dict[str, Any]],
        images: list[dict[str, str]],
        fallback_text: str,
        *,
        anthropic: bool,
    ) -> list[dict[str, Any]]:
        """Attach images to the last user turn, preserving text-only behavior when empty."""
        prepared = [dict(message) for message in messages]
        if not images:
            return prepared

        target_index: int | None = None
        for index in range(len(prepared) - 1, -1, -1):
            if prepared[index].get("role") == "user":
                target_index = index
                break
        if target_index is None:
            prepared.append({"role": "user", "content": fallback_text})
            target_index = len(prepared) - 1

        content = prepared[target_index].get("content", "")
        text = content if isinstance(content, str) else str(content)
        prepared[target_index] = {
            **prepared[target_index],
            "content": self._format_user_content(text, images, anthropic=anthropic),
        }
        return prepared

    @staticmethod
    def _gemini_contents(
        messages: list[dict[str, Any]],
        images: list[dict[str, str]],
        fallback_text: str,
    ) -> list[dict[str, Any]]:
        contents: list[dict[str, Any]] = []
        for message in messages:
            role = "model" if message.get("role") == "assistant" else "user"
            text = message.get("content", "")
            contents.append(
                {
                    "role": role,
                    "parts": [{"text": text if isinstance(text, str) else str(text)}],
                }
            )
        if not contents:
            contents.append({"role": "user", "parts": [{"text": fallback_text}]})
        if images:
            target = next(
                (entry for entry in reversed(contents) if entry.get("role") == "user"),
                None,
            )
            if target is None:
                target = {"role": "user", "parts": [{"text": fallback_text}]}
                contents.append(target)
            target["parts"].extend(
                {
                    "inline_data": {
                        "mime_type": image["mime_type"],
                        "data": image["base64"],
                    }
                }
                for image in images
            )
        return contents

    def _is_gemini_native(self) -> bool:
        """Whether this agent targets Gemini's native ``generateContent`` API."""
        style = (self.spec.api_style or "").strip().lower()
        if style in _GEMINI_NATIVE_API_STYLES:
            return True
        api_base = (self.spec.api_base or "").strip().lower()
        if ":generatecontent" in api_base:
            return True
        return "generativelanguage.googleapis.com" in api_base and "/openai" not in api_base

    def _is_gemini_compatible(self, api_base: str) -> bool:
        """Detect the Gemini OpenAI-compatible endpoint, not arbitrary proxies."""
        if self.spec.preset == "gemini":
            return True
        try:
            parsed = urllib.parse.urlsplit(api_base)
        except ValueError:
            return False
        return (
            parsed.hostname == "generativelanguage.googleapis.com"
            and parsed.path.rstrip("/").lower().endswith("/openai")
        )

    def _gemini_effort(self) -> str:
        effort = (self.spec.reasoning_effort or "").strip().lower()
        return effort if effort in gemini_efforts(self.spec.model) else ""

    def _gemini_generate_content_url(self, api_base: str) -> str:
        base = api_base.rstrip("/")
        if base.lower().endswith("/openai"):
            base = base[: -len("/openai")]
        lower = base.lower()
        model = (self.spec.model or "").strip()
        if ":generatecontent" in lower:
            return base
        if lower.endswith("/models"):
            return f"{base}/{model}:generateContent"
        if "/models/" in lower:
            return f"{base}:generateContent"
        model_path = model if model.startswith("models/") else f"models/{model}"
        return f"{base}/{model_path}:generateContent"

    def _build_messages_payload(self, request: AgentRequest) -> tuple[str | None, list[dict[str, Any]]]:
        """Return (system_text, chat_messages) supporting single prompt or multi-turn history."""
        if not request.messages:
            return None, [{"role": "user", "content": request.prompt}]

        system_parts: list[str] = []
        msgs: list[dict[str, Any]] = []
        for item in request.messages:
            role = str(item.get("role", "user"))
            content = str(item.get("content", ""))
            if not content:
                continue
            if role == "system":
                system_parts.append(content)
            else:
                msgs.append({"role": role if role in ("user", "assistant") else "user", "content": content})
        if not msgs:
            msgs.append({"role": "user", "content": request.prompt})
        return ("\n\n".join(system_parts) if system_parts else None), msgs

    def _build_http_request(
        self,
        request: AgentRequest,
        *,
        stream: bool = False,
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        api_base = (self.spec.api_base or "").rstrip("/")
        api_key = self._resolve_api_key()
        headers = {"Content-Type": "application/json", **self.spec.extra_headers}
        system_text, chat_msgs = self._build_messages_payload(request)
        images = self._collect_image_attachments(request)

        if self._is_gemini_native():
            url = self._gemini_generate_content_url(api_base)
            if api_key:
                headers["x-goog-api-key"] = api_key
            body: dict[str, Any] = {
                "contents": self._gemini_contents(chat_msgs, images, request.prompt),
            }
            if system_text:
                body["systemInstruction"] = {"parts": [{"text": system_text}]}
            generation_config: dict[str, Any] = {"maxOutputTokens": self.spec.max_tokens}
            if self.spec.temperature is not None:
                generation_config["temperature"] = self.spec.temperature
            effort = self._gemini_effort()
            if effort:
                generation_config["thinkingConfig"] = {"thinkingLevel": effort.upper()}
            body["generationConfig"] = generation_config
            return url, headers, body

        if self.spec.api_style == "anthropic":
            url = f"{api_base}/messages"
            if api_key:
                headers["x-api-key"] = api_key
            headers.setdefault("anthropic-version", "2023-06-01")
            body = {
                "model": self.spec.model,
                "max_tokens": self.spec.max_tokens,
                "messages": self._attach_images_to_final_user_message(
                    chat_msgs,
                    images,
                    request.prompt,
                    anthropic=True,
                ),
            }
            if system_text:
                body["system"] = system_text
            effort = (self.spec.reasoning_effort or "").strip().lower()
            if effort and self.spec.max_tokens > 1536:
                budget_map = {"low": 1024, "medium": 2048, "high": 4096, "xhigh": 8192, "max": 12288}
                budget = min(budget_map.get(effort, 2048), self.spec.max_tokens - 512)
                if budget >= 1024:
                    body["thinking"] = {"type": "enabled", "budget_tokens": budget}
            elif self.spec.temperature is not None:
                body["temperature"] = self.spec.temperature
            if stream:
                body["stream"] = True
            return url, headers, body

        # OpenAI Chat Completions compatible (OpenAI, OpenRouter, Ollama, Gemini, vLLM)
        url = f"{api_base}/chat/completions"
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        prepared_msgs = self._attach_images_to_final_user_message(
            chat_msgs,
            images,
            request.prompt,
            anthropic=False,
        )
        full_msgs = ([{"role": "system", "content": system_text}] if system_text else []) + prepared_msgs
        body = {
            "model": self.spec.model,
            "max_tokens": self.spec.max_tokens,
            "messages": full_msgs,
        }
        effort = self._gemini_effort() if self._is_gemini_compatible(api_base) else self.spec.reasoning_effort
        if effort:
            body["reasoning_effort"] = effort
        if self.spec.temperature is not None:
            body["temperature"] = self.spec.temperature
        if stream:
            body["stream"] = True
        return url, headers, body

    def _extract_response_parts(self, raw_json: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
        """Extract (text, reasoning, usage) from a non-streaming JSON payload."""
        usage = raw_json.get("usage") if isinstance(raw_json.get("usage"), dict) else {}

        if self._is_gemini_native():
            if isinstance(raw_json.get("usageMetadata"), dict):
                usage = raw_json["usageMetadata"]
            candidates = raw_json.get("candidates", [])
            texts: list[str] = []
            reasonings: list[str] = []
            if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict):
                content = candidates[0].get("content", {})
                parts = content.get("parts", []) if isinstance(content, dict) else []
                for part in parts:
                    if not isinstance(part, dict) or not part.get("text"):
                        continue
                    if part.get("thought"):
                        reasonings.append(str(part["text"]))
                    else:
                        texts.append(str(part["text"]))
            return "\n".join(texts).strip(), "\n".join(reasonings).strip(), usage

        if self.spec.api_style == "anthropic":
            blocks = raw_json.get("content", [])
            texts: list[str] = []
            reasonings: list[str] = []
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    texts.append(str(block.get("text", "")))
                elif block.get("type") == "thinking":
                    reasonings.append(str(block.get("thinking") or block.get("text") or ""))
            return "\n".join(texts).strip(), "\n".join(reasonings).strip(), usage

        choices = raw_json.get("choices", [])
        if not choices or not isinstance(choices[0], dict):
            raise AdapterError(f"Unexpected OpenAI-compatible payload: {raw_json!r}")
        message = choices[0].get("message", {})
        content = message.get("content", "")
        reasoning = str(message.get("reasoning_content") or message.get("reasoning") or "").strip()
        if isinstance(content, list):
            parts = [str(p.get("text", "")) for p in content if isinstance(p, dict)]
            return "\n".join(parts).strip(), reasoning, usage
        return str(content).strip(), reasoning, usage

    def _post_with_retries(
        self, url: str, headers: dict[str, str], body: dict[str, Any],
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        encoded = json.dumps(body).encode("utf-8")
        last_error: Exception | None = None

        sock_timeout = (
            self.spec.timeout_seconds
            if self.spec.timeout_seconds > 0
            else (self.spec.idle_timeout_seconds if self.spec.idle_timeout_seconds > 0 else None)
        )
        open_kwargs = {"timeout": sock_timeout} if sock_timeout else {}
        for attempt in range(3):
            req = urllib.request.Request(url, data=encoded, headers=headers, method="POST")
            try:
                with _cancellable_opener(cancel_event) as open_request:
                    try:
                        with open_request(req, **open_kwargs) as resp:
                            raw_bytes = resp.read()
                    except urllib.error.HTTPError as exc:
                        with exc:
                            err_body = exc.read(500).decode("utf-8", errors="replace")
                        last_error = AdapterError(f"HTTP {exc.code} from {url}: {err_body}")
                        if exc.code not in RETRYABLE_STATUS_CODES or attempt == 2:
                            raise last_error from exc
                    else:
                        return json.loads(raw_bytes.decode("utf-8"))
            except (OSError, http.client.HTTPException) as exc:
                last_error = AdapterError(f"Network error calling {url}: {exc}")
                if attempt == 2:
                    raise last_error from exc
            _retry_delay(attempt, cancel_event)

        assert last_error is not None
        raise last_error

    @staticmethod
    def _open_stream(open_request, req, open_kwargs, url):
        try:
            return open_request(req, **open_kwargs)
        except urllib.error.HTTPError as exc:
            with exc:
                err_body = exc.read(500).decode("utf-8", errors="replace")
            raise AdapterError(f"HTTP {exc.code} from {url}: {err_body}") from exc

    def _post_streaming(
        self,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        emit: Any,
        cancel_event: threading.Event | None = None,
    ) -> tuple[str, str, dict[str, Any]]:
        """Stream SSE chunks from OpenAI-compatible or Anthropic endpoints using stdlib."""
        encoded = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=encoded, headers=headers, method="POST")
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        usage: dict[str, Any] = {}

        sock_timeout = (
            self.spec.timeout_seconds
            if self.spec.timeout_seconds > 0
            else (self.spec.idle_timeout_seconds if self.spec.idle_timeout_seconds > 0 else None)
        )
        open_kwargs = {"timeout": sock_timeout} if sock_timeout else {}
        try:
            with _cancellable_opener(cancel_event) as open_request, self._open_stream(
                open_request, req, open_kwargs, url,
            ) as resp:
                ctype = resp.headers.get("Content-Type", "")
                if "application/json" in ctype:
                    raw = json.loads(resp.read().decode("utf-8"))
                    text, reasoning, usage = self._extract_response_parts(raw)
                    if reasoning:
                        emit({"type": "reasoning_delta", "delta": reasoning})
                    if text:
                        emit({"type": "text_delta", "delta": text})
                    if usage:
                        emit({"type": "usage", "usage": usage})
                    return text, reasoning, usage

                for raw_line in resp:
                    _check_cancel(cancel_event)
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        continue
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(chunk, dict):
                        continue

                    if self.spec.api_style == "anthropic":
                        ctype_ev = chunk.get("type")
                        if ctype_ev == "content_block_delta":
                            delta = chunk.get("delta", {})
                            if delta.get("type") == "thinking_delta" and delta.get("thinking"):
                                d = str(delta["thinking"])
                                reasoning_parts.append(d)
                                emit({"type": "reasoning_delta", "delta": d})
                            elif delta.get("type") == "text_delta" and delta.get("text"):
                                d = str(delta["text"])
                                text_parts.append(d)
                                emit({"type": "text_delta", "delta": d})
                        elif ctype_ev in ("message_start", "message_delta"):
                            u = chunk.get("usage") or (chunk.get("message") or {}).get("usage")
                            if isinstance(u, dict) and u:
                                usage.update(u)
                                emit({"type": "usage", "usage": usage})
                    else:
                        if isinstance(chunk.get("usage"), dict) and chunk["usage"]:
                            usage = chunk["usage"]
                            emit({"type": "usage", "usage": usage})
                        choices = chunk.get("choices") or []
                        if choices and isinstance(choices[0], dict):
                            delta = choices[0].get("delta") or {}
                            r_delta = delta.get("reasoning_content") or delta.get("reasoning")
                            if r_delta:
                                r_str = str(r_delta)
                                reasoning_parts.append(r_str)
                                emit({"type": "reasoning_delta", "delta": r_str})
                            t_delta = delta.get("content")
                            if t_delta:
                                t_str = str(t_delta)
                                text_parts.append(t_str)
                                emit({"type": "text_delta", "delta": t_str})
        except (OSError, http.client.HTTPException) as exc:
            raise AdapterError(f"Network error calling {url}: {exc}") from exc

        return "".join(text_parts).strip(), "".join(reasoning_parts).strip(), usage

    def invoke(self, request: AgentRequest) -> AgentResponse:
        started = time.monotonic()
        cancel_event = request.cancel_event

        def emit(event: dict[str, Any]) -> None:
            _check_cancel(cancel_event)
            if request.on_event is not None:
                request.on_event(event)

        try:
            _check_cancel(cancel_event)
            use_stream = bool(request.on_event is not None and not request.allow_file_edits)
            if self._is_gemini_native():
                # Native Gemini streaming uses a different SSE dialect; keep the
                # existing event flow by using the non-streaming endpoint.
                use_stream = False
            url, headers, body = self._build_http_request(request, stream=use_stream)
            if use_stream:
                text, reasoning, usage = self._post_streaming(url, headers, body, emit, cancel_event)
            else:
                raw_json = self._post_with_retries(url, headers, body, cancel_event)
                text, reasoning, usage = self._extract_response_parts(raw_json)
                if request.on_event is not None:
                    if reasoning:
                        emit({"type": "reasoning_delta", "delta": reasoning})
                    if text:
                        emit({"type": "text_delta", "delta": text})
                    if usage:
                        emit({"type": "usage", "usage": usage})

            summary = text.splitlines()[0][:200] if text else "Empty HTTP response"
            meta: dict[str, Any] = {"model": self.spec.model, "url": url}

            if request.allow_file_edits:
                payload = extract_json_object(text)
                touched = apply_file_mutations(request.workdir, payload, cancel_event=cancel_event)
                summary = str(payload.get("summary", f"Applied {len(touched)} file mutation(s)"))
                meta["touched_files"] = touched

            _check_cancel(cancel_event)
            elapsed = round(time.monotonic() - started, 3)
            return AgentResponse(
                ok=True,
                output=text,
                exit_code=0,
                duration_seconds=elapsed,
                summary=summary,
                metadata=meta,
                reasoning=reasoning,
                usage=usage,
            )
        except _RequestCancelled:
            return AgentResponse(
                ok=False,
                output="",
                stderr="Cancelled by user.",
                exit_code=-2,
                duration_seconds=round(time.monotonic() - started, 3),
                summary="Cancelled by user",
            )
        except (AdapterError, OutputParseError, json.JSONDecodeError) as exc:
            elapsed = round(time.monotonic() - started, 3)
            return AgentResponse(
                ok=False,
                output="",
                stderr=str(exc),
                exit_code=1,
                duration_seconds=elapsed,
                summary=str(exc)[:200],
            )
