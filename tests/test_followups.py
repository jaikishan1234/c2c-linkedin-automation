"""Focused Phase 9 tests: fictional outreach data with mocked SMTP and IMAP."""

from __future__ import annotations

import imaplib
import smtplib
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from database.connection import create_db_engine, get_db, init_db
from database.models import OutreachHistory
from database.service import create_candidate, record_outreach
from main import app
from services import followup_service
from services.delivery_limits import DeliveryLimitExceededError, daily_delivery_usage
from services.email_service import EmailSendError, EmailSendResult, EmailSettings
from services.followup_service import (
    FollowUpConfirmationError,
    FollowUpError,
    FollowUpNotEligibleError,
    FollowUpSendError,
    build_followup_preview,
    find_eligible_followups,
    send_followup,
)
from services.llm_client import LLMConfigurationError, LLMResult, LLMSettings
from services.imap_reply_detector import (
    ImapConfigurationError,
    ImapConnectionError,
    ImapSettings,
    sync_replies,
)
from tests.conftest import ASGITestClient

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
DEFAULT_SUBJECT = "Regarding Java C2C Opportunity"


def _make_candidate(session: Session, slug: str = "alex_rivera"):
    return create_candidate(
        session,
        {
            "slug": slug,
            "name": "Alex Rivera",
            "email": "alex.rivera@fictional.example",
            "primary_role": "Java Developer",
            "experience": "7 years",
            "availability": "Immediate",
        },
    )


def _make_outreach(
    session: Session,
    candidate,
    *,
    email: str,
    message_id: str | None = "<outreach-1@agency.example>",
    status: str = "sent",
    subject: str = DEFAULT_SUBJECT,
    days_ago: int = 8,
    replied: int = 0,
    followup_count: int = 0,
):
    record = record_outreach(
        session,
        recruiter_email=email,
        subject=subject,
        email_sent_status=status,
        candidate_id=candidate.id,
        recruiter_name="Elena Vance",
        role="Java Developer",
        message_id=message_id,
        timestamp=NOW - timedelta(days=days_ago),
    )
    if replied or followup_count:
        record.replied = replied
        record.followup_count = followup_count
        session.commit()
        session.refresh(record)
    return record


def _mock_email_settings() -> EmailSettings:
    return EmailSettings(mock_mode=True, smtp_enabled=False)


def _fake_send_result(
    *,
    status: str = "sent",
    mode: str = "smtp",
    recipient: str = "recruiter@agency.example",
) -> EmailSendResult:
    return EmailSendResult(
        status=status,  # type: ignore[arg-type]
        mode=mode,  # type: ignore[arg-type]
        recipient=recipient,
        subject="Re: Regarding Java C2C Opportunity",
        body="Following up.",
        message="Follow-up dispatched.",
    )


def _smtp_ssl_settings() -> EmailSettings:
    return EmailSettings(
        mock_mode=False,
        smtp_enabled=True,
        smtp_host="smtp.gmail.com",
        smtp_port=465,
        smtp_ssl_port=465,
        smtp_user="sender@acme-staffing.com",
        smtp_password="app-password",
        email_from="sender@acme-staffing.com",
    )


def _imap_settings() -> ImapSettings:
    return ImapSettings(
        host="imap.gmail.com",
        port=993,
        mailbox="INBOX",
        username="sender.test@gmail.com",
        app_password="app-password",
        lookback_days=30,
    )


def _install_fake_smtp_ssl(monkeypatch: pytest.MonkeyPatch, *, fail: bool = False) -> dict:
    captured: dict[str, object] = {}

    class FakeSMTPSSL:
        def __init__(self, host: str, port: int, timeout: int = 15) -> None:
            captured["host"] = host
            captured["port"] = port

        def __enter__(self) -> FakeSMTPSSL:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def login(self, user: str, password: str) -> None:
            captured["login"] = (user, password)

        def send_message(self, msg: object) -> None:
            captured["msg"] = msg
            if fail:
                raise OSError("simulated SMTP failure")

    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTPSSL)
    return captured


def _raw_headers(
    *,
    message_id: str | None = "<reply-1@mail.test>",
    in_reply_to: str | None = None,
    references: str | None = None,
    sender: str | None = "Elena Vance <recruiter@agency.example>",
    subject: str | None = "Re: Regarding Java C2C Opportunity",
    date: str | None = "Mon, 07 Dec 2026 12:00:00 +0000",
) -> bytes:
    lines = []
    if date:
        lines.append(f"Date: {date}")
    if message_id:
        lines.append(f"Message-ID: {message_id}")
    if in_reply_to:
        lines.append(f"In-Reply-To: {in_reply_to}")
    if references:
        lines.append(f"References: {references}")
    if sender:
        lines.append(f"From: {sender}")
    if subject:
        lines.append(f"Subject: {subject}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")


def _fake_imap_factory(
    raw_headers: list[bytes],
    *,
    fail_connect: bool = False,
    fail_login: bool = False,
    fetch_status: str = "OK",
    recorded: dict | None = None,
):
    journal = recorded if recorded is not None else {}

    class FakeIMAP:
        def __init__(self, host: str, port: int, timeout: float | None = None) -> None:
            if fail_connect:
                raise OSError("connection refused")
            journal["host"] = host
            journal["port"] = port
            journal["timeout"] = timeout
            journal["logged_out"] = False
            journal["readonly"] = None

        def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
            if fail_login:
                raise imaplib.IMAP4.error("invalid credentials")
            journal["login"] = (user, password)
            return "OK", [b"logged in"]

        def select(self, mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
            journal["mailbox"] = mailbox
            journal["readonly"] = readonly
            return "OK", [b"1"]

        def search(self, charset: object, *criteria: str) -> tuple[str, list[bytes]]:
            journal["search"] = criteria
            ids = b" ".join(str(index + 1).encode() for index in range(len(raw_headers)))
            return "OK", [ids]

        def fetch(self, ids: bytes, spec: str) -> tuple[str, list[object]]:
            journal["fetch_spec"] = spec
            if fetch_status != "OK":
                return "NO", [b"fetch failed"]
            return "OK", [(b"1 (BODY[HEADER] {10}", raw) for raw in raw_headers]

        def logout(self) -> tuple[str, list[bytes]]:
            journal["logged_out"] = True
            return "BYE", [b"bye"]

    return FakeIMAP


def test_follow_up_eligibility_boundaries_and_exclusions(temp_db_session: Session) -> None:
    candidate = _make_candidate(temp_db_session, "eligibility_cand")

    boundary = _make_outreach(
        temp_db_session,
        candidate,
        email="boundary@agency.example",
        message_id="<boundary@agency.example>",
        days_ago=7,
    )
    too_recent = _make_outreach(
        temp_db_session,
        candidate,
        email="recent@agency.example",
        message_id="<recent@agency.example>",
        days_ago=6,
    )
    mock_record = _make_outreach(
        temp_db_session,
        candidate,
        email="mock@agency.example",
        message_id="<mock@agency.example>",
        status="mock_sent",
        days_ago=10,
    )
    failed_record = _make_outreach(
        temp_db_session,
        candidate,
        email="failed@agency.example",
        message_id="<failed@agency.example>",
        status="failed",
        days_ago=10,
    )
    sending_record = _make_outreach(
        temp_db_session,
        candidate,
        email="sending@agency.example",
        message_id="<sending@agency.example>",
        status="sending",
        days_ago=10,
    )
    uncertain_record = _make_outreach(
        temp_db_session,
        candidate,
        email="uncertain@agency.example",
        message_id="<uncertain@agency.example>",
        status="uncertain",
        days_ago=10,
    )
    replied_record = _make_outreach(
        temp_db_session,
        candidate,
        email="replied@agency.example",
        message_id="<replied@agency.example>",
        days_ago=10,
        replied=1,
    )
    followed_record = _make_outreach(
        temp_db_session,
        candidate,
        email="followed@agency.example",
        message_id="<followed@agency.example>",
        days_ago=10,
        followup_count=1,
    )
    no_message_id = _make_outreach(
        temp_db_session,
        candidate,
        email="nomsgid@agency.example",
        message_id=None,
        days_ago=10,
    )

    eligible_ids = {
        record.id
        for record in find_eligible_followups(temp_db_session, delay_days=7, now=NOW)
    }

    assert eligible_ids == {boundary.id}
    for excluded in (
        too_recent,
        mock_record,
        failed_record,
        sending_record,
        uncertain_record,
        replied_record,
        followed_record,
        no_message_id,
    ):
        assert excluded.id not in eligible_ids


def test_follow_up_preview_threads_original_message(temp_db_session: Session) -> None:
    candidate = _make_candidate(temp_db_session, "preview_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="recruiter@agency.example",
        message_id="<original-thread@agency.example>",
        days_ago=10,
    )
    prefixed = _make_outreach(
        temp_db_session,
        candidate,
        email="prefixed@agency.example",
        message_id="<prefixed-thread@agency.example>",
        subject="Re: Existing Thread",
        days_ago=10,
    )

    preview = build_followup_preview(temp_db_session, record, delay_days=7, now=NOW)

    assert preview.subject == f"Re: {DEFAULT_SUBJECT}"
    assert preview.in_reply_to == "<original-thread@agency.example>"
    assert preview.references == "<original-thread@agency.example>"
    assert preview.recipient_email == "recruiter@agency.example"
    assert preview.eligible is True
    assert preview.days_waiting == 10
    assert "Java Developer" in preview.body
    assert "7 years" in preview.body
    assert "Alex Rivera" in preview.body

    # Subjects that already start with "Re:" are not double-prefixed.
    prefixed_preview = build_followup_preview(
        temp_db_session, prefixed, delay_days=7, now=NOW
    )
    assert prefixed_preview.subject == "Re: Existing Thread"


def test_follow_up_dispatch_sets_threading_headers_and_updates_counters(
    temp_db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _make_candidate(temp_db_session, "dispatch_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="recruiter@acme-staffing.com",
        message_id="<dispatch-thread@acme-staffing.com>",
        days_ago=10,
    )
    captured = _install_fake_smtp_ssl(monkeypatch)

    result = send_followup(
        temp_db_session,
        outreach_id=record.id,
        confirmed=True,
        settings=_smtp_ssl_settings(),
        now=NOW,
    )

    assert result.status == "sent"
    assert result.mode == "smtp"
    assert result.followup_count == 1
    message = captured["msg"]
    assert str(message["In-Reply-To"]) == "<dispatch-thread@acme-staffing.com>"
    assert str(message["References"]) == "<dispatch-thread@acme-staffing.com>"
    assert "Re:" in str(message["Subject"])

    temp_db_session.refresh(record)
    assert record.followup_count == 1
    assert record.last_followup_at is not None

    # A second follow-up for the same record is refused.
    with pytest.raises(FollowUpNotEligibleError):
        send_followup(
            temp_db_session,
            outreach_id=record.id,
            confirmed=True,
            settings=_smtp_ssl_settings(),
            now=NOW,
        )
    temp_db_session.refresh(record)
    assert record.followup_count == 1


def test_follow_up_requires_approval_and_keeps_mock_mode(
    temp_db_session: Session,
) -> None:
    candidate = _make_candidate(temp_db_session, "approval_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="approval@agency.example",
        message_id="<approval-thread@agency.example>",
        days_ago=10,
    )

    with pytest.raises(FollowUpConfirmationError):
        send_followup(
            temp_db_session,
            outreach_id=record.id,
            confirmed=False,
            settings=_mock_email_settings(),
            now=NOW,
        )
    temp_db_session.refresh(record)
    assert record.followup_count == 0
    assert record.last_followup_at is None

    result = send_followup(
        temp_db_session,
        outreach_id=record.id,
        confirmed=True,
        settings=_mock_email_settings(),
        now=NOW,
    )
    assert result.status == "mock_sent"
    assert result.mode == "mock"
    assert result.simulated is True
    assert result.followup_status == "mock_sent"
    temp_db_session.refresh(record)
    # Simulated sends never touch real counters or real last_followup_at.
    assert record.followup_count == 0
    assert record.last_followup_at is None
    assert record.followup_status == "mock_sent"


def test_follow_up_send_failure_leaves_counters_untouched(
    temp_db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _make_candidate(temp_db_session, "failure_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="recruiter@acme-staffing.com",
        message_id="<failure-thread@acme-staffing.com>",
        days_ago=10,
    )
    _install_fake_smtp_ssl(monkeypatch, fail=True)

    with pytest.raises(FollowUpSendError) as exc_info:
        send_followup(
            temp_db_session,
            outreach_id=record.id,
            confirmed=True,
            settings=_smtp_ssl_settings(),
            now=NOW,
        )
    assert exc_info.value.uncertain_delivery is True
    assert exc_info.value.followup_status == "uncertain"

    temp_db_session.refresh(record)
    assert record.followup_count == 0
    assert record.last_followup_at is None
    assert record.followup_status == "uncertain"


def test_sync_replies_matches_thread_identifier_and_is_idempotent(
    temp_db_session: Session,
) -> None:
    candidate = _make_candidate(temp_db_session, "sync_cand")
    matched_record = _make_outreach(
        temp_db_session,
        candidate,
        email="recruiter@agency.example",
        message_id="<original-1@agency.example>",
        days_ago=3,
    )
    other_record = _make_outreach(
        temp_db_session,
        candidate,
        email="other@agency.example",
        message_id="<original-2@agency.example>",
        days_ago=4,
    )
    reply = _raw_headers(
        message_id="<reply-1@mail.test>",
        in_reply_to="<original-1@agency.example>",
        sender="Elena Vance <recruiter@agency.example>",
    )
    journal: dict = {}

    result = sync_replies(
        temp_db_session,
        settings=_imap_settings(),
        now=NOW,
        imap_factory=_fake_imap_factory([reply], recorded=journal),
    )

    assert result.mailbox == "INBOX"
    assert result.messages_scanned == 1
    assert result.updated_outreach_ids == [matched_record.id]
    assert journal["readonly"] is True
    assert journal["logged_out"] is True
    temp_db_session.refresh(matched_record)
    temp_db_session.refresh(other_record)
    assert matched_record.replied == 1
    assert other_record.replied == 0

    second = sync_replies(
        temp_db_session,
        settings=_imap_settings(),
        now=NOW,
        imap_factory=_fake_imap_factory([reply]),
    )
    assert second.updated_outreach_ids == []
    temp_db_session.refresh(matched_record)
    assert matched_record.replied == 1


def test_sync_replies_requires_sender_and_subject_for_unthreaded_mail(
    temp_db_session: Session,
) -> None:
    candidate = _make_candidate(temp_db_session, "unthreaded_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="recruiter@agency.example",
        message_id="<thread-a@agency.example>",
        days_ago=3,
    )

    unrelated = _raw_headers(
        message_id="<newsletter@mail.test>",
        sender="Elena Vance <recruiter@agency.example>",
        subject="Newsletter: hiring trends",
    )
    result = sync_replies(
        temp_db_session,
        settings=_imap_settings(),
        now=NOW,
        imap_factory=_fake_imap_factory([unrelated]),
    )
    assert result.updated_outreach_ids == []
    temp_db_session.refresh(record)
    assert record.replied == 0

    matching = _raw_headers(
        message_id="<reply-b@mail.test>",
        sender="Elena Vance <recruiter@agency.example>",
        subject="RE:   regarding java c2c opportunity",
    )
    result = sync_replies(
        temp_db_session,
        settings=_imap_settings(),
        now=NOW,
        imap_factory=_fake_imap_factory([matching]),
    )
    assert result.updated_outreach_ids == [record.id]


def test_sync_replies_handles_malformed_headers_and_fetch_failures(
    temp_db_session: Session,
) -> None:
    candidate = _make_candidate(temp_db_session, "malformed_cand")
    _make_outreach(
        temp_db_session,
        candidate,
        email="recruiter@agency.example",
        message_id="<thread-m@agency.example>",
        days_ago=3,
    )

    malformed = sync_replies(
        temp_db_session,
        settings=_imap_settings(),
        now=NOW,
        imap_factory=_fake_imap_factory([b"not-a-header-block"]),
    )
    assert malformed.messages_scanned == 1
    assert malformed.malformed_messages == 1
    assert malformed.updated_outreach_ids == []

    fetch_failure = sync_replies(
        temp_db_session,
        settings=_imap_settings(),
        now=NOW,
        imap_factory=_fake_imap_factory([b"whatever"], fetch_status="NO"),
    )
    assert fetch_failure.messages_scanned == 0
    assert fetch_failure.errors == ["IMAP FETCH failed for one batch of headers."]


def test_sync_replies_requires_credentials_and_releases_connections(
    temp_db_session: Session,
) -> None:
    with pytest.raises(ImapConfigurationError):
        sync_replies(
            temp_db_session,
            settings=ImapSettings(username="", app_password=""),
            now=NOW,
        )

    with pytest.raises(ImapConnectionError, match="connection failed"):
        sync_replies(
            temp_db_session,
            settings=_imap_settings(),
            now=NOW,
            imap_factory=_fake_imap_factory([], fail_connect=True),
        )

    journal: dict = {}
    with pytest.raises(ImapConnectionError, match="authentication"):
        sync_replies(
            temp_db_session,
            settings=_imap_settings(),
            now=NOW,
            imap_factory=_fake_imap_factory([], fail_login=True, recorded=journal),
        )
    assert journal["logged_out"] is True


def test_imap_settings_from_env_and_bounded_lookback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GMAIL_EMAIL", "sender.test@gmail.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "abcd efgh ijkl mnop")
    monkeypatch.setenv("REPLY_LOOKBACK_DAYS", "45")
    monkeypatch.delenv("IMAP_HOST", raising=False)
    monkeypatch.delenv("IMAP_PORT", raising=False)

    settings = ImapSettings.from_env()
    assert settings.username == "sender.test@gmail.com"
    assert settings.app_password == "abcd efgh ijkl mnop"
    assert settings.lookback_days == 45
    assert settings.host == "imap.gmail.com"
    assert settings.port == 993

    monkeypatch.setenv("REPLY_LOOKBACK_DAYS", "9999")
    assert ImapSettings.from_env().lookback_days == 365


def test_sync_replies_anchors_search_window_on_oldest_pending_send(
    temp_db_session: Session,
) -> None:
    candidate = _make_candidate(temp_db_session, "window_cand")
    _make_outreach(
        temp_db_session,
        candidate,
        email="old@agency.example",
        message_id="<old-thread@agency.example>",
        days_ago=100,
    )
    journal: dict = {}

    result = sync_replies(
        temp_db_session,
        settings=_imap_settings(),
        lookback_days=30,
        now=NOW,
        imap_factory=_fake_imap_factory([], recorded=journal),
    )

    # The window starts at the oldest unreplied send (100 days ago), not at the
    # configured 30-day fallback, so an older campaign's reply is still detected.
    assert result.window_source == "oldest_pending"
    assert result.window_clamped is False
    assert result.searched_since == "29-Aug-2026"
    assert journal["search"] == ("SINCE", "29-Aug-2026")


def test_sync_replies_uses_lookback_fallback_when_nothing_is_pending(
    temp_db_session: Session,
) -> None:
    journal: dict = {}

    result = sync_replies(
        temp_db_session,
        settings=_imap_settings(),
        lookback_days=30,
        now=NOW,
        imap_factory=_fake_imap_factory([], recorded=journal),
    )

    assert result.window_source == "lookback_fallback"
    assert result.window_clamped is False
    assert result.searched_since == "07-Nov-2026"
    assert journal["search"] == ("SINCE", "07-Nov-2026")


def test_sync_replies_clamps_an_ancient_pending_send_to_the_safeguard(
    temp_db_session: Session,
) -> None:
    candidate = _make_candidate(temp_db_session, "ancient_cand")
    _make_outreach(
        temp_db_session,
        candidate,
        email="ancient@agency.example",
        message_id="<ancient-thread@agency.example>",
        days_ago=400,
    )
    journal: dict = {}

    result = sync_replies(
        temp_db_session,
        settings=_imap_settings(),
        lookback_days=30,
        now=NOW,
        imap_factory=_fake_imap_factory([], recorded=journal),
    )

    assert result.window_source == "oldest_pending"
    assert result.window_clamped is True
    assert result.searched_since == "07-Dec-2025"
    assert any("clamped" in error for error in result.errors)


def test_follow_up_api_endpoints(
    api_client: ASGITestClient,
    temp_db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("EMAIL_MOCK_MODE", raising=False)
    monkeypatch.delenv("SMTP_ENABLED", raising=False)
    monkeypatch.delenv("GMAIL_EMAIL", raising=False)
    monkeypatch.delenv("GMAIL_APP_PASSWORD", raising=False)
    monkeypatch.delenv("SMTP_USER", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)

    candidate = _make_candidate(temp_db_session, "api_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="recruiter@agency.example",
        message_id="<api-thread@agency.example>",
        days_ago=10,
    )
    too_recent = _make_outreach(
        temp_db_session,
        candidate,
        email="fresh@agency.example",
        message_id="<api-thread-2@agency.example>",
        days_ago=2,
    )

    def _override_db():
        yield temp_db_session

    app.dependency_overrides[get_db] = _override_db
    try:
        eligible_resp = api_client.get("/api/outreach/followups/eligible")
        assert eligible_resp.status_code == 200
        eligible_data = eligible_resp.json()
        assert eligible_data["total"] == 1
        assert eligible_data["items"][0]["outreach_id"] == record.id
        assert eligible_data["items"][0]["days_waiting"] >= 7

        preview_resp = api_client.post(
            "/api/outreach/followups/preview",
            json_body={"outreach_id": record.id},
        )
        assert preview_resp.status_code == 200
        preview = preview_resp.json()
        assert preview["subject"] == f"Re: {DEFAULT_SUBJECT}"
        assert preview["in_reply_to"] == "<api-thread@agency.example>"
        assert preview["eligible"] is True

        ineligible_preview = api_client.post(
            "/api/outreach/followups/preview",
            json_body={"outreach_id": too_recent.id},
        )
        assert ineligible_preview.status_code == 200
        assert ineligible_preview.json()["eligible"] is False

        assert (
            api_client.post(
                "/api/outreach/followups/preview",
                json_body={"outreach_id": 99999},
            ).status_code
            == 404
        )

        unconfirmed = api_client.post(
            "/api/outreach/followups/send",
            json_body={"outreach_id": record.id, "confirmed": False},
        )
        assert unconfirmed.status_code == 400

        send_resp = api_client.post(
            "/api/outreach/followups/send",
            json_body={"outreach_id": record.id, "confirmed": True},
        )
        assert send_resp.status_code == 200
        send_data = send_resp.json()
        assert send_data["status"] == "mock_sent"
        assert send_data["simulated"] is True
        assert send_data["followup_status"] == "mock_sent"
        assert send_data["followup_count"] == 0
        assert send_data["last_followup_at"] is None

        # A simulated follow-up does not consume real eligibility.
        second_mock = api_client.post(
            "/api/outreach/followups/send",
            json_body={"outreach_id": record.id, "confirmed": True},
        )
        assert second_mock.status_code == 200
        temp_db_session.refresh(record)
        assert record.followup_count == 0

        # An in-flight reservation blocks a concurrent dispatch.
        record.followup_status = "sending"
        record.followup_reserved_at = datetime.now(timezone.utc).replace(tzinfo=None)
        temp_db_session.commit()
        conflict = api_client.post(
            "/api/outreach/followups/send",
            json_body={"outreach_id": record.id, "confirmed": True},
        )
        assert conflict.status_code == 409

        assert (
            api_client.post(
                "/api/outreach/followups/send",
                json_body={"outreach_id": 99999, "confirmed": True},
            ).status_code
            == 404
        )

        sync_resp = api_client.post("/api/outreach/sync-replies", json_body={})
        assert sync_resp.status_code == 503
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_follow_up_is_reserved_before_dispatch(
    temp_db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _make_candidate(temp_db_session, "reserve_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="recruiter@agency.example",
        message_id="<reserve-thread@agency.example>",
        days_ago=10,
    )
    observed: dict = {}

    def fake_send(**kwargs: object) -> EmailSendResult:
        current = temp_db_session.get(OutreachHistory, record.id)
        observed["followup_status"] = current.followup_status
        observed["followup_count"] = current.followup_count
        observed["in_reply_to"] = kwargs.get("in_reply_to")
        return _fake_send_result()

    monkeypatch.setattr(followup_service, "send_email", fake_send)

    result = send_followup(
        temp_db_session,
        outreach_id=record.id,
        confirmed=True,
        settings=_mock_email_settings(),
        now=NOW,
    )

    # The slot is reserved ('sending') while SMTP runs, before counters change.
    assert observed["followup_status"] == "sending"
    assert observed["followup_count"] == 0
    assert observed["in_reply_to"] == "<reserve-thread@agency.example>"
    assert result.followup_status == "sent"
    assert result.followup_count == 1

    temp_db_session.refresh(record)
    assert record.followup_status == "sent"
    assert record.followup_count == 1
    assert record.last_followup_at is not None


def test_in_flight_reservation_blocks_concurrent_dispatch(
    temp_db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _make_candidate(temp_db_session, "inflight_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="recruiter@agency.example",
        message_id="<inflight-thread@agency.example>",
        days_ago=10,
    )
    record.followup_status = "sending"
    record.followup_reserved_at = (NOW - timedelta(minutes=1)).replace(tzinfo=None)
    temp_db_session.commit()

    sent: list[dict] = []
    monkeypatch.setattr(
        followup_service,
        "send_email",
        lambda **kwargs: sent.append(kwargs) or _fake_send_result(),
    )

    with pytest.raises(FollowUpNotEligibleError):
        send_followup(
            temp_db_session,
            outreach_id=record.id,
            confirmed=True,
            settings=_mock_email_settings(),
            now=NOW,
        )
    assert sent == []
    temp_db_session.refresh(record)
    assert record.followup_count == 0


def test_stale_reservation_becomes_uncertain_and_blocks_retry(
    temp_db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _make_candidate(temp_db_session, "stale_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="recruiter@acme-staffing.com",
        message_id="<stale-thread@acme-staffing.com>",
        days_ago=10,
    )
    record.followup_status = "sending"
    record.followup_reserved_at = (NOW - timedelta(hours=2)).replace(tzinfo=None)
    temp_db_session.commit()

    # An expired reservation is not offered as eligible any more.
    assert record.id not in {
        item.id for item in find_eligible_followups(temp_db_session, delay_days=7, now=NOW)
    }
    temp_db_session.refresh(record)
    assert record.followup_status == "uncertain"

    sent: list[dict] = []
    monkeypatch.setattr(
        followup_service,
        "send_email",
        lambda **kwargs: sent.append(kwargs) or _fake_send_result(),
    )

    with pytest.raises(FollowUpNotEligibleError) as exc_info:
        send_followup(
            temp_db_session,
            outreach_id=record.id,
            confirmed=True,
            settings=_mock_email_settings(),
            now=NOW,
        )
    assert "reconciled" in str(exc_info.value).lower()
    assert sent == []

    temp_db_session.refresh(record)
    assert record.followup_status == "uncertain"
    assert record.followup_count == 0
    assert record.last_followup_at is None


def test_mock_follow_up_does_not_consume_real_eligibility(
    temp_db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _make_candidate(temp_db_session, "mock_isolation_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="recruiter@agency.example",
        message_id="<mock-isolation@agency.example>",
        days_ago=10,
    )

    simulated = send_followup(
        temp_db_session,
        outreach_id=record.id,
        confirmed=True,
        settings=_mock_email_settings(),
        now=NOW,
    )
    assert simulated.simulated is True
    assert simulated.followup_status == "mock_sent"
    assert simulated.followup_count == 0
    assert simulated.last_followup_at is None

    temp_db_session.refresh(record)
    assert record.followup_count == 0
    assert record.last_followup_at is None
    assert record.followup_status == "mock_sent"
    eligible_ids = {
        item.id for item in find_eligible_followups(temp_db_session, delay_days=7, now=NOW)
    }
    assert record.id in eligible_ids

    monkeypatch.setattr(
        followup_service,
        "send_email",
        lambda **kwargs: _fake_send_result(),
    )
    real = send_followup(
        temp_db_session,
        outreach_id=record.id,
        confirmed=True,
        settings=_mock_email_settings(),
        now=NOW,
    )
    assert real.simulated is False
    assert real.followup_status == "sent"
    assert real.followup_count == 1

    temp_db_session.refresh(record)
    assert record.followup_count == 1
    assert record.last_followup_at is not None
    remaining = {
        item.id for item in find_eligible_followups(temp_db_session, delay_days=7, now=NOW)
    }
    assert record.id not in remaining


def test_uncertain_follow_up_blocks_retries(
    temp_db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _make_candidate(temp_db_session, "uncertain_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="recruiter@acme-staffing.com",
        message_id="<uncertain-thread@acme-staffing.com>",
        days_ago=10,
    )
    attempts: list[dict] = []

    def failing(**kwargs: object) -> EmailSendResult:
        attempts.append(kwargs)
        raise EmailSendError("timed out after DATA", uncertain_delivery=True)

    monkeypatch.setattr(followup_service, "send_email", failing)

    with pytest.raises(FollowUpSendError) as exc_info:
        send_followup(
            temp_db_session,
            outreach_id=record.id,
            confirmed=True,
            settings=_mock_email_settings(),
            now=NOW,
        )
    assert exc_info.value.uncertain_delivery is True
    assert exc_info.value.followup_status == "uncertain"

    temp_db_session.refresh(record)
    assert record.followup_status == "uncertain"
    assert record.followup_count == 0
    assert record.last_followup_at is None

    # An automatic retry is refused without contacting SMTP again.
    with pytest.raises(FollowUpNotEligibleError):
        send_followup(
            temp_db_session,
            outreach_id=record.id,
            confirmed=True,
            settings=_mock_email_settings(),
            now=NOW,
        )
    assert len(attempts) == 1


def test_definite_pre_send_failure_is_retriable(
    temp_db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _make_candidate(temp_db_session, "retry_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="recruiter@acme-staffing.com",
        message_id="<retry-thread@acme-staffing.com>",
        days_ago=10,
    )

    def failing(**kwargs: object) -> EmailSendResult:
        raise EmailSendError("SMTP authentication failed", uncertain_delivery=False)

    monkeypatch.setattr(followup_service, "send_email", failing)
    with pytest.raises(FollowUpSendError) as exc_info:
        send_followup(
            temp_db_session,
            outreach_id=record.id,
            confirmed=True,
            settings=_mock_email_settings(),
            now=NOW,
        )
    assert exc_info.value.uncertain_delivery is False
    assert exc_info.value.followup_status == "failed"

    temp_db_session.refresh(record)
    assert record.followup_status == "failed"
    assert record.followup_count == 0

    monkeypatch.setattr(
        followup_service,
        "send_email",
        lambda **kwargs: _fake_send_result(),
    )
    retried = send_followup(
        temp_db_session,
        outreach_id=record.id,
        confirmed=True,
        settings=_mock_email_settings(),
        now=NOW,
    )
    assert retried.followup_status == "sent"
    assert retried.followup_count == 1


def test_thread_match_takes_priority_over_sender_fallback(
    temp_db_session: Session,
) -> None:
    threaded_candidate = _make_candidate(temp_db_session, "priority_a")
    other_candidate = _make_candidate(temp_db_session, "priority_b")
    threaded = _make_outreach(
        temp_db_session,
        threaded_candidate,
        email="shared@agency.example",
        message_id="<thread-a@agency.example>",
        subject="Regarding Java C2C",
        days_ago=5,
    )
    ambiguous_twin = _make_outreach(
        temp_db_session,
        other_candidate,
        email="shared@agency.example",
        message_id="<thread-b@agency.example>",
        subject="Regarding Java C2C",
        days_ago=5,
    )
    reply = _raw_headers(
        message_id="<reply-priority@mail.test>",
        in_reply_to="<thread-a@agency.example>",
        sender="Elena Vance <shared@agency.example>",
        subject="Re: Regarding Java C2C",
    )

    result = sync_replies(
        temp_db_session,
        settings=_imap_settings(),
        now=NOW,
        imap_factory=_fake_imap_factory([reply]),
    )

    assert result.matched_outreach_ids == [threaded.id]
    assert result.updated_outreach_ids == [threaded.id]
    assert result.ambiguous_messages == 0
    temp_db_session.refresh(threaded)
    temp_db_session.refresh(ambiguous_twin)
    assert threaded.replied == 1
    assert ambiguous_twin.replied == 0


def test_ambiguous_fallback_reply_is_skipped(temp_db_session: Session) -> None:
    candidate_a = _make_candidate(temp_db_session, "ambiguous_a")
    candidate_b = _make_candidate(temp_db_session, "ambiguous_b")
    first = _make_outreach(
        temp_db_session,
        candidate_a,
        email="shared@agency.example",
        message_id="<ambiguous-a@agency.example>",
        subject="Regarding Java C2C",
        days_ago=5,
    )
    second = _make_outreach(
        temp_db_session,
        candidate_b,
        email="shared@agency.example",
        message_id="<ambiguous-b@agency.example>",
        subject="Regarding Java C2C",
        days_ago=5,
    )
    reply = _raw_headers(
        message_id="<reply-ambiguous@mail.test>",
        sender="Elena Vance <shared@agency.example>",
        subject="Re: Regarding Java C2C",
    )

    result = sync_replies(
        temp_db_session,
        settings=_imap_settings(),
        now=NOW,
        imap_factory=_fake_imap_factory([reply]),
    )

    assert result.updated_outreach_ids == []
    assert result.ambiguous_messages == 1
    assert any("Ambiguous" in error for error in result.errors)
    temp_db_session.refresh(first)
    temp_db_session.refresh(second)
    assert first.replied == 0
    assert second.replied == 0


def test_fallback_reply_before_dispatch_is_ignored(temp_db_session: Session) -> None:
    candidate = _make_candidate(temp_db_session, "pre_dispatch_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="recruiter@agency.example",
        message_id="<pre-dispatch@agency.example>",
        days_ago=5,
    )
    early_reply = _raw_headers(
        message_id="<early-reply@mail.test>",
        sender="Elena Vance <recruiter@agency.example>",
        subject="Re: Regarding Java C2C Opportunity",
        date="Mon, 30 Nov 2026 09:00:00 +0000",
    )

    result = sync_replies(
        temp_db_session,
        settings=_imap_settings(),
        now=NOW,
        imap_factory=_fake_imap_factory([early_reply]),
    )

    assert result.updated_outreach_ids == []
    assert result.ambiguous_messages == 0
    temp_db_session.refresh(record)
    assert record.replied == 0


def test_outreach_followup_columns_migration_preserves_records(tmp_path) -> None:
    db_path = tmp_path / "followup_migration.db"
    engine = create_db_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE outreach_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lead_id INTEGER,
                    candidate_id INTEGER,
                    recruiter_name VARCHAR(255),
                    recruiter_email VARCHAR(255) NOT NULL,
                    role VARCHAR(255),
                    post_url VARCHAR(512),
                    candidate VARCHAR(255),
                    email_sent_status VARCHAR(50) NOT NULL,
                    timestamp DATETIME NOT NULL,
                    subject VARCHAR(512) NOT NULL,
                    message_id VARCHAR(255),
                    followup_count INTEGER NOT NULL DEFAULT 0,
                    last_followup_at DATETIME,
                    replied INTEGER NOT NULL DEFAULT 0
                )
                """
            )
        )
        conn.execute(
            text(
                "INSERT INTO outreach_history "
                "(recruiter_email, email_sent_status, timestamp, subject, message_id) "
                "VALUES ('recruiter@agency.example', 'sent', '2026-11-01 00:00:00', "
                "'Regarding Java C2C', '<legacy-1@agency.example>')"
            )
        )

    init_db(engine)
    init_db(engine)  # idempotent

    with engine.begin() as conn:
        columns = {
            row[1]
            for row in conn.execute(text("PRAGMA table_info(outreach_history)")).fetchall()
        }
        row_count = conn.execute(text("SELECT COUNT(*) FROM outreach_history")).scalar()
        status_value = conn.execute(
            text("SELECT followup_status FROM outreach_history")
        ).scalar()

    assert {"followup_status", "followup_reserved_at"}.issubset(columns)
    assert row_count == 1
    assert status_value is None
    engine.dispose()


def test_follow_up_prefers_openrouter_for_an_ai_value_proposition(
    temp_db_session: Session,
) -> None:
    candidate = _make_candidate(temp_db_session, "ai_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="ai@agency.example",
        message_id="<ai-thread@agency.example>",
        days_ago=10,
    )
    captured: dict[str, object] = {}

    def fake_generate(prompt: str, *, settings: LLMSettings) -> LLMResult:
        captured["prompt"] = prompt
        captured["order"] = list(settings.provider_order)
        return LLMResult(
            provider="openrouter",
            model="test-model",
            payload={
                "value_proposition": (
                    "My 7 years of Java delivery experience line up with this C2C role."
                )
            },
            raw_text="{}",
        )

    preview = build_followup_preview(
        temp_db_session,
        record,
        delay_days=7,
        now=NOW,
        llm_generate=fake_generate,
        llm_settings=LLMSettings(
            openrouter_api_key="test-key",
            openrouter_model="test-model",
            gemini_api_key="test-gemini",
            gemini_model="test-gemini-model",
        ),
    )

    assert preview.value_prop_source == "ai"
    assert "7 years of Java" in preview.value_prop
    assert "7 years of Java" in preview.body
    assert captured["order"][0] == "openrouter"  # type: ignore[index]
    prompt = str(captured["prompt"])
    assert "Never invent employers" in prompt
    assert "Years" not in prompt or "Experience: 7 years" in prompt


def test_follow_up_value_proposition_falls_back_to_facts(
    temp_db_session: Session,
) -> None:
    candidate = _make_candidate(temp_db_session, "fallback_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="fallback@agency.example",
        message_id="<fallback-thread@agency.example>",
        days_ago=10,
    )

    disabled = build_followup_preview(
        temp_db_session,
        record,
        delay_days=7,
        now=NOW,
        ai_value_prop=False,
    )
    assert disabled.value_prop_source == "deterministic"
    assert "7 years" in disabled.body

    def fabricated(_prompt: str, *, settings: LLMSettings) -> LLMResult:
        return LLMResult(
            provider="openrouter",
            model="test-model",
            payload={"value_proposition": "I bring 12 years of enterprise delivery."},
            raw_text="{}",
        )

    rejected = build_followup_preview(
        temp_db_session,
        record,
        delay_days=7,
        now=NOW,
        llm_generate=fabricated,
        llm_settings=LLMSettings(openrouter_api_key="k", openrouter_model="m"),
    )
    assert rejected.value_prop_source == "deterministic"
    assert any("unverified" in warning for warning in rejected.warnings)
    assert "12 years" not in rejected.body

    def unavailable(_prompt: str, *, settings: LLMSettings) -> LLMResult:
        raise LLMConfigurationError("No LLM provider is configured.")

    offline = build_followup_preview(
        temp_db_session,
        record,
        delay_days=7,
        now=NOW,
        llm_generate=unavailable,
    )
    assert offline.value_prop_source == "deterministic"
    assert any("Deterministic" in warning or "AI value proposition skipped" in warning
               for warning in offline.warnings)


def test_follow_up_preview_selects_a_validated_resume_attachment(
    temp_db_session: Session,
    tmp_path: Path,
) -> None:
    clients_dir = tmp_path / "clients"
    clients_dir.mkdir()
    output_dir = tmp_path / "scratch"
    output_dir.mkdir()

    candidate = _make_candidate(temp_db_session, "attach_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="attach@agency.example",
        message_id="<attach-thread@agency.example>",
        days_ago=10,
    )

    customized = output_dir / "attach_cand_Resume_1700000000.pdf"
    customized.write_bytes(b"%PDF-1.4 customized")

    preview = build_followup_preview(
        temp_db_session,
        record,
        delay_days=7,
        now=NOW,
        clients_dir=clients_dir,
        resume_output_dir=output_dir,
        ai_value_prop=False,
    )
    assert preview.attachment_path is not None
    assert preview.attachment_path.endswith(".pdf")
    assert preview.attachment_source == "customized_resume"

    configured = clients_dir / "attach_cand_resume.pdf"
    configured.write_bytes(b"%PDF-1.4 configured")
    candidate.resume_candidates = ["clients/attach_cand_resume.pdf"]
    temp_db_session.commit()
    temp_db_session.refresh(candidate)

    configured_preview = build_followup_preview(
        temp_db_session,
        record,
        delay_days=7,
        now=NOW,
        clients_dir=clients_dir,
        ai_value_prop=False,
    )
    assert configured_preview.attachment_source == "configured_resume"
    assert configured_preview.attachment_path is not None
    assert configured_preview.attachment_path.endswith("attach_cand_resume.pdf")


def test_follow_up_preview_shows_cc_and_admin_bcc(
    temp_db_session: Session,
) -> None:
    candidate = create_candidate(
        temp_db_session,
        {
            "slug": "cc_cand",
            "name": "Casey Cruz",
            "email": "casey@acme-staffing.com",
            "primary_role": "Java Developer",
        },
    )
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="cc@agency.example",
        message_id="<cc-thread@agency.example>",
        days_ago=10,
    )
    settings = EmailSettings(
        mock_mode=True,
        team_lead_cc_email="lead@acme-staffing.com",
        admin_bcc_email="admin@acme-staffing.com",
    )

    preview = build_followup_preview(
        temp_db_session,
        record,
        settings=settings,
        delay_days=7,
        now=NOW,
        ai_value_prop=False,
    )

    assert preview.cc == ["casey@acme-staffing.com", "lead@acme-staffing.com"]
    assert preview.bcc == ["admin@acme-staffing.com"]

    # CC_CANDIDATE=false removes only the candidate address.
    no_candidate_cc = build_followup_preview(
        temp_db_session,
        record,
        settings=settings.model_copy(update={"candidate_cc_enabled": False}),
        delay_days=7,
        now=NOW,
        ai_value_prop=False,
    )
    assert no_candidate_cc.cc == ["lead@acme-staffing.com"]


def test_real_follow_up_consumes_the_daily_delivery_limit(
    temp_db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _make_candidate(temp_db_session, "limit_cand")
    first = _make_outreach(
        temp_db_session,
        candidate,
        email="first@acme-staffing.com",
        message_id="<limit-1@acme-staffing.com>",
        days_ago=10,
    )
    second = _make_outreach(
        temp_db_session,
        candidate,
        email="second@acme-staffing.com",
        message_id="<limit-2@acme-staffing.com>",
        days_ago=10,
    )
    _install_fake_smtp_ssl(monkeypatch)

    result = send_followup(
        temp_db_session,
        outreach_id=first.id,
        confirmed=True,
        settings=_smtp_ssl_settings(),
        now=NOW,
        daily_limit=1,
    )
    assert result.status == "sent"
    assert daily_delivery_usage(temp_db_session, limit=1, now=NOW).real_sent == 1

    with pytest.raises(DeliveryLimitExceededError):
        send_followup(
            temp_db_session,
            outreach_id=second.id,
            confirmed=True,
            settings=_smtp_ssl_settings(),
            now=NOW,
            daily_limit=1,
        )
    temp_db_session.refresh(second)
    assert second.followup_status is None
    assert second.followup_count == 0

    # Simulated follow-ups never claim a real slot, even with a zero budget.
    mock_result = send_followup(
        temp_db_session,
        outreach_id=second.id,
        confirmed=True,
        settings=_mock_email_settings(),
        now=NOW,
        daily_limit=0,
    )
    assert mock_result.status == "mock_sent"
    assert daily_delivery_usage(temp_db_session, limit=1, now=NOW).real_sent == 1


def test_definite_follow_up_failure_releases_the_daily_slot(
    temp_db_session: Session,
) -> None:
    candidate = _make_candidate(temp_db_session, "release_cand")
    record = _make_outreach(
        temp_db_session,
        candidate,
        email="release@acme-staffing.com",
        message_id="<release-thread@acme-staffing.com>",
        days_ago=10,
    )

    # An invalid attachment fails before SMTP, so the claimed slot is returned.
    with pytest.raises(FollowUpError):
        send_followup(
            temp_db_session,
            outreach_id=record.id,
            confirmed=True,
            settings=_smtp_ssl_settings(),
            attachment_path="clients/does_not_exist.pdf",
            now=NOW,
            daily_limit=5,
        )

    assert daily_delivery_usage(temp_db_session, limit=5, now=NOW).real_sent == 0
    temp_db_session.refresh(record)
    assert record.followup_status == "failed"
