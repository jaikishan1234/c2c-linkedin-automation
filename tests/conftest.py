from __future__ import annotations

import asyncio
import json
from collections.abc import Generator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from sqlalchemy.orm import Session, sessionmaker

from database.connection import create_db_engine, get_db, init_db
from main import app
from services.delivery_limits import reset_real_send_throttle


@dataclass
class ASGIResponse:
    status_code: int
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))

    @property
    def text(self) -> str:
        return self.body.decode("utf-8")


class ASGITestClient:
    """Minimal ASGI client for testing FastAPI endpoints without external HTTP dependencies."""

    def __init__(self, asgi_app: Any) -> None:
        self.app = asgi_app

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> ASGIResponse:
        return asyncio.run(self._async_request(method, path, params=params, json_body=json_body))

    def get(self, path: str, *, params: dict[str, Any] | None = None) -> ASGIResponse:
        return self.request("GET", path, params=params)

    def post(self, path: str, *, json_body: Any = None) -> ASGIResponse:
        return self.request("POST", path, json_body=json_body)

    def put(self, path: str, *, json_body: Any = None) -> ASGIResponse:
        return self.request("PUT", path, json_body=json_body)

    def patch(self, path: str, *, json_body: Any = None) -> ASGIResponse:
        return self.request("PATCH", path, json_body=json_body)

    def delete(self, path: str, *, params: dict[str, Any] | None = None) -> ASGIResponse:
        return self.request("DELETE", path, params=params)

    async def _async_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> ASGIResponse:
        query_string = urlencode({k: v for k, v in (params or {}).items() if v is not None}).encode("utf-8")
        body_bytes = b""
        headers: list[tuple[bytes, bytes]] = []
        if json_body is not None:
            body_bytes = json.dumps(json_body).encode("utf-8")
            headers.append((b"content-type", b"application/json"))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("utf-8"),
            "query_string": query_string,
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }

        sent_body = False
        status_code = 500
        chunks: list[bytes] = []
        response_headers: dict[str, str] = {}

        async def receive() -> dict[str, Any]:
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                response_headers.update(
                    {
                        key.decode("latin-1").lower(): value.decode("latin-1")
                        for key, value in message.get("headers", [])
                    }
                )
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))

        await self.app(scope, receive, send)
        return ASGIResponse(
            status_code=status_code,
            body=b"".join(chunks),
            headers=response_headers,
        )


@pytest.fixture(autouse=True)
def _no_real_send_delay(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Keep real-delivery throttling at zero except in its dedicated tests."""
    monkeypatch.setenv("EMAIL_THROTTLE_SECONDS", "0")
    reset_real_send_throttle()
    yield
    reset_real_send_throttle()


@pytest.fixture()
def temp_db_session(tmp_path: Path) -> Generator[Session, None, None]:
    """Provide an isolated temporary SQLite session for each test."""
    db_path = tmp_path / "test_leads.db"
    test_engine = create_db_engine(f"sqlite:///{db_path}")
    init_db(test_engine)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()
        test_engine.dispose()


@pytest.fixture()
def api_client(tmp_path: Path) -> Generator[ASGITestClient, None, None]:
    """Provide an ASGI client wired to a temporary SQLite database."""
    db_path = tmp_path / "test_api_leads.db"
    test_engine = create_db_engine(f"sqlite:///{db_path}")
    init_db(test_engine)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    def _override_get_db() -> Generator[Session, None, None]:
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        yield ASGITestClient(app)
    finally:
        app.dependency_overrides.clear()
        test_engine.dispose()
