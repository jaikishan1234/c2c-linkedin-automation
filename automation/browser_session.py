"""Secure management of Playwright browser storage-state files.

This module is intentionally site-agnostic: it does not log in to any service,
does not implement scraping, and does not know site-specific cookie names. It
only stores, loads, validates, and reports on a Playwright ``storage_state``
file that an operator established through a separate, authorized workflow.

Authentication material is never included in status objects, logs, or errors.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

from automation.collector import CollectorError

_DEFAULT_REQUIRED_COOKIES: tuple[str, ...] = ()


class BrowserSessionError(CollectorError):
    """Base class for browser-session storage and validation failures."""


class BrowserSessionMissingError(BrowserSessionError):
    """Raised when a configured session file does not exist."""


class BrowserSessionInvalidError(BrowserSessionError):
    """Raised when a session file is malformed or lacks required cookies."""


class BrowserSessionExpiredError(BrowserSessionError):
    """Raised when every required authentication cookie has expired."""


class StorageStateWriter(Protocol):
    """Protocol for objects that can write Playwright storage state."""

    def storage_state(self, path: str | os.PathLike[str]) -> None:
        """Write browser storage state to ``path``."""


class BrowserSessionStatus(BaseModel):
    """Non-sensitive summary of a browser session file.

    Cookie names may be reported, but cookie values, local-storage values, and
    raw file contents are never included.
    """

    path: str
    exists: bool = False
    valid: bool = False
    cookie_count: int = 0
    origin_count: int = 0
    required_cookies: list[str] = Field(default_factory=list)
    required_cookies_present: bool = False
    expires_at: datetime | None = None
    expired: bool = False
    modified_at: datetime | None = None
    error: str | None = None


def _resolve_path(path: Path | str) -> Path:
    return Path(path).expanduser()


def _read_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise BrowserSessionMissingError(
            f"Browser session file not found: {path}. Run the authorized local "
            "login/session setup before collecting from a protected source."
        )

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise BrowserSessionInvalidError(
            f"Browser session file could not be read: {path}. "
            "Re-run the authorized local login/session setup."
        ) from exc
    except json.JSONDecodeError as exc:
        raise BrowserSessionInvalidError(
            f"Browser session file is not valid JSON: {path}. "
            "Re-run the authorized local login/session setup."
        ) from exc

    if not isinstance(payload, dict):
        raise BrowserSessionInvalidError(
            f"Browser session file must contain a JSON object: {path}."
        )

    cookies = payload.get("cookies")
    origins = payload.get("origins")
    if not isinstance(cookies, list) or not isinstance(origins, list):
        raise BrowserSessionInvalidError(
            f"Browser session file is missing the Playwright 'cookies' or 'origins' "
            f"lists: {path}. Re-run the authorized local login/session setup."
        )

    return payload


def _cookie_expiry(cookie: dict[str, Any]) -> datetime | None:
    raw = cookie.get("expires")
    if not isinstance(raw, (int, float)) or raw <= 0:
        return None
    try:
        return datetime.fromtimestamp(float(raw), tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _matching_cookies(
    state: dict[str, Any],
    required_cookie_names: Sequence[str],
) -> list[dict[str, Any]]:
    wanted = {name.strip() for name in required_cookie_names if name and name.strip()}
    if not wanted:
        return []
    return [
        cookie
        for cookie in state.get("cookies", [])
        if isinstance(cookie, dict) and cookie.get("name") in wanted
    ]


def _expiry_summary(
    cookies: Sequence[dict[str, Any]],
    *,
    now: datetime,
) -> tuple[datetime | None, bool]:
    """Return (earliest expiry, expired) for the supplied authentication cookies."""
    if not cookies:
        return None, False

    expiries: list[datetime] = []
    has_non_expiring_cookie = False
    for cookie in cookies:
        expiry = _cookie_expiry(cookie)
        if expiry is None:
            has_non_expiring_cookie = True
        else:
            expiries.append(expiry)

    earliest = min(expiries) if expiries else None
    # A session cookie (expires <= 0) can only be judged by the site itself, so
    # it is not treated as expired here.
    expired = bool(
        not has_non_expiring_cookie
        and expiries
        and all(expiry <= now for expiry in expiries)
    )
    return earliest, expired


def validate_session_state(
    state: dict[str, Any],
    *,
    required_cookie_names: Sequence[str] = _DEFAULT_REQUIRED_COOKIES,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate a loaded storage-state object and return it unchanged.

    Raises a subclass of :class:`BrowserSessionError` with an actionable message
    when the file is unusable. Cookie values are never included in exceptions.
    """
    if not isinstance(state, dict):
        raise BrowserSessionInvalidError("Browser session state must be a JSON object.")
    cookies = state.get("cookies")
    origins = state.get("origins")
    if not isinstance(cookies, list) or not isinstance(origins, list):
        raise BrowserSessionInvalidError(
            "Browser session state is missing the Playwright 'cookies' or 'origins' lists."
        )

    wanted = [name.strip() for name in required_cookie_names if name and name.strip()]
    if wanted:
        matching = _matching_cookies(state, wanted)
        present_names = {
            cookie.get("name")
            for cookie in matching
            if isinstance(cookie.get("name"), str)
        }
        missing = [name for name in wanted if name not in present_names]
        if missing:
            raise BrowserSessionInvalidError(
                "Browser session is missing required authentication cookie(s): "
                f"{', '.join(missing)}. Re-run the authorized local login/session setup."
            )

        reference = now or datetime.now(timezone.utc)
        _earliest, expired = _expiry_summary(matching, now=reference)
        if expired:
            raise BrowserSessionExpiredError(
                "The browser session's required authentication cookie(s) have expired. "
                "Re-run the authorized local login/session setup."
            )

    return state


def load_session_state(
    path: Path | str,
    *,
    required_cookie_names: Sequence[str] = _DEFAULT_REQUIRED_COOKIES,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read and validate a Playwright storage-state file.

    The returned object can be passed directly to
    ``browser.new_context(storage_state=...)``.
    """
    resolved = _resolve_path(path)
    state = _read_state(resolved)
    return validate_session_state(
        state,
        required_cookie_names=required_cookie_names,
        now=now,
    )


def inspect_session_state(
    path: Path | str,
    *,
    required_cookie_names: Sequence[str] = _DEFAULT_REQUIRED_COOKIES,
    now: datetime | None = None,
) -> BrowserSessionStatus:
    """Return a non-sensitive status summary without raising on invalid files."""
    resolved = _resolve_path(path)
    status = BrowserSessionStatus(
        path=str(resolved),
        required_cookies=[
            name.strip() for name in required_cookie_names if name and name.strip()
        ],
    )

    if not resolved.is_file():
        status.error = "Browser session file not found."
        return status

    status.exists = True
    try:
        status.modified_at = datetime.fromtimestamp(
            resolved.stat().st_mtime, tz=timezone.utc
        )
    except OSError:
        status.modified_at = None

    try:
        state = _read_state(resolved)
        cookies = state.get("cookies", [])
        origins = state.get("origins", [])
        status.cookie_count = len(cookies)
        status.origin_count = len(origins)

        wanted = [
            name.strip() for name in required_cookie_names if name and name.strip()
        ]
        matching = _matching_cookies(state, wanted) if wanted else []
        if wanted:
            present_names = {
                cookie.get("name")
                for cookie in matching
                if isinstance(cookie.get("name"), str)
            }
            status.required_cookies_present = all(name in present_names for name in wanted)
        else:
            status.required_cookies_present = True

        reference = now or datetime.now(timezone.utc)
        expires_at, expired = _expiry_summary(matching, now=reference)
        status.expires_at = expires_at
        status.expired = expired

        if wanted and not status.required_cookies_present:
            status.error = (
                "Required authentication cookie(s) are missing from the session file."
            )
        elif expired:
            status.error = "The session's authentication cookie(s) have expired."
        else:
            status.valid = True
    except BrowserSessionError as exc:
        status.error = str(exc)

    return status


def save_session_state_atomic(
    context: StorageStateWriter,
    path: Path | str,
    *,
    required_cookie_names: Sequence[str] = _DEFAULT_REQUIRED_COOKIES,
) -> Path:
    """Persist storage state to ``path`` atomically after validation.

    The state is written to a temporary file in the same directory, validated,
    and only then replaced into place. A failed save never overwrites an
    existing session. The file is restricted to the current user where the
    platform supports POSIX permissions.
    """
    target = _resolve_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    file_descriptor, temp_name = tempfile.mkstemp(
        prefix=f"{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    os.close(file_descriptor)
    temp_path = Path(temp_name)

    try:
        context.storage_state(path=str(temp_path))
        load_session_state(
            temp_path,
            required_cookie_names=required_cookie_names,
        )
        os.replace(temp_path, target)
    except BrowserSessionError:
        raise
    except Exception as exc:  # noqa: BLE001 - wrap third-party storage errors
        raise BrowserSessionError(
            f"Failed to save browser session state to {target}. "
            "Re-run the authorized local login/session setup."
        ) from exc
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass

    try:
        os.chmod(target, 0o600)
    except OSError:
        # Windows does not map POSIX permission bits to file ACLs.
        pass

    return target
