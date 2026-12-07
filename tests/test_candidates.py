from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from database.models import Lead
from database.service import (
    CandidateValidationError,
    create_candidate,
    delete_candidate,
    get_candidate_by_id,
    get_candidate_by_slug,
    list_candidates,
    update_candidate,
    validate_resume_paths,
)
from main import app
from routes.candidates import get_clients_dir
from tests.conftest import ASGITestClient


def test_validate_resume_paths_accepts_valid_and_rejects_invalid(tmp_path: Path) -> None:
    clients_dir = tmp_path / "clients"
    clients_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    docx_file = clients_dir / "jane_doe_resume.docx"
    pdf_file = clients_dir / "jane_doe_resume.pdf"
    txt_file = clients_dir / "jane_doe_resume.txt"
    outside_file = outside_dir / "secret_resume.docx"
    docx_file.write_bytes(b"fictional-docx")
    pdf_file.write_bytes(b"%PDF-1.4 fictional")
    txt_file.write_text("not allowed", encoding="utf-8")
    outside_file.write_bytes(b"outside-docx")

    validated = validate_resume_paths(
        ["clients/jane_doe_resume.docx", "jane_doe_resume.pdf"],
        clients_dir=clients_dir,
    )
    assert validated == ["clients/jane_doe_resume.docx", "jane_doe_resume.pdf"]

    with pytest.raises(CandidateValidationError, match="not found"):
        validate_resume_paths(["missing_resume.docx"], clients_dir=clients_dir)

    with pytest.raises(CandidateValidationError, match="Unsupported resume format"):
        validate_resume_paths(["jane_doe_resume.txt"], clients_dir=clients_dir)

    with pytest.raises(CandidateValidationError, match="\\.\\."):
        validate_resume_paths(["../outside/secret_resume.docx"], clients_dir=clients_dir)

    with pytest.raises(CandidateValidationError, match="permitted clients directory"):
        validate_resume_paths([str(outside_file)], clients_dir=clients_dir)

    symlink_path = clients_dir / "escaped.docx"
    try:
        symlink_path.symlink_to(outside_file)
    except OSError:
        pass
    else:
        with pytest.raises(CandidateValidationError, match="permitted clients directory"):
            validate_resume_paths(["escaped.docx"], clients_dir=clients_dir)


def test_candidate_crud_preserves_existing_leads(
    temp_db_session: Session,
    tmp_path: Path,
) -> None:
    existing_lead = Lead(
        post_id="existing-1",
        post_url="https://example.com/posts/existing-1",
        recruiter_name="Elena Vance",
        recruiter_email="elena@example.com",
        job_category="Java Developer C2C",
    )
    temp_db_session.add(existing_lead)
    temp_db_session.commit()

    clients_dir = tmp_path / "clients"
    clients_dir.mkdir()
    resume_path = clients_dir / "jane_doe_fictional.docx"
    resume_path.write_bytes(b"fictional-docx")

    created = create_candidate(
        temp_db_session,
        {
            "slug": "Jane_Doe",
            "name": "Jane Doe",
            "email": "janedoe@fictional.example",
            "phone": "555-019-2834",
            "linkedin": "https://www.linkedin.com/in/janedoe",
            "location": "Dallas, TX",
            "relocation": "Yes",
            "work_auth": "H1B",
            "availability": "Immediate",
            "experience": "6+ Years",
            "primary_role": "Java Developer",
            "search_roles": ["Java Developer", "Backend Engineer"],
            "exclusion_keywords": ["hotlist", "fulltime"],
            "resume_candidates": ["clients/jane_doe_fictional.docx"],
        },
        clients_dir=clients_dir,
    )
    assert created.id is not None
    assert created.slug == "jane_doe"
    assert created.search_roles == ["Java Developer", "Backend Engineer"]

    with pytest.raises(CandidateValidationError, match="already exists"):
        create_candidate(
            temp_db_session,
            {
                "slug": "jane_doe",
                "name": "Duplicate Jane",
                "email": "dup@fictional.example",
                "primary_role": "Java Developer",
            },
            clients_dir=clients_dir,
        )

    fetched = get_candidate_by_slug(temp_db_session, "JANE_DOE")
    assert fetched is not None
    assert fetched.id == created.id

    all_candidates = list_candidates(temp_db_session)
    assert len(all_candidates) == 1

    updated = update_candidate(
        temp_db_session,
        created.id,
        {"location": "Austin, TX", "is_active": False},
        clients_dir=clients_dir,
    )
    assert updated is not None
    assert updated.location == "Austin, TX"
    assert updated.is_active is False

    assert list_candidates(temp_db_session, active_only=True) == []
    assert delete_candidate(temp_db_session, created.id) is True
    assert get_candidate_by_id(temp_db_session, created.id) is None

    # Existing leads remain untouched.
    assert temp_db_session.get(Lead, existing_lead.id) is not None


def test_candidates_api_crud_and_pipeline_configuration(
    api_client: ASGITestClient,
    tmp_path: Path,
) -> None:
    clients_dir = tmp_path / "clients"
    clients_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    resume_path = clients_dir / "alex_rivera_fictional.pdf"
    resume_path.write_bytes(b"%PDF-1.4 fictional")
    outside_resume = outside_dir / "outside.pdf"
    outside_resume.write_bytes(b"%PDF-1.4 outside")

    app.dependency_overrides[get_clients_dir] = lambda: clients_dir
    try:
        bad_resp = api_client.post(
            "/api/candidates",
            json_body={
                "slug": "bad_resume",
                "name": "Bad Resume",
                "email": "bad@fictional.example",
                "primary_role": "Java Developer",
                "resume_candidates": ["clients/does_not_exist.docx"],
            },
        )
        assert bad_resp.status_code == 400

        outside_resp = api_client.post(
            "/api/candidates",
            json_body={
                "slug": "outside_resume",
                "name": "Outside Resume",
                "email": "outside@fictional.example",
                "primary_role": "Java Developer",
                "resume_candidates": [str(outside_resume)],
            },
        )
        assert outside_resp.status_code == 400

        create_resp = api_client.post(
            "/api/candidates",
            json_body={
                "slug": "alex_rivera",
                "name": "Alex Rivera",
                "email": "alex.rivera@fictional.example",
                "phone": "555-010-9999",
                "linkedin": "https://www.linkedin.com/in/alexrivera",
                "location": "Austin, TX",
                "relocation": "Open",
                "work_auth": "USC",
                "availability": "Immediate",
                "experience": "7 Years",
                "primary_role": "Java Developer",
                "search_roles": ["Java Developer"],
                "exclusion_keywords": ["w2", "hotlist"],
                "resume_candidates": ["clients/alex_rivera_fictional.pdf"],
            },
        )
        assert create_resp.status_code == 201
        candidate_id = create_resp.json()["id"]

        list_resp = api_client.get("/api/candidates")
        assert list_resp.status_code == 200
        assert list_resp.json()["total"] == 1

        get_resp = api_client.get(f"/api/candidates/{candidate_id}")
        assert get_resp.status_code == 200
        assert get_resp.json()["name"] == "Alex Rivera"

        patch_resp = api_client.patch(
            f"/api/candidates/{candidate_id}",
            json_body={"availability": "2 Weeks"},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["availability"] == "2 Weeks"

        put_resp = api_client.put(
            f"/api/candidates/{candidate_id}",
            json_body={"location": "Dallas, TX"},
        )
        assert put_resp.status_code == 200
        assert put_resp.json()["location"] == "Dallas, TX"

        pipeline_resp = api_client.post(
            "/api/pipeline/run",
            json_body={
                "candidate_id": candidate_id,
                "include_keywords": ["C2C"],
                "max_age_hours": 24,
                "us_only": True,
                "reference_time": "2026-12-05T01:00:00Z",
            },
        )
        assert pipeline_resp.status_code == 200
        assert pipeline_resp.json()["extracted_count"] > 0

        missing_pipeline = api_client.post(
            "/api/pipeline/run",
            json_body={"candidate_id": 99999},
        )
        assert missing_pipeline.status_code == 404

        del_resp = api_client.delete(f"/api/candidates/{candidate_id}")
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted"] is True

        assert api_client.get(f"/api/candidates/{candidate_id}").status_code == 404
    finally:
        app.dependency_overrides.pop(get_clients_dir, None)
