"""Tests for secure, site-agnostic Playwright storage-state management."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from automation.browser_session import (
    BrowserSessionError,
    BrowserSessionExpiredError,
    BrowserSessionInvalidError,
    BrowserSessionMissingError,
    inspect_session_state,
    load_session_state,
    save_session_state_atomic,
)


def _state(*, cookie_name: str = "local_auth", expires: int = -1) -> dict:
    return {
        "cookies": [
            {
                "name": cookie_name,
                "value": "super-secret-cookie-value",
                "domain": "127.0.0.1",
                "path": "/",
                "expires": expires,
                "httpOnly": False,
                "secure": False,
                "sameSite": "Lax",
            }
        ],
        "origins": [],
    }


class _FakeContext:
    def __init__(self, state: dict) -> None:
        self.state = state

    def storage_state(self, path: str) -> None:
        Path(path).write_text(json.dumps(self.state), encoding="utf-8")


class _FailingContext:
    def storage_state(self, path: str) -> None:
        raise RuntimeError("simulated storage failure")


def test_missing_session_raises_actionable_error(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    with pytest.raises(BrowserSessionMissingError, match="login/session setup"):
        load_session_state(session_path)


def test_invalid_json_raises_actionable_error(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    session_path.write_text("{not json", encoding="utf-8")
    with pytest.raises(BrowserSessionInvalidError, match="not valid JSON"):
        load_session_state(session_path)


def test_missing_required_cookie_rejected(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    session_path.write_text(json.dumps(_state(cookie_name="other")), encoding="utf-8")
    with pytest.raises(BrowserSessionInvalidError, match="missing required"):
        load_session_state(session_path, required_cookie_names=("local_auth",))


def test_expired_cookie_rejected(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    session_path.write_text(json.dumps(_state(expires=1)), encoding="utf-8")
    with pytest.raises(BrowserSessionExpiredError, match="expired"):
        load_session_state(session_path, required_cookie_names=("local_auth",))


def test_session_cookie_without_expiry_is_valid(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    session_path.write_text(json.dumps(_state(expires=-1)), encoding="utf-8")
    state = load_session_state(session_path, required_cookie_names=("local_auth",))
    assert len(state["cookies"]) == 1


def test_atomic_save_validates_and_replaces_target(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    session_path.write_text('{"old": true}', encoding="utf-8")

    saved = save_session_state_atomic(
        _FakeContext(_state()),
        session_path,
        required_cookie_names=("local_auth",),
    )

    assert saved == session_path
    payload = json.loads(session_path.read_text(encoding="utf-8"))
    assert payload["cookies"][0]["name"] == "local_auth"
    assert list(tmp_path.glob("session.json.*.tmp")) == []


def test_failed_save_preserves_existing_session_and_cleans_temp(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    session_path.write_text('{"old": true}', encoding="utf-8")

    with pytest.raises(BrowserSessionError, match="Failed to save"):
        save_session_state_atomic(_FailingContext(), session_path)

    assert session_path.read_text(encoding="utf-8") == '{"old": true}'
    assert list(tmp_path.glob("session.json.*.tmp")) == []


def test_inspection_reports_metadata_without_cookie_values(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    session_path.write_text(json.dumps(_state()), encoding="utf-8")

    status = inspect_session_state(
        session_path,
        required_cookie_names=("local_auth",),
        now=datetime(2026, 12, 5, tzinfo=timezone.utc),
    )

    assert status.exists is True
    assert status.valid is True
    assert status.cookie_count == 1
    assert status.required_cookies_present is True
    assert status.expired is False
    dumped = status.model_dump_json()
    assert "super-secret-cookie-value" not in dumped
    assert "local_auth" in dumped


def test_inspection_reports_missing_file() -> None:
    status = inspect_session_state("does-not-exist.json")
    assert status.exists is False
    assert status.valid is False
    assert status.error == "Browser session file not found."


def test_inspection_reports_expired_without_raising(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    session_path.write_text(json.dumps(_state(expires=1)), encoding="utf-8")

    status = inspect_session_state(
        session_path,
        required_cookie_names=("local_auth",),
        now=datetime(2026, 12, 5, tzinfo=timezone.utc),
    )

    assert status.exists is True
    assert status.valid is False
    assert status.expired is True
    assert "expired" in (status.error or "").lower()
