"""Deterministic offline tests for surfacing the signed-in `agy` account email."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_team.accounts import AccountStore
from agent_team.agy_auth import get_agy_status, read_agy_account_email
from agent_team.usage_monitor import build_usage_snapshot


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _oauth_token_path(home: Path) -> Path:
    return home / ".gemini" / "antigravity-acp" / "antigravity-oauth-token"


def _project_cache_path(home: Path) -> Path:
    return (
        home
        / ".gemini"
        / "antigravity-cli"
        / "cache"
        / "default_cloud_project_ids.json"
    )


def _gemini_account(email: str | None = None) -> dict[str, object]:
    account: dict[str, object] = {
        "id": "default:antigravity",
        "provider": "antigravity",
        "label": "Principal",
        "installed": True,
        "authenticated": True,
        "status_label": "Conectada",
        "detail": "Sesión activa",
        "quota": [],
    }
    if email is not None:
        account["email"] = email
    return account


class ReadAgyAccountEmailTests(unittest.TestCase):
    def test_reads_id_token_email_without_exposing_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            _write_json(
                _oauth_token_path(home),
                {
                    "id_token_email": "  alice@example.com  ",
                    "token": "super-secret-token",
                    "access_token": "access-secret",
                    "refresh_token": "refresh-secret",
                },
            )

            email = read_agy_account_email(home)

            self.assertEqual(email, "alice@example.com")
            self.assertNotIn("secret", email)

    def test_falls_back_to_project_cache_when_oauth_missing_or_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            _write_json(
                _project_cache_path(home),
                {
                    "bob@example.com": "project-123",
                    "another-project": "project-456",
                },
            )

            self.assertEqual(read_agy_account_email(home), "bob@example.com")

            _oauth_token_path(home).parent.mkdir(parents=True, exist_ok=True)
            _oauth_token_path(home).write_text("{not valid json", encoding="utf-8")

            self.assertEqual(read_agy_account_email(home), "bob@example.com")

    def test_returns_empty_when_sources_are_missing_or_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.assertEqual(read_agy_account_email(home), "")

            _write_json(_oauth_token_path(home), {"id_token_email": "not-an-email"})
            _write_json(_project_cache_path(home), ["not", "a", "dict"])
            self.assertEqual(read_agy_account_email(home), "")

            _oauth_token_path(home).write_text("[]", encoding="utf-8")
            _project_cache_path(home).write_text("broken", encoding="utf-8")
            self.assertEqual(read_agy_account_email(home), "")


class UsageEmailLabelTests(unittest.TestCase):
    def test_gemini_label_uses_authenticated_email(self) -> None:
        snapshot = build_usage_snapshot(
            [_gemini_account("alice@example.com")],
            now=0.0,
        )

        gemini = snapshot["accounts"][0]
        self.assertEqual(gemini["email"], "alice@example.com")
        self.assertEqual(gemini["account_name"], "alice@example.com")
        self.assertEqual(gemini["label"], "Gemini · alice@example.com")

    def test_gemini_label_falls_back_to_cuenta_1_without_email(self) -> None:
        for email in (None, "", "   "):
            with self.subTest(email=email):
                snapshot = build_usage_snapshot([_gemini_account(email)], now=0.0)

                gemini = snapshot["accounts"][0]
                self.assertEqual(gemini["email"], "")
                self.assertEqual(gemini["account_name"], "Cuenta 1")
                self.assertEqual(gemini["label"], "Gemini · Cuenta 1")


class AgyEmailPropagationTests(unittest.TestCase):
    def test_get_agy_status_populates_email_for_authenticated_account(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            _write_json(
                _oauth_token_path(home),
                {"id_token_email": "carol@example.com", "token": "secret-token"},
            )

            def _runner(argv: list[str], _timeout: float) -> tuple[int, str, str]:
                if argv[1] == "usage":
                    return (
                        0,
                        "Gemini Models\tWeekly Limit Remaining\t90%\t2026-12-08T18:00:00Z\n",
                        "",
                    )
                return 0, "", ""

            with patch.dict(os.environ, {"HOME": str(home)}):
                status = get_agy_status(
                    binary_path="/usr/bin/agy",
                    runner=_runner,
                    terminal_detector=lambda: None,
                )

            self.assertTrue(status["authenticated"])
            self.assertEqual(status["email"], "carol@example.com")
            self.assertNotIn("secret-token", status["email"])

    def test_account_probe_propagates_email(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AccountStore(
                accounts_file=Path(tmp) / "accounts.json",
                profiles_dir=Path(tmp) / "profiles",
                which_fn=lambda name: "/usr/bin/agy" if name == "agy" else None,
                agy_status_fn=lambda: {
                    "installed": True,
                    "authenticated": True,
                    "auth_mode": "oauth",
                    "quota": [],
                    "models_count": 3,
                    "detail": "Sesión activa",
                    "email": "  dave@example.com  ",
                },
                terminal_detector=lambda: None,
            )

            view = store.list_accounts_with_status()
            gemini = next(a for a in view["accounts"] if a["provider"] == "antigravity")

            self.assertEqual(gemini["email"], "dave@example.com")
            self.assertEqual(gemini["label"], "Principal")
            self.assertEqual(gemini["status_label"], "Conectada")
            self.assertEqual(gemini["quota"], [])


if __name__ == "__main__":
    unittest.main()
