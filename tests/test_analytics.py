"""Phase 10 analytics: funnel metrics, dark HTML report, and safe CSV exports."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from database.models import Lead, OutreachHistory
from database.service import LeadInput, create_candidate, record_outreach, save_leads
from services.analytics import (
    build_analytics,
    build_analytics_report_html,
    build_leads_csv,
    build_outreach_csv,
    csv_safe,
    export_leads_csv,
    export_outreach_csv,
)
from tests.conftest import ASGITestClient

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def _make_candidate(db: Session, slug: str) -> int:
    candidate = create_candidate(
        db,
        {
            "slug": slug,
            "name": f"Candidate {slug}",
            "email": f"{slug}@acme-staffing.com",
            "primary_role": "Java Developer",
            "search_roles": ["Java Developer"],
        },
    )
    return int(candidate.id)


def _make_leads(db: Session) -> None:
    save_leads(
        db,
        [
            LeadInput(
                post_id="analytics-1",
                post_url="https://example.com/posts/analytics-1",
                recruiter_name="Elena Vance",
                recruiter_email="elena.vance@northstar-fictional.example",
                company="Northstar (Fictional)",
                job_category="Java Developer C2C",
                role="Senior Java Developer",
                location="Dallas, TX",
                post_content="Java 17, Spring Boot, C2C only.",
            ),
            LeadInput(
                post_id="analytics-2",
                post_url="https://example.com/posts/analytics-2",
                recruiter_name="Elena Vance",
                recruiter_email="ELENA.VANCE@northstar-fictional.example",
                job_category="Java Developer C2C",
                role="Java Developer",
                location="Austin, TX",
                post_content="Kafka, Kubernetes, C2C.",
            ),
            LeadInput(
                post_id="analytics-3",
                post_url="https://example.com/posts/analytics-3",
                recruiter_name=None,
                recruiter_email=None,
                job_category="Java Developer C2C",
                post_content="No recruiter email available.",
            ),
        ],
    )


def _record(
    db: Session,
    *,
    candidate_id: int | None,
    email: str,
    status: str,
    replied: int = 0,
    followup_count: int = 0,
) -> OutreachHistory:
    record = record_outreach(
        db,
        recruiter_email=email,
        subject="Regarding Java C2C",
        email_sent_status=status,
        candidate_id=candidate_id,
        candidate_name="Candidate",
    )
    record.replied = replied
    record.followup_count = followup_count
    db.commit()
    return record


def test_empty_analytics_is_zero_safe(temp_db_session: Session) -> None:
    summary = build_analytics(temp_db_session, now=NOW)

    assert summary.leads_total == 0
    assert summary.leads_with_email == 0
    assert summary.unique_recruiters == 0
    assert summary.real.sent == 0
    assert summary.real.failed == 0
    assert summary.real.uncertain == 0
    assert summary.real.followups == 0
    assert summary.real.replies == 0
    assert summary.real.reply_rate == 0.0
    assert summary.simulated.sends == 0
    assert summary.simulated.reply_rate == 0.0
    assert summary.candidates == []
    assert summary.daily_delivery is not None
    assert summary.daily_delivery.real_sent == 0

    # Empty datasets still produce a valid report and header-only CSVs.
    html = build_analytics_report_html(summary)
    assert "C2C Outreach Analytics" in html
    assert "No outreach activity recorded yet." in html
    assert build_leads_csv(temp_db_session).strip().startswith("recruiter_name")
    assert len(build_leads_csv(temp_db_session).strip().splitlines()) == 1


def test_analytics_separates_real_and_simulated_deliveries(temp_db_session: Session) -> None:
    candidate_id = _make_candidate(temp_db_session, "analytics_cand")
    _make_leads(temp_db_session)

    _record(
        temp_db_session,
        candidate_id=candidate_id,
        email="real-one@agency.example",
        status="sent",
        replied=1,
        followup_count=1,
    )
    _record(
        temp_db_session,
        candidate_id=candidate_id,
        email="real-two@agency.example",
        status="sent",
    )
    _record(
        temp_db_session,
        candidate_id=candidate_id,
        email="failed@agency.example",
        status="failed",
    )
    _record(
        temp_db_session,
        candidate_id=candidate_id,
        email="uncertain@agency.example",
        status="uncertain",
    )
    _record(
        temp_db_session,
        candidate_id=candidate_id,
        email="mock-one@agency.example",
        status="mock_sent",
    )
    _record(
        temp_db_session,
        candidate_id=candidate_id,
        email="mock-two@agency.example",
        status="mock_sent",
        replied=0,
    )

    summary = build_analytics(temp_db_session, now=NOW)

    assert summary.leads_total == 3
    assert summary.leads_with_email == 2
    # 1 unique lead email + 6 distinct outreach recipients.
    assert summary.unique_recruiters == 7

    assert summary.real.sent == 2
    assert summary.real.failed == 1
    assert summary.real.uncertain == 1
    assert summary.real.followups == 1
    assert summary.real.replies == 1
    assert summary.real.reply_rate == 50.0

    # Simulated sends never pollute real delivery statistics.
    assert summary.simulated.sends == 2
    assert summary.simulated.replies == 0
    assert summary.simulated.reply_rate == 0.0

    assert len(summary.candidates) == 1
    row = summary.candidates[0]
    assert row.candidate_id == candidate_id
    assert row.real.sent == 2
    assert row.simulated.sends == 2


def test_analytics_candidate_scope_filters_outreach_only(temp_db_session: Session) -> None:
    candidate_a = _make_candidate(temp_db_session, "scope_a")
    candidate_b = _make_candidate(temp_db_session, "scope_b")
    _make_leads(temp_db_session)
    _record(temp_db_session, candidate_id=candidate_a, email="a@agency.example", status="sent")
    _record(temp_db_session, candidate_id=candidate_b, email="b1@agency.example", status="sent")
    _record(temp_db_session, candidate_id=candidate_b, email="b2@agency.example", status="sent")

    overall = build_analytics(temp_db_session, now=NOW)
    scoped = build_analytics(temp_db_session, candidate_id=candidate_a, now=NOW)

    assert overall.real.sent == 3
    assert len(overall.candidates) == 2
    assert scoped.real.sent == 1
    assert scoped.scope == "Candidate scope_a"
    assert [row.candidate_id for row in scoped.candidates] == [candidate_a]
    # Leads are stored globally, so lead totals remain visible in a scoped view.
    assert scoped.leads_total == 3


def test_html_report_is_dark_themed_and_escapes_untrusted_content(
    temp_db_session: Session,
) -> None:
    candidate = create_candidate(
        temp_db_session,
        {
            "slug": "escape_cand",
            "name": "<script>alert('xss')</script>",
            "email": "escape.cand@acme-staffing.com",
            "primary_role": "Java Developer",
            "search_roles": ["Java Developer"],
        },
    )
    candidate_id = int(candidate.id)
    save_leads(
        temp_db_session,
        [
            LeadInput(
                post_id="escape-1",
                post_url="https://example.com/posts/escape-1",
                recruiter_name="<script>alert('xss')</script>",
                recruiter_email="escape@agency.example",
                job_category="Java Developer C2C",
                post_content="<img src=x onerror=alert(1)>",
            )
        ],
    )
    _record(
        temp_db_session,
        candidate_id=candidate_id,
        email="escape@agency.example",
        status="sent",
    )

    html = build_analytics_report_html(build_analytics(temp_db_session, now=NOW))

    assert "--bg: #0b1220" in html
    assert "<script>alert('xss')</script>" not in html
    assert "&lt;script&gt;alert" in html
    assert "<img src=x" not in html


def test_csv_exports_match_company_schema_and_block_formula_injection(
    temp_db_session: Session,
) -> None:
    candidate_id = _make_candidate(temp_db_session, "csv_cand")
    save_leads(
        temp_db_session,
        [
            LeadInput(
                post_id="csv-1",
                post_url="https://example.com/posts/csv-1",
                recruiter_name="=cmd|' /C calc'!A0",
                recruiter_email="+1@agency.example",
                company="Formula Corp",
                job_category="Java Developer C2C",
                role="Java Developer",
                location="Dallas, TX",
                post_content="@SUM(1+1)",
            )
        ],
    )
    record = record_outreach(
        temp_db_session,
        recruiter_email="+1@agency.example",
        subject="=HYPERLINK(\"http://evil\")",
        email_sent_status="sent",
        candidate_id=candidate_id,
        candidate_name="@candidate",
        message_id="<csv-thread@agency.example>",
    )

    all_leads = list(temp_db_session.scalars(select(Lead)).all())
    leads_csv = export_leads_csv(
        [lead for lead in all_leads if (lead.post_url or "").endswith("csv-1")]
    )
    outreach_csv = export_outreach_csv([record])

    lead_rows = list(csv.reader(io.StringIO(leads_csv)))
    assert lead_rows[0] == [
        "recruiter_name",
        "recruiter_email",
        "role",
        "post_url",
        "job_description",
        "email_sent_status",
        "timestamp",
    ]
    assert lead_rows[1][0].startswith("'=cmd")
    assert lead_rows[1][1].startswith("'+1")
    assert lead_rows[1][4].startswith("'@SUM")
    assert lead_rows[1][3] == "https://example.com/posts/csv-1"

    outreach_rows = list(csv.reader(io.StringIO(outreach_csv)))
    assert outreach_rows[0] == [
        "recruiter_name",
        "recruiter_email",
        "role",
        "post_url",
        "candidate",
        "email_sent_status",
        "timestamp",
        "subject",
        "message_id",
        "followup_count",
        "last_followup_at",
    ]
    assert outreach_rows[1][7].startswith("'=HYPERLINK")
    assert outreach_rows[1][4].startswith("'@candidate")
    assert outreach_rows[1][8] == "<csv-thread@agency.example>"

    assert csv_safe("safe value") == "safe value"
    assert csv_safe(None) == ""
    assert csv_safe(3) == "3"


def test_analytics_api_endpoints_cover_metrics_report_and_exports(
    api_client: ASGITestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EMAIL_MOCK_MODE", "true")
    monkeypatch.setenv("SMTP_ENABLED", "false")

    candidate_resp = api_client.post(
        "/api/candidates",
        json_body={
            "slug": "api_analytics",
            "name": "API Analytics",
            "email": "api.analytics@acme-staffing.com",
            "primary_role": "Java Developer",
            "search_roles": ["Java Developer"],
        },
    )
    assert candidate_resp.status_code == 201
    candidate_id = candidate_resp.json()["id"]

    import_resp = api_client.post(
        "/api/leads/import",
        json_body={
            "leads": [
                {
                    "post_id": "api-analytics-1",
                    "post_url": "https://example.com/posts/api-analytics-1",
                    "recruiter_name": "API Recruiter",
                    "recruiter_email": "api.recruiter@agency.example",
                    "job_category": "Java Developer C2C",
                    "role": "Java Developer",
                }
            ]
        },
    )
    assert import_resp.status_code == 201

    send_resp = api_client.post(
        "/api/outreach/send",
        json_body={
            "recipient_email": "api.recruiter@agency.example",
            "subject": "Regarding Java C2C",
            "body": "Hello from the analytics API test.",
            "confirmed": True,
            "candidate_id": candidate_id,
        },
    )
    assert send_resp.status_code == 200
    assert send_resp.json()["status"] == "mock_sent"

    analytics_resp = api_client.get("/api/analytics")
    assert analytics_resp.status_code == 200
    payload = analytics_resp.json()
    assert payload["leads_total"] == 1
    assert payload["unique_recruiters"] == 1
    assert payload["real"]["sent"] == 0
    assert payload["simulated"]["sends"] == 1
    assert payload["daily_delivery"]["real_sent"] == 0

    scoped_resp = api_client.get("/api/analytics", params={"candidate_id": candidate_id})
    assert scoped_resp.status_code == 200
    assert scoped_resp.json()["scope"] == "API Analytics"

    report_resp = api_client.get("/api/analytics/report.html")
    assert report_resp.status_code == 200
    assert report_resp.headers["content-type"].startswith("text/html")
    assert "analytics_report.html" in report_resp.headers["content-disposition"]
    assert "<!DOCTYPE html>" in report_resp.text
    assert "#0b1220" in report_resp.text

    leads_export = api_client.get("/api/analytics/export/leads.csv")
    assert leads_export.status_code == 200
    assert leads_export.headers["content-type"].startswith("text/csv")
    assert "recruiters.csv" in leads_export.headers["content-disposition"]
    assert leads_export.text.startswith("recruiter_name,")

    outreach_export = api_client.get("/api/analytics/export/outreach.csv")
    assert outreach_export.status_code == 200
    assert "email_sent_history.csv" in outreach_export.headers["content-disposition"]
    assert "mock_sent" in outreach_export.text
