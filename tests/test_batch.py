"""Phase 10 batch processing, daily delivery limits, and legacy migration checks."""

from __future__ import annotations

import smtplib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from database.connection import create_db_engine, init_db
from database.models import Candidate, OutreachHistory
from database.service import create_candidate
from services.analytics import build_analytics
from services.batch_runner import BatchConfirmationError, run_batch
from services.delivery_limits import (
    DeliveryLimitExceededError,
    claim_daily_delivery,
    daily_delivery_usage,
    release_daily_delivery,
)
from services.email_service import EmailSettings
from tests.conftest import ASGITestClient

NOW = datetime(2026, 12, 5, 1, 0, tzinfo=timezone.utc)  # matches sample post timestamps


def _candidate(
    db: Session,
    slug: str,
    *,
    exclusions: list[str] | None = None,
    resumes: list[str] | None = None,
) -> int:
    candidate = create_candidate(
        db,
        {
            "slug": slug,
            "name": f"Candidate {slug}",
            "email": f"{slug}@acme-staffing.com",
            "primary_role": "Java Developer",
            "search_roles": ["Java Developer"],
            "exclusion_keywords": exclusions or [],
            "resume_candidates": resumes or [],
        },
    )
    return int(candidate.id)


def _outreach_rows(db: Session) -> list[OutreachHistory]:
    return list(db.scalars(select(OutreachHistory)).all())


def test_dry_run_batch_prepares_drafts_without_records(temp_db_session: Session) -> None:
    restricted = _candidate(temp_db_session, "batch_restricted", exclusions=["Kafka"])
    open_candidate = _candidate(temp_db_session, "batch_open")

    result = run_batch(
        temp_db_session,
        candidate_ids=[restricted, open_candidate],
        dry_run=True,
        reference_time=NOW,
    )

    assert result.mode == "dry_run"
    assert result.real_dispatch_blocked is True
    assert result.simulated_deliveries is False
    assert len(result.candidates) == 2
    assert all(item.status == "dry_run" for item in result.candidates)
    assert all(item.simulated_sends == 0 for item in result.candidates)
    assert result.total_drafts_prepared > 0
    assert _outreach_rows(temp_db_session) == []
    assert daily_delivery_usage(temp_db_session, limit=50, now=NOW).real_sent == 0


def test_batch_applies_candidate_search_roles_and_exclusions(temp_db_session: Session) -> None:
    restricted = _candidate(temp_db_session, "excl_cand", exclusions=["Kafka"])
    open_candidate = _candidate(temp_db_session, "open_cand")

    result = run_batch(
        temp_db_session,
        candidate_ids=[restricted, open_candidate],
        dry_run=True,
        reference_time=NOW,
    )
    by_id = {item.candidate_id: item for item in result.candidates}

    assert by_id[restricted].exclusion_keywords == ["Kafka"]
    assert by_id[open_candidate].exclusion_keywords == []
    # The Kafka exclusion removes the second Java post for the restricted candidate only.
    assert by_id[open_candidate].leads_extracted > by_id[restricted].leads_extracted
    assert by_id[open_candidate].pending_recruiters > by_id[restricted].pending_recruiters
    assert by_id[restricted].status == "dry_run"


def test_configuration_error_is_isolated_per_candidate(
    temp_db_session: Session,
    tmp_path: Path,
) -> None:
    broken = _candidate(temp_db_session, "broken_cand")
    healthy = _candidate(temp_db_session, "healthy_cand")
    # Simulate a resume that was registered earlier and has since been removed.
    broken_record = temp_db_session.get(Candidate, broken)
    assert broken_record is not None
    broken_record.resume_candidates = ["clients/missing_resume.docx"]
    temp_db_session.commit()

    clients_dir = tmp_path / "clients"
    clients_dir.mkdir()

    result = run_batch(
        temp_db_session,
        candidate_ids=[broken, healthy],
        dry_run=True,
        clients_dir=clients_dir,
        reference_time=NOW,
    )
    by_id = {item.candidate_id: item for item in result.candidates}

    assert by_id[broken].status == "configuration_error"
    assert any("Resume file not found" in error for error in by_id[broken].errors)
    assert by_id[broken].leads_extracted == 0
    # The failing candidate never aborts the batch.
    assert by_id[healthy].status == "dry_run"
    assert by_id[healthy].leads_extracted > 0


def test_non_dry_run_requires_explicit_confirmation(temp_db_session: Session) -> None:
    candidate_id = _candidate(temp_db_session, "confirm_cand")

    with pytest.raises(BatchConfirmationError):
        run_batch(
            temp_db_session,
            candidate_ids=[candidate_id],
            dry_run=False,
            confirmed=False,
            reference_time=NOW,
        )


def test_simulated_batch_records_mock_sent_with_throttling(temp_db_session: Session) -> None:
    candidate_id = _candidate(temp_db_session, "simulated_cand")
    sleeps: list[float] = []

    result = run_batch(
        temp_db_session,
        candidate_ids=[candidate_id],
        dry_run=False,
        confirmed=True,
        reference_time=NOW,
        email_settings=EmailSettings(),  # mock mode by default
        throttle_seconds=2.0,
        sleep_fn=sleeps.append,
    )

    assert result.mode == "simulated"
    assert result.simulated_deliveries is True
    summary = result.candidates[0]
    assert summary.status == "simulated"
    assert summary.simulated_sends == summary.pending_recruiters > 0
    # One throttle delay between consecutive deliveries, never before the first.
    assert sleeps == [2.0] * (summary.simulated_sends - 1)

    rows = _outreach_rows(temp_db_session)
    assert len(rows) == summary.simulated_sends
    assert {row.email_sent_status for row in rows} == {"mock_sent"}
    assert {row.candidate_id for row in rows} == {candidate_id}
    # Simulated deliveries never consume the real daily budget.
    assert daily_delivery_usage(temp_db_session, limit=50, now=NOW).real_sent == 0

    # Re-running skips recruiters already contacted by this candidate.
    repeat = run_batch(
        temp_db_session,
        candidate_ids=[candidate_id],
        dry_run=False,
        confirmed=True,
        reference_time=NOW,
        email_settings=EmailSettings(),
        throttle_seconds=0.0,
        sleep_fn=sleeps.append,
    )
    assert repeat.candidates[0].simulated_sends == 0
    assert repeat.candidates[0].skipped_already_contacted == summary.simulated_sends


def test_real_mode_batch_never_dispatches_email(
    temp_db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fail_smtp(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("Batch mode must never contact a real SMTP server")

    monkeypatch.setattr(smtplib, "SMTP", _fail_smtp)
    candidate_id = _candidate(temp_db_session, "realmode_cand")

    result = run_batch(
        temp_db_session,
        candidate_ids=[candidate_id],
        dry_run=False,
        confirmed=True,
        reference_time=NOW,
        email_settings=EmailSettings(
            mock_mode=False,
            smtp_enabled=True,
            smtp_host="smtp.invalid",
            email_from="sender@acme-staffing.com",
        ),
        throttle_seconds=0.0,
    )

    assert result.mode == "real_blocked"
    summary = result.candidates[0]
    assert summary.status == "blocked_real_mode"
    assert summary.simulated_sends == 0
    assert summary.drafts_prepared > 0
    assert any("individually" in warning for warning in summary.warnings)
    assert _outreach_rows(temp_db_session) == []


def test_batch_api_dry_run_simulated_and_confirmation_gate(
    api_client: ASGITestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EMAIL_MOCK_MODE", "true")
    monkeypatch.setenv("SMTP_ENABLED", "false")

    candidate_resp = api_client.post(
        "/api/candidates",
        json_body={
            "slug": "api_batch",
            "name": "API Batch",
            "email": "api.batch@acme-staffing.com",
            "primary_role": "Java Developer",
            "search_roles": ["Java Developer"],
        },
    )
    assert candidate_resp.status_code == 201
    candidate_id = candidate_resp.json()["id"]

    unconfirmed = api_client.post(
        "/api/pipeline/batch",
        json_body={
            "candidate_ids": [candidate_id],
            "dry_run": False,
            "confirmed": False,
            "throttle_seconds": 0,
        },
    )
    assert unconfirmed.status_code == 400
    assert "confirmed" in unconfirmed.json()["detail"].lower()

    dry_run = api_client.post(
        "/api/pipeline/batch",
        json_body={
            "candidate_ids": [candidate_id],
            "dry_run": True,
            "max_age_hours": 1000,
        },
    )
    assert dry_run.status_code == 200
    dry_payload = dry_run.json()
    assert dry_payload["mode"] == "dry_run"
    assert dry_payload["real_dispatch_blocked"] is True
    assert len(dry_payload["candidates"]) == 1
    assert dry_payload["candidates"][0]["status"] == "dry_run"

    simulated = api_client.post(
        "/api/pipeline/batch",
        json_body={
            "candidate_ids": [candidate_id],
            "dry_run": False,
            "confirmed": True,
            "throttle_seconds": 0,
            "max_age_hours": 1000,
        },
    )
    assert simulated.status_code == 200
    simulated_payload = simulated.json()
    assert simulated_payload["mode"] == "simulated"
    assert simulated_payload["simulated_deliveries"] is True
    assert simulated_payload["daily_limit"] >= 1
    # Simulated deliveries never consume real delivery slots.
    assert simulated_payload["real_sent_today"] == 0


def test_daily_delivery_limit_is_atomic_under_concurrency(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'delivery_limit.db'}")
    init_db(engine)
    session_factory = sessionmaker(bind=engine)

    def _claim() -> str:
        with session_factory() as session:
            try:
                claim_daily_delivery(session, limit=3, now=NOW)
                return "claimed"
            except DeliveryLimitExceededError:
                return "blocked"

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: _claim(), range(8)))

    assert results.count("claimed") == 3
    assert results.count("blocked") == 5

    with session_factory() as session:
        usage = daily_delivery_usage(session, limit=3, now=NOW)
        assert usage.real_sent == 3
        assert usage.remaining == 0
        released = release_daily_delivery(session, now=NOW)
        assert released.real_sent == 2
        assert daily_delivery_usage(session, limit=3, now=NOW).remaining == 1
    engine.dispose()


def _install_success_smtp(monkeypatch: pytest.MonkeyPatch, sent: list[object]) -> None:
    class SuccessSMTP:
        def __init__(self, host: str, port: int, timeout: int = 15) -> None:
            pass

        def __enter__(self) -> SuccessSMTP:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def starttls(self) -> None:
            return None

        def login(self, user: str, password: str) -> None:
            return None

        def send_message(self, msg: object) -> None:
            sent.append(msg)

    monkeypatch.setattr(smtplib, "SMTP", SuccessSMTP)


def _real_mode_env(monkeypatch: pytest.MonkeyPatch, limit: int) -> None:
    monkeypatch.setenv("EMAIL_MOCK_MODE", "false")
    monkeypatch.setenv("SMTP_ENABLED", "true")
    monkeypatch.setenv("SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("EMAIL_FROM", "sender@acme-staffing.com")
    monkeypatch.setenv("SMTP_USER", "sender@acme-staffing.com")
    monkeypatch.setenv("SMTP_PASSWORD", "app-password")
    monkeypatch.setenv("GMAIL_EMAIL", "")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "")
    monkeypatch.setenv("DAILY_DELIVERY_LIMIT", str(limit))


def test_real_send_endpoint_enforces_daily_limit(
    api_client: ASGITestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _real_mode_env(monkeypatch, limit=1)
    sent: list[object] = []
    _install_success_smtp(monkeypatch, sent)

    first = api_client.post(
        "/api/outreach/send",
        json_body={
            "recipient_email": "first.recruiter@acme-staffing.com",
            "subject": "Java C2C",
            "body": "Hello",
            "confirmed": True,
        },
    )
    assert first.status_code == 200
    assert first.json()["status"] == "sent"

    second = api_client.post(
        "/api/outreach/send",
        json_body={
            "recipient_email": "second.recruiter@acme-staffing.com",
            "subject": "Java C2C",
            "body": "Hello",
            "confirmed": True,
        },
    )
    assert second.status_code == 429
    assert "limit" in second.json()["detail"].lower()
    assert len(sent) == 1


def test_definite_failure_releases_slot_but_uncertain_delivery_keeps_it(
    api_client: ASGITestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _real_mode_env(monkeypatch, limit=2)

    class AuthFailingSMTP:
        def __init__(self, host: str, port: int, timeout: int = 15) -> None:
            pass

        def __enter__(self) -> AuthFailingSMTP:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def starttls(self) -> None:
            return None

        def login(self, user: str, password: str) -> None:
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    monkeypatch.setattr(smtplib, "SMTP", AuthFailingSMTP)
    failed = api_client.post(
        "/api/outreach/send",
        json_body={
            "recipient_email": "definite@acme-staffing.com",
            "subject": "Java C2C",
            "body": "Hello",
            "confirmed": True,
        },
    )
    assert failed.status_code == 500

    # The slot from the definite pre-send failure was released, so a retry can claim it.
    sent: list[object] = []
    _install_success_smtp(monkeypatch, sent)
    retried = api_client.post(
        "/api/outreach/send",
        json_body={
            "recipient_email": "retry@acme-staffing.com",
            "subject": "Java C2C",
            "body": "Hello",
            "confirmed": True,
        },
    )
    assert retried.status_code == 200
    assert retried.json()["status"] == "sent"

    # An uncertain delivery (may already have been delivered) keeps its slot. The retry above
    # used one of the two available slots, so this claim consumes the last one.
    class TimeoutSMTP:
        def __init__(self, host: str, port: int, timeout: int = 15) -> None:
            pass

        def __enter__(self) -> TimeoutSMTP:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def starttls(self) -> None:
            return None

        def login(self, user: str, password: str) -> None:
            return None

        def send_message(self, msg: object) -> None:
            raise TimeoutError("Timed out after DATA")

    monkeypatch.setattr(smtplib, "SMTP", TimeoutSMTP)
    uncertain = api_client.post(
        "/api/outreach/send",
        json_body={
            "recipient_email": "uncertain@acme-staffing.com",
            "subject": "Java C2C",
            "body": "Hello",
            "confirmed": True,
        },
    )
    assert uncertain.status_code == 500

    blocked = api_client.post(
        "/api/outreach/send",
        json_body={
            "recipient_email": "after-uncertain@acme-staffing.com",
            "subject": "Java C2C",
            "body": "Hello",
            "confirmed": True,
        },
    )
    assert blocked.status_code == 429


def test_migrations_upgrade_legacy_database_and_analytics_still_work(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'legacy_phase10.db'}")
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
                CREATE TABLE candidates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    slug VARCHAR(100) NOT NULL UNIQUE,
                    name VARCHAR(255) NOT NULL,
                    email VARCHAR(255) NOT NULL,
                    phone VARCHAR(50),
                    linkedin VARCHAR(512),
                    location VARCHAR(255),
                    relocation VARCHAR(100),
                    work_auth VARCHAR(100),
                    availability VARCHAR(100),
                    experience VARCHAR(100),
                    primary_role VARCHAR(255) NOT NULL,
                    search_roles JSON NOT NULL,
                    exclusion_keywords JSON NOT NULL,
                    resume_candidates JSON NOT NULL,
                    customizer_key VARCHAR(100),
                    is_active BOOLEAN NOT NULL,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL
                )
                """
            )
        )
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
                "INSERT INTO leads (post_id, post_url, recruiter_email, job_category, created_at) "
                "VALUES ('legacy-1', 'https://example.com/posts/legacy-1', "
                "'legacy@agency.example', 'C2C', '2026-11-01 00:00:00')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO candidates (slug, name, email, primary_role, search_roles, "
                "exclusion_keywords, resume_candidates, is_active, created_at, updated_at) "
                "VALUES ('legacy_cand', 'Legacy Cand', 'legacy_cand@acme-staffing.com', "
                "'Java Developer', '[\"Java Developer\"]', '[]', '[]', 1, "
                "'2026-11-01 00:00:00', '2026-11-01 00:00:00')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO outreach_history (candidate_id, recruiter_email, "
                "email_sent_status, timestamp, subject, message_id) VALUES (1, "
                "'legacy@agency.example', 'sent', '2026-11-02 00:00:00', "
                "'Regarding Java C2C', '<legacy-thread@agency.example>')"
            )
        )

    init_db(engine)
    init_db(engine)  # idempotent on an already-migrated database

    session_factory = sessionmaker(bind=engine)
    with session_factory() as session:
        summary = build_analytics(session, now=NOW)
        assert summary.leads_total == 1
        assert summary.real.sent == 1
        assert summary.unique_recruiters == 1
        assert daily_delivery_usage(session, limit=5, now=NOW).real_sent == 0

    with engine.begin() as conn:
        lead_columns = {row[1] for row in conn.execute(text("PRAGMA table_info(leads)")).fetchall()}
        outreach_columns = {
            row[1] for row in conn.execute(text("PRAGMA table_info(outreach_history)")).fetchall()
        }
        counters = conn.execute(
            text("SELECT COUNT(*) FROM sqlite_master WHERE name='daily_delivery_counters'")
        ).scalar()
        lead_status = conn.execute(
            text("SELECT email_sent_status FROM leads WHERE post_id = 'legacy-1'")
        ).scalar()

    assert {"role", "email_sent_status", "jd_keywords"}.issubset(lead_columns)
    assert {"followup_status", "followup_reserved_at"}.issubset(outreach_columns)
    assert counters == 1
    assert lead_status == "pending"
    engine.dispose()


def test_batch_ai_resume_customization_is_optional_and_isolated(
    temp_db_session: Session,
    tmp_path: Path,
) -> None:
    candidate_id = _candidate(temp_db_session, "ai_batch")
    captured: dict[str, object] = {}

    class FakeResult:
        output_docx = str(tmp_path / "scratch" / "ai_batch_Resume_1.docx")
        output_pdf = str(tmp_path / "scratch" / "ai_batch_Resume_1.pdf")
        warnings = ["summary rewritten"]

    def fake_customize(**kwargs: object) -> FakeResult:
        captured.update(kwargs)
        return FakeResult()

    # Off by default: nothing is customized without the explicit option.
    default_run = run_batch(
        temp_db_session,
        candidate_ids=[candidate_id],
        dry_run=True,
        reference_time=NOW,
    )
    assert default_run.candidates[0].ai_customization_requested is False
    assert default_run.candidates[0].resume_customized is False
    assert captured == {}

    result = run_batch(
        temp_db_session,
        candidate_ids=[candidate_id],
        dry_run=True,
        reference_time=NOW,
        customize_resumes=True,
        resume_output_dir=tmp_path / "scratch",
        customize_fn=fake_customize,
    )
    summary = result.candidates[0]
    assert result.mode == "dry_run"
    assert result.customize_resumes is True
    assert summary.ai_customization_requested is True
    assert summary.resume_customized is True
    assert summary.customized_resume == FakeResult.output_pdf
    assert "summary rewritten" in summary.warnings
    assert summary.drafts_prepared == summary.pending_recruiters > 0
    assert captured["compile_pdf"] is True
    assert captured["job_description"]
    assert _outreach_rows(temp_db_session) == []


def test_batch_isolates_ai_customization_failures(
    temp_db_session: Session,
    tmp_path: Path,
) -> None:
    failing = _candidate(temp_db_session, "ai_fail")
    healthy = _candidate(temp_db_session, "ai_ok")
    healthy_pdf = str(tmp_path / "scratch" / "ai_ok_Resume_2.pdf")

    class FakePassed:
        output_pdf = healthy_pdf
        warnings: list[str] = []

    def flaky_customize(**kwargs: object) -> object:
        candidate = kwargs.get("candidate")
        if getattr(candidate, "slug", "") == "ai_fail":
            raise RuntimeError("provider quota exceeded")
        return FakePassed()

    result = run_batch(
        temp_db_session,
        candidate_ids=[failing, healthy],
        dry_run=True,
        reference_time=NOW,
        customize_resumes=True,
        resume_output_dir=tmp_path / "scratch",
        customize_fn=flaky_customize,
    )
    by_id = {item.candidate_id: item for item in result.candidates}

    assert by_id[failing].status == "dry_run"
    assert by_id[failing].resume_customized is False
    assert any("AI resume customization failed" in item for item in by_id[failing].warnings)
    assert by_id[failing].drafts_prepared > 0
    assert by_id[healthy].resume_customized is True
    assert by_id[healthy].customized_resume == healthy_pdf
