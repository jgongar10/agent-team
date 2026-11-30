"""Zero-dependency arrow-key interactive terminal menus (Linux/macOS TTY + safe fallback)."""

from __future__ import annotations

import os
import re
import select
import shutil
import sys
from typing import Callable, TextIO

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - Windows fallback
    termios = None  # type: ignore[assignment]
    tty = None  # type: ignore[assignment]

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

KeyReader = Callable[[], str]


def is_interactive_tty() -> bool:
    """Return True when stdin/stdout are real interactive POSIX terminals."""
    return bool(
        termios is not None
        and tty is not None
        and sys.stdin.isatty()
        and sys.stdout.isatty()
    )


def strip_ansi(text: str) -> str:
    """Strip ANSI SGR/control codes to measure visible width."""
    return ANSI_RE.sub("", text)


def truncate_ansi(text: str, max_width: int) -> str:
    """Truncate text containing ANSI escapes to fit within `max_width` visible columns."""
    if max_width <= 1:
        return ""
    if len(strip_ansi(text)) <= max_width:
        return text

    out: list[str] = []
    visible = 0
    limit = max_width - 1
    pos = 0
    for match in ANSI_RE.finditer(text):
        chunk = text[pos : match.start()]
        for ch in chunk:
            if visible >= limit:
                break
            out.append(ch)
            visible += 1
        if visible >= limit:
            break
        out.append(match.group(0))
        pos = match.end()

    if visible < limit:
        for ch in text[pos:]:
            if visible >= limit:
                break
            out.append(ch)
            visible += 1

    out.append("…\033[0m")
    return "".join(out)


def decode_key_from_bytes(read_byte: Callable[[float | None], bytes]) -> str:
    """Decode a single keypress from raw terminal bytes into a canonical key name."""
    first = read_byte(None)
    if not first:
        raise EOFError()

    if first == b"\x03":
        raise KeyboardInterrupt()
    if first == b"\x04":
        raise EOFError()
    if first in (b"\r", b"\n"):
        return "ENTER"
    if first in (b"\x7f", b"\x08"):
        return "BACKSPACE"
    if first == b"\t":
        return "TAB"

    if first == b"\x1b":
        nxt = read_byte(0.05)
        if not nxt:
            return "ESC"
        if nxt in (b"[", b"O"):
            code = read_byte(0.05)
            if not code:
                return "ESC"
            if code == b"A":
                return "UP"
            if code == b"B":
                return "DOWN"
            if code == b"C":
                return "RIGHT"
            if code == b"D":
                return "LEFT"
            if code == b"H":
                return "HOME"
            if code == b"F":
                return "END"
            if code in (b"1", b"4", b"5", b"6"):
                # Consume trailing '~' (or extra modifier bytes)
                tail = read_byte(0.05)
                while tail and tail not in (b"~", b"A", b"B", b"C", b"D", b"H", b"F"):
                    tail = read_byte(0.05)
                if code == b"5":
                    return "PGUP"
                if code == b"6":
                    return "PGDN"
                if code == b"1":
                    return "HOME"
                if code == b"4":
                    return "END"
            return "UNKNOWN"
        return "ESC"

    # Decode single UTF-8 character cleanly (supports Spanish accents/ñ)
    byte0 = first[0]
    if byte0 < 0x80:
        ch = first.decode("ascii", errors="ignore")
        return ch if ch.isprintable() else "UNKNOWN"

    needed = 0
    if (byte0 & 0xE0) == 0xC0:
        needed = 1
    elif (byte0 & 0xF0) == 0xE0:
        needed = 2
    elif (byte0 & 0xF8) == 0xF0:
        needed = 3

    buf = bytearray(first)
    for _ in range(needed):
        more = read_byte(0.05)
        if not more:
            break
        buf.extend(more)
    ch = buf.decode("utf-8", errors="ignore")
    return ch if (ch and ch.isprintable()) else "UNKNOWN"


def _make_posix_key_reader(fd: int) -> KeyReader:
    def _read_byte(timeout: float | None) -> bytes:
        if timeout is not None:
            ready, _, _ = select.select([fd], [], [], timeout)
            if not ready:
                return b""
        return os.read(fd, 1)

    return lambda: decode_key_from_bytes(_read_byte)


def _compute_window(selected: int, total: int, max_visible: int) -> tuple[int, int]:
    """Return (start, end) slice indices keeping `selected` smoothly visible."""
    if total <= max_visible:
        return 0, total
    half = max_visible // 2
    start = max(0, selected - half)
    end = start + max_visible
    if end > total:
        end = total
        start = max(0, end - max_visible)
    return start, end


class _RawTerminalGuard:
    """Context manager putting a POSIX TTY into cbreak/raw mode and restoring cleanly."""

    def __init__(self, fd: int, stream: TextIO) -> None:
        self.fd = fd
        self.stream = stream
        self._old_attrs: list[object] | None = None

    def __enter__(self) -> _RawTerminalGuard:
        if termios is not None and tty is not None:
            self._old_attrs = termios.tcgetattr(self.fd)
            tty.setcbreak(self.fd)
        self.stream.write("\033[?25l")  # Hide cursor
        self.stream.flush()
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._old_attrs is not None and termios is not None:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self._old_attrs)
        self.stream.write("\033[?25h")  # Restore cursor
        self.stream.flush()


def _redraw_lines(stream: TextIO, lines: list[str], prev_count: int, cols: int) -> int:
    """Erase previously drawn `prev_count` lines in-place and write `lines` safely."""
    if prev_count > 0:
        stream.write(f"\033[{prev_count}A\r\033[J")
    rendered = [truncate_ansi(line, max(20, cols - 1)) for line in lines]
    stream.write("\n".join(rendered) + "\n")
    stream.flush()
    return len(rendered)


def _clear_and_confirm(
    stream: TextIO,
    prev_count: int,
    prompt: str,
    chosen_label: str,
    *,
    use_color: bool,
    cols: int,
) -> None:
    if prev_count > 0:
        stream.write(f"\033[{prev_count}A\r\033[J")
    clean_label = strip_ansi(chosen_label).strip()
    if use_color:
        line = f"  \033[32m✓\033[0m \033[1m{prompt}:\033[0m \033[36m{clean_label}\033[0m"
    else:
        line = f"  ✓ {prompt}: {clean_label}"
    stream.write(truncate_ansi(line, max(20, cols - 1)) + "\n")
    stream.flush()


def select_menu(
    prompt: str,
    options: list[tuple[str, str]],
    *,
    default_index: int = 0,
    use_color: bool = True,
    stream: TextIO | None = None,
    key_reader: KeyReader | None = None,
    max_visible: int | None = None,
) -> str:
    """Arrow-key single-selection menu with scrolling viewport and vim j/k support."""
    if not options:
        raise ValueError("select_menu requires at least one option.")

    out = stream or sys.stdout
    term_size = shutil.get_terminal_size((90, 24))
    cols = term_size.columns
    visible_limit = max_visible or max(5, min(14, term_size.lines - 6))
    selected = max(0, min(default_index, len(options) - 1))

    def _run(read_key: KeyReader) -> str:
        nonlocal selected
        prev_lines = 0
        while True:
            start, end = _compute_window(selected, len(options), visible_limit)
            hint = "↑/↓ mover · Enter elegir"
            if use_color:
                lines = [f"\033[1m{prompt}\033[0m  \033[2m({hint})\033[0m"]
            else:
                lines = [f"{prompt}  ({hint})"]

            if start > 0:
                lines.append("  \033[2m↑ más arriba...\033[0m" if use_color else "  ↑ más arriba...")

            for idx in range(start, end):
                _val, label = options[idx]
                if idx == selected:
                    if use_color:
                        lines.append(f"  \033[36m\033[1m❯ {strip_ansi(label)}\033[0m")
                    else:
                        lines.append(f"  ❯ {strip_ansi(label)}")
                else:
                    lines.append(f"    {label}")

            if end < len(options):
                lines.append("  \033[2m↓ más abajo...\033[0m" if use_color else "  ↓ más abajo...")

            prev_lines = _redraw_lines(out, lines, prev_lines, cols)
            key = read_key()

            if key in ("UP", "k"):
                selected = (selected - 1) % len(options)
            elif key in ("DOWN", "j"):
                selected = (selected + 1) % len(options)
            elif key == "PGUP":
                selected = max(0, selected - visible_limit)
            elif key == "PGDN":
                selected = min(len(options) - 1, selected + visible_limit)
            elif key == "HOME":
                selected = 0
            elif key == "END":
                selected = len(options) - 1
            elif key == "ENTER":
                val, label = options[selected]
                _clear_and_confirm(out, prev_lines, prompt, label, use_color=use_color, cols=cols)
                return val

    if key_reader is not None:
        return _run(key_reader)

    fd = sys.stdin.fileno()
    with _RawTerminalGuard(fd, out):
        return _run(_make_posix_key_reader(fd))


def confirm_menu(
    prompt: str,
    *,
    default: bool = True,
    use_color: bool = True,
    stream: TextIO | None = None,
    key_reader: KeyReader | None = None,
) -> bool:
    """Compact arrow-key Sí / No confirmation widget (also supports s/n keys)."""
    out = stream or sys.stdout
    cols = shutil.get_terminal_size((90, 24)).columns
    value = default

    def _run(read_key: KeyReader) -> bool:
        nonlocal value
        prev_lines = 0
        while True:
            if use_color:
                yes_btn = "\033[36m\033[1m[❯ Sí]\033[0m" if value else "\033[2m  Sí  \033[0m"
                no_btn = "\033[36m\033[1m[❯ No]\033[0m" if not value else "\033[2m  No  \033[0m"
                line = f"\033[1m{prompt}\033[0m  {yes_btn}  {no_btn}  \033[2m(←/→ · s/n · Enter)\033[0m"
            else:
                yes_btn = "[❯ Sí]" if value else "  Sí  "
                no_btn = "[❯ No]" if not value else "  No  "
                line = f"{prompt}  {yes_btn}  {no_btn}  (←/→ · s/n · Enter)"

            prev_lines = _redraw_lines(out, [line], prev_lines, cols)
            key = read_key()
            if key in ("LEFT", "RIGHT", "UP", "DOWN", "TAB"):
                value = not value
            elif key.lower() in ("s", "y"):
                value = True
                _clear_and_confirm(out, prev_lines, prompt, "Sí", use_color=use_color, cols=cols)
                return True
            elif key.lower() == "n":
                value = False
                _clear_and_confirm(out, prev_lines, prompt, "No", use_color=use_color, cols=cols)
                return False
            elif key == "ENTER":
                _clear_and_confirm(
                    out, prev_lines, prompt, "Sí" if value else "No", use_color=use_color, cols=cols
                )
                return value

    if key_reader is not None:
        return _run(key_reader)

    fd = sys.stdin.fileno()
    with _RawTerminalGuard(fd, out):
        return _run(_make_posix_key_reader(fd))


def searchable_select_menu(
    prompt: str,
    options: list[tuple[str, str]],
    *,
    pinned_top: tuple[str, str] | None = None,
    pinned_bottom: tuple[str, str] | None = None,
    use_color: bool = True,
    stream: TextIO | None = None,
    key_reader: KeyReader | None = None,
    max_visible: int | None = None,
) -> str:
    """Arrow-key selector with instant live search on every keystroke (fzf-style)."""
    out = stream or sys.stdout
    term_size = shutil.get_terminal_size((90, 24))
    cols = term_size.columns
    visible_limit = max_visible or max(6, min(12, term_size.lines - 8))

    query = ""
    selected = 0

    def _current_items() -> list[tuple[str, str]]:
        tokens = [t.lower() for t in query.split() if t.strip()]
        if not tokens:
            filtered = list(options)
        else:
            filtered = [
                (val, label)
                for val, label in options
                if all(tok in f"{val} {strip_ansi(label)}".lower() for tok in tokens)
            ]
        items: list[tuple[str, str]] = []
        if pinned_top is not None and not tokens:
            items.append(pinned_top)
        items.extend(filtered)
        if pinned_bottom is not None:
            items.append(pinned_bottom)
        return items

    def _run(read_key: KeyReader) -> str:
        nonlocal query, selected
        prev_lines = 0
        while True:
            items = _current_items()
            if items:
                selected = max(0, min(selected, len(items) - 1))
            else:
                selected = 0

            start, end = _compute_window(selected, len(items), visible_limit)
            hint = "↑/↓ mover · escribe para filtrar · Esc limpia · Enter elegir"
            if use_color:
                lines = [
                    f"\033[1m{prompt}\033[0m  \033[2m({hint})\033[0m",
                    f"  \033[36mBuscar:\033[0m {query}\033[2m_\033[0m  \033[2m({len(items)} opciones)\033[0m",
                ]
            else:
                lines = [
                    f"{prompt}  ({hint})",
                    f"  Buscar: {query}_  ({len(items)} opciones)",
                ]

            if not items:
                lines.append("  \033[33mSin coincidencias (pulsa Esc o Backspace).\033[0m" if use_color else "  Sin coincidencias.")
            else:
                if start > 0:
                    lines.append("  \033[2m↑ más arriba...\033[0m" if use_color else "  ↑ más arriba...")
                for idx in range(start, end):
                    _val, label = items[idx]
                    if idx == selected:
                        if use_color:
                            lines.append(f"  \033[36m\033[1m❯ {strip_ansi(label)}\033[0m")
                        else:
                            lines.append(f"  ❯ {strip_ansi(label)}")
                    else:
                        lines.append(f"    {label}")
                if end < len(items):
                    lines.append("  \033[2m↓ más abajo...\033[0m" if use_color else "  ↓ más abajo...")

            prev_lines = _redraw_lines(out, lines, prev_lines, cols)
            key = read_key()

            if key == "UP" and items:
                selected = (selected - 1) % len(items)
            elif key == "DOWN" and items:
                selected = (selected + 1) % len(items)
            elif key == "PGUP" and items:
                selected = max(0, selected - visible_limit)
            elif key == "PGDN" and items:
                selected = min(len(items) - 1, selected + visible_limit)
            elif key == "HOME":
                selected = 0
            elif key == "END" and items:
                selected = len(items) - 1
            elif key == "BACKSPACE":
                if query:
                    query = query[:-1]
                    selected = 0
            elif key == "ESC":
                if query:
                    query = ""
                    selected = 0
            elif key == "ENTER":
                if items:
                    val, label = items[selected]
                    _clear_and_confirm(out, prev_lines, prompt, label, use_color=use_color, cols=cols)
                    return val
            elif len(key) == 1 and key.isprintable():
                query += key
                selected = 0

    if key_reader is not None:
        return _run(key_reader)

    fd = sys.stdin.fileno()
    with _RawTerminalGuard(fd, out):
        return _run(_make_posix_key_reader(fd))
