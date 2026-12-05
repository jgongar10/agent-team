"""Gemini Developer API discovery and documented per-model thinking levels."""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.parse
import urllib.request

# https://aistudio.google.com/docs/thinking#thinking-levels
_STANDARD = ("low", "medium", "high")
_LITE = ("minimal", *_STANDARD)
_EFFORTS = {
    "gemini-4-neon": (*_STANDARD, "xhigh"),
    "gemini-4-hydrogen": (*_STANDARD, "xhigh"),
    "gemini-4-carbon": _STANDARD,
    "gemini-4-argon": _STANDARD,
    "gemini-3.8-flash": _STANDARD,
    "gemini-3.6-flash": _LITE,
    "gemini-3.5-flash-lite": _LITE,
    "gemini-3.1-pro-preview": _STANDARD,
    "gemini-3.1-flash-lite": _LITE,
    "gemini-3-flash-preview": _LITE,
    "gemini-3-pro-preview": ("low", "high"),
}
_MODEL_ID = re.compile(r"[a-z0-9][a-z0-9._-]*", re.IGNORECASE)
_NON_CHAT = re.compile(r"(?:^|-)(?:audio|computer-use|embedding|image|live|robotics|tts|transcribe|vision)(?:-|$)")
# These IDs now redirect to different models. https://aistudio.google.com/docs/deprecations
_RETIRED = {"gemini-2.5-pro", "gemini-2.5-flash"}
_MAX_PAGES = 20
_MAX_PAGE_BYTES = 2 * 1024 * 1024


def gemini_efforts(model_id: str | None) -> tuple[str, ...]:
    """Return verified levels only; unrecognized and budget-only models use Auto."""
    model = (model_id or "").strip().lower().removeprefix("models/")
    return _EFFORTS.get(model, ())


def native_gemini_catalog(
    api_base: str,
    api_key: str | None,
    timeout: float = 5,
) -> list[tuple[str, str]]:
    """Read text-generation model IDs using the native, paginated list API."""
    try:
        parsed = urllib.parse.urlsplit(api_base)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            return []
        path = parsed.path.rstrip("/")
        models_path = re.search(r"/models(?:/|$)", path, re.IGNORECASE)
        if models_path:
            path = path[:models_path.start()]
        if path.lower().endswith("/openai"):
            path = path[:-len("/openai")]
        if not re.search(r"/v\d+(?:alpha|beta)?$", path, re.IGNORECASE):
            path += "/v1beta"
        deadline = time.monotonic() + timeout
        models: dict[str, str] = {}
        next_token = ""
        tokens_seen: set[str] = set()
        for _ in range(_MAX_PAGES):
            query = urllib.parse.urlencode({"pageToken": next_token}) if next_token else ""
            url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, f"{path}/models", query, ""))
            request = urllib.request.Request(url, headers={"Accept": "application/json"})
            if api_key:
                # urllib does not copy unredirected headers to a redirected request.
                request.add_unredirected_header("x-goog-api-key", api_key)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return []
            with urllib.request.urlopen(request, timeout=remaining) as response:
                data = response.read(_MAX_PAGE_BYTES + 1)
            if len(data) > _MAX_PAGE_BYTES:
                return []
            payload = json.loads(data)
            if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
                return []
            for model in payload["models"]:
                if not isinstance(model, dict):
                    continue
                name = model.get("name")
                methods = model.get("supportedGenerationMethods")
                if not isinstance(name, str) or not name.startswith("models/"):
                    continue
                if not isinstance(methods, list) or "generateContent" not in methods:
                    continue
                model_id = name.removeprefix("models/")
                lower_id = model_id.lower()
                if not _MODEL_ID.fullmatch(model_id) or not lower_id.startswith(("gemini-", "gemma-")):
                    continue
                if lower_id in _RETIRED or _NON_CHAT.search(lower_id):
                    continue
                label = model.get("displayName")
                models.setdefault(model_id, label.strip() if isinstance(label, str) else "")
            next_token = payload.get("nextPageToken", "")
            if not next_token:
                return sorted(models.items())
            if not isinstance(next_token, str) or next_token in tokens_seen:
                return []
            tokens_seen.add(next_token)
    except (OSError, ValueError, http.client.HTTPException):
        return []
    return []
