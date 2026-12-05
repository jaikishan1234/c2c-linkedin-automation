import smtplib

import pytest

from services.email_service import (
    EmailSettings,
    EmailValidationError,
    is_fictional_or_placeholder_email,
    is_valid_email_syntax,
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
