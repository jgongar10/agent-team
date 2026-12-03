"""Zero-dependency HTTP adapter with multi-turn chat, SSE streaming, and reasoning extraction."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from agent_team.adapters.base import AdapterError, AgentAdapter, AgentRequest, AgentResponse
from agent_team.prompts import OutputParseError, extract_json_object

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


def apply_file_mutations(workdir: Path, payload: dict[str, Any]) -> list[str]:
    """Safely apply JSON-specified file writes/deletes strictly within `workdir`."""
    files = payload.get("files")
    if not isinstance(files, list):
        raise AdapterError("HTTP worker response JSON missing required 'files' list.")

    root = workdir.resolve()
    touched: list[str] = []
    for idx, entry in enumerate(files, start=1):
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

    def _build_messages_payload(self, request: AgentRequest) -> tuple[str | None, list[dict[str, str]]]:
        """Return (system_text, chat_messages) supporting single prompt or multi-turn history."""
        if not request.messages:
            return None, [{"role": "user", "content": request.prompt}]

        system_parts: list[str] = []
        msgs: list[dict[str, str]] = []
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

        if self.spec.api_style == "anthropic":
            url = f"{api_base}/messages"
            if api_key:
                headers["x-api-key"] = api_key
            headers.setdefault("anthropic-version", "2023-06-01")
            body: dict[str, Any] = {
                "model": self.spec.model,
                "max_tokens": self.spec.max_tokens,
                "messages": chat_msgs,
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
        full_msgs = ([{"role": "system", "content": system_text}] if system_text else []) + chat_msgs
        body = {
            "model": self.spec.model,
            "max_tokens": self.spec.max_tokens,
            "messages": full_msgs,
        }
        if self.spec.reasoning_effort:
            body["reasoning_effort"] = self.spec.reasoning_effort
        if self.spec.temperature is not None:
            body["temperature"] = self.spec.temperature
        if stream:
            body["stream"] = True
        return url, headers, body

    def _extract_response_parts(self, raw_json: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
        """Extract (text, reasoning, usage) from a non-streaming JSON payload."""
        usage = raw_json.get("usage") if isinstance(raw_json.get("usage"), dict) else {}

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

    def _post_with_retries(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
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
                with urllib.request.urlopen(req, **open_kwargs) as resp:
                    raw_bytes = resp.read()
                    return json.loads(raw_bytes.decode("utf-8"))
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")[:500]
                last_error = AdapterError(f"HTTP {exc.code} from {url}: {err_body}")
                if exc.code in RETRYABLE_STATUS_CODES and attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise last_error from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                last_error = AdapterError(f"Network error calling {url}: {exc}")
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise last_error from exc

        assert last_error is not None
        raise last_error

    def _post_streaming(
        self,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        emit: Any,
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
            with urllib.request.urlopen(req, **open_kwargs) as resp:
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
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:500]
            raise AdapterError(f"HTTP {exc.code} from {url}: {err_body}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise AdapterError(f"Network error calling {url}: {exc}") from exc

        return "".join(text_parts).strip(), "".join(reasoning_parts).strip(), usage

    def invoke(self, request: AgentRequest) -> AgentResponse:
        started = time.monotonic()
        try:
            use_stream = bool(request.on_event is not None and not request.allow_file_edits)
            url, headers, body = self._build_http_request(request, stream=use_stream)
            if use_stream:
                text, reasoning, usage = self._post_streaming(url, headers, body, request.on_event)
            else:
                raw_json = self._post_with_retries(url, headers, body)
                text, reasoning, usage = self._extract_response_parts(raw_json)
                if request.on_event is not None:
                    if reasoning:
                        request.on_event({"type": "reasoning_delta", "delta": reasoning})
                    if text:
                        request.on_event({"type": "text_delta", "delta": text})
                    if usage:
                        request.on_event({"type": "usage", "usage": usage})

            summary = text.splitlines()[0][:200] if text else "Empty HTTP response"
            meta: dict[str, Any] = {"model": self.spec.model, "url": url}

            if request.allow_file_edits:
                payload = extract_json_object(text)
                touched = apply_file_mutations(request.workdir, payload)
                summary = str(payload.get("summary", f"Applied {len(touched)} file mutation(s)"))
                meta["touched_files"] = touched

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
