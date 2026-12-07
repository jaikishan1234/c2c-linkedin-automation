"""Local-only authentication and browser-collection integration tests.

A fictional site is served from 127.0.0.1. No external network calls are made
and no real service credentials are used.
"""

from __future__ import annotations

import json
import re
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright

from automation.browser_collector import BrowserCollectorConfig, BrowserPostCollector
from automation.browser_session import (
    BrowserSessionExpiredError,
    inspect_session_state,
    save_session_state_atomic,
)

FIXTURES = Path(__file__).parent / "fixtures" / "local_auth"


def _fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class _LocalAuthHandler(BaseHTTPRequestHandler):
    """Fictional local site with a cookie-protected jobs page."""

    def log_message(self, *_args: object) -> None:
        return None

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        path = urlsplit(self.path).path
        if path == "/login":
            self._send(200, _fixture("login.html"))
            return
        if path == "/feed":
            self._send(200, _fixture("feed.html"))
            return
        if path == "/jobs":
            cookie_header = self.headers.get("Cookie", "")
            if "local_auth=test-session" not in cookie_header:
                self._send(401, b"<html><body>Unauthorized</body></html>")
                return
            self._send(200, _fixture("jobs.html"))
            return
        self._send(404, b"<html><body>Not found</body></html>")


@contextmanager
def _local_site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _LocalAuthHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _establish_local_session(base_url: str, session_path: Path) -> None:
    """Simulate an operator completing the fictional local login form."""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context()
        try:
            page = context.new_page()
            page.goto(f"{base_url}/login", wait_until="domcontentloaded")
            page.fill("#username", "local-test-user")
            page.fill("#password", "local-test-password")
            page.click("button[type='submit']")
            page.wait_for_url(re.compile(r"/feed$"))
            page.wait_for_selector("[data-test-global-nav]")
            save_session_state_atomic(
                context,
                session_path,
                required_cookie_names=("local_auth",),
            )
        finally:
            context.close()
            browser.close()


def test_local_auth_session_is_reused_for_browser_collection(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"

    with _local_site() as base_url:
        _establish_local_session(base_url, session_path)

        status = inspect_session_state(
            session_path,
            required_cookie_names=("local_auth",),
        )
        assert status.valid is True
        assert status.cookie_count >= 1
        assert "test-session" not in status.model_dump_json()

        collector = BrowserPostCollector(
            BrowserCollectorConfig(
                source_url=f"{base_url}/jobs",
                headless=True,
                session_file=session_path,
                required_session_cookies=("local_auth",),
            )
        )
        posts = collector.collect()

        assert len(posts) == 4
        assert posts[0].post_id == "local-001"
        assert "Senior Java Developer C2C" in posts[0].content
        assert posts[0].email == "jordan.lee@fictional-staffing.example"

        # Without the saved session the local site returns 401 and no cards.
        unauthenticated = BrowserPostCollector(
            BrowserCollectorConfig(source_url=f"{base_url}/jobs", headless=True)
        )
        assert unauthenticated.collect() == []


def test_expired_local_session_fails_before_browser_launch(tmp_path: Path) -> None:
    session_path = tmp_path / "expired-session.json"
    session_path.write_text(
        json.dumps(
            {
                "cookies": [
                    {
                        "name": "local_auth",
                        "value": "expired-secret-value",
                        "domain": "127.0.0.1",
                        "path": "/",
                        "expires": 1,
                        "httpOnly": False,
                        "secure": False,
                        "sameSite": "Lax",
                    }
                ],
                "origins": [],
            }
        ),
        encoding="utf-8",
    )

    collector = BrowserPostCollector(
        BrowserCollectorConfig(
            source_url="http://127.0.0.1:9/jobs",
            headless=True,
            session_file=session_path,
            required_session_cookies=("local_auth",),
        )
    )

    with pytest.raises(BrowserSessionExpiredError, match="expired"):
        collector.collect()
