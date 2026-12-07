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


def test_phase10_sample_workflow_analytics_report_csv_and_batch(
    api_client: ASGITestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify the Phase 10 analytics, exports, and safe batch workflow end to end."""

    def _fail_smtp(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("No real SMTP connection may be attempted in the sample workflow")

    monkeypatch.setattr(smtplib, "SMTP", _fail_smtp)
    monkeypatch.setattr(smtplib, "SMTP_SSL", _fail_smtp)
    monkeypatch.setenv("EMAIL_MOCK_MODE", "true")
    monkeypatch.setenv("SMTP_ENABLED", "false")

    pipeline = api_client.post(
        "/api/pipeline/run",
        json_body={
            "include_keywords": ["Java", "C2C"],
            "exclude_keywords": ["No C2C"],
            "max_age_hours": 24,
            "reference_time": "2026-12-05T01:00:00Z",
        },
    )
    assert pipeline.status_code == 200
    assert pipeline.json()["inserted_count"] > 0

    candidate_resp = api_client.post(
        "/api/candidates",
        json_body={
            "slug": "phase10_cand",
            "name": "Phase Ten Candidate",
            "email": "phase10@acme-staffing.com",
            "primary_role": "Java Developer",
            "search_roles": ["Java Developer"],
            "exclusion_keywords": ["Kafka"],
        },
    )
    assert candidate_resp.status_code == 201
    candidate_id = candidate_resp.json()["id"]

    # Batch dry run uses candidate-specific roles/exclusions and never sends email.
    batch_resp = api_client.post(
        "/api/pipeline/batch",
        json_body={
            "candidate_ids": [candidate_id],
            "dry_run": True,
            "max_age_hours": 1000,
        },
    )
    assert batch_resp.status_code == 200
    batch = batch_resp.json()
    assert batch["mode"] == "dry_run"
    assert batch["real_dispatch_blocked"] is True
    assert batch["candidates"][0]["status"] == "dry_run"
    assert batch["candidates"][0]["exclusion_keywords"] == ["Kafka"]

    analytics_resp = api_client.get("/api/analytics")
    assert analytics_resp.status_code == 200
    analytics = analytics_resp.json()
    assert analytics["leads_total"] > 0
    assert analytics["real"]["sent"] == 0
    assert analytics["simulated"]["sends"] == 0

    report_resp = api_client.get("/api/analytics/report.html")
    assert report_resp.status_code == 200
    assert "analytics_report.html" in report_resp.headers["content-disposition"]
    assert "--bg: #0b1220" in report_resp.text

    leads_csv = api_client.get("/api/analytics/export/leads.csv")
    assert leads_csv.status_code == 200
    assert leads_csv.text.startswith("recruiter_name,recruiter_email,role,post_url,job_description,")
    assert len(leads_csv.text.strip().splitlines()) == analytics["leads_total"] + 1

    outreach_csv = api_client.get("/api/analytics/export/outreach.csv")
    assert outreach_csv.status_code == 200
    assert len(outreach_csv.text.strip().splitlines()) == 1  # header only, no sends yet

    # Simulated single outreach keeps real delivery counters at zero.
    leads = api_client.get("/api/leads").json()["items"]
    eligible_lead = next(lead for lead in leads if lead["recruiter_email"])
    preview = api_client.post(
        "/api/outreach/preview",
        json_body={"lead_id": eligible_lead["id"], "candidate_id": candidate_id},
    ).json()
    send_resp = api_client.post(
        "/api/outreach/send",
        json_body={
            "recipient_email": preview["recipient_email"],
            "subject": preview["subject"],
            "body": preview["body"],
            "confirmed": True,
            "lead_id": eligible_lead["id"],
            "candidate_id": candidate_id,
        },
    )
    assert send_resp.status_code == 200
    assert send_resp.json()["status"] == "mock_sent"

    updated = api_client.get("/api/analytics").json()
    assert updated["simulated"]["sends"] == 1
    assert updated["real"]["sent"] == 0
    assert updated["daily_delivery"]["real_sent"] == 0

    outreach_csv = api_client.get("/api/analytics/export/outreach.csv")
    assert "mock_sent" in outreach_csv.text

    # Follow-ups still require a real 'sent' record, so nothing is eligible yet.
    followups = api_client.get("/api/outreach/followups/eligible")
    assert followups.status_code == 200
    assert followups.json()["total"] == 0
