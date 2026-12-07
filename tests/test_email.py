from __future__ import annotations

import smtplib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from database.connection import create_db_engine, init_db
from database.service import (
    DatabaseServiceError,
    DuplicateOutreachError,
    create_candidate,
    finalize_outreach,
    list_outreach_history,
    reserve_outreach,
)
from main import app
from routes.candidates import get_clients_dir
from services.delivery_limits import (
    DEFAULT_REAL_THROTTLE_SECONDS,
    DeliveryLimitSettings,
    throttle_real_send,
)
from services.email_service import (
    EmailSendError,
    EmailSettings,
    EmailValidationError,
    is_fictional_or_placeholder_email,
    is_valid_email_syntax,
    resolve_default_bcc,
    resolve_default_cc,
    sanitize_attachment_filename,
    send_email,
)
from services.email_templates import render_email_template
from tests.conftest import ASGITestClient


def test_template_rendering_replaces_all_placeholders() -> None:
    rendered = render_email_template(
        recruiter_name="Elena Vance",
        job_category="Java Developer C2C",
        location="Dallas, TX",
        sender_name="Alex Rivera",
    )
    assert rendered.subject == "Regarding Java Developer C2C Opportunity"
    assert "Hi Elena Vance," in rendered.body
    assert "Java Developer C2C opportunity in Dallas, TX." in rendered.body
    assert "Alex Rivera" in rendered.body
    assert "{{" not in rendered.subject
    assert "{{" not in rendered.body


def test_template_handles_missing_recruiter_name_gracefully() -> None:
    rendered = render_email_template(
        recruiter_name=None,
        job_category="Hotlist",
        location=None,
        sender_name=None,
    )
    assert rendered.subject == "Regarding Hotlist Opportunity"
    assert "Hi Hiring Team," in rendered.body
    assert "your listed location" in rendered.body


def test_email_syntax_validation() -> None:
    assert is_valid_email_syntax("recruiter@example.com") is True
    assert is_valid_email_syntax(None) is False
    assert is_valid_email_syntax("") is False
    assert is_valid_email_syntax("not-an-email") is False


def test_email_settings_mock_enabled_and_smtp_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EMAIL_MOCK_MODE", raising=False)
    monkeypatch.delenv("SMTP_ENABLED", raising=False)
    settings = EmailSettings.from_env()
    assert settings.mock_mode is True
    assert settings.smtp_enabled is False


def test_mock_email_sending_never_contacts_smtp(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fail_smtp(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("smtplib.SMTP must not be called in mock mode")

    monkeypatch.setattr(smtplib, "SMTP", _fail_smtp)

    result = send_email(
        recipient="elena@northstar-fictional.example",
        subject="Regarding Java Developer C2C Opportunity",
        body="Hi Elena,\n\nLet's connect.",
        confirmed=True,
    )
    assert result.status == "mock_sent"
    assert result.mode == "mock"
    assert result.recipient == "elena@northstar-fictional.example"


def test_send_requires_explicit_confirmation() -> None:
    with pytest.raises(EmailValidationError, match="confirmation"):
        send_email(
            recipient="recruiter@company.com",
            subject="Subject",
            body="Body",
            confirmed=False,
        )


def test_send_rejects_missing_or_invalid_email() -> None:
    with pytest.raises(EmailValidationError, match="missing"):
        send_email(recipient=None, subject="Subject", body="Body", confirmed=True)

    with pytest.raises(EmailValidationError, match="Invalid"):
        send_email(recipient="bad-email", subject="Subject", body="Body", confirmed=True)


def test_smtp_blocks_fictional_example_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    assert is_fictional_or_placeholder_email("test@northstar.example") is True
    assert is_fictional_or_placeholder_email("user@example.com") is True
    assert is_fictional_or_placeholder_email("recruiter@acme-staffing.com") is False

    smtp_settings = EmailSettings(
        mock_mode=False,
        smtp_enabled=True,
        smtp_host="smtp.invalid",
        email_from="sender@acme-staffing.com",
    )

    def _fail_smtp(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("smtplib.SMTP must not be called for .example addresses")

    monkeypatch.setattr(smtplib, "SMTP", _fail_smtp)

    with pytest.raises(EmailValidationError, match="fictional or placeholder"):
        send_email(
            recipient="elena@northstar-fictional.example",
            subject="Subject",
            body="Body",
            confirmed=True,
            settings=smtp_settings,
        )


def test_outreach_api_preview_and_send(api_client: ASGITestClient) -> None:
    import_resp = api_client.post(
        "/api/leads/import",
        json_body={
            "leads": [
                {
                    "post_url": "https://example.com/posts/outreach-1",
                    "recruiter_name": "Elena Vance",
                    "recruiter_email": "elena@northstar-fictional.example",
                    "company": "Northstar Tech",
                    "job_category": "Java Developer C2C",
                    "location": "Dallas, TX",
                }
            ]
        },
    )
    assert import_resp.status_code == 201
    lead_id = import_resp.json()["inserted_ids"][0]

    preview_resp = api_client.post(
        "/api/outreach/preview",
        json_body={"lead_id": lead_id, "sender_name": "Alex Rivera"},
    )
    assert preview_resp.status_code == 200
    preview_data = preview_resp.json()
    assert preview_data["is_valid_recipient"] is True
    assert preview_data["subject"] == "Regarding Java Developer C2C Opportunity"
    assert "Hi Elena Vance," in preview_data["body"]

    unconfirmed_resp = api_client.post(
        "/api/outreach/send",
        json_body={
            "recipient_email": preview_data["recipient_email"],
            "subject": preview_data["subject"],
            "body": preview_data["body"],
            "confirmed": False,
        },
    )
    assert unconfirmed_resp.status_code == 400

    send_resp = api_client.post(
        "/api/outreach/send",
        json_body={
            "recipient_email": preview_data["recipient_email"],
            "subject": preview_data["subject"],
            "body": preview_data["body"],
            "confirmed": True,
        },
    )
    assert send_resp.status_code == 200
    assert send_resp.json()["status"] == "mock_sent"
    assert send_resp.json()["mode"] == "mock"


def test_template_rendering_with_jd_keywords_and_candidate_details() -> None:
    rendered = render_email_template(
        recruiter_name="Elena Vance",
        job_category="Java Developer C2C",
        location="Dallas, TX",
        jd_keywords=["Java", "Spring Boot", "PostgreSQL", "AWS"],
        candidate_name="Alex Rivera",
        candidate_role="Senior Java Developer",
        candidate_experience="7+ Years",
        candidate_location="Austin, TX",
        candidate_work_auth="USC",
        candidate_availability="Immediate",
    )
    assert "Java, Spring Boot, and PostgreSQL" in rendered.body
    assert "AWS" not in rendered.body
    assert "Candidate Profile (Alex Rivera):" in rendered.body
    assert "Work Auth: USC" in rendered.body
    assert rendered.body.endswith("Alex Rivera")


def test_gmail_settings_from_env_and_attachment_sanitization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GMAIL_EMAIL", "sender.test@gmail.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "abcd efgh ijkl mnop")
    monkeypatch.setenv("ADMIN_BCC_EMAIL", "admin@company-test.org")
    monkeypatch.delenv("SMTP_HOST", raising=False)
    monkeypatch.delenv("SMTP_USER", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    monkeypatch.delenv("EMAIL_FROM", raising=False)

    settings = EmailSettings.from_env()
    assert settings.mock_mode is True
    assert settings.smtp_enabled is False
    assert settings.smtp_host == "smtp.gmail.com"
    assert settings.smtp_user == "sender.test@gmail.com"
    assert settings.email_from == "sender.test@gmail.com"
    assert settings.admin_bcc_email == "admin@company-test.org"

    filename = sanitize_attachment_filename("José Álvarez-García!", timestamp=1700000000)
    assert filename == "Jose_Alvarez_Garcia_Resume_1700000000.pdf"


def test_smtp_starttls_587_with_attachment_cc_bcc_and_message_id(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    clients_dir = tmp_path / "clients"
    clients_dir.mkdir()
    pdf_file = clients_dir / "alex_resume.pdf"
    pdf_file.write_bytes(b"%PDF-1.4 dummy content")

    captured: dict[str, object] = {}

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: int = 15) -> None:
            captured["host"] = host
            captured["port"] = port

        def __enter__(self) -> FakeSMTP:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def starttls(self) -> None:
            captured["starttls"] = True

        def login(self, user: str, password: str) -> None:
            captured["login"] = (user, password)

        def send_message(self, msg: object) -> None:
            captured["msg"] = msg

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)

    settings = EmailSettings(
        mock_mode=False,
        smtp_enabled=True,
        smtp_host="smtp.gmail.com",
        smtp_port=587,
        smtp_user="sender@acme-staffing.com",
        smtp_password="app-password",
        email_from="sender@acme-staffing.com",
        admin_bcc_email="admin@acme-staffing.com",
    )

    result = send_email(
        recipient="recruiter@acme-staffing.com",
        subject="Regarding Java C2C",
        body="Hello, attached is my resume.",
        confirmed=True,
        settings=settings,
        cc=["lead@acme-staffing.com"],
        attachment_path="clients/alex_resume.pdf",
        attachment_candidate_name="Alex Rivera",
        clients_dir=clients_dir,
    )

    assert result.status == "sent"
    assert result.mode == "smtp"
    assert result.message_id is not None
    assert result.message_id.startswith("<")
    assert result.cc == ["lead@acme-staffing.com"]
    assert result.bcc == ["admin@acme-staffing.com"]
    assert result.attachment_filename is not None
    assert result.attachment_filename.startswith("Alex_Rivera_Resume_")
    assert captured["port"] == 587
    assert captured["starttls"] is True


def test_smtp_587_pre_send_failure_falls_back_to_465_ssl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, int]] = []

    class FailingStarttlsSMTP:
        def __init__(self, host: str, port: int, timeout: int = 15) -> None:
            calls.append(("smtp", port))

        def __enter__(self) -> FailingStarttlsSMTP:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def starttls(self) -> None:
            raise OSError("587 blocked")

    class WorkingSSL:
        def __init__(self, host: str, port: int, timeout: int = 15) -> None:
            calls.append(("ssl", port))

        def __enter__(self) -> WorkingSSL:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def login(self, user: str, password: str) -> None:
            return None

        def send_message(self, msg: object) -> None:
            calls.append(("sent_via_ssl", 465))

    monkeypatch.setattr(smtplib, "SMTP", FailingStarttlsSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", WorkingSSL)

    settings = EmailSettings(
        mock_mode=False,
        smtp_enabled=True,
        smtp_host="smtp.gmail.com",
        smtp_port=587,
        smtp_ssl_port=465,
        smtp_user="sender@acme-staffing.com",
        smtp_password="app-password",
        email_from="sender@acme-staffing.com",
    )

    result = send_email(
        recipient="recruiter@acme-staffing.com",
        subject="Subject",
        body="Body",
        confirmed=True,
        settings=settings,
    )
    assert result.status == "sent"
    assert calls == [("smtp", 587), ("ssl", 465), ("sent_via_ssl", 465)]


def test_smtp_uncertain_delivery_does_not_retry_on_465(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ssl_called = False

    class UncertainSMTP:
        def __init__(self, host: str, port: int, timeout: int = 15) -> None:
            pass

        def __enter__(self) -> UncertainSMTP:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def starttls(self) -> None:
            return None

        def login(self, user: str, password: str) -> None:
            return None

        def send_message(self, msg: object) -> None:
            raise TimeoutError("Socket timed out after DATA")

    class UnexpectedSSL:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            nonlocal ssl_called
            ssl_called = True

    monkeypatch.setattr(smtplib, "SMTP", UncertainSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", UnexpectedSSL)

    settings = EmailSettings(
        mock_mode=False,
        smtp_enabled=True,
        smtp_host="smtp.gmail.com",
        smtp_port=587,
        smtp_user="sender@acme-staffing.com",
        smtp_password="app-password",
        email_from="sender@acme-staffing.com",
    )

    with pytest.raises(EmailSendError) as exc_info:
        send_email(
            recipient="recruiter@acme-staffing.com",
            subject="Subject",
            body="Body",
            confirmed=True,
            settings=settings,
        )
    assert exc_info.value.uncertain_delivery is True
    assert ssl_called is False


def test_atomic_outreach_reservation_prevents_concurrent_duplicates(
    temp_db_session: Session,
    api_client: ASGITestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Direct reservations use temp_db_session, which is a different SQLite file than
    # the api_client database, so the candidate must be created in that same database.
    candidate = create_candidate(
        temp_db_session,
        {
            "slug": "concurrent_cand",
            "name": "Concurrent Cand",
            "email": "cand@acme-staffing.com",
            "primary_role": "Java Developer",
        },
    )
    candidate_id = candidate.id

    # Direct DB reservation blocks a second concurrent reservation.
    first = reserve_outreach(
        temp_db_session,
        recruiter_email="recruiter@acme-staffing.com",
        subject="Subject",
        candidate_id=candidate_id,
    )
    with pytest.raises(DuplicateOutreachError):
        reserve_outreach(
            temp_db_session,
            recruiter_email="RECRUITER@acme-staffing.com",
            subject="Subject",
            candidate_id=candidate_id,
        )

    # Releasing via 'failed' allows retry.
    finalize_outreach(temp_db_session, first.id, email_sent_status="failed")
    second = reserve_outreach(
        temp_db_session,
        recruiter_email="recruiter@acme-staffing.com",
        subject="Subject",
        candidate_id=candidate_id,
    )
    assert second.email_sent_status == "sending"

    # API send with uncertain SMTP outcome records 'uncertain' and blocks blind retry.
    monkeypatch.setenv("EMAIL_MOCK_MODE", "false")
    monkeypatch.setenv("SMTP_ENABLED", "true")
    monkeypatch.setenv("SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("EMAIL_FROM", "sender@acme-staffing.com")

    class TimeoutOnSendSMTP:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def __enter__(self) -> TimeoutOnSendSMTP:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def starttls(self) -> None:
            return None

        def send_message(self, _msg: object) -> None:
            raise TimeoutError("Timed out during send")

    monkeypatch.setattr(smtplib, "SMTP", TimeoutOnSendSMTP)

    api_cand_resp = api_client.post(
        "/api/candidates",
        json_body={
            "slug": "concurrent_cand",
            "name": "Concurrent Cand",
            "email": "cand@acme-staffing.com",
            "primary_role": "Java Developer",
        },
    )
    assert api_cand_resp.status_code == 201
    api_candidate_id = api_cand_resp.json()["id"]

    clients_dir = tmp_path / "clients"
    clients_dir.mkdir(exist_ok=True)
    app.dependency_overrides[get_clients_dir] = lambda: clients_dir
    try:
        err_resp = api_client.post(
            "/api/outreach/send",
            json_body={
                "recipient_email": "target@acme-staffing.com",
                "subject": "Java C2C",
                "body": "Hello",
                "confirmed": True,
                "candidate_id": api_candidate_id,
            },
        )
        assert err_resp.status_code == 500

        history = api_client.get(
            "/api/outreach/history",
            params={"candidate_id": api_candidate_id, "status": "uncertain"},
        )
        assert history.status_code == 200
        assert history.json()["total"] == 1

        retry_resp = api_client.post(
            "/api/outreach/send",
            json_body={
                "recipient_email": "target@acme-staffing.com",
                "subject": "Java C2C",
                "body": "Hello",
                "confirmed": True,
                "candidate_id": api_candidate_id,
            },
        )
        assert retry_resp.status_code == 409
    finally:
        app.dependency_overrides.pop(get_clients_dir, None)


def test_reserve_outreach_foreign_key_violation_is_not_reported_as_duplicate(
    temp_db_session: Session,
) -> None:
    with pytest.raises(DatabaseServiceError) as exc_info:
        reserve_outreach(
            temp_db_session,
            recruiter_email="recruiter@acme-staffing.com",
            subject="Subject",
            candidate_id=424242,
        )
    assert not isinstance(exc_info.value, DuplicateOutreachError)
    assert list_outreach_history(temp_db_session, candidate_id=424242) == []


def test_sqlite_foreign_keys_enabled_and_legacy_lead_backfill(tmp_path: Path) -> None:
    db_path = tmp_path / "fk_migration.db"
    engine = create_db_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        fk_status = conn.execute(text("PRAGMA foreign_keys")).scalar()
        assert fk_status == 1

        conn.execute(
            text(
                """
                CREATE TABLE leads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    post_id VARCHAR(128),
                    post_url VARCHAR(512) UNIQUE,
                    recruiter_name VARCHAR(255),
                    recruiter_email VARCHAR(255),
                    company VARCHAR(255),
                    job_category VARCHAR(100) NOT NULL,
                    location VARCHAR(255),
                    post_content TEXT,
                    posted_at VARCHAR(64),
                    created_at DATETIME NOT NULL
                )
                """
            )
        )
        conn.execute(
            text(
                "INSERT INTO leads (post_id, job_category, created_at) "
                "VALUES ('old-1', 'C2C', '2026-12-01 00:00:00')"
            )
        )

    init_db(engine)
    with engine.begin() as conn:
        status_val = conn.execute(
            text("SELECT email_sent_status FROM leads WHERE post_id = 'old-1'")
        ).scalar()
        assert status_val == "pending"
    engine.dispose()


def test_real_send_throttle_defaults_to_three_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("EMAIL_THROTTLE_SECONDS", raising=False)
    assert DeliveryLimitSettings.from_env().real_throttle_seconds == 3.0
    assert DEFAULT_REAL_THROTTLE_SECONDS == 3.0

    monkeypatch.setenv("EMAIL_THROTTLE_SECONDS", "0.5")
    assert DeliveryLimitSettings.from_env().real_throttle_seconds == 0.5
    monkeypatch.setenv("EMAIL_THROTTLE_SECONDS", "999")
    assert DeliveryLimitSettings.from_env().real_throttle_seconds == 60.0


def test_real_send_throttle_spaces_concurrent_dispatch() -> None:
    clock = {"now": 0.0}
    sleeps: list[float] = []

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds

    def wait() -> None:
        throttle_real_send(3.0, sleep_fn=fake_sleep, monotonic=lambda: clock["now"])

    # Concurrent approvals share the gate: only the later one waits the window.
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: wait(), range(2)))

    assert sleeps == [3.0]


def test_default_cc_and_bcc_are_configurable_and_visible() -> None:
    settings = EmailSettings(
        mock_mode=True,
        candidate_cc_enabled=True,
        team_lead_cc_email="lead@acme-staffing.com",
        admin_bcc_email="admin@acme-staffing.com",
    )

    assert resolve_default_cc(
        settings,
        candidate_email="alex.rivera@acme-staffing.com",
        recipient="recruiter@acme-staffing.com",
    ) == ["alex.rivera@acme-staffing.com", "lead@acme-staffing.com"]
    assert resolve_default_bcc(settings) == ["admin@acme-staffing.com"]

    # Fictional candidate or recipient-identical addresses are never auto-CC'd.
    assert resolve_default_cc(
        settings,
        candidate_email="alex@fictional.example",
        recipient="recruiter@acme-staffing.com",
    ) == ["lead@acme-staffing.com"]
    assert resolve_default_cc(
        settings,
        candidate_email="recruiter@acme-staffing.com",
        recipient="recruiter@acme-staffing.com",
    ) == ["lead@acme-staffing.com"]

    disabled = settings.model_copy(update={"candidate_cc_enabled": False})
    assert resolve_default_cc(
        disabled,
        candidate_email="alex.rivera@acme-staffing.com",
        recipient="recruiter@acme-staffing.com",
    ) == ["lead@acme-staffing.com"]
    assert resolve_default_bcc(EmailSettings()) == []


def test_cc_settings_load_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CC_CANDIDATE", "false")
    monkeypatch.setenv("TEAM_LEAD_CC_EMAIL", "lead@acme-staffing.com")
    settings = EmailSettings.from_env()
    assert settings.candidate_cc_enabled is False
    assert settings.team_lead_cc_email == "lead@acme-staffing.com"

    monkeypatch.setenv("CC_CANDIDATE", "true")
    assert EmailSettings.from_env().candidate_cc_enabled is True


def test_email_preview_lists_cc_and_bcc_before_approval(
    api_client: ASGITestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEAM_LEAD_CC_EMAIL", "lead@acme-staffing.com")
    monkeypatch.setenv("ADMIN_BCC_EMAIL", "admin@acme-staffing.com")
    monkeypatch.delenv("CC_CANDIDATE", raising=False)

    candidate_resp = api_client.post(
        "/api/candidates",
        json_body={
            "slug": "cc_preview_cand",
            "name": "Casey Cruz",
            "email": "casey@acme-staffing.com",
            "primary_role": "Java Developer",
        },
    )
    assert candidate_resp.status_code == 201
    candidate_id = candidate_resp.json()["id"]

    import_resp = api_client.post(
        "/api/leads/import",
        json_body={
            "leads": [
                {
                    "post_id": "cc-preview-1",
                    "recruiter_name": "Elena Vance",
                    "recruiter_email": "elena@northstar-staffing.com",
                    "company": "Northstar",
                    "job_category": "Java Developer C2C",
                    "location": "Dallas, TX",
                }
            ]
        },
    )
    assert import_resp.status_code == 201
    lead_id = import_resp.json()["inserted_ids"][0]

    preview = api_client.post(
        "/api/outreach/preview",
        json_body={"lead_id": lead_id, "candidate_id": candidate_id},
    )
    assert preview.status_code == 200
    data = preview.json()
    assert data["recipient_email"] == "elena@northstar-staffing.com"
    assert data["cc"] == ["casey@acme-staffing.com", "lead@acme-staffing.com"]
    assert data["bcc"] == ["admin@acme-staffing.com"]

