from pathlib import Path

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from database.connection import create_db_engine, init_db
from database.service import LeadInput, get_lead_by_id, get_leads, save_leads


def test_init_db_creates_leads_table(tmp_path: Path) -> None:
    db_path = tmp_path / "init_test.db"
    engine = create_db_engine(f"sqlite:///{db_path}")
    init_db(engine)

    inspector = inspect(engine)
    assert "leads" in inspector.get_table_names()
    columns = {col["name"] for col in inspector.get_columns("leads")}
    assert {
        "id",
        "post_id",
        "post_url",
        "recruiter_name",
        "recruiter_email",
        "company",
        "job_category",
        "location",
        "post_content",
        "posted_at",
        "created_at",
    }.issubset(columns)
    engine.dispose()


def test_save_and_retrieve_leads(temp_db_session: Session) -> None:
    leads = [
        LeadInput(
            post_id="p1",
            post_url="https://example.com/posts/1",
            recruiter_name="Elena Vance",
            recruiter_email="elena@example.com",
            company="Northstar Staffing",
            job_category="Java Developer C2C",
            location="Dallas, TX",
            post_content="Senior Java Developer C2C",
            posted_at="2026-12-04T20:00:00Z",
        ),
        LeadInput(
            post_id="p2",
            post_url="https://example.com/posts/2",
            recruiter_name="Priya Nair",
            recruiter_email="priya@example.com",
            company="Summit Talent",
            job_category="Hotlist",
            location="Chicago, IL",
            post_content="Hotlist of Java consultants",
            posted_at="2026-12-04T22:00:00Z",
        ),
    ]

    result = save_leads(temp_db_session, leads)
    assert result.total_received == 2
    assert result.inserted_count == 2
    assert result.duplicate_count == 0
    assert len(result.inserted_ids) == 2

    all_leads = get_leads(temp_db_session)
    assert len(all_leads) == 2

    fetched = get_lead_by_id(temp_db_session, result.inserted_ids[0])
    assert fetched is not None
    assert fetched.recruiter_name == "Elena Vance"

    filtered = get_leads(temp_db_session, job_category="Hotlist", search="Summit")
    assert len(filtered) == 1
    assert filtered[0].post_url == "https://example.com/posts/2"


def test_duplicate_post_url_prevented(temp_db_session: Session) -> None:
    lead = LeadInput(
        post_url="https://example.com/posts/dup",
        job_category="Java Developer C2C",
    )
    first = save_leads(temp_db_session, [lead, lead])
    assert first.inserted_count == 1
    assert first.duplicate_count == 1

    second = save_leads(temp_db_session, [lead])
    assert second.inserted_count == 0
    assert second.duplicate_count == 1
    assert len(get_leads(temp_db_session)) == 1


def test_missing_post_urls_saved_safely(temp_db_session: Session) -> None:
    leads = [
        LeadInput(post_url=None, job_category="C2C", recruiter_name="Recruiter A"),
        LeadInput(post_url="", job_category="Bench", recruiter_name="Recruiter B"),
    ]
    result = save_leads(temp_db_session, leads)
    assert result.inserted_count == 2
    assert result.duplicate_count == 0
    assert len(get_leads(temp_db_session)) == 2
