"""Editing and event framing for the terminal client."""
from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass

LIMIT = 12_000
PASTE_START = "[200~"
PASTE_END = "\x1b[201~"


def clean_text(value: object) -> str:
    return "".join(ch for ch in str(value or "") if ch == "\n" or not unicodedata.category(ch).startswith("C"))


def cell_width(ch: str) -> int:
    if unicodedata.category(ch).startswith("M"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def fit(value: str, width: int) -> str:
    width = max(0, width)
    size = 0
    end = 0
    for ch in value:
        size += cell_width(ch)
        if size > width:
            break
        end += 1
    return value[:end]


@dataclass
class Draft:
    text: str = ""
    cursor: int = 0

    def insert(self, raw: str) -> None:
        text = clean_text(raw.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    "))
        text = text[:max(0, LIMIT-len(self.text))]
        self.text = self.text[:self.cursor] + text + self.text[self.cursor:]
        self.cursor += len(text)

    def backspace(self) -> None:
        if self.cursor:
            self.move(-1)
            self.delete()

    def delete(self) -> None:
        if self.cursor < len(self.text):
            end = self.cursor + 1
            while end < len(self.text) and cell_width(self.text[end]) == 0:
                end += 1
            self.text = self.text[:self.cursor] + self.text[end:]

    def move(self, delta: int) -> None:
        self.cursor = max(0, min(len(self.text), self.cursor + delta))
        while 0 < self.cursor < len(self.text) and cell_width(self.text[self.cursor]) == 0:
            self.cursor += delta

    def line_edge(self, end: bool) -> None:
        if end:
            nxt = self.text.find("\n", self.cursor)
            self.cursor = len(self.text) if nxt < 0 else nxt
        else:
            self.cursor = self.text.rfind("\n", 0, self.cursor) + 1

    def vertical(self, delta: int) -> None:
        start = self.text.rfind("\n", 0, self.cursor) + 1
        col = self.cursor - start
        if delta < 0 and start:
            end = start - 1
            self.cursor = min(end, self.text.rfind("\n", 0, end) + 1 + col)
        elif delta > 0:
            following = self.text.find("\n", self.cursor)
            if following != -1:
                end = self.text.find("\n", following + 1)
                self.cursor = min(end if end != -1 else len(self.text), following + 1 + col)
        while 0 < self.cursor < len(self.text) and cell_width(self.text[self.cursor]) == 0:
            self.cursor -= 1

    def visible(self, width: int, height: int) -> tuple[list[str], int, int]:
        width, height = max(2, width), max(1, height)
        rows = [""]
        columns = 0
        y = x = 0
        for i, ch in enumerate(self.text):
            size = cell_width(ch)
            if ch != "\n" and columns + size > width:
                rows.append("")
                columns = 0
            if i == self.cursor:
                y, x = len(rows)-1, columns
            if ch == "\n":
                rows.append("")
                columns = 0
            else:
                rows[-1] += ch
                columns += size
        if self.cursor == len(self.text):
            y, x = len(rows)-1, columns
        start = max(0, y - height + 1)
        return rows[start:start+height], y-start, min(x, width)


class Paste:
    """Consume all clipboard keystrokes as literal text, never as commands."""
    def __init__(self) -> None:
        self.buffer: list[str] = []
        self.end_prefix = ""

    def feed(self, key: str | int) -> str | None:
        if not isinstance(key, str):
            return None
        self.end_prefix += key
        while self.end_prefix and not PASTE_END.startswith(self.end_prefix):
            first, self.end_prefix = self.end_prefix[0], self.end_prefix[1:]
            if len(self.buffer) < LIMIT:
                self.buffer.append(first)
        if self.end_prefix == PASTE_END:
            return "".join(self.buffer)
        return None


EVENTS = {"agent_text", "agent_activity", "chat_message", "project_changed"}


def events(response):
    event = ""
    data: list[str] = []
    size = 0
    while raw := response.readline(262145):
        if len(raw) > 262144:
            raise ValueError("Evento demasiado grande")
        line = raw.decode("utf-8").rstrip("\r\n")
        if not line:
            if event in EVENTS and data:
                decoded = json.loads("\n".join(data))
                payload = decoded.get("payload") if isinstance(decoded, dict) else None
                if isinstance(payload, dict):
                    yield event, payload
            event, data, size = "", [], 0
        elif line.startswith("event:"):
            event = line[6:].lstrip(" ")
        elif line.startswith("data:"):
            size += len(line)
            if size > 524288:
                raise ValueError("Evento demasiado grande")
            data.append(line[5:].lstrip(" "))
