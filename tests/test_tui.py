"""Tests for zero-dependency arrow-key TUI widgets, key decoding, and live search."""

from __future__ import annotations

import io
import unittest

from agent_team.tui import (
    confirm_menu,
    decode_key_from_bytes,
    searchable_select_menu,
    select_menu,
    strip_ansi,
    truncate_ansi,
)


def _byte_feeder(raw: bytes):
    idx = 0

    def _read(_timeout: float | None) -> bytes:
        nonlocal idx
        if idx >= len(raw):
            return b""
        b = raw[idx : idx + 1]
        idx += 1
        return b

    return _read


class TUITests(unittest.TestCase):
    def test_decode_key_sequences_and_utf8(self) -> None:
        self.assertEqual(decode_key_from_bytes(_byte_feeder(b"\x1b[A")), "UP")
        self.assertEqual(decode_key_from_bytes(_byte_feeder(b"\x1b[B")), "DOWN")
        self.assertEqual(decode_key_from_bytes(_byte_feeder(b"\x1b[C")), "RIGHT")
        self.assertEqual(decode_key_from_bytes(_byte_feeder(b"\x1b[D")), "LEFT")
        self.assertEqual(decode_key_from_bytes(_byte_feeder(b"\x1bOA")), "UP")
        self.assertEqual(decode_key_from_bytes(_byte_feeder(b"\x1b[5~")), "PGUP")
        self.assertEqual(decode_key_from_bytes(_byte_feeder(b"\x1b[6~")), "PGDN")
        self.assertEqual(decode_key_from_bytes(_byte_feeder(b"\x1b")), "ESC")
        self.assertEqual(decode_key_from_bytes(_byte_feeder(b"\r")), "ENTER")
        self.assertEqual(decode_key_from_bytes(_byte_feeder(b"\x7f")), "BACKSPACE")
        self.assertEqual(decode_key_from_bytes(_byte_feeder("ñ".encode("utf-8"))), "ñ")

        with self.assertRaises(KeyboardInterrupt):
            decode_key_from_bytes(_byte_feeder(b"\x03"))
        with self.assertRaises(EOFError):
            decode_key_from_bytes(_byte_feeder(b"\x04"))

    def test_truncate_ansi_respects_visible_width(self) -> None:
        styled = "\033[36m" + ("a" * 50) + "\033[0m"
        truncated = truncate_ansi(styled, 20)
        self.assertLessEqual(len(strip_ansi(truncated)), 20)
        self.assertTrue(strip_ansi(truncated).endswith("…"))

    def test_select_menu_arrow_navigation_and_wraparound(self) -> None:
        options = [("a", "Alpha"), ("b", "Beta"), ("c", "Gamma"), ("d", "Delta")]
        keys = iter(["DOWN", "DOWN", "UP", "ENTER"])
        buf = io.StringIO()
        chosen = select_menu(
            "Elige letra",
            options,
            default_index=0,
            use_color=False,
            stream=buf,
            key_reader=lambda: next(keys),
            max_visible=2,
        )
        self.assertEqual(chosen, "b")
        self.assertIn("✓ Elige letra: Beta", buf.getvalue())

        # Wrap-around UP from index 0 -> last item
        keys2 = iter(["UP", "ENTER"])
        chosen2 = select_menu(
            "Wrap",
            options,
            default_index=0,
            use_color=False,
            stream=io.StringIO(),
            key_reader=lambda: next(keys2),
        )
        self.assertEqual(chosen2, "d")

    def test_confirm_menu_arrows_and_shortcuts(self) -> None:
        keys = iter(["RIGHT", "ENTER"])
        self.assertFalse(
            confirm_menu("¿Continuar?", default=True, use_color=False, stream=io.StringIO(), key_reader=lambda: next(keys))
        )
        keys2 = iter(["s"])
        self.assertTrue(
            confirm_menu("¿Continuar?", default=False, use_color=False, stream=io.StringIO(), key_reader=lambda: next(keys2))
        )
        keys3 = iter(["n"])
        self.assertFalse(
            confirm_menu("¿Continuar?", default=True, use_color=False, stream=io.StringIO(), key_reader=lambda: next(keys3))
        )

    def test_searchable_select_menu_filters_live_and_supports_arrows(self) -> None:
        options = [
            ("gemini-4-neon-xhigh", "Gemini 4 Neon (XHigh)"),
            ("opencode/deepseek-v4.1-flash-free", "DeepSeek Flash Free"),
            ("opencode/claude-sonnet-5-5", "Claude Sonnet 5.5"),
            ("ollama/qwen3.5:9b", "Qwen 3.5 9B"),
        ]
        # Type "flash", hit ENTER -> selects deepseek flash
        keys = iter(["f", "l", "a", "s", "h", "ENTER"])
        buf = io.StringIO()
        chosen = searchable_select_menu(
            "Modelo",
            options,
            pinned_top=("__DEFAULT__", "Por defecto"),
            pinned_bottom=("__MANUAL__", "Manual..."),
            use_color=False,
            stream=buf,
            key_reader=lambda: next(keys),
        )
        self.assertEqual(chosen, "opencode/deepseek-v4.1-flash-free")

        # Type "xyz" (0 model matches), ESC clears filter, ENTER picks pinned_top default
        keys2 = iter(["x", "y", "z", "ESC", "ENTER"])
        chosen2 = searchable_select_menu(
            "Modelo",
            options,
            pinned_top=("__DEFAULT__", "Por defecto"),
            pinned_bottom=("__MANUAL__", "Manual..."),
            use_color=False,
            stream=io.StringIO(),
            key_reader=lambda: next(keys2),
        )
        self.assertEqual(chosen2, "__DEFAULT__")


if __name__ == "__main__":
    unittest.main()
