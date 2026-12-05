from datetime import datetime, timezone

import pytest

from automation.collector import (
    CollectorError,
    PostCollector,
    RawJobPost,
    SamplePostCollector,
    get_collector,
)
from automation.linkedin_collector import LinkedInPostCollector, LinkedInProviderConfig
from services.pipeline import run_lead_pipeline
from tests.conftest import ASGITestClient


def test_sample_source_remains_default() -> None:
    collector = get_collector()
    assert isinstance(collector, SamplePostCollector)

    ref = datetime(2026, 12, 5, 1, 0, tzinfo=timezone.utc)
    leads = run_lead_pipeline(
        include_keywords=["Java", "C2C"],
        exclude_keywords=["No C2C"],
        max_age_hours=24,
        us_only=True,
        reference_time=ref,
    )
    assert len(leads) > 0


def test_linkedin_collector_implements_post_collector() -> None:
    collector = LinkedInPostCollector(LinkedInProviderConfig())
    assert isinstance(collector, PostCollector)


def test_missing_linkedin_config_raises_actionable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "LINKEDIN_PROVIDER",
        "LINKEDIN_API_BASE_URL",
        "LINKEDIN_CLIENT_ID",
        "LINKEDIN_CLIENT_SECRET",
        "LINKEDIN_ACCESS_TOKEN",
    ):
        monkeypatch.delenv(var, raising=False)

    collector = get_collector("linkedin")
    assert isinstance(collector, LinkedInPostCollector)
    with pytest.raises(CollectorError, match="approved API credentials"):
        collector.collect()


def test_configured_linkedin_without_adapter_raises_clear_error() -> None:
    config = LinkedInProviderConfig(
        provider_name="approved-partner",
        api_base_url="https://api.partner.example",
        access_token="dummy-token",
    )
    collector = LinkedInPostCollector(config=config)
    with pytest.raises(CollectorError, match="no approved LinkedIn API/provider adapter is registered"):
        collector.collect()


def test_linkedin_collector_with_registered_adapter_integrates_with_pipeline() -> None:
    class _ApprovedDummyAdapter:
        def fetch_posts(self, config: LinkedInProviderConfig) -> list[RawJobPost]:
            return [
                RawJobPost(
                    post_id="li-001",
                    content="Senior Java Developer C2C in Dallas, TX",
                    posted_at="2026-12-04T20:00:00Z",
                    location="Dallas, TX",
                    recruiter_name="Elena Vance",
                    email="elena@partner.example",
                    source=config.provider_name,
                )
            ]

    config = LinkedInProviderConfig(
        provider_name="approved-partner",
        api_base_url="https://api.partner.example",
        access_token="dummy-token",
    )
    collector = LinkedInPostCollector(config=config, provider=_ApprovedDummyAdapter())
    ref = datetime(2026, 12, 5, 1, 0, tzinfo=timezone.utc)
    leads = run_lead_pipeline(
        collector=collector,
        include_keywords=["Java", "C2C"],
        max_age_hours=24,
        us_only=True,
        reference_time=ref,
    )
    assert len(leads) == 1
    assert leads[0].post_id == "li-001"
    assert leads[0].job_category == "Java Developer C2C"


def test_pipeline_api_handles_missing_linkedin_config_cleanly(
    api_client: ASGITestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "LINKEDIN_PROVIDER",
        "LINKEDIN_API_BASE_URL",
        "LINKEDIN_CLIENT_ID",
        "LINKEDIN_CLIENT_SECRET",
        "LINKEDIN_ACCESS_TOKEN",
    ):
        monkeypatch.delenv(var, raising=False)

    resp = api_client.post("/api/pipeline/run", json_body={"source": "linkedin"})
    assert resp.status_code == 500
    assert "approved API credentials" in resp.json()["detail"]
