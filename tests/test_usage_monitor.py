"""Deterministic offline tests for real-time usage snapshots and the UsageMonitor."""

from __future__ import annotations

import threading
import time
import unittest
from datetime import datetime, timezone

from agent_team.events import EventBus
from agent_team.usage_monitor import (
    UsageMonitor,
    build_usage_snapshot,
    format_reset_countdown,
    level_for_remaining,
    localize_window,
)

_NOW = datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc).timestamp()


def _wait_for(predicate, timeout: float = 2.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _usage_events(bus: EventBus):
    return [event for event in bus.history() if event.type == "usage_update"]


def _gemini_account(
    remaining_weekly: str | None = "74%",
    remaining_five: str | None = "18%",
    *,
    account_label: str = "Principal",
) -> dict[str, object]:
    quota = []
    if remaining_weekly is not None:
        quota.append(
            {
                "group": "Gemini Models",
                "window": "Weekly Limit Remaining",
                "remaining": remaining_weekly,
                "resets_at": "2026-12-08T18:00:00Z",
            }
        )
    if remaining_five is not None:
        quota.append(
            {
                "group": "Gemini Models",
                "window": "Five Hour Limit Remaining",
                "remaining": remaining_five,
                "resets_at": "2026-12-03T17:16:00+00:00",
            }
        )
    quota.append(
        {
            "group": "Claude Models",
            "window": "Weekly Limit Remaining",
            "remaining": "10%",
            "resets_at": "2026-12-08T18:00:00Z",
        }
    )
    return {
        "id": "default:antigravity",
        "provider": "antigravity",
        "label": account_label,
        "installed": True,
        "authenticated": True,
        "status_label": "Conectada",
        "detail": "Sesión activa",
        "quota": quota,
    }


def _opencode_account(*, account_label: str = "Principal") -> dict[str, object]:
    return {
        "id": "default:opencode",
        "provider": "opencode",
        "label": account_label,
        "installed": True,
        "authenticated": True,
        "status_label": "Conectada",
        "detail": "Sesión activa",
    }


class UsageSnapshotTests(unittest.TestCase):
    def test_gemini_five_hour_ring_and_full_group_breakdown(self) -> None:
        snapshot = build_usage_snapshot(
            [_opencode_account(), _gemini_account()],
            relay_status={"installed": True, "active": True, "proxy_ok": True},
            live_telemetry={"opencode": {"requests": 2}},
            now=_NOW,
        )

        self.assertEqual(snapshot["ts"], _NOW)
        self.assertEqual([a["provider"] for a in snapshot["accounts"]], ["antigravity", "opencode"])

        gemini = snapshot["accounts"][0]
        self.assertEqual(gemini["id"], "default:antigravity")
        self.assertEqual(gemini["icon"], "gemini")
        self.assertEqual(gemini["label"], "Gemini · Cuenta 1")
        self.assertEqual(gemini["account_name"], "Cuenta 1")

        # Exactly one ring, always the five-hour Gemini Models window, never the
        # weekly window (74%) nor the lower Claude/GPT quota (10%).
        self.assertEqual(len(gemini["rings"]), 1)
        ring = gemini["rings"][0]
        self.assertEqual(ring["label"], "5 horas")
        self.assertEqual(ring["id"], "5h")
        self.assertEqual(ring["remaining"], 18)
        self.assertEqual(ring["level"], "warn")
        self.assertEqual(ring["resets_at"], "2 h 16 min")

        # The hover popover still receives every group and both windows.
        self.assertEqual([group["name"] for group in gemini["groups"]], ["Gemini", "Claude"])
        self.assertEqual(
            [window["label"] for window in gemini["groups"][0]["windows"]],
            ["5 horas", "Semanal"],
        )
        self.assertEqual(
            [window["raw_window"] for window in gemini["groups"][0]["windows"]],
            ["Five Hour Limit Remaining", "Weekly Limit Remaining"],
        )
        self.assertEqual(
            [window["remaining"] for window in gemini["groups"][0]["windows"]],
            [18, 74],
        )
        self.assertEqual(
            [window["resets_at"] for window in gemini["groups"][0]["windows"]],
            ["2 h 16 min", "5 d 3 h"],
        )
        self.assertEqual(
            [window["remaining"] for window in gemini["groups"][1]["windows"]],
            [10],
        )
        self.assertEqual(gemini["live"]["requests"], 0)
        self.assertFalse(gemini["live"]["active"])

    def test_gemini_ring_always_uses_five_hour_window_over_lower_weekly(self) -> None:
        snapshot = build_usage_snapshot(
            [_gemini_account(remaining_weekly="16%", remaining_five="66%")],
            now=_NOW,
        )
        gemini = snapshot["accounts"][0]

        # The ring follows the 5-hour window even though Weekly is lower (16%)
        # and the Claude/GPT group is lower still (10%).
        self.assertEqual(len(gemini["rings"]), 1)
        ring = gemini["rings"][0]
        self.assertEqual(ring["id"], "5h")
        self.assertEqual(ring["label"], "5 horas")
        self.assertEqual(ring["remaining"], 66)
        self.assertEqual(ring["level"], "ok")
        self.assertEqual(ring["resets_at"], "2 h 16 min")

        # The hover popover still receives both Gemini windows and the Claude/GPT group.
        self.assertEqual([group["name"] for group in gemini["groups"]], ["Gemini", "Claude"])
        self.assertEqual(
            [window["label"] for window in gemini["groups"][0]["windows"]],
            ["5 horas", "Semanal"],
        )
        self.assertEqual(
            [window["remaining"] for window in gemini["groups"][0]["windows"]],
            [66, 16],
        )
        self.assertEqual(
            [window["remaining"] for window in gemini["groups"][1]["windows"]],
            [10],
        )

    def test_gemini_single_ring_tie_break_and_group_fallback(self) -> None:
        tied = build_usage_snapshot(
            [_gemini_account(remaining_weekly="25%", remaining_five="25%")],
            now=_NOW,
        )
        tied_ring = tied["accounts"][0]["rings"]
        self.assertEqual(len(tied_ring), 1)
        self.assertEqual(tied_ring[0]["label"], "5 horas")
        self.assertEqual(tied_ring[0]["id"], "5h")
        self.assertEqual(tied_ring[0]["remaining"], 25)

        claude_only = build_usage_snapshot(
            [
                {
                    "id": "default:antigravity",
                    "provider": "antigravity",
                    "label": "Principal",
                    "installed": True,
                    "authenticated": True,
                    "quota": [
                        {
                            "group": "Claude and GPT models",
                            "window": "Weekly Limit Remaining",
                            "remaining": "40%",
                            "resets_at": "2026-12-08T18:00:00Z",
                        }
                    ],
                }
            ],
            now=_NOW,
        )
        fallback = claude_only["accounts"][0]
        self.assertEqual(len(fallback["rings"]), 1)
        self.assertEqual(fallback["rings"][0]["remaining"], 40)
        self.assertEqual([group["name"] for group in fallback["groups"]], ["Claude"])

    def test_group_name_normalizes_claude_and_gpt_variants(self) -> None:
        variants = (
            "Claude and GPT",
            "Claude and GPT models",
            "Claude & GPT",
            "Claude & GPT Models",
            "claude and gpt",
            "Claude Models",
        )
        for raw_group in variants:
            with self.subTest(raw_group=raw_group):
                snapshot = build_usage_snapshot(
                    [
                        {
                            "id": "default:antigravity",
                            "provider": "antigravity",
                            "label": "Principal",
                            "installed": True,
                            "authenticated": True,
                            "quota": [
                                {
                                    "group": raw_group,
                                    "window": "Weekly Limit Remaining",
                                    "remaining": "10%",
                                    "resets_at": "2026-12-08T18:00:00Z",
                                },
                                {
                                    "group": "Gemini Models",
                                    "window": "Five Hour Limit Remaining",
                                    "remaining": "18%",
                                    "resets_at": "2026-12-03T17:16:00+00:00",
                                },
                            ],
                        }
                    ],
                    now=_NOW,
                )
                account = snapshot["accounts"][0]

                self.assertEqual(
                    [group["name"] for group in account["groups"]],
                    ["Claude", "Gemini"],
                )
                claude_windows = account["groups"][0]["windows"]
                self.assertEqual([window["label"] for window in claude_windows], ["Semanal"])
                self.assertEqual([window["remaining"] for window in claude_windows], [10])
                self.assertEqual(
                    [window["resets_at"] for window in claude_windows],
                    ["5 d 3 h"],
                )

                # The Gemini outer ring stays bound to the Gemini 5-hour window.
                self.assertEqual(len(account["rings"]), 1)
                self.assertEqual(account["rings"][0]["id"], "5h")
                self.assertEqual(account["rings"][0]["remaining"], 18)
                self.assertEqual(account["rings"][0]["resets_at"], "2 h 16 min")

    def test_claude_and_gpt_variants_merge_into_one_group(self) -> None:
        snapshot = build_usage_snapshot(
            [
                {
                    "id": "default:antigravity",
                    "provider": "antigravity",
                    "label": "Principal",
                    "installed": True,
                    "authenticated": True,
                    "quota": [
                        {
                            "group": "Claude and GPT",
                            "window": "Weekly Limit Remaining",
                            "remaining": "10%",
                            "resets_at": "2026-12-08T18:00:00Z",
                        },
                        {
                            "group": "Claude and GPT models",
                            "window": "Five Hour Limit Remaining",
                            "remaining": "37%",
                            "resets_at": "2026-12-03T17:16:00+00:00",
                        },
                    ],
                }
            ],
            now=_NOW,
        )
        account = snapshot["accounts"][0]

        self.assertEqual([group["name"] for group in account["groups"]], ["Claude"])
        windows = account["groups"][0]["windows"]
        self.assertEqual([window["label"] for window in windows], ["5 horas", "Semanal"])
        self.assertEqual([window["remaining"] for window in windows], [37, 10])
        self.assertEqual(
            [window["resets_at"] for window in windows],
            ["2 h 16 min", "5 d 3 h"],
        )

    def test_localize_window_recognizes_agy_variants(self) -> None:
        cases = {
            "Five Hour Limit Remaining": "5 horas",
            "five-hour": "5 horas",
            "5 hour": "5 horas",
            "5h": "5 horas",
            "Weekly Limit Remaining": "Semanal",
            "weekly": "Semanal",
            "7 day": "Semanal",
            "semanal": "Semanal",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(localize_window(raw), expected)

    def test_format_reset_countdown_handles_iso_epoch_and_relative(self) -> None:
        self.assertEqual(format_reset_countdown("", now=_NOW), "")
        self.assertEqual(format_reset_countdown(None, now=_NOW), "")  # type: ignore[arg-type]
        self.assertEqual(
            format_reset_countdown("2026-12-08T18:00:00Z", now=_NOW),
            "5 d 3 h",
        )
        self.assertEqual(
            format_reset_countdown("2026-12-03T17:16:00+00:00", now=_NOW),
            "2 h 16 min",
        )
        self.assertEqual(
            format_reset_countdown("2026-12-04T15:00:00Z", now=_NOW),
            "1 d",
        )
        self.assertEqual(
            format_reset_countdown("2026-12-03T16:00:00Z", now=_NOW),
            "1 h",
        )
        self.assertEqual(
            format_reset_countdown("2026-12-03T15:05:30Z", now=_NOW),
            "5 min",
        )
        self.assertEqual(
            format_reset_countdown("1970-01-01T00:00:00Z", now=_NOW),
            "",
        )
        self.assertEqual(
            format_reset_countdown("2026-12-03T14:59:00Z", now=_NOW),
            "",
        )
        self.assertEqual(format_reset_countdown("2 h 16 min", now=_NOW), "2 h 16 min")

    def test_gemini_single_ring_fallback_and_level_thresholds(self) -> None:
        only_five = build_usage_snapshot(
            [_gemini_account(remaining_weekly=None, remaining_five="10%")],
            now=_NOW,
        )
        rings = only_five["accounts"][0]["rings"]
        self.assertEqual(len(rings), 1)
        self.assertEqual(rings[0]["label"], "5 horas")
        self.assertEqual(rings[0]["id"], "5h")
        self.assertEqual(rings[0]["remaining"], 10)
        self.assertEqual(rings[0]["level"], "critical")

        only_weekly = build_usage_snapshot(
            [_gemini_account(remaining_weekly="18%", remaining_five=None)],
            now=_NOW,
        )
        rings = only_weekly["accounts"][0]["rings"]
        self.assertEqual(len(rings), 1)
        self.assertEqual(rings[0]["label"], "Semanal")
        self.assertEqual(rings[0]["remaining"], 18)
        self.assertEqual(rings[0]["level"], "warn")

        no_quota = build_usage_snapshot(
            [
                {
                    "id": "default:antigravity",
                    "provider": "antigravity",
                    "label": "Principal",
                    "installed": True,
                    "authenticated": True,
                    "quota": [],
                }
            ]
        )
        status_ring = no_quota["accounts"][0]["rings"][0]
        self.assertEqual(status_ring["id"], "status")
        self.assertEqual(status_ring["label"], "Cuota")
        self.assertIsNone(status_ring["remaining"])
        self.assertEqual(status_ring["level"], "muted")

        self.assertEqual(level_for_remaining(74), "ok")
        self.assertEqual(level_for_remaining(18), "warn")
        self.assertEqual(level_for_remaining(10), "critical")
        self.assertEqual(level_for_remaining(None), "muted")

    def test_opencode_relay_quota_live_telemetry_and_health(self) -> None:
        relay = {
            "installed": True,
            "active": True,
            "proxy_ok": True,
            "capacity": 256,
            "free_blocks": 253,
            "requests": 27,
            "session_id": "ses_live_123",
            "resets_at": "2026-12-03T21:00",
        }
        live = {
            "opencode": {
                "active": True,
                "requests": 4,
                "input_tokens": 1200,
                "output_tokens": 340,
                "thinking_tokens": 60,
            }
        }
        snapshot = build_usage_snapshot([_opencode_account()], relay, live, now=_NOW)
        account = snapshot["accounts"][0]

        self.assertEqual(account["provider"], "opencode")
        self.assertEqual(account["icon"], "opencode")
        self.assertEqual(account["label"], "OpenCode")
        self.assertEqual(account["account_name"], "")

        # The single ring tracks available /64 blocks out of the 256-IP pool.
        self.assertEqual(len(account["rings"]), 1)
        ring = account["rings"][0]
        self.assertEqual(ring["id"], "relay_ips")
        self.assertEqual(ring["label"], "IPs disponibles")
        self.assertEqual(ring["remaining"], 99)
        self.assertEqual(ring["level"], "ok")
        self.assertEqual(ring["resets_at"], "253/256 IPs")

        self.assertTrue(account["live"]["active"])
        self.assertEqual(account["live"]["requests"], 4)
        self.assertEqual(account["live"]["input_tokens"], 1200)
        self.assertEqual(account["live"]["output_tokens"], 340)
        self.assertEqual(account["live"]["thinking_tokens"], 60)
        self.assertEqual(account["live"]["worker_tokens"], 1600)
        self.assertEqual(account["live"]["relay_session"], "ses_live_123")
        self.assertEqual(account["live"]["relay_used"], 27)
        self.assertEqual(account["live"]["relay_limit"], 256)
        self.assertEqual(account["live"]["relay_remaining"], 253)

        # Exactly one group with one metric-only row: total worker tokens.
        self.assertEqual([group["name"] for group in account["groups"]], ["opencode-relay"])
        windows = account["groups"][0]["windows"]
        self.assertEqual(len(windows), 1)
        window = windows[0]
        self.assertEqual(
            window,
            {
                "label": "Tokens workers",
                "raw_window": "worker_tokens",
                "remaining": None,
                "resets_at": "",
                "level": "ok",
                "metric_only": True,
                "value_text": "1.6k tokens",
                "total_tokens": 1600,
            },
        )
        labels = [item["label"] for item in windows]
        self.assertNotIn("Sesión", labels)
        self.assertNotIn("Peticiones", labels)

    def test_opencode_label_is_always_plain(self) -> None:
        for account_label in ("Principal", "principal", "default", "opencode", "Cuenta 1"):
            with self.subTest(account_label=account_label):
                snapshot = build_usage_snapshot(
                    [_opencode_account(account_label=account_label)],
                    {"installed": True, "active": True, "free_blocks": 256},
                    now=_NOW,
                )
                account = snapshot["accounts"][0]
                self.assertEqual(account["label"], "OpenCode")
                self.assertEqual(account["account_name"], "")

    def test_opencode_ring_uses_256_ip_pool_and_depletes_proportionally(self) -> None:
        cases = (
            (256, 100, "ok"),
            (253, 99, "ok"),
            (128, 50, "ok"),
            (32, 12, "critical"),
            (0, 0, "critical"),
        )
        for free_blocks, expected_percent, expected_level in cases:
            with self.subTest(free_blocks=free_blocks):
                snapshot = build_usage_snapshot(
                    [_opencode_account()],
                    {
                        "installed": True,
                        "active": True,
                        "capacity": 256,
                        "free_blocks": free_blocks,
                    },
                    now=_NOW,
                )
                ring = snapshot["accounts"][0]["rings"][0]
                self.assertEqual(ring["id"], "relay_ips")
                self.assertEqual(ring["label"], "IPs disponibles")
                self.assertEqual(ring["remaining"], expected_percent)
                self.assertEqual(ring["level"], expected_level)
                self.assertEqual(ring["resets_at"], f"{free_blocks}/256 IPs")

        # Missing capacity defaults to the maximum 256-IP pool.
        defaulted = build_usage_snapshot(
            [_opencode_account()],
            {"installed": True, "active": True, "free_blocks": 256},
            now=_NOW,
        )
        ring = defaulted["accounts"][0]["rings"][0]
        self.assertEqual(ring["remaining"], 100)
        self.assertEqual(ring["resets_at"], "256/256 IPs")

        # burnt_blocks is enough to reconstruct free_blocks.
        burnt = build_usage_snapshot(
            [_opencode_account()],
            {"installed": True, "active": True, "burnt_blocks": 3},
            now=_NOW,
        )
        ring = burnt["accounts"][0]["rings"][0]
        self.assertEqual(ring["remaining"], 99)
        self.assertEqual(ring["resets_at"], "253/256 IPs")

        inactive = build_usage_snapshot(
            [_opencode_account()],
            {
                "installed": True,
                "active": False,
                "capacity": 256,
                "free_blocks": 253,
            },
            now=_NOW,
        )
        inactive_ring = inactive["accounts"][0]["rings"][0]
        self.assertIsNone(inactive_ring["remaining"])
        self.assertEqual(inactive_ring["level"], "muted")

        unknown = build_usage_snapshot(
            [_opencode_account()],
            {"installed": True, "active": True},
            now=_NOW,
        )
        unknown_ring = unknown["accounts"][0]["rings"][0]
        self.assertIsNone(unknown_ring["remaining"])
        self.assertEqual(unknown_ring["level"], "muted")
        self.assertEqual(unknown_ring["resets_at"], "")

        exhausted = build_usage_snapshot(
            [_opencode_account()],
            {
                "installed": True,
                "active": True,
                "free_blocks": 0,
                "status": "429 FreeUsageLimit",
            },
        )
        exhausted_ring = exhausted["accounts"][0]["rings"][0]
        self.assertEqual(exhausted_ring["remaining"], 0)
        self.assertEqual(exhausted_ring["level"], "critical")
        self.assertEqual(exhausted["accounts"][0]["status_label"], "Límite alcanzado")

    def test_opencode_worker_token_value_formatting(self) -> None:
        cases = (
            (0, "0 tokens"),
            (842, "842 tokens"),
            (12_400, "12.4k tokens"),
            (1_250_000, "1.25M tokens"),
        )
        for total, expected in cases:
            with self.subTest(total=total):
                snapshot = build_usage_snapshot(
                    [_opencode_account()],
                    {"installed": True, "active": True, "free_blocks": 256},
                    {"opencode": {"worker_tokens": total}},
                    now=_NOW,
                )
                window = snapshot["accounts"][0]["groups"][0]["windows"][0]
                self.assertEqual(window["total_tokens"], total)
                self.assertEqual(window["value_text"], expected)
                self.assertTrue(window["metric_only"])


class UsageMonitorTests(unittest.TestCase):
    def test_event_driven_emission_and_debounced_refresh(self) -> None:
        bus = EventBus()
        probe_lock = threading.Lock()
        probe_calls = {"accounts": 0, "relay": 0}
        accounts = [_gemini_account(), _opencode_account()]

        def accounts_probe(refresh: bool = False):
            self.assertTrue(refresh)
            with probe_lock:
                probe_calls["accounts"] += 1
            return list(accounts)

        def relay_probe(refresh: bool = False):
            self.assertTrue(refresh)
            with probe_lock:
                probe_calls["relay"] += 1
            return {"installed": True, "active": True, "proxy_ok": True}

        monitor = UsageMonitor(
            bus,
            accounts_probe,
            relay_probe=relay_probe,
            poll_interval_s=60.0,
            debounce_s=0.25,
        )
        try:
            monitor.get_snapshot(refresh=True)
            monitor.start()
            self.assertTrue(
                _wait_for(
                    lambda: probe_calls["accounts"] >= 2 and probe_calls["relay"] >= 2,
                )
            )
            with probe_lock:
                baseline_probes = dict(probe_calls)
            baseline_events = len(_usage_events(bus))

            bus.emit(
                "agent_status",
                {
                    "agent_id": "worker-1",
                    "provider": "antigravity",
                    "status": "working",
                    "usage": {
                        "input_tokens": 120,
                        "output_tokens": 40,
                        "thinking_tokens": 12,
                    },
                },
            )

            self.assertTrue(
                _wait_for(lambda: len(_usage_events(bus)) > baseline_events, timeout=1.0)
            )
            with probe_lock:
                self.assertEqual(probe_calls["accounts"], baseline_probes["accounts"])

            self.assertTrue(
                _wait_for(
                    lambda: probe_calls["accounts"] > baseline_probes["accounts"],
                    timeout=1.5,
                )
            )
            snapshot = monitor.get_snapshot()
            gemini = next(a for a in snapshot["accounts"] if a["provider"] == "antigravity")
            self.assertTrue(gemini["live"]["active"])
            self.assertEqual(gemini["live"]["input_tokens"], 120)
            self.assertEqual(gemini["live"]["output_tokens"], 40)
            self.assertEqual(gemini["live"]["thinking_tokens"], 12)
        finally:
            monitor.stop()

    def test_live_worker_tokens_accumulate_without_double_counting(self) -> None:
        bus = EventBus()
        accounts = [_gemini_account(), _opencode_account()]
        monitor = UsageMonitor(
            bus,
            lambda refresh=False: accounts,
            relay_probe=lambda refresh=False: {
                "installed": True,
                "active": True,
                "capacity": 256,
                "free_blocks": 253,
            },
            debounce_s=60.0,
        )

        def usage_event(event_type, payload):
            monitor._handle_event({"type": event_type, "payload": payload})

        def opencode_live():
            snapshot = monitor.get_snapshot()
            account = next(a for a in snapshot["accounts"] if a["provider"] == "opencode")
            return account["live"]

        def gemini_live():
            snapshot = monitor.get_snapshot()
            account = next(a for a in snapshot["accounts"] if a["provider"] == "antigravity")
            return account["live"]

        try:
            monitor.get_snapshot(refresh=True)
            monitor._handle_event(
                {
                    "type": "agent_registered",
                    "payload": {
                        "agent_id": "task:t1",
                        "preset": "opencode",
                        "adapter": "cli",
                    },
                }
            )

            # Partial stream, then the same cumulative snapshot arrives again as
            # agent_status and again as the final team_note: count it exactly once.
            stream_usage = {
                "input_tokens": 100,
                "output_tokens": 20,
                "thinking_tokens": 5,
            }
            usage_event(
                "agent_stream",
                {
                    "agent_id": "task:t1",
                    "event": {"type": "usage", "usage": stream_usage},
                },
            )
            usage_event(
                "agent_status",
                {
                    "agent_id": "task:t1",
                    "status": "working",
                    "usage": stream_usage,
                },
            )
            usage_event(
                "team_note",
                {
                    "sender_id": "task:t1",
                    "content": "done",
                    "usage": stream_usage,
                },
            )
            usage_event(
                "team_note",
                {
                    "sender_id": "task:t1",
                    "content": "duplicate final snapshot",
                    "usage": stream_usage,
                },
            )

            live = opencode_live()
            self.assertTrue(live["active"])
            self.assertEqual(live["input_tokens"], 100)
            self.assertEqual(live["output_tokens"], 20)
            self.assertEqual(live["thinking_tokens"], 5)
            self.assertEqual(live["worker_tokens"], 125)

            # A second OpenCode worker adds its own tokens.
            usage_event(
                "team_note",
                {
                    "sender_id": "task:t2",
                    "content": "done",
                    "usage": {"input_tokens": 50, "output_tokens": 10},
                },
            )
            live = opencode_live()
            self.assertEqual(live["worker_tokens"], 185)
            self.assertEqual(live["input_tokens"], 150)
            self.assertEqual(live["output_tokens"], 30)

            # total_tokens wins only when it is larger than the component sum.
            usage_event(
                "team_note",
                {
                    "sender_id": "task:t3",
                    "content": "done",
                    "usage": {
                        "input_tokens": 1,
                        "output_tokens": 2,
                        "total_tokens": 100,
                    },
                },
            )
            self.assertEqual(opencode_live()["worker_tokens"], 285)

            # A reused role/agent id starting from a smaller snapshot must add the
            # new work instead of regressing the accumulated total.
            usage_event(
                "team_note",
                {
                    "sender_id": "task:t1",
                    "content": "new invocation",
                    "usage": {"input_tokens": 10, "output_tokens": 2},
                },
            )
            self.assertEqual(opencode_live()["worker_tokens"], 297)

            # Gemini leads/reviewers/escalators are attributed strictly to
            # antigravity, never to OpenCode.
            before_opencode = opencode_live()["worker_tokens"]
            for agent_id, role in (
                ("lead", "lead"),
                ("reviewer", "reviewer"),
                ("escalator", "escalator"),
            ):
                usage_event(
                    "agent_status",
                    {
                        "agent_id": agent_id,
                        "role": role,
                        "status": "working",
                        "usage": {
                            "input_tokens": 900,
                            "output_tokens": 100,
                            "thinking_tokens": 50,
                        },
                    },
                )
            self.assertEqual(opencode_live()["worker_tokens"], before_opencode)
            gemini = gemini_live()
            self.assertEqual(gemini["worker_tokens"], 3 * 1050)
            self.assertEqual(gemini["input_tokens"], 3 * 900)

            # A task explicitly registered as Antigravity must also stay out of
            # the OpenCode bucket even though its id looks like a worker.
            monitor._handle_event(
                {
                    "type": "agent_registered",
                    "payload": {
                        "agent_id": "task:gemini-1",
                        "preset": "antigravity",
                        "adapter": "cli",
                    },
                }
            )
            usage_event(
                "team_note",
                {
                    "sender_id": "task:gemini-1",
                    "content": "gemini worker done",
                    "usage": {"input_tokens": 7, "output_tokens": 3},
                },
            )
            self.assertEqual(opencode_live()["worker_tokens"], before_opencode)
            self.assertEqual(gemini_live()["worker_tokens"], 3 * 1050 + 10)

            group = next(
                account
                for account in monitor.get_snapshot()["accounts"]
                if account["provider"] == "opencode"
            )["groups"][0]
            self.assertEqual(group["name"], "opencode-relay")
            self.assertEqual(group["windows"][0]["total_tokens"], before_opencode)
            self.assertEqual(group["windows"][0]["value_text"], "297 tokens")
        finally:
            monitor.stop()

    def test_deduplicates_unchanged_snapshots_and_ignores_ts(self) -> None:
        bus = EventBus()
        holder = {"accounts": [_gemini_account()]}

        def accounts_probe(refresh: bool = False):
            self.assertTrue(refresh)
            return holder["accounts"]

        monitor = UsageMonitor(bus, accounts_probe, debounce_s=0.0)
        monitor.get_snapshot(refresh=True)
        self.assertEqual(len(_usage_events(bus)), 1)

        monitor.get_snapshot(refresh=True)
        self.assertEqual(len(_usage_events(bus)), 1)

        holder["accounts"][0]["quota"][1]["remaining"] = "9%"
        snapshot = monitor.get_snapshot(refresh=True)
        self.assertEqual(len(_usage_events(bus)), 2)
        self.assertEqual(snapshot["accounts"][0]["rings"][0]["remaining"], 9)

    def test_no_clients_means_no_probe_churn(self) -> None:
        bus = EventBus()
        calls = {"count": 0}

        def accounts_probe(refresh: bool = False):
            self.assertTrue(refresh)
            calls["count"] += 1
            return [_gemini_account()]

        monitor = UsageMonitor(
            bus,
            accounts_probe,
            poll_interval_s=0.02,
            debounce_s=0.0,
            has_clients_fn=lambda: False,
        )
        monitor.start()
        try:
            time.sleep(0.08)
            self.assertEqual(calls["count"], 0)
        finally:
            monitor.stop()

    def test_start_stop_is_clean_and_polling_respects_clients(self) -> None:
        bus = EventBus()
        clients = {"present": True}
        probe_calls = {"count": 0}
        lock = threading.Lock()
        accounts = [_gemini_account()]

        def accounts_probe(refresh: bool = False):
            self.assertTrue(refresh)
            with lock:
                probe_calls["count"] += 1
            return accounts

        monitor = UsageMonitor(
            bus,
            accounts_probe,
            poll_interval_s=0.03,
            debounce_s=0.0,
            has_clients_fn=lambda: clients["present"],
        )
        monitor.start()
        try:
            self.assertTrue(_wait_for(lambda: probe_calls["count"] >= 1))
            with lock:
                baseline = probe_calls["count"]

            clients["present"] = False
            time.sleep(0.02)
            with lock:
                after_idle = probe_calls["count"]
            time.sleep(0.08)
            with lock:
                self.assertEqual(probe_calls["count"], after_idle)

            clients["present"] = True
            self.assertTrue(_wait_for(lambda: probe_calls["count"] > after_idle))
        finally:
            monitor.stop()

        self.assertIsNone(monitor._listener_thread)
        self.assertIsNone(monitor._poll_thread)
        monitor.stop()
        self.assertTrue(bus._subscribers == [])


if __name__ == "__main__":
    unittest.main()
