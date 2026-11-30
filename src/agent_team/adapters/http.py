"""Zero-dependency HTTP adapter for OpenAI-compatible and Anthropic APIs."""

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

    def _build_http_request(self, prompt: str) -> tuple[str, dict[str, str], dict[str, Any]]:
        api_base = (self.spec.api_base or "").rstrip("/")
        api_key = self._resolve_api_key()
        headers = {"Content-Type": "application/json", **self.spec.extra_headers}

        if self.spec.api_style == "anthropic":
            url = f"{api_base}/messages"
            if api_key:
                headers["x-api-key"] = api_key
            headers.setdefault("anthropic-version", "2023-06-01")
            body: dict[str, Any] = {
                "model": self.spec.model,
                "max_tokens": self.spec.max_tokens,
                "messages": [{"role": "user", "content": prompt}],
            }
            if self.spec.temperature is not None:
                body["temperature"] = self.spec.temperature
            return url, headers, body

        # Default: OpenAI Chat Completions compatible (OpenAI, OpenRouter, Ollama, Gemini, vLLM)
        url = f"{api_base}/chat/completions"
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        body = {
            "model": self.spec.model,
            "max_tokens": self.spec.max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        if self.spec.temperature is not None:
            body["temperature"] = self.spec.temperature
        return url, headers, body

    def _extract_response_text(self, raw_json: dict[str, Any]) -> str:
        if self.spec.api_style == "anthropic":
            blocks = raw_json.get("content", [])
            texts = [
                str(block.get("text", ""))
                for block in blocks
                if isinstance(block, dict) and block.get("type") == "text"
            ]
            return "\n".join(texts).strip()

        choices = raw_json.get("choices", [])
        if not choices or not isinstance(choices[0], dict):
            raise AdapterError(f"Unexpected OpenAI-compatible payload: {raw_json!r}")
        message = choices[0].get("message", {})
        content = message.get("content", "")
        if isinstance(content, list):
            parts = [str(p.get("text", "")) for p in content if isinstance(p, dict)]
            return "\n".join(parts).strip()
        return str(content).strip()

    def _post_with_retries(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        encoded = json.dumps(body).encode("utf-8")
        last_error: Exception | None = None

        for attempt in range(3):
            req = urllib.request.Request(url, data=encoded, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.spec.timeout_seconds) as resp:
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

    def invoke(self, request: AgentRequest) -> AgentResponse:
        started = time.monotonic()
        try:
            url, headers, body = self._build_http_request(request.prompt)
            raw_json = self._post_with_retries(url, headers, body)
            text = self._extract_response_text(raw_json)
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
