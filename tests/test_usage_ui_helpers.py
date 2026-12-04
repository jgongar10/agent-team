"""Offline contracts for the usage rings / Uso popover frontend helpers."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPERS_PATH = ROOT / "src" / "agent_team" / "assets" / "web" / "ui_helpers.js"
STYLES_PATH = ROOT / "src" / "agent_team" / "assets" / "web" / "styles.css"
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "node is required for behavioral UI helper checks")
class UsageUiHelperBehaviorTests(unittest.TestCase):
    def _eval(self, expression: str, data=None):
        script = (
            f"const helpers = require({json.dumps(str(HELPERS_PATH))});\n"
            f"const data = {json.dumps(data)};\n"
            f"const h = helpers;\n"
            f"const result = ({expression});\n"
            "process.stdout.write(JSON.stringify(result));"
        )
        proc = subprocess.run(
            [NODE, "-e", script],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        return json.loads(proc.stdout)

    # --------------------------------------------------------------- levels

    def test_usage_level_thresholds(self) -> None:
        levels = self._eval(
            "[null, undefined, NaN, 0, 15, 16, 35, 36, 100, '20', 'nope', ''].map((v) => h.usageLevelFromRemaining(v))"
        )
        self.assertEqual(
            levels,
            [
                "muted",
                "muted",
                "muted",
                "critical",
                "critical",
                "warn",
                "warn",
                "ok",
                "ok",
                "warn",
                "muted",
                "muted",
            ],
        )

    # --------------------------------------------------------------- labels

    def test_format_usage_window_labels(self) -> None:
        labels = self._eval(
            "data.map((v) => h.formatUsageWindowLabel(v))",
            data=[
                "5 hours",
                "5h",
                "5 hrs",
                "5 hour",
                "five hour",
                "five-hour",
                "Five Hour Limit Remaining",
                "Weekly",
                "Weekly*",
                "Weekly (all models)",
                "7 day",
                "7 days",
                "Semanal",
                "5 horas",
                "Mensual",
                "",
                None,
            ],
        )
        self.assertEqual(
            labels,
            [
                "5 horas",
                "5 horas",
                "5 horas",
                "5 horas",
                "5 horas",
                "5 horas",
                "5 horas",
                "Semanal",
                "Semanal",
                "Semanal",
                "Semanal",
                "Semanal",
                "Semanal",
                "5 horas",
                "Mensual",
                "",
                "",
            ],
        )

    def test_format_usage_reset_labels(self) -> None:
        now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
        cases = [
            ("2026-12-08T15:00:00Z", "5 d 3 h"),
            ("2026-12-03T14:16:00Z", "2 h 16 min"),
            ("2026-12-03T12:12:00Z", "12 min"),
            ("2026-12-03T12:00:30Z", "1 min"),
            ("2026-12-03T11:59:00Z", ""),
            ("1970-01-01T00:00:00Z", ""),
            ("1971-12-31T23:59:59Z", ""),
            ("5 d 3 h", "5 d 3 h"),
            ("2 h 16 min", "2 h 16 min"),
            ("", ""),
        ]
        labels = self._eval(
            "data.cases.map((c) => h.formatUsageResetLabel(c[0], data.nowMs))",
            data={"nowMs": int(now.timestamp() * 1000), "cases": cases},
        )
        self.assertEqual(labels, [expected for _, expected in cases])

        # The epoch guard hides 1970/1971 timestamps even when "now" is epoch-zero.
        epoch = self._eval("h.formatUsageResetLabel('1971-12-31T23:59:59Z', 0)")
        self.assertEqual(epoch, "")

    # ---------------------------------------------------------------- icons

    def test_provider_icons_are_crisp_inline_svgs(self) -> None:
        gemini, opencode, gauge = self._eval(
            "['gemini', 'opencode', 'gauge'].map((k) => h.renderProviderIconSvg(k, 14))"
        )

        self.assertIn('width="14"', gemini)
        self.assertIn('height="14"', gemini)
        self.assertIn('viewBox="0 0 24 24"', gemini)
        self.assertIn('class="provider-icon-svg provider-icon-gemini"', gemini)
        self.assertIn("<radialGradient ", gemini)
        self.assertIn("<clipPath ", gemini)
        self.assertIn('stop-color="#2275e7"', gemini)
        self.assertIn('fill="#d13f43"', gemini)
        self.assertIn('fill="#c19500"', gemini)
        self.assertIn('fill="#02a05b"', gemini)
        self.assertIn('fill="#cc6659"', gemini)
        self.assertIn('fill="#6baf53"', gemini)
        self.assertIn('fill="#377de3"', gemini)
        self.assertGreaterEqual(gemini.count("<path "), 24)
        self.assertNotIn('fill="#9b72cb"', gemini.lower())
        self.assertNotIn('fill="#1f232a"', gemini.lower())

        self.assertIn('width="14"', opencode)
        self.assertIn('height="14"', opencode)
        self.assertIn('viewBox="0 0 24 24"', opencode)
        self.assertIn('class="provider-icon-svg provider-icon-opencode"', opencode)
        self.assertIn('fill="#b4b4b4"', opencode)
        self.assertIn('fill="#474747"', opencode)
        self.assertIn('fill-rule="evenodd"', opencode)
        self.assertIn(
            'd="M2 1.2h20v21.6H2zM7 5.52h10v12.96H7z"',
            opencode,
        )
        self.assertIn('<rect x="7" y="9.84" width="10" height="8.64"', opencode)
        self.assertNotIn('fill="#71717a"', opencode.lower())
        self.assertNotIn('stroke="#e4e4e7"', opencode.lower())
        self.assertNotIn('fill="#e4e4e7"', opencode.lower())

        self.assertIn('stroke="currentColor"', gauge)
        self.assertIn('class="provider-icon-svg provider-icon-gauge"', gauge)
        self.assertIn("<path ", gauge)

        sized = self._eval("h.renderProviderIconSvg('opencode', 16)")
        self.assertIn('width="16"', sized)
        self.assertIn('height="16"', sized)

        fallback = self._eval("h.renderProviderIconSvg('claude', 13)")
        self.assertIn('width="13"', fallback)
        self.assertIn("<svg ", fallback)

    def test_gemini_and_opencode_icons_share_visual_footprint(self) -> None:
        gemini, opencode = self._eval(
            "[h.renderProviderIconSvg('gemini', 18), h.renderProviderIconSvg('opencode', 18)]"
        )

        star = re.search(r'<clipPath[^>]*><path d="([^"]+)"', gemini)
        self.assertIsNotNone(star, gemini)
        # Tips sit at (12, 22.5), (1.5, 12), (12, 1.5) and (22.5, 12), i.e. a
        # 21x21 footprint centered in the 24x24 viewBox.
        self.assertIn(
            'M12 22.5A12.516 12.516 0 0 0 1.5 12 12.516 12.516 0 0 0 12 1.5'
            "a12.516 12.516 0 0 0 10.5 10.5 12.516 12.516 0 0 0-10.5 10.5Z",
            star.group(1),
        )

        # OpenCode's outer frame is x 2..22 and y 1.2..22.8, so both logos fill
        # the same generous footprint inside the 24x24 viewBox.
        self.assertIn('M2 1.2h20v21.6H2z', opencode)
        self.assertIn('width="18"', gemini)
        self.assertIn('height="18"', gemini)
        self.assertIn('width="18"', opencode)
        self.assertIn('height="18"', opencode)

    def test_gemini_gradient_ids_stay_local_to_each_render(self) -> None:
        first, second = self._eval(
            "[h.renderProviderIconSvg('gemini', 14), h.renderProviderIconSvg('gemini', 12)]"
        )
        first_ids = set(re.findall(r'id="([^"]+)"', first))
        second_ids = set(re.findall(r'id="([^"]+)"', second))
        self.assertTrue(first_ids)
        self.assertTrue(second_ids)
        self.assertFalse(first_ids & second_ids)

        for svg in (first, second):
            ids = set(re.findall(r'id="([^"]+)"', svg))
            refs = set(re.findall(r"url\(#([^)]+)\)", svg))
            self.assertTrue(refs)
            self.assertEqual(refs - ids, set())

    def _css_rule(self, selector: str) -> str:
        source = STYLES_PATH.read_text(encoding="utf-8")
        match = re.search(rf"{re.escape(selector)}\s*\{{([^}}]*)\}}", source)
        self.assertIsNotNone(match, f"missing CSS rule {selector}")
        return match.group(1)

    def test_usage_ring_buttons_never_shift_on_hover_or_press(self) -> None:
        base = self._css_rule(".usage-ring-btn")
        hover = self._css_rule(".usage-ring-btn:hover")
        active = self._css_rule(".usage-ring-btn:active")
        focus = self._css_rule(".usage-ring-btn:focus-visible")

        self.assertIn("transform: none", base)
        self.assertIn("transform: none", hover)
        self.assertIn("transform: none", active)
        transition = re.search(r"transition:\s*([^;]+);", base)
        self.assertIsNotNone(transition)
        self.assertNotIn("transform", transition.group(1))

        for selector, body in (
            (".usage-ring-btn:hover", hover),
            (".usage-ring-btn:active", active),
            (".usage-ring-btn:focus-visible", focus),
        ):
            with self.subTest(selector=selector):
                for token in ("scale(", "translateY(", "translate(", "rotate("):
                    self.assertNotIn(token, body)
                for prop in (
                    "padding",
                    "margin",
                    "border-width",
                    "top:",
                    "bottom:",
                    "left:",
                    "right:",
                    "width:",
                    "height:",
                ):
                    self.assertNotIn(prop, body)

    # ---------------------------------------------------------------- rings

    def test_single_and_dual_usage_rings(self) -> None:
        outputs = self._eval(
            """({
              single: h.renderUsageRingSvg({
                provider: 'antigravity', icon: 'gemini',
                rings: [{id: 'weekly', label: 'Semanal', remaining: 74, level: 'ok'}],
              }),
              dual: h.renderUsageRingSvg({
                provider: 'opencode', icon: 'opencode',
                rings: [
                  {id: 'weekly', label: 'Semanal', remaining: 74, level: 'ok'},
                  {id: 'five-hour', label: '5 horas', remaining: 18, level: 'warn'},
                ],
              }),
              empty: h.renderUsageRingSvg({provider: 'opencode', icon: 'opencode', rings: []}),
              zero: h.renderUsageRingSvg({
                icon: 'gemini',
                rings: [{id: 'weekly', label: 'Semanal', remaining: 0, level: 'critical'}],
              }),
              muted: h.renderUsageRingSvg({
                icon: 'gemini',
                rings: [{id: 'status', label: 'Cuota', remaining: null, level: 'muted'}],
              }),
            })"""
        )

        single = outputs["single"]
        self.assertIn('class="usage-ring-svg"', single)
        self.assertIn('width="34"', single)
        self.assertIn('height="34"', single)
        self.assertIn('viewBox="0 0 36 36"', single)
        self.assertIn('r="15.5"', single)
        self.assertIn('stroke-width="2.5"', single)
        self.assertIn('usage-ring-track', single)
        self.assertIn('usage-ring-arc level-ok', single)
        self.assertIn('stroke-linecap="round"', single)
        self.assertIn('transform="rotate(-90 18 18)"', single)
        self.assertIn('stroke-dasharray="97.39"', single)
        self.assertIn('stroke-dashoffset="25.32"', single)
        self.assertIn('width="18"', single)
        self.assertIn('transform="translate(9 9)"', single)
        self.assertIn("provider-icon-gemini", single)
        self.assertIn("radialGradient", single)
        single_arcs = re.findall(r'<circle class="usage-ring-arc[^>]*>', single)
        self.assertTrue(single_arcs)
        for arc in single_arcs:
            self.assertNotIn(' opacity="0"', arc)
        self.assertEqual(single.count("usage-ring-track"), 1)
        self.assertEqual(single.count("usage-ring-arc"), 1)

        dual = outputs["dual"]
        self.assertIn('r="16"', dual)
        self.assertIn('r="12.2"', dual)
        self.assertEqual(dual.count('stroke-width="2.4"'), 4)
        self.assertIn('level-ok', dual)
        self.assertIn('level-warn', dual)
        self.assertIn('width="16"', dual)
        self.assertIn('transform="translate(10 10)"', dual)
        self.assertIn("provider-icon-opencode", dual)
        self.assertIn('stroke-dashoffset="26.14"', dual)
        self.assertIn('stroke-dashoffset="62.86"', dual)
        self.assertEqual(dual.count("usage-ring-track"), 2)
        self.assertEqual(dual.count("usage-ring-arc"), 2)

        empty = outputs["empty"]
        self.assertIn('r="15.5"', empty)
        self.assertIn('width="18"', empty)
        self.assertIn('provider-icon-opencode', empty)
        self.assertEqual(empty.count("usage-ring-arc"), 1)

        for key in ("zero", "muted"):
            with self.subTest(key=key):
                html = outputs[key]
                arcs = re.findall(r'<circle class="usage-ring-arc[^>]*>', html)
                self.assertTrue(arcs)
                for arc in arcs:
                    self.assertIn(' opacity="0"', arc)
                self.assertIn("usage-ring-track", html)

    def test_gemini_always_renders_one_ring_like_opencode(self) -> None:
        outputs = self._eval(
            """({
              gemini_two: h.renderUsageRingSvg({
                provider: 'antigravity',
                icon: 'gemini',
                rings: [
                  {id: 'weekly', label: 'Semanal', remaining: 74, level: 'ok'},
                  {id: '5h', label: '5 horas', remaining: 18, level: 'warn'},
                ],
              }),
              gemini_provider_only: h.renderUsageRingSvg({
                provider: 'antigravity',
                rings: [
                  {id: 'weekly', label: 'Semanal', remaining: 74, level: 'ok'},
                  {id: '5h', label: '5 horas', remaining: 42, level: 'ok'},
                ],
              }),
              gemini_icon_only: h.renderUsageRingSvg({
                icon: 'gemini',
                rings: [
                  {id: 'a', remaining: 60, level: 'ok'},
                  {id: 'b', remaining: 12, level: 'critical'},
                ],
              }),
              gemini_tie: h.renderUsageRingSvg({
                provider: 'antigravity',
                rings: [
                  {id: 'weekly', label: 'Semanal', remaining: 42, level: 'ok'},
                  {id: '5h', label: '5 horas', remaining: 42, level: 'ok'},
                ],
              }),
              opencode_single: h.renderUsageRingSvg({
                provider: 'opencode',
                icon: 'opencode',
                rings: [{id: 'relay_quota', label: 'Cuota', remaining: 74, level: 'ok'}],
              }),
              opencode_two: h.renderUsageRingSvg({
                provider: 'opencode',
                icon: 'opencode',
                rings: [
                  {id: 'a', remaining: 74, level: 'ok'},
                  {id: 'b', remaining: 18, level: 'warn'},
                ],
              }),
            })"""
        )

        gemini_two = outputs["gemini_two"]
        self.assertIn('r="15.5"', gemini_two)
        self.assertIn('stroke-width="2.5"', gemini_two)
        self.assertNotIn('r="16"', gemini_two)
        self.assertNotIn('r="12.2"', gemini_two)
        self.assertIn('data-ring-id="5h"', gemini_two)
        self.assertIn('usage-ring-arc level-warn', gemini_two)
        self.assertEqual(gemini_two.count("usage-ring-track"), 1)
        self.assertEqual(gemini_two.count("usage-ring-arc"), 1)
        self.assertIn("provider-icon-gemini", gemini_two)

        # Provider-only, icon-only and tied Gemini accounts take the same path;
        # ties favor the five-hour window so the short-term reset stays visible.
        for key, ring_id in (
            ("gemini_provider_only", "5h"),
            ("gemini_icon_only", "b"),
            ("gemini_tie", "5h"),
        ):
            with self.subTest(key=key):
                html = outputs[key]
                self.assertIn(f'data-ring-id="{ring_id}"', html)
                self.assertIn('r="15.5"', html)
                self.assertEqual(html.count("usage-ring-arc"), 1)

        # OpenCode still renders two rings when the account actually has two windows.
        opencode_two = outputs["opencode_two"]
        self.assertIn('r="16"', opencode_two)
        self.assertIn('r="12.2"', opencode_two)
        self.assertEqual(opencode_two.count("usage-ring-arc"), 2)
        self.assertIn('width="16"', opencode_two)
        self.assertIn('transform="translate(10 10)"', opencode_two)

        # Gemini's single ring uses exactly the same geometry and icon box as
        # OpenCode's single ring, so both topbar icons are equally large.
        for key in (
            "gemini_two",
            "gemini_provider_only",
            "gemini_icon_only",
            "gemini_tie",
            "opencode_single",
        ):
            with self.subTest(key=key):
                html = outputs[key]
                self.assertIn('r="15.5"', html)
                self.assertIn('stroke-width="2.5"', html)
                self.assertIn('width="18"', html)
                self.assertIn('height="18"', html)
                self.assertIn('transform="translate(9 9)"', html)

        # Collapsing the ring never removes the detailed groups from the popover.
        popover = self._eval(
            "h.renderUsagePopoverHtml(data)",
            data={
                "provider": "antigravity",
                "icon": "gemini",
                "label": "Gemini · Cuenta 1",
                "rings": [
                    {"id": "weekly", "label": "Semanal", "remaining": 74, "level": "ok"},
                    {"id": "5h", "label": "5 horas", "remaining": 18, "level": "warn"},
                ],
                "groups": [
                    {
                        "name": "Gemini Models",
                        "windows": [
                            {"label": "5 horas", "remaining": 100, "level": "ok"},
                            {"label": "Semanal", "remaining": 18, "level": "warn"},
                        ],
                    },
                    {
                        "name": "Claude and GPT models",
                        "windows": [
                            {"label": "5 horas", "remaining": 74, "level": "ok"},
                            {"label": "Semanal", "remaining": 97, "level": "ok"},
                        ],
                    },
                ],
            },
        )
        self.assertEqual(popover.count('class="usage-popover-group"'), 2)
        self.assertIn("Gemini Models", popover)
        self.assertIn("Claude and GPT models", popover)
        self.assertEqual(popover.count('class="usage-popover-row"'), 4)

    def test_usage_ring_icons_are_enlarged_and_centered(self) -> None:
        single, gemini_multi, dual = self._eval(
            """[
              h.renderUsageRingSvg({icon: 'gemini', rings: [{remaining: 74, level: 'ok'}]}),
              h.renderUsageRingSvg({
                icon: 'gemini',
                rings: [
                  {remaining: 74, level: 'ok'},
                  {remaining: 18, level: 'warn'},
                ],
              }),
              h.renderUsageRingSvg({
                icon: 'opencode',
                rings: [
                  {remaining: 74, level: 'ok'},
                  {remaining: 18, level: 'warn'},
                ],
              }),
            ]"""
        )

        for html, expected in ((single, 18), (gemini_multi, 18), (dual, 16)):
            with self.subTest(expected=expected):
                match = re.search(
                    r'<g transform="translate\(([0-9.]+) ([0-9.]+)\)"><svg width="([0-9.]+)" height="([0-9.]+)"',
                    html,
                )
                self.assertIsNotNone(match, html)
                offset_x, offset_y, icon_w, icon_h = (float(value) for value in match.groups())
                self.assertEqual(icon_w, expected)
                self.assertEqual(icon_w, icon_h)
                self.assertAlmostEqual(offset_x, (36 - icon_w) / 2)
                self.assertAlmostEqual(offset_y, (36 - icon_h) / 2)

        button_rule = self._css_rule(".usage-ring-btn")
        svg_rule = self._css_rule(".usage-ring-svg")
        self.assertRegex(button_rule, r"width:\s*34px")
        self.assertRegex(button_rule, r"height:\s*34px")
        self.assertRegex(svg_rule, r"width:\s*34px")
        self.assertRegex(svg_rule, r"height:\s*34px")

    def test_ring_dash_offsets_track_remaining_percentage(self) -> None:
        html = self._eval(
            "h.renderUsageRingSvg({icon: 'gemini', rings: [{remaining: 100, level: 'ok'}]})"
        )
        self.assertIn('stroke-dashoffset="0"', html)

        html = self._eval(
            "h.renderUsageRingSvg({icon: 'gemini', rings: [{remaining: 50, level: 'ok'}]})"
        )
        match = re.search(r'stroke-dashoffset="([0-9.]+)"', html)
        self.assertIsNotNone(match)
        self.assertAlmostEqual(float(match.group(1)), (2 * 3.141592653589793 * 15.5) / 2, places=2)

    # ---------------------------------------------------------- rings strip

    def test_usage_rings_html_state_and_escaping(self) -> None:
        html = self._eval(
            "h.renderUsageRingsHtml(data)",
            data=[
                {
                    "id": 'antigravity:<default> "x"',
                    "provider": "antigravity",
                    "icon": "gemini",
                    "label": '<Gemini & "Cuenta 1">',
                    "authenticated": True,
                    "live": {"active": True},
                    "rings": [{"id": "weekly", "label": "Semanal", "remaining": 74, "level": "ok"}],
                },
                {
                    "id": "opencode:default",
                    "provider": "opencode",
                    "icon": "opencode",
                    "label": "OpenCode · Cuenta 2",
                    "authenticated": False,
                    "live": {"active": False},
                    "rings": [{"id": "status", "label": "Cuota", "remaining": None, "level": "muted"}],
                },
            ],
        )

        self.assertEqual(html.count("<button "), 2)
        self.assertIn('class="usage-ring-btn is-active"', html)
        self.assertIn('class="usage-ring-btn is-muted"', html)
        self.assertIn('data-account-id="antigravity:&lt;default&gt; &quot;x&quot;"', html)
        self.assertIn('data-provider="opencode"', html)
        self.assertIn(
            'aria-label="Uso de &lt;Gemini &amp; &quot;Cuenta 1&quot;&gt;: Semanal 74 % restante"',
            html,
        )
        self.assertIn("&lt;Gemini &amp; &quot;Cuenta 1&quot;&gt;", html)
        self.assertNotIn('<Gemini & "Cuenta 1">', html)
        self.assertEqual(html.count("usage-ring-svg"), 2)

        self.assertEqual(self._eval("h.renderUsageRingsHtml([])"), "")
        self.assertEqual(self._eval("h.renderUsageRingsHtml(null)"), "")

    # ------------------------------------------------------------ popover

    def test_usage_popover_renders_layout_groups_and_live_footer(self) -> None:
        account = {
            "id": "antigravity:default",
            "provider": "antigravity",
            "icon": "gemini",
            "label": "Gemini · Cuenta 1",
            "authenticated": True,
            "status_label": "Conectada",
            "detail": "",
            "groups": [
                {
                    "name": "Gemini Models",
                    "windows": [
                        {
                            "label": "5 horas",
                            "raw_window": "5 hours",
                            "remaining": 100,
                            "resets_at": "",
                            "level": "ok",
                        },
                        {
                            "label": "Semanal",
                            "raw_window": "Weekly",
                            "remaining": 18,
                            "resets_at": "5 d 3 h",
                            "level": "warn",
                        },
                    ],
                },
                {
                    "name": "Claude and GPT models",
                    "windows": [
                        {
                            "label": "5 horas",
                            "raw_window": "5 hours",
                            "remaining": 74,
                            "resets_at": "2 h 16 min",
                            "level": "ok",
                        },
                        {
                            "label": "Semanal",
                            "raw_window": "7 days",
                            "remaining": 97,
                            "resets_at": "1 d 21 h",
                            "level": "ok",
                        },
                    ],
                },
            ],
            "live": {
                "active": True,
                "requests": 4,
                "input_tokens": 10000,
                "output_tokens": 2400,
                "thinking_tokens": 0,
                "relay_session": "",
                "relay_used": None,
                "relay_limit": None,
                "relay_remaining": None,
            },
        }
        html = self._eval("h.renderUsagePopoverHtml(data)", data=account)

        self.assertIn('class="usage-popover-head"', html)
        self.assertIn("provider-icon-gauge", html)
        self.assertIn("<span>Uso</span>", html)
        self.assertIn('class="usage-popover-account"', html)
        self.assertIn('class="usage-popover-account-title">Gemini · Cuenta 1</span>', html)
        self.assertIn('width="18"', html)

        self.assertIn('class="usage-popover-group"', html)
        self.assertIn('class="usage-popover-group-title">Gemini Models</div>', html)
        self.assertIn('class="usage-popover-group-title">Claude and GPT models</div>', html)
        self.assertEqual(html.count('class="usage-popover-row"'), 4)

        self.assertIn('class="usage-popover-window">5 horas</span>', html)
        self.assertIn('class="usage-popover-window">Semanal</span>', html)
        self.assertIn('class="usage-bar-fill level-warn" style="width: 18%"', html)
        self.assertIn('class="usage-bar-fill level-ok" style="width: 100%"', html)
        self.assertIn('class="usage-popover-pct level-warn">18 % restante</span>', html)
        self.assertIn('class="usage-popover-pct level-ok">100 % restante</span>', html)
        self.assertIn('class="usage-popover-reset">5 d 3 h</span>', html)
        self.assertIn('class="usage-popover-reset">2 h 16 min</span>', html)

        self.assertIn('class="usage-popover-live">En vivo: 4 req · 12.4k tok</div>', html)
        self.assertNotIn("usage-popover-hint", html)
        self.assertNotIn("Clic para gestionar cuentas", html)
        self.assertNotIn("usage-popover-empty", html)

    def test_usage_popover_formats_iso_reset_timestamps(self) -> None:
        future = datetime.now(timezone.utc) + timedelta(days=5, hours=3, minutes=10)
        iso_future = future.strftime("%Y-%m-%dT%H:%M:%SZ")
        html = self._eval(
            "h.renderUsagePopoverHtml(data)",
            data={
                "provider": "antigravity",
                "icon": "gemini",
                "label": "Gemini · Cuenta 1",
                "groups": [
                    {
                        "name": "Gemini",
                        "windows": [
                            {
                                "label": "Five Hour Limit Remaining",
                                "remaining": 66,
                                "resets_at": iso_future,
                                "level": "ok",
                            },
                            {
                                "label": "Semanal",
                                "remaining": 16,
                                "resets_at": "1970-01-01T00:00:00Z",
                                "level": "warn",
                            },
                        ],
                    }
                ],
            },
        )
        self.assertNotIn(iso_future, html)
        self.assertNotIn("1970-01-01", html)
        self.assertIn('class="usage-popover-window">5 horas</span>', html)
        self.assertIn('class="usage-popover-reset">5 d 3 h</span>', html)
        self.assertIn('<span class="usage-popover-reset"></span>', html)

    def test_usage_popover_empty_state_and_null_remaining_status(self) -> None:
        empty = self._eval(
            "h.renderUsagePopoverHtml(data)",
            data={
                "provider": "opencode",
                "icon": "opencode",
                "label": "OpenCode · Cuenta 2",
                "status_label": "Sin sesión",
                "detail": "Conecta una cuenta en OpenCode",
                "groups": [],
            },
        )
        self.assertIn('class="usage-popover-empty">Conecta una cuenta en OpenCode</div>', empty)
        self.assertIn("OpenCode · Cuenta 2", empty)
        self.assertNotIn("usage-popover-live", empty)
        self.assertNotIn("Clic para gestionar cuentas", empty)

        muted = self._eval(
            "h.renderUsagePopoverHtml(data)",
            data={
                "provider": "antigravity",
                "icon": "gemini",
                "label": "Gemini · Cuenta 3",
                "status_label": "Sin sesión",
                "groups": [
                    {
                        "name": "Gemini Models",
                        "windows": [
                            {"label": "5 horas", "remaining": None, "resets_at": "", "level": "muted"}
                        ],
                    }
                ],
            },
        )
        self.assertIn('class="usage-bar-fill level-muted" style="width: 0%"', muted)
        self.assertIn('class="usage-popover-pct level-muted">Sin sesión</span>', muted)
        self.assertNotIn("% restante", muted)
        self.assertIn('class="usage-popover-reset"></span>', muted)

    def test_usage_popover_escapes_untrusted_text_and_attributes(self) -> None:
        html = self._eval(
            "h.renderUsagePopoverHtml(data)",
            data={
                "provider": "antigravity",
                "icon": "gemini",
                "label": '<img src=x onerror="alert(1)">',
                "detail": "<script>alert(2)</script>",
                "status_label": "Conectada",
                "groups": [
                    {
                        "name": "<script>alert(3)</script>",
                        "windows": [
                            {
                                "label": '"><svg onload=alert(4)>',
                                "remaining": 42,
                                "resets_at": "5 d <b>",
                                "level": "ok",
                            }
                        ],
                    }
                ],
                "live": {"active": True, "requests": 1, "relay_session": '<img src=x onerror="alert(5)">'},
            },
        )
        self.assertNotIn("<img", html)
        self.assertNotIn("<script", html)
        self.assertNotIn("<svg onload", html)
        self.assertIn("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;", html)
        self.assertIn("&lt;script&gt;alert(3)&lt;/script&gt;", html)
        self.assertIn("&quot;&gt;&lt;svg onload=alert(4)&gt;", html)
        self.assertIn("5 d &lt;b&gt;", html)
        self.assertIn("&lt;img src=x onerror=&quot;alert(5)&quot;&gt;", html)

    def test_usage_popover_can_render_without_optional_fields(self) -> None:
        html = self._eval("h.renderUsagePopoverHtml(null)")
        self.assertIn("<span>Uso</span>", html)
        self.assertIn("usage-popover-account-title", html)
        self.assertIn("usage-popover-empty", html)


class UsageUiHelperStaticTests(unittest.TestCase):
    def test_helpers_file_declares_and_exports_new_usage_helpers(self) -> None:
        source = HELPERS_PATH.read_text(encoding="utf-8")
        for name in (
            "usageLevelFromRemaining",
            "formatUsageWindowLabel",
            "formatUsageResetLabel",
            "renderProviderIconSvg",
            "renderUsageRingSvg",
            "renderUsageRingsHtml",
            "renderUsagePopoverHtml",
        ):
            with self.subTest(name=name):
                self.assertIn(f"function {name}", source)
                self.assertIn(f"    {name},", source)

        for token in (
            "#2275e7",
            "[209, 63, 67]",
            "[193, 149, 0]",
            "[2, 160, 91]",
            "[204, 102, 89]",
            "[107, 175, 83]",
            "[55, 125, 227]",
            "#b4b4b4",
            "#474747",
            "radialGradient",
            "clipPath",
            'stroke="currentColor"',
            "rotate(-90 18 18)",
            "usage-ring-arc level-",
            "usage-ring-track",
            "usage-popover-head",
            "usage-popover-account-title",
            "usage-popover-group-title",
            "usage-bar-fill level-",
            "usage-popover-pct level-",
            "usage-popover-reset",
            "usage-popover-live",
        ):
            with self.subTest(token=token):
                self.assertIn(token, source)
        self.assertNotIn("usage-popover-hint", source)
        self.assertNotIn("Clic para gestionar cuentas", source)

    def test_existing_ui_helper_exports_are_preserved(self) -> None:
        if not NODE:
            self.skipTest("node is required to inspect module exports")
        script = (
            f"const h = require({json.dumps(str(HELPERS_PATH))});"
            "process.stdout.write(JSON.stringify(Object.keys(h)));"
        )
        proc = subprocess.run(
            [NODE, "-e", script],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        keys = set(json.loads(proc.stdout))
        for name in (
            "escapeHtml",
            "renderMarkdown",
            "renderDiffLines",
            "renderAttachmentsHtml",
            "iconForProvider",
            "formatFileSize",
            "usageLevelFromRemaining",
            "formatUsageWindowLabel",
            "formatUsageResetLabel",
            "renderProviderIconSvg",
            "renderUsageRingSvg",
            "renderUsageRingsHtml",
            "renderUsagePopoverHtml",
        ):
            with self.subTest(name=name):
                self.assertIn(name, keys)

    @unittest.skipUnless(NODE, "node is required for syntax checks")
    def test_ui_helpers_javascript_syntax(self) -> None:
        proc = subprocess.run(
            [NODE, "--check", str(HELPERS_PATH)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


if __name__ == "__main__":
    unittest.main()
