from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from database.connection import create_db_engine, init_db
from database.models import Lead
from database.service import (
    DatabaseServiceError,
    DuplicateOutreachError,
    create_candidate,
    is_duplicate_outreach,
    list_outreach_history,
    record_outreach,
    save_leads,
)
from routes.schemas import LeadResponse
from services.extraction import ExtractedLead
from tests.conftest import ASGITestClient


def test_sqlite_migration_preserves_legacy_leads_and_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_leads.db"
    engine = create_db_engine(f"sqlite:///{db_path}")

    with engine.begin() as conn:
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
                """
                INSERT INTO leads (
                    post_id, post_url, recruiter_name, recruiter_email,
                    company, job_category, location, post_content, posted_at, created_at
                ) VALUES (
                    'legacy-1', 'https://example.com/posts/legacy-1', 'Elena Vance',
                    'elena@example.com', 'Northstar', 'Java Developer C2C',
                    'Dallas, TX', 'Java Spring Boot C2C', '2026-12-01T10:00:00Z',
                    '2026-12-01 10:05:00'
                )
                """
            )
        )

    # Run init_db twice to verify idempotency.
    init_db(engine)
    init_db(engine)

    with engine.begin() as conn:
        columns = {row[1] for row in conn.execute(text("PRAGMA table_info(leads)")).fetchall()}
        tables = {
            row[0]
            for row in conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table'")
            ).fetchall()
        }

    assert {"role", "email_sent_status", "jd_keywords"}.issubset(columns)
    assert {"leads", "candidates", "outreach_history"}.issubset(tables)

    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    with SessionLocal() as session:
        legacy_row = session.get(Lead, 1)
        assert legacy_row is not None
        assert legacy_row.post_id == "legacy-1"
        serialized = LeadResponse.model_validate(legacy_row)
        assert serialized.jd_keywords == []

    engine.dispose()


def test_save_leads_persists_jd_keywords(temp_db_session: Session) -> None:
    extracted = ExtractedLead(
        post_id="kw-1",
        recruiter_name="Marcus Cole",
        email="marcus@example.com",
        job_category="Java Developer C2C",
        post_url="https://example.com/posts/kw-1",
        post_content="Senior Java Developer with Spring Boot and PostgreSQL.",
        jd_keywords=["Java", "Spring Boot", "PostgreSQL"],
        is_fictional=True,
    )
    result = save_leads(temp_db_session, [extracted])
    assert result.inserted_count == 1

    stored = temp_db_session.get(Lead, result.inserted_ids[0])
    assert stored is not None
    assert stored.jd_keywords == ["Java", "Spring Boot", "PostgreSQL"]
    assert stored.email_sent_status == "pending"


def test_candidate_specific_normalized_dedup_and_mock_distinction(
    temp_db_session: Session,
) -> None:
    cand_a = create_candidate(
        temp_db_session,
        {
            "slug": "cand_a",
            "name": "Candidate A",
            "email": "canda@fictional.example",
            "primary_role": "Java Developer",
        },
    )
    cand_b = create_candidate(
        temp_db_session,
        {
            "slug": "cand_b",
            "name": "Candidate B",
            "email": "candb@fictional.example",
            "primary_role": "Python Developer",
        },
    )

    # Simulated mock send is recorded as 'mock_sent' and does not count as real 'sent'.
    mock_rec = record_outreach(
        temp_db_session,
        recruiter_email="  Recruiter@Agency.Example ",
        subject="Mock Subject",
        email_sent_status="mock_sent",
        candidate_id=cand_a.id,
    )
    assert mock_rec.recruiter_email == "recruiter@agency.example"
    assert mock_rec.email_sent_status == "mock_sent"
    assert (
        is_duplicate_outreach(
            temp_db_session,
            candidate_id=cand_a.id,
            recruiter_email="RECRUITER@agency.example",
            include_mock=False,
        )
        is False
    )
    assert (
        is_duplicate_outreach(
            temp_db_session,
            candidate_id=cand_a.id,
            recruiter_email="RECRUITER@agency.example",
            include_mock=True,
        )
        is True
    )

    # Real send is allowed after mock_sent, then blocks duplicate real sends for Candidate A.
    sent_rec = record_outreach(
        temp_db_session,
        recruiter_email="recruiter@agency.example",
        subject="Real Subject",
        email_sent_status="sent",
        candidate_id=cand_a.id,
        message_id="<msg-123@gmail.com>",
    )
    assert sent_rec.message_id == "<msg-123@gmail.com>"

    with pytest.raises(DuplicateOutreachError):
        record_outreach(
            temp_db_session,
            recruiter_email="RECRUITER@AGENCY.EXAMPLE",
            subject="Duplicate Subject",
            email_sent_status="sent",
            candidate_id=cand_a.id,
        )

    # Candidate B can still reach out to the same recruiter email.
    cand_b_rec = record_outreach(
        temp_db_session,
        recruiter_email="recruiter@agency.example",
        subject="Candidate B Subject",
        email_sent_status="sent",
        candidate_id=cand_b.id,
    )
    assert cand_b_rec.candidate_id == cand_b.id
    assert len(list_outreach_history(temp_db_session, candidate_id=cand_a.id)) == 2


def test_record_outreach_foreign_key_violation_is_not_reported_as_duplicate(
    temp_db_session: Session,
) -> None:
    with pytest.raises(DatabaseServiceError) as exc_info:
        record_outreach(
            temp_db_session,
            recruiter_email="recruiter@agency.example",
            subject="Subject",
            email_sent_status="sent",
            candidate_id=424242,
        )
    assert not isinstance(exc_info.value, DuplicateOutreachError)
    assert list_outreach_history(temp_db_session, candidate_id=424242) == []


def test_outreach_history_api_and_mock_workflow(api_client: ASGITestClient) -> None:
    cand_resp = api_client.post(
        "/api/candidates",
        json_body={
            "slug": "elena_client",
            "name": "Elena Client",
            "email": "elena.client@fictional.example",
            "primary_role": "Java Developer",
        },
    )
    assert cand_resp.status_code == 201
    candidate_id = cand_resp.json()["id"]

    lead_resp = api_client.post(
        "/api/leads/import",
        json_body={
            "leads": [
                {
                    "post_url": "https://example.com/posts/oh-1",
                    "recruiter_name": "Marcus Cole",
                    "recruiter_email": "Marcus@Northstar-Fictional.example",
                    "job_category": "Java Developer C2C",
                    "jd_keywords": ["Java", "Spring Boot"],
                }
            ]
        },
    )
    assert lead_resp.status_code == 201
    lead_id = lead_resp.json()["inserted_ids"][0]

    send_resp = api_client.post(
        "/api/outreach/send",
        json_body={
            "recipient_email": "Marcus@Northstar-Fictional.example",
            "subject": "Regarding Java Developer C2C",
            "body": "Hi Marcus, sharing my profile.",
            "confirmed": True,
            "lead_id": lead_id,
            "candidate_id": candidate_id,
        },
    )
    assert send_resp.status_code == 200
    send_data = send_resp.json()
    assert send_data["status"] == "mock_sent"
    assert send_data["mode"] == "mock"
    outreach_id = send_data["outreach_id"]
    assert outreach_id is not None

    # Second mock send for same candidate + normalized email is blocked.
    dup_resp = api_client.post(
        "/api/outreach/send",
        json_body={
            "recipient_email": "marcus@northstar-fictional.example",
            "subject": "Regarding Java Developer C2C",
            "body": "Duplicate attempt.",
            "confirmed": True,
            "lead_id": lead_id,
            "candidate_id": candidate_id,
        },
    )
    assert dup_resp.status_code == 409

    history_resp = api_client.get(
        "/api/outreach/history",
        params={"candidate_id": candidate_id, "status": "mock_sent"},
    )
    assert history_resp.status_code == 200
    history_data = history_resp.json()
    assert history_data["total"] == 1
    item = history_data["items"][0]
    assert item["recruiter_email"] == "marcus@northstar-fictional.example"
    assert item["candidate"] == "Elena Client"
    assert item["followup_count"] == 0
    assert item["replied"] == 0

    detail_resp = api_client.get(f"/api/outreach/history/{outreach_id}")
    assert detail_resp.status_code == 200
    assert detail_resp.json()["lead_id"] == lead_id

    assert api_client.get("/api/outreach/history/99999").status_code == 404
