"""Read OpenCode variant IDs without improvising provider capabilities."""

from __future__ import annotations

import base64
import ipaddress
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

_VARIANT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*/[A-Za-z0-9][A-Za-z0-9_.:/@+~-]*\Z")


def is_opencode_model_id(value: str) -> bool:
    return bool(_SLUG.fullmatch(value))


def is_opencode_variant_id(value: str) -> bool:
    return bool(_VARIANT.fullmatch(value))


def _variant_ids(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, dict):
        # Older model schemas use a mapping. Disabled choices are not selectable.
        entries = [(key, meta) for key, meta in raw.items()]
    elif isinstance(raw, list):
        entries = [(item.get("id"), item) for item in raw if isinstance(item, dict)]
    else:
        entries = []
    return tuple(
        dict.fromkeys(
            key for key, meta in entries
            if isinstance(key, str)
            and is_opencode_variant_id(key)
            and not (isinstance(meta, dict) and (meta.get("disabled") is True or meta.get("enabled") is False))
        )
    )


def parse_opencode_model_metadata(payload: Any) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Decode v2 /api/model or a legacy verbose list. Never guess variant IDs."""
    rows: Any = payload.get("data") if isinstance(payload, dict) and "data" in payload else payload
    if isinstance(rows, dict):
        rows = [rows]
    result: dict[str, tuple[str, tuple[str, ...]]] = {}
    if not isinstance(rows, list):
        return result
    for row in rows:
        if not isinstance(row, dict):
            continue
        model, provider = row.get("id"), row.get("providerID")
        if not isinstance(model, str) or not isinstance(provider, str):
            continue
        slug = f"{provider}/{model}"
        if not is_opencode_model_id(slug):
            continue
        label = row.get("name")
        result[slug] = (label if isinstance(label, str) else "", _variant_ids(row.get("variants")))
    return result


def parse_opencode_verbose_output(output: str) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Accept legacy output with standalone model IDs followed by JSON objects."""
    output = output.strip()
    if not output:
        return {}
    try:
        return parse_opencode_model_metadata(json.loads(output))
    except json.JSONDecodeError:
        pass
    ids: dict[str, tuple[str, tuple[str, ...]]] = {}
    decoder = json.JSONDecoder()
    # Row text is used only to fill a missing providerID in a legacy JSON object.
    for match in re.finditer(r"(?m)^[ \t]*(\{)", output):
        try:
            row, _ = decoder.raw_decode(output[match.start(1):])
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        line = output[:match.start()].rstrip().splitlines()[-1:]
        if line and is_opencode_model_id(line[0].strip()):
            p, model_id = line[0].strip().split("/", 1)
            row.setdefault("providerID", p)
            row.setdefault("id", model_id)
        ids.update(parse_opencode_model_metadata(row))
    return ids


def _loopback_url(text: str) -> str | None:
    try:
        url = urllib.parse.urlsplit(text.strip())
        if url.scheme != "http" or url.username or url.password or not url.port:
            return None
        if url.hostname != "localhost" and not ipaddress.ip_address(url.hostname or "").is_loopback:
            return None
        if url.path not in ("", "/") or url.query or url.fragment:
            return None
        return urllib.parse.urlunsplit(("http", url.netloc, "", "", ""))
    except ValueError:
        return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


def read_opencode_daemon_catalog(
    status_output: str,
    *,
    env: dict[str, str],
    directory: Path,
    timeout: float = 2.5,
) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Read only the existing, registered loopback daemon reported by the CLI."""
    url = next(
        (one for line in status_output.splitlines() if (one := _loopback_url(line))),
        None,
    )
    if not url:
        return {}
    home = Path(env.get("HOME") or Path.home())
    registration = Path(env.get("XDG_STATE_HOME") or home / ".local" / "state") / "opencode"
    key = ""
    if registration.is_dir():
        for path in sorted(registration.glob("service*.json"))[:15]:
            try:
                # Match the CLI-selected daemon exactly; never send a stored
                # password to an unrelated service or to a network address.
                if not path.is_file() or path.stat().st_size > 64 * 1024:
                    continue
                state = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            if isinstance(state, dict) and _loopback_url(str(state.get("url") or "")) == url:
                key = str(state.get("password") or "")
                break
        else:
            return {}
    else:
        return {}
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = "Basic " + base64.b64encode(f"opencode:{key}".encode()).decode("ascii")
    query = urllib.parse.urlencode({"location[directory]": str(directory.resolve())})
    req = urllib.request.Request(f"{url}/api/model?{query}", headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(req, timeout=timeout) as response:
            payload = json.loads(response.read(4 * 1024 * 1024))
    except (OSError, ValueError, UnicodeError, urllib.error.URLError):
        return {}
    return parse_opencode_model_metadata(payload)
