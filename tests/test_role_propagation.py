"""Target-role propagation through the collector factory, pipeline, and batch."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy.orm import Session

import services.batch_runner as batch_module
import services.pipeline as pipeline_module
from automation.collector import PostCollector, RawJobPost, get_collector
from automation.linkedin_collector import LinkedInPostCollector
from database.service import create_candidate
from services.batch_runner import run_batch
from services.pipeline import run_lead_pipeline

NOW = datetime(2026, 12, 5, 1, 0, tzinfo=timezone.utc)


class _EmptyCollector(PostCollector):
    def collect(self) -> list[RawJobPost]:
        return []


class _RecordingProvider:
    def __init__(self) -> None:
        self.config = None

    def fetch_posts(self, config):
        self.config = config
        return []


def test_factory_passes_roles_to_retained_linkedin_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LINKEDIN_PROVIDER", "approved-test-provider")
    monkeypatch.setenv("LINKEDIN_API_BASE_URL", "https://provider.example.test")
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "dummy-token")
    monkeypatch.delenv("LINKEDIN_CLIENT_ID", raising=False)
    monkeypatch.delenv("LINKEDIN_CLIENT_SECRET", raising=False)

    collector = get_collector(
        "linkedin",
        target_roles=["Java Developer", "Backend Engineer"],
    )
    assert isinstance(collector, LinkedInPostCollector)
    assert collector.config.target_roles == ["Java Developer", "Backend Engineer"]

    provider = _RecordingProvider()
    collector.provider = provider
    assert collector.collect() == []
    assert provider.config is not None
    assert provider.config.target_roles == ["Java Developer", "Backend Engineer"]


def test_individual_pipeline_passes_roles_to_collector_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def fake_get_collector(source: str = "sample", *, target_roles=None):
        captured["source"] = source
        captured["target_roles"] = list(target_roles or [])
        return _EmptyCollector()

    monkeypatch.setattr(pipeline_module, "get_collector", fake_get_collector)

    leads = run_lead_pipeline(
        source="linkedin",
        target_roles=["Java Developer"],
        max_age_hours=None,
    )

    assert leads == []
    assert captured == {
        "source": "linkedin",
        "target_roles": ["Java Developer"],
    }


def _candidate(db: Session, slug: str, role: str) -> int:
    candidate = create_candidate(
        db,
        {
            "slug": slug,
            "name": f"Candidate {slug}",
            "email": f"{slug}@acme-staffing.com",
            "primary_role": role,
            "search_roles": [role],
            "exclusion_keywords": [],
            "resume_candidates": [],
        },
    )
    return int(candidate.id)


def test_batch_uses_each_candidates_roles_for_collector_factory(
    temp_db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    java_id = _candidate(temp_db_session, "roles_java", "Java Developer")
    data_id = _candidate(temp_db_session, "roles_data", "Data Engineer")
    calls: list[tuple[str, tuple[str, ...]]] = []

    def fake_factory(source: str, *, target_roles=None):
        calls.append((source, tuple(target_roles or ())))
        return _EmptyCollector()

    monkeypatch.setattr(batch_module, "get_collector", fake_factory)

    result = run_batch(
        temp_db_session,
        candidate_ids=[java_id, data_id],
        source="sample",
        dry_run=True,
        reference_time=NOW,
    )

    assert result.mode == "dry_run"
    assert {item.status for item in result.candidates} == {"dry_run"}
    assert calls == [
        ("sample", ("Java Developer",)),
        ("sample", ("Data Engineer",)),
    ]
