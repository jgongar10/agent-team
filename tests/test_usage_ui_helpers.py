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
APP_PATH = ROOT / "src" / "agent_team" / "assets" / "web" / "app.js"
STYLES_PATH = ROOT / "src" / "agent_team" / "assets" / "web" / "styles.css"
INDEX_PATH = ROOT / "src" / "agent_team" / "assets" / "web" / "index.html"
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

    def test_discovered_model_efforts_and_payloads(self) -> None:
        actual = self._eval("""(() => {
            const opencode = {preset:"opencode",adapter:"cli"};
            const gemini = {preset:"gemini",adapter:"http"};
            const ag = {preset:"antigravity",adapter:"cli"};
            const codex = {preset:"codex",adapter:"cli"};
            const openRow = {key:"provider/model",default_id:"provider/model",
                             efforts:["", "High", "Deep-Review"],variants:{}};
            const gemRow = {default_id:"gemini-model",efforts:["", "minimal", "high"],variants:{}};
            const agRow = {key:"model",default_id:"model-high",
                           efforts:["", "high", "medium", "max"],
                           variants:{high:"model-high",medium:"model-medium",fake:""}};
            const fixed = {default_id:"fixed-high",efforts:["", "high"],variants:{}};
            const rows = [openRow];
            const legacyRow = h.pickerGroupForModel(opencode, rows, "provider/model#Deep-Review");
            const unknownRow = h.pickerGroupForModel(opencode, rows, "provider/missing#Deep-Review");
            return {
              unknown: [opencode, gemini, ag].map((a) => h.pickerAvailableEfforts(a, null)),
              open: h.pickerAvailableEfforts(opencode, openRow),
              gem: h.pickerAvailableEfforts(gemini, gemRow),
              ag: h.pickerAvailableEfforts(ag, agRow),
              fixed: h.pickerAvailableEfforts(ag, fixed),
              codex: h.pickerAvailableEfforts(codex, null),
              openLegacy: h.pickerEffortForSpec(opencode, legacyRow, {model:"provider/model#Deep-Review"}),
              unknownLegacy: unknownRow,
              openStale: h.pickerEffortForSpec(opencode, openRow, {model:"provider/model", reasoning_effort:"high"}),
              staleLegacy: h.pickerEffortForSpec(opencode, openRow, {model:"provider/model#Removed"}),
              agDefault: h.pickerEffortForSpec(ag, agRow, {model:"model-high",reasoning_effort:""}),
              agWithoutEffort: h.pickerEffortForSpec(ag, agRow, {model:"model-medium"}),
              agStale: h.pickerEffortForSpec(ag, agRow, {model:"model-medium",reasoning_effort:"max"}),
              fixedShown: h.pickerEffortForSpec(ag, fixed, {model:"fixed-high"}),
              selected: [
                h.pickerResolveSelection(opencode, openRow, "", "Deep-Review"),
                h.pickerResolveSelection(gemini, gemRow, "", "minimal"),
                h.pickerResolveSelection(ag, agRow, "", "medium"),
                h.pickerResolveSelection(ag, agRow, "", ""),
                h.pickerResolveSelection(ag, agRow, "", "max"),
                h.pickerResolveSelection(ag, fixed, "", "high"),
              ],
            };
        })()""")
        self.assertEqual(actual, {
            "unknown": [[""], [""], [""]],
            "open": ["", "High", "Deep-Review"],
            "gem": ["", "minimal", "high"],
            "ag": ["", "high", "medium"],
            "fixed": [""],
            "codex": ["", "low", "medium", "high", "xhigh", "max"],
            "openLegacy": "Deep-Review",
            "unknownLegacy": None,
            "openStale": "",
            "staleLegacy": "",
            "agDefault": "",
            "agWithoutEffort": "medium",
            "agStale": "",
            "fixedShown": "",
            "selected": [
                {"model": "provider/model", "reasoning_effort": "Deep-Review"},
                {"model": "gemini-model", "reasoning_effort": "minimal"},
                {"model": "model-medium", "reasoning_effort": "medium"},
                {"model": "model-high", "reasoning_effort": ""},
                {"model": "model-high", "reasoning_effort": ""},
                {"model": "fixed-high", "reasoning_effort": ""},
            ],
        })

    def test_picker_refresh_search_click_and_effort_change_use_actual_model_rows(self) -> None:
        actual = self._eval(r"""(() => {
            const app = require("node:fs").readFileSync(data, "utf8");
            const start = app.indexOf("  function createOpenBotPicker(");
            const end = app.indexOf("  // Apply model/account/effort", start);
            const pickerFactory = new Function(
                ...Object.keys(h), "modelsState", "findAccountBySpec", "on",
                app.slice(start, end) + "\nreturn createOpenBotPicker;"
            );
            class Element {
                constructor(dataset = {}) {
                    this.dataset = dataset;
                    this.children = new Map();
                    this.listeners = new Map();
                    this.classList = {toggle(){},add(){},remove(){}};
                    this.value = "";
                    this.disabled = false;
                    this.html = "";
                }
                set innerHTML(html) { this.html = html; this.children.clear(); }
                get innerHTML() { return this.html; }
                querySelector(selector) {
                    if (!this.children.has(selector)) this.children.set(selector, new Element());
                    return this.children.get(selector);
                }
                querySelectorAll(selector) {
                    if (selector !== ".ob-model-row") return [];
                    if (!this.modelRows || this.modelRowsHtml !== this.html) {
                      this.modelRowsHtml = this.html;
                      this.modelRows = [...this.html.matchAll(/data-(group-key|custom-id)="([^"]*)"/g)]
                        .map((m) => new Element({[m[1] === "group-key" ? "groupKey" : "customId"]:m[2]}));
                    }
                    return this.modelRows;
                }
                addEventListener(event, cb) { this.listeners.set(event, cb); }
                fire(event) { this.listeners.get(event)?.(); }
            }
            const acc = {id:"account",preset:"opencode",provider:"opencode",adapter:"cli",authenticated:true};
            const mount = new Element();
            const payloads = [];
            const server = { accounts:[acc], discovered: {} };
            const on = (el, event, cb) => el.addEventListener(event, cb);
            const createPicker = pickerFactory(...Object.values(h), server, () => acc, on);
            let spec = {account_id:acc.id,model:"provider/first#Deep-Review",reasoning_effort:""};
            const picker = createPicker(mount, {getTargetSpec:() => spec, onApply:(s) => payloads.push(s)});
            const select = mount.querySelector(".ob-effort-select");
            const list = mount.querySelector(".ob-model-list");
            const search = mount.querySelector(".ob-search");
            const choices = () => [...select.innerHTML.matchAll(/<option value="([^"]*)"/g)].map((m) => m[1]);
            picker.render();
            const pending = {choices:choices(),disabled:select.disabled};
            server.discovered[acc.id] = {grouped_models:[
                {key:"provider/first",default_id:"provider/first",efforts:["","Deep-Review"],variants:{}},
                {key:"provider/second",default_id:"provider/second",efforts:["","Deep-Review"],variants:{}},
            ]};
            picker.render();
            const current = {choices:choices(),value:select.value};
            list.querySelectorAll(".ob-model-row")[1].fire("click");
            spec = {account_id:acc.id,model:"provider/second",reasoning_effort:"removed"};
            picker.render();
            const stale = select.value;
            select.value = "Deep-Review";
            select.fire("change");
            select.value = "removed";
            select.fire("change");
            search.value = "made-up-model";
            search.fire("input");
            return {
              pending,current,stale,
              noInventedRow: !list.querySelectorAll(".ob-model-row").length,
              payloads: payloads.map(({model,reasoning_effort}) => ({model,reasoning_effort})),
            };
        })()""", data=str(APP_PATH))
        self.assertEqual(actual, {
            "pending": {"choices": [""], "disabled": True},
            "current": {"choices": ["", "Deep-Review"], "value": "Deep-Review"},
            "stale": "",
            "noInventedRow": True,
            "payloads": [
                {"model": "provider/second", "reasoning_effort": ""},
                {"model": "provider/second", "reasoning_effort": "Deep-Review"},
                {"model": "provider/second", "reasoning_effort": ""},
            ],
        })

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

    def test_format_usage_group_labels_collapse_claude_and_gpt(self) -> None:
        labels = self._eval(
            "data.map((v) => h.formatUsageGroupLabel(v))",
            data=[
                "Claude and GPT",
                "Claude and GPT models",
                "Claude & GPT",
                "claude and gpt models",
                "CLAUDE & GPT MODELS",
                "Claude and OpenAI",
                "Gemini Models",
                "Claude",
                "GPT",
                "OpenCode Relay",
                "opencode relay",
                "OPENCODE-RELAY",
                "",
                None,
            ],
        )
        self.assertEqual(
            labels,
            [
                "Claude",
                "Claude",
                "Claude",
                "Claude",
                "Claude",
                "Claude",
                "Gemini Models",
                "Claude",
                "GPT",
                "opencode-relay",
                "opencode-relay",
                "opencode-relay",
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
        self.assertIn('viewBox="0 0 28 28"', gemini)
        self.assertIn('class="provider-icon-svg provider-icon-gemini"', gemini)
        self.assertIn('shape-rendering="geometricPrecision"', gemini)
        self.assertIn('preserveAspectRatio="xMidYMid meet"', gemini)
        self.assertEqual(gemini.count("<radialGradient "), 4)
        self.assertNotIn("<linearGradient", gemini)
        self.assertNotIn("<clipPath", gemini)
        self.assertNotIn("<rect", gemini)
        self.assertIn('fill="#3186FF"', gemini)
        self.assertIn('stop-color="#FA4442"', gemini)
        self.assertIn('stop-color="#F9BD12"', gemini)
        self.assertIn('stop-color="#09BA61"', gemini)
        self.assertIn('cx="14" cy="0" r="13"', gemini)
        self.assertIn('cx="0" cy="14" r="13"', gemini)
        self.assertIn('cx="14" cy="28" r="13"', gemini)
        self.assertIn('cx="28" cy="14" r="18"', gemini)
        self.assertIn('fill="url(#gemini-gradient-', gemini)
        self.assertIn(
            'd="M14 28C14 26.0633 13.6267 24.2433 12.88 22.54C12.1567 20.8367 11.165 19.355'
            ' 9.905 18.095C8.645 16.835 7.16333 15.8433 5.46 15.12C3.75667 14.3733 1.93667 14'
            ' 0 14C1.93667 14 3.75667 13.6383 5.46 12.915C7.16333 12.1683 8.645 11.165 9.905'
            ' 9.905C11.165 8.645 12.1567 7.16333 12.88 5.46C13.6267 3.75667 14 1.93667 14 0C14'
            ' 1.93667 14.3617 3.75667 15.085 5.46C15.8317 7.16333 16.835 8.645 18.095 9.905C19.355'
            ' 11.165 20.8367 12.1683 22.54 12.915C24.2433 13.6383 26.0633 14 28 14C26.0633 14'
            ' 24.2433 14.3733 22.54 15.12C20.8367 15.8433 19.355 16.835 18.095 18.095C16.835'
            ' 19.355 15.8317 20.8367 15.085 22.54C14.3617 24.2433 14 26.0633 14 28Z"',
            gemini,
        )
        self.assertEqual(gemini.count("<path "), 5)

        self.assertIn('width="14"', opencode)
        self.assertIn('height="14"', opencode)
        self.assertIn('viewBox="0 0 32 40"', opencode)
        self.assertIn('class="provider-icon-svg provider-icon-opencode"', opencode)
        self.assertIn('shape-rendering="geometricPrecision"', opencode)
        self.assertIn('preserveAspectRatio="xMidYMid meet"', opencode)
        self.assertIn('fill="#EEEEEE"', opencode)
        self.assertIn('fill="#4B4B4B"', opencode)
        self.assertIn('d="M24 32H8V16H24V32Z"', opencode)
        self.assertIn('d="M24 8H8V32H24V8ZM32 40H0V0H32V40Z"', opencode)
        self.assertNotIn("<rect", opencode)
        self.assertNotIn("stroke=", opencode)
        self.assertEqual(opencode.count("<path "), 2)

        self.assertIn('stroke="currentColor"', gauge)
        self.assertIn('class="provider-icon-svg provider-icon-gauge"', gauge)
        self.assertIn("<path ", gauge)

        sized = self._eval("h.renderProviderIconSvg('opencode', 16)")
        self.assertIn('width="16"', sized)
        self.assertIn('height="16"', sized)

        fallback = self._eval("h.renderProviderIconSvg('claude', 13)")
        self.assertIn('width="13"', fallback)
        self.assertIn("<svg ", fallback)

    def test_gemini_and_opencode_icons_keep_clean_optical_geometry(self) -> None:
        gemini, opencode = self._eval(
            "[h.renderProviderIconSvg('gemini', 18), h.renderProviderIconSvg('opencode', 18)]"
        )

        star = re.search(r'<path d="([^"]+)" fill="url\(#', gemini)
        self.assertIsNotNone(star, gemini)
        self.assertIn("M14 28C14 26.0633", star.group(1))
        self.assertTrue(star.group(1).endswith("14 28Z"))
        self.assertEqual(star.group(1).count("C"), 16)
        self.assertNotIn("A", star.group(1))

        # Official OpenCode mark: 4:5 portrait frame with a recessed lower
        # block and an open upper slot, all on whole-unit coordinates.
        self.assertIn("M24 32H8V16H24V32Z", opencode)
        self.assertIn("M24 8H8V32H24V8ZM32 40H0V0H32V40Z", opencode)
        frame = re.search(r'<path d="([^"]+)" fill="#EEEEEE"', opencode)
        self.assertIsNotNone(frame, opencode)
        self.assertNotIn(".", frame.group(1), "OpenCode frame must use integer coordinates")

        self.assertIn('width="18"', gemini)
        self.assertIn('height="18"', gemini)
        self.assertIn('width="18"', opencode)
        self.assertIn('height="18"', opencode)

    def test_gemini_gradient_ids_stay_local_to_each_render(self) -> None:
        first, second, third = self._eval(
            """[
              h.renderProviderIconSvg('gemini', 14),
              h.renderProviderIconSvg('gemini', 12),
              h.renderProviderIconSvg('gemini', 18),
            ]"""
        )
        renders = (first, second, third)
        id_sets = [set(re.findall(r'id="([^"]+)"', svg)) for svg in renders]
        for ids in id_sets:
            self.assertEqual(len(ids), 4, "red, yellow, green and blue gradients are expected")
            self.assertTrue(all(value.startswith("gemini-gradient-") for value in ids))
        self.assertEqual(len(set().union(*id_sets)), 12, "gradient ids must never collide")

        for svg in renders:
            ids = set(re.findall(r'id="([^"]+)"', svg))
            refs = set(re.findall(r"url\(#([^)]+)\)", svg))
            self.assertEqual(len(refs), 4)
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
        self.assertIn('stroke-width="2.4"', single)
        self.assertIn('usage-ring-track', single)
        self.assertIn('usage-ring-arc level-ok', single)
        self.assertIn('stroke-linecap="round"', single)
        self.assertIn('shape-rendering="geometricPrecision"', single)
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
        self.assertIn('stroke-width="2.4"', empty)
        self.assertIn('width="14"', empty)
        self.assertIn('height="14"', empty)
        self.assertIn('transform="translate(11 11)"', empty)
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
                  {id: 'weekly', label: 'Semanal', remaining: 18, level: 'warn'},
                  {id: '5h', label: '5 horas', remaining: 74, level: 'ok'},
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
        self.assertIn('stroke-width="2.4"', gemini_two)
        self.assertNotIn('r="16"', gemini_two)
        self.assertNotIn('r="12.2"', gemini_two)
        self.assertIn('data-ring-id="5h"', gemini_two)
        self.assertIn('usage-ring-arc level-ok', gemini_two)
        self.assertNotIn('usage-ring-arc level-warn', gemini_two)
        self.assertIn('stroke-dashoffset="25.32"', gemini_two)
        self.assertEqual(gemini_two.count("usage-ring-track"), 1)
        self.assertEqual(gemini_two.count("usage-ring-arc"), 1)
        self.assertIn("provider-icon-gemini", gemini_two)

        # The five-hour window wins even when the weekly window has less
        # remaining; without one, the first ring is used.
        for key, ring_id in (
            ("gemini_provider_only", "5h"),
            ("gemini_icon_only", "a"),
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

        # Gemini and OpenCode single rings share r=15.5 and stroke-width=2.4;
        # Gemini keeps the 18px sparkle while the square OpenCode mark shrinks
        # to 14px so both carry the same optical weight inside the ring.
        for key in (
            "gemini_two",
            "gemini_provider_only",
            "gemini_icon_only",
            "gemini_tie",
        ):
            with self.subTest(key=key):
                html = outputs[key]
                self.assertIn('r="15.5"', html)
                self.assertIn('stroke-width="2.4"', html)
                self.assertIn('width="18"', html)
                self.assertIn('height="18"', html)
                self.assertIn('transform="translate(9 9)"', html)

        opencode_single = outputs["opencode_single"]
        self.assertIn('r="15.5"', opencode_single)
        self.assertIn('stroke-width="2.4"', opencode_single)
        self.assertIn('width="14"', opencode_single)
        self.assertIn('height="14"', opencode_single)
        self.assertIn('transform="translate(11 11)"', opencode_single)
        self.assertIn("provider-icon-opencode", opencode_single)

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
        self.assertIn('class="usage-popover-group-title">Gemini Models</div>', popover)
        self.assertIn('class="usage-popover-group-title">Claude</div>', popover)
        self.assertNotIn("Claude and GPT", popover)
        self.assertEqual(popover.count('class="usage-popover-row"'), 4)

    def test_usage_ring_icons_are_optically_sized_and_centered(self) -> None:
        gemini_single, gemini_multi, opencode_single, dual = self._eval(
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
                rings: [{remaining: 74, level: 'ok'}],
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

        cases = (
            (gemini_single, 18),
            (gemini_multi, 18),
            (opencode_single, 14),
            (dual, 16),
        )
        for html, expected in cases:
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

        self.assertIn('r="15.5"', opencode_single)
        self.assertIn('stroke-width="2.4"', opencode_single)
        self.assertIn("translate(11 11)", opencode_single)
        self.assertIn('width="18"', gemini_single)
        self.assertIn("translate(9 9)", gemini_single)

        button_rule = self._css_rule(".usage-ring-btn")
        svg_rule = self._css_rule(".usage-ring-svg")
        gear_svg_rule = self._css_rule(".settings-gear-btn svg")
        self.assertRegex(button_rule, r"width:\s*34px")
        self.assertRegex(button_rule, r"height:\s*34px")
        self.assertRegex(svg_rule, r"width:\s*34px")
        self.assertRegex(svg_rule, r"height:\s*34px")
        self.assertRegex(svg_rule, r"shape-rendering:\s*geometricPrecision")
        self.assertRegex(gear_svg_rule, r"shape-rendering:\s*geometricPrecision")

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
        self.assertIn(
            'class="usage-popover-account-title" title="Gemini · Cuenta 1">Gemini · Cuenta 1</span>',
            html,
        )
        self.assertIn('class="usage-popover-account-icon"', html)
        self.assertIn('width="18"', html)

        self.assertIn('class="usage-popover-group"', html)
        self.assertIn('class="usage-popover-group-title">Gemini Models</div>', html)
        self.assertIn('class="usage-popover-group-title">Claude</div>', html)
        self.assertNotIn("Claude and GPT", html)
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

    def test_usage_popover_opencode_relay_renders_metric_only_worker_tokens(self) -> None:
        account = {
            "id": "opencode:default",
            "provider": "opencode",
            "icon": "opencode",
            "label": "OpenCode · Principal",
            "authenticated": True,
            "status_label": "Conectado",
            "groups": [
                {
                    "name": "OpenCode Relay",
                    "windows": [
                        {
                            "label": "Tokens de workers",
                            "value_text": "12.4k tokens",
                            "metric_only": True,
                            "remaining": None,
                        }
                    ],
                }
            ],
            "live": {
                "active": True,
                "requests": 4,
                "input_tokens": 10000,
                "output_tokens": 2400,
                "thinking_tokens": 0,
            },
        }
        html = self._eval("h.renderUsagePopoverHtml(data)", data=account)

        self.assertIn(
            'class="usage-popover-account-title" title="OpenCode">OpenCode</span>',
            html,
        )
        self.assertNotIn("Principal", html)
        self.assertIn('class="usage-popover-group-title">opencode-relay</div>', html)
        self.assertIn(
            '<div class="usage-popover-metric-row"><span class="usage-popover-window">Tokens workers</span>'
            '<span class="usage-popover-metric-val">12.4k tokens</span></div>',
            html,
        )
        self.assertNotIn("usage-bar-track", html)
        self.assertNotIn("usage-popover-live", html)
        self.assertNotIn("En vivo:", html)
        self.assertNotIn("% restante", html)

        # A window without quota and with a text value is metric-only too.
        fallback = self._eval(
            "h.renderUsagePopoverHtml(data)",
            data={
                "provider": "opencode",
                "icon": "opencode",
                "label": "OpenCode",
                "groups": [
                    {
                        "name": "opencode relay",
                        "windows": [{"label": "Tokens", "value_text": "9.1k tokens"}],
                    }
                ],
            },
        )
        self.assertIn('class="usage-popover-group-title">opencode-relay</div>', fallback)
        self.assertIn(
            '<div class="usage-popover-metric-row"><span class="usage-popover-window">Tokens workers</span>'
            '<span class="usage-popover-metric-val">9.1k tokens</span></div>',
            fallback,
        )
        self.assertNotIn("usage-bar-track", fallback)
        self.assertNotIn("usage-popover-live", fallback)

    def test_usage_popover_collapses_every_claude_and_gpt_group_variant(self) -> None:
        variants = (
            "Claude and GPT",
            "Claude and GPT models",
            "Claude & GPT",
            "claude and gpt models",
        )
        groups = [
            {
                "name": name,
                "windows": [{"label": "Semanal", "remaining": 90, "level": "ok"}],
            }
            for name in variants
        ]
        groups.append(
            {
                "name": "Gemini Models",
                "windows": [{"label": "5 horas", "remaining": 80, "level": "ok"}],
            }
        )
        html = self._eval(
            "h.renderUsagePopoverHtml(data)",
            data={"provider": "antigravity", "label": "Gemini · Cuenta 1", "groups": groups},
        )

        self.assertEqual(html.count('class="usage-popover-group-title">Claude</div>'), 4)
        self.assertIn('class="usage-popover-group-title">Gemini Models</div>', html)
        for variant in variants:
            with self.subTest(variant=variant):
                self.assertNotIn(variant, html)

    def test_usage_popover_email_labels_fit_with_full_title_attribute(self) -> None:
        email_label = "Gemini · alice.long.address@gmail.com"
        account = {
            "id": "antigravity:default",
            "provider": "antigravity",
            "icon": "gemini",
            "label": email_label,
            "authenticated": True,
            "rings": [{"id": "5h", "label": "Semanal", "remaining": 74, "level": "ok"}],
            "groups": [],
        }

        html = self._eval("h.renderUsagePopoverHtml(data)", data=account)
        self.assertIn(
            f'class="usage-popover-account-title" title="{email_label}">{email_label}</span>',
            html,
        )
        self.assertIn('class="usage-popover-account-icon"', html)

        rings = self._eval("h.renderUsageRingsHtml(data)", data=[account])
        self.assertIn(
            f'aria-label="Uso de {email_label}: Semanal 74 % restante"',
            rings,
        )

        hostile_label = 'Gemini · <alice.long.address@gmail.com> & "x"'
        escaped = self._eval(
            "h.renderUsagePopoverHtml(data)",
            data={**account, "label": hostile_label},
        )
        escaped_label = "Gemini · &lt;alice.long.address@gmail.com&gt; &amp; &quot;x&quot;"
        self.assertIn(f'title="{escaped_label}"', escaped)
        self.assertIn(f'class="usage-popover-account-title" title="{escaped_label}">{escaped_label}</span>', escaped)
        self.assertNotIn(hostile_label, escaped)
        self.assertNotIn("<alice.long.address@gmail.com>", escaped)

    def test_format_usage_total_tokens_matches_backend_compaction(self) -> None:
        formatted = self._eval(
            "data.map((v) => h.formatUsageTotalTokens(v))",
            data=[0, -42, None, "", "nope", 999, 1000, 1500, 12400, 999949, 999950, 1000000, 1250000],
        )
        self.assertEqual(
            formatted,
            [
                "0 tokens",
                "0 tokens",
                "0 tokens",
                "0 tokens",
                "0 tokens",
                "999 tokens",
                "1k tokens",
                "1.5k tokens",
                "12.4k tokens",
                "999.9k tokens",
                "1M tokens",
                "1M tokens",
                "1.25M tokens",
            ],
        )

    def test_usage_popover_opencode_legacy_payload_renders_numeric_worker_tokens(self) -> None:
        legacy = {
            "id": "opencode:default",
            "provider": "opencode",
            "icon": "opencode",
            "label": "OpenCode · Principal",
            "authenticated": True,
            "status_label": "Conectada",
            "detail": "Sesión activa en OpenCode.",
            "groups": [
                {
                    "name": "OpenCode Relay",
                    "windows": [
                        {
                            "label": "Sesión",
                            "raw_window": "sesión-legacy-123",
                            "remaining": 74,
                            "resets_at": "5 d 3 h",
                            "level": "ok",
                        },
                        {
                            "label": "Peticiones",
                            "raw_window": "4/50 peticiones",
                            "remaining": 74,
                            "resets_at": "5 d 3 h",
                            "level": "ok",
                        },
                        {
                            "label": "Tokens",
                            "raw_window": "Entrada 10.000 · Salida 2.400 · Pensamiento 0 (12.400 tokens)",
                            "remaining": None,
                            "resets_at": "",
                            "level": "muted",
                        },
                    ],
                }
            ],
            "live": {
                "active": True,
                "requests": 4,
                "input_tokens": 10000,
                "output_tokens": 2400,
                "thinking_tokens": 0,
            },
        }
        html = self._eval("h.renderUsagePopoverHtml(data)", data=legacy)

        self.assertIn('class="usage-popover-account-title" title="OpenCode">OpenCode</span>', html)
        self.assertIn('class="usage-popover-group-title">opencode-relay</div>', html)
        self.assertEqual(html.count('class="usage-popover-group"'), 1)
        self.assertEqual(html.count('class="usage-popover-metric-row"'), 1)
        self.assertIn(
            '<div class="usage-popover-metric-row"><span class="usage-popover-window">Tokens workers</span>'
            '<span class="usage-popover-metric-val">12.4k tokens</span></div>',
            html,
        )
        for forbidden in (
            "Sesión",
            "Peticiones",
            "Conectada",
            "sesión-legacy-123",
            "usage-bar-track",
            "usage-popover-live",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, html)

        # A legacy payload without live telemetry still shows 0 tokens, never the
        # connection status or the old session/request rows.
        zero = self._eval(
            "h.renderUsagePopoverHtml(data)",
            data={
                "provider": "opencode",
                "icon": "opencode",
                "status_label": "Conectada",
                "groups": [
                    {
                        "name": "OpenCode Relay",
                        "windows": [
                            {"label": "Sesión", "raw_window": "abc", "remaining": 74, "level": "ok"},
                            {"label": "Peticiones", "raw_window": "4/50 peticiones", "remaining": 74, "level": "ok"},
                            {"label": "Tokens", "remaining": None, "level": "muted"},
                        ],
                    }
                ],
            },
        )
        self.assertIn(
            '<div class="usage-popover-metric-row"><span class="usage-popover-window">Tokens workers</span>'
            '<span class="usage-popover-metric-val">0 tokens</span></div>',
            zero,
        )
        for forbidden in ("Sesión", "Peticiones", "Conectada", "usage-bar-track", "usage-popover-live"):
            with self.subTest(forbidden=forbidden, case="zero"):
                self.assertNotIn(forbidden, zero)

        # Numeric total_tokens wins over live telemetry, and worker_tokens wins
        # over the input/output/thinking breakdown.
        numeric_total = self._eval(
            "h.renderUsagePopoverHtml(data)",
            data={
                "provider": "opencode",
                "icon": "opencode",
                "groups": [
                    {
                        "name": "opencode-relay",
                        "windows": [{"label": "Tokens workers", "total_tokens": 842, "remaining": None}],
                    }
                ],
                "live": {"input_tokens": 1, "output_tokens": 2, "thinking_tokens": 3},
            },
        )
        self.assertIn('<span class="usage-popover-metric-val">842 tokens</span>', numeric_total)

        worker_total = self._eval(
            "h.renderUsagePopoverHtml(data)",
            data={
                "provider": "opencode",
                "icon": "opencode",
                "groups": [{"name": "opencode-relay", "windows": []}],
                "live": {"worker_tokens": 777, "input_tokens": 1, "output_tokens": 2, "thinking_tokens": 3},
            },
        )
        self.assertIn('<span class="usage-popover-metric-val">777 tokens</span>', worker_total)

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
                "provider": "antigravity",
                "icon": "gemini",
                "label": "Gemini · Cuenta 2",
                "status_label": "Sin sesión",
                "detail": "Conecta una cuenta en Gemini",
                "groups": [],
            },
        )
        self.assertIn('class="usage-popover-empty">Conecta una cuenta en Gemini</div>', empty)
        self.assertIn("Gemini · Cuenta 2", empty)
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
            "formatUsageGroupLabel",
            "formatUsageResetLabel",
            "formatUsageTotalTokens",
            "renderProviderIconSvg",
            "renderUsageRingSvg",
            "renderUsageRingsHtml",
            "renderUsagePopoverHtml",
        ):
            with self.subTest(name=name):
                self.assertIn(f"function {name}", source)
                self.assertIn(f"    {name},", source)

        for token in (
            "#3186FF",
            "#FA4442",
            "#F9BD12",
            "#09BA61",
            "#EEEEEE",
            "#4B4B4B",
            'viewBox="0 0 28 28"',
            'viewBox="0 0 32 40"',
            'preserveAspectRatio="xMidYMid meet"',
            "radialGradient",
            'shape-rendering="geometricPrecision"',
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
            "usage-popover-metric-row",
            "usage-popover-metric-val",
        ):
            with self.subTest(token=token):
                self.assertIn(token, source)
        self.assertNotIn("linearGradient", source)
        self.assertNotIn("clipPath", source)
        self.assertNotIn("GEMINI_WEDGE_PATHS", source)
        self.assertNotIn("usage-popover-hint", source)
        self.assertNotIn("Clic para gestionar cuentas", source)

    def test_usage_popover_layout_guards_long_email_labels(self) -> None:
        styles = STYLES_PATH.read_text(encoding="utf-8")

        def rule(selector: str) -> str:
            match = re.search(rf"{re.escape(selector)}\s*\{{([^}}]*)\}}", styles)
            self.assertIsNotNone(match, f"missing CSS rule {selector}")
            return match.group(1)

        self.assertIn("min-width: 0", rule(".usage-popover-account"))
        self.assertIn("flex-shrink: 0", rule(".usage-popover-account-icon"))
        title = rule(".usage-popover-account-title")
        for declaration in (
            "min-width: 0",
            "overflow: hidden",
            "text-overflow: ellipsis",
            "white-space: nowrap",
        ):
            with self.subTest(declaration=declaration):
                self.assertIn(declaration, title)

    def test_usage_popover_metric_row_has_clean_two_column_styles(self) -> None:
        styles = STYLES_PATH.read_text(encoding="utf-8")

        def rule(selector: str) -> str:
            match = re.search(rf"{re.escape(selector)}\s*\{{([^}}]*)\}}", styles)
            self.assertIsNotNone(match, f"missing CSS rule {selector}")
            return match.group(1)

        row = rule(".usage-popover-metric-row")
        for declaration in (
            "display: flex",
            "align-items: center",
            "justify-content: space-between",
            "gap: 12px",
            "padding: 4px 0",
        ):
            with self.subTest(declaration=declaration):
                self.assertIn(declaration, row)

        val = rule(".usage-popover-metric-val")
        for declaration in (
            "font-size: 12.5px",
            "font-weight: 600",
            "font-variant-numeric: tabular-nums",
            "color: #f4f4f5",
            "white-space: nowrap",
        ):
            with self.subTest(declaration=declaration):
                self.assertIn(declaration, val)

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
            "formatUsageGroupLabel",
            "formatUsageResetLabel",
            "formatUsageTotalTokens",
            "renderProviderIconSvg",
            "renderUsageRingSvg",
            "renderUsageRingsHtml",
            "renderUsagePopoverHtml",
        ):
            with self.subTest(name=name):
                self.assertIn(name, keys)

    def test_live_usage_update_patches_arcs_from_live_radius(self) -> None:
        source = APP_PATH.read_text(encoding="utf-8")
        self.assertIn('handle("usage_update"', source)
        self.assertIn("function applyUsageSnapshot", source)
        self.assertIn("function renderUsageRings", source)
        self.assertIn("function patchUsageRingButton", source)
        self.assertIn("function usageArcDashOffset", source)
        self.assertIn('svgAttrNumber(freshArc, "r")', source)
        self.assertIn("copySvgAttributes(arc, freshArc", source)
        self.assertIn('arc.setAttribute("stroke-dashoffset"', source)
        self.assertNotIn("14.5", source, "arcs must use the rendered circle radius, not a stale constant")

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

    @unittest.skipUnless(NODE, "node is required for syntax checks")
    def test_app_javascript_syntax(self) -> None:
        proc = subprocess.run(
            [NODE, "--check", str(APP_PATH)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


class TopbarIconStaticTests(unittest.TestCase):
    def setUp(self) -> None:
        self.html = INDEX_PATH.read_text(encoding="utf-8")

    def test_settings_gear_is_symmetric_precision_svg(self) -> None:
        start = self.html.index('<button id="settingsBtn"')
        markup = self.html[start:self.html.index("</button>", start)]

        self.assertIn('class="settings-gear-btn"', markup)
        self.assertIn('width="20" height="20"', markup)
        self.assertIn('viewBox="0 0 24 24"', markup)
        self.assertIn('fill="none"', markup)
        self.assertIn('stroke="currentColor"', markup)
        self.assertIn('stroke-width="1.5"', markup)
        self.assertIn('stroke-linecap="round"', markup)
        self.assertIn('stroke-linejoin="round"', markup)
        self.assertIn('shape-rendering="geometricPrecision"', markup)
        self.assertIn('aria-hidden="true"', markup)
        self.assertIn("<path ", markup)
        self.assertIn("<circle ", markup)
        self.assertNotIn("<rect", markup, "the gear must not use an opaque badge")
        self.assertNotIn('fill="#', markup, "the gear must stay a transparent outline")

        circle = re.search(r'<circle cx="12" cy="12" r="([0-9.]+)"/>', markup)
        self.assertIsNotNone(circle, markup)
        self.assertGreater(float(circle.group(1)), 2.8)
        self.assertLess(float(circle.group(1)), 3.6)

        path = re.search(r'<path d="([^"]+)"/>', markup)
        self.assertIsNotNone(path, markup)
        gear = path.group(1)
        self.assertTrue(gear.startswith("M"))
        self.assertTrue(gear.endswith("Z"))
        # Six identical rounded teeth: each tooth contributes a tip arc, a
        # valley arc and two tangent-matched cubic flanks (rotated by 60°).
        self.assertEqual(gear.count("A"), 12)
        self.assertEqual(gear.count("C"), 12)
        self.assertEqual(len(re.findall(r"A8\.8 8\.8", gear)), 6)
        self.assertEqual(len(re.findall(r"A6\.9 6\.9", gear)), 6)
        self.assertNotIn("-", gear, "gear coordinates live in the positive 24x24 box")
        # Rounding is symmetric around the 12,12 center.
        for tip in ("9.722 3.5", "14.278 3.5", "3.5 14.278", "20.5 14.278"):
            self.assertIn(tip, gear)

    def test_inline_icon_svgs_have_no_opaque_background_rects(self) -> None:
        helpers = HELPERS_PATH.read_text(encoding="utf-8")
        self.assertNotIn("<rect", helpers)
        self.assertNotIn("<image", helpers)

        styles = STYLES_PATH.read_text(encoding="utf-8")
        self.assertRegex(styles, r"\.usage-ring-svg\s*\{[^}]*shape-rendering:\s*geometricPrecision")
        self.assertRegex(
            styles,
            r"\.settings-gear-btn svg\s*\{[^}]*shape-rendering:\s*geometricPrecision",
        )


if __name__ == "__main__":
    unittest.main()
