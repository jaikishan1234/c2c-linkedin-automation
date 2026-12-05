import smtplib

import pytest

from services.email_service import EmailSettings, EmailValidationError, send_email
from tests.conftest import ASGITestClient


def test_end_to_end_pipeline_to_mock_outreach(
    api_client: ASGITestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify full flow: sample load -> filter/extract -> SQLite -> API -> preview -> mock send."""
    def _fail_smtp(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("smtplib.SMTP must never be called during mock integration tests")

    monkeypatch.setattr(smtplib, "SMTP", _fail_smtp)

    # 1-3. Run sample-data pipeline and persist into isolated temporary SQLite DB.
    run_payload = {
        "include_keywords": ["Java", "C2C"],
        "exclude_keywords": ["No C2C"],
        "max_age_hours": 24,
        "us_only": True,
        "reference_time": "2026-12-05T01:00:00Z",
    }
    first_run = api_client.post("/api/pipeline/run", json_body=run_payload)
    assert first_run.status_code == 200
    first_data = first_run.json()
    assert first_data["extracted_count"] > 0
    assert first_data["inserted_count"] == first_data["extracted_count"]
    assert first_data["duplicate_count"] == 0

    # Verify duplicate posts are not inserted again on re-run.
    second_run = api_client.post("/api/pipeline/run", json_body=run_payload)
    assert second_run.status_code == 200
    second_data = second_run.json()
    assert second_data["inserted_count"] == 0
    assert second_data["duplicate_count"] == first_data["extracted_count"]

    # 4. Retrieve persisted leads through FastAPI.
    list_resp = api_client.get("/api/leads")
    assert list_resp.status_code == 200
    leads = list_resp.json()["items"]
    assert len(leads) == first_data["inserted_count"]

    eligible_lead = next(lead for lead in leads if lead["recruiter_email"] is not None)
    missing_info_lead = next(lead for lead in leads if lead["post_id"] == "fict-012")
    assert missing_info_lead["recruiter_name"] is None
    assert missing_info_lead["recruiter_email"] is None
    assert missing_info_lead["company"] is None

    detail_resp = api_client.get(f"/api/leads/{eligible_lead['id']}")
    assert detail_resp.status_code == 200
    assert detail_resp.json()["id"] == eligible_lead["id"]

    # 5. Generate email previews for eligible and missing-email leads.
    eligible_preview_resp = api_client.post(
        "/api/outreach/preview",
        json_body={"lead_id": eligible_lead["id"], "sender_name": "Alex Rivera"},
    )
    assert eligible_preview_resp.status_code == 200
    eligible_preview = eligible_preview_resp.json()
    assert eligible_preview["is_valid_recipient"] is True
    assert "Alex Rivera" in eligible_preview["body"]

    missing_preview_resp = api_client.post(
        "/api/outreach/preview",
        json_body={"lead_id": missing_info_lead["id"]},
    )
    assert missing_preview_resp.status_code == 200
    missing_preview = missing_preview_resp.json()
    assert missing_preview["is_valid_recipient"] is False
    assert "Hi Hiring Team," in missing_preview["body"]

    # Explicit confirmation is required before sending.
    unconfirmed_send = api_client.post(
        "/api/outreach/send",
        json_body={
            "recipient_email": eligible_preview["recipient_email"],
            "subject": eligible_preview["subject"],
            "body": eligible_preview["body"],
            "confirmed": False,
        },
    )
    assert unconfirmed_send.status_code == 400

    # Missing email cannot be sent.
    missing_send = api_client.post(
        "/api/outreach/send",
        json_body={
            "recipient_email": missing_preview["recipient_email"],
            "subject": missing_preview["subject"],
            "body": missing_preview["body"],
            "confirmed": True,
        },
    )
    assert missing_send.status_code == 400

    # 6. Simulate email sending in mock mode.
    mock_send = api_client.post(
        "/api/outreach/send",
        json_body={
            "recipient_email": eligible_preview["recipient_email"],
            "subject": eligible_preview["subject"],
            "body": eligible_preview["body"],
            "confirmed": True,
        },
    )
    assert mock_send.status_code == 200
    mock_data = mock_send.json()
    assert mock_data["status"] == "mock_sent"
    assert mock_data["mode"] == "mock"

    # Safeguard: .example addresses cannot be sent even if SMTP is enabled.
    with pytest.raises(EmailValidationError, match="fictional or placeholder"):
        send_email(
            recipient=eligible_preview["recipient_email"],
            subject=eligible_preview["subject"],
            body=eligible_preview["body"],
            confirmed=True,
            settings=EmailSettings(
                mock_mode=False,
                smtp_enabled=True,
                smtp_host="smtp.invalid",
                email_from="sender@acme-staffing.com",
            ),
        )
