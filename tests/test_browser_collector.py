from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

import automation.browser_collector as browser_module
from automation.browser_collector import (
    BrowserCollectorConfig,
    BrowserPostCollector,
    BrowserSelectors,
)
from automation.collector import CollectorError, RawJobPost, SamplePostCollector, get_collector
from services.pipeline import run_lead_pipeline


def test_browser_collector_config_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROWSER_SOURCE_URL", "https://jobs.example.com/feed")
    monkeypatch.setenv("BROWSER_HEADLESS", "false")
    monkeypatch.setenv("BROWSER_TIMEOUT_MS", "9000")

    config = BrowserCollectorConfig.from_env()
    assert config.source_url == "https://jobs.example.com/feed"
    assert config.headless is False
    assert config.timeout_ms == 9000


def test_disallowed_linkedin_url_rejected() -> None:
    collector = BrowserPostCollector(
        BrowserCollectorConfig(source_url="https://www.linkedin.com/feed/")
    )
    with pytest.raises(CollectorError, match="LinkedIn"):
        collector.collect()


def test_extracts_and_normalizes_from_local_html_fixture(tmp_path: Path) -> None:
    html_file = tmp_path / "permitted_jobs.html"
    html_file.write_text(
        """<!DOCTYPE html>
<html>
<body>
  <article class="job-post" data-post-id="html-001">
    <p class="post-content">Senior Java Developer C2C needed in Austin, TX. Email elena@test-corp.example</p>
    <span class="posted-at">2026-12-04T20:00:00Z</span>
    <span class="location">Austin, TX</span>
    <span class="recruiter-name">Elena Vance</span>
    <span class="company">Test Staffing</span>
    <span class="recruiter-email">elena@test-corp.example</span>
    <a class="post-url" href="https://example.com/jobs/html-001">View</a>
  </article>
  <article class="job-post">
    <p class="post-content">Java Developer C2C in London, UK. Outside IR35.</p>
    <span class="posted-at">2026-12-04T21:00:00Z</span>
    <span class="location">London, UK</span>
  </article>
  <article class="job-post">
    <p class="post-content"></p>
  </article>
</body>
</html>""",
        encoding="utf-8",
    )

    collector = BrowserPostCollector(
        BrowserCollectorConfig(
            source_url=html_file.as_uri(),
            headless=True,
            selectors=BrowserSelectors(
                # Intentionally point company_selector to a missing class to verify graceful None.
                company_selector=".company",
            ),
        )
    )
    posts = collector.collect()
    assert len(posts) == 2
    assert all(isinstance(post, RawJobPost) for post in posts)

    first = posts[0]
    assert first.post_id == "html-001"
    assert first.recruiter_name == "Elena Vance"
    assert first.company == "Test Staffing"
    assert first.email == "elena@test-corp.example"
    assert first.post_url == "https://example.com/jobs/html-001"
    assert first.source == "browser"

    second = posts[1]
    assert second.recruiter_name is None
    assert second.company is None
    assert second.email is None

    # Verify compatibility with the existing pipeline (filters out London, UK).
    ref = datetime(2026, 12, 5, 1, 0, tzinfo=timezone.utc)
    leads = run_lead_pipeline(
        collector=collector,
        include_keywords=["Java", "C2C"],
        max_age_hours=24,
        us_only=True,
        reference_time=ref,
    )
    assert len(leads) == 1
    assert leads[0].post_id == "html-001"
    assert leads[0].job_category == "Java Developer C2C"


def test_missing_selectors_handled_gracefully(tmp_path: Path) -> None:
    html_file = tmp_path / "minimal.html"
    html_file.write_text(
        '<div class="card"><div class="body">Java C2C remote US</div></div>',
        encoding="utf-8",
    )

    collector = BrowserPostCollector(
        BrowserCollectorConfig(
            source_url=html_file.as_uri(),
            selectors=BrowserSelectors(
                item_selector=".card",
                content_selector=".body",
                posted_at_selector=".nonexistent",
                location_selector=".nonexistent",
                recruiter_name_selector=".nonexistent",
                company_selector=".nonexistent",
                email_selector=".nonexistent",
                post_url_selector=".nonexistent",
            ),
        )
    )
    posts = collector.collect()
    assert len(posts) == 1
    assert posts[0].content == "Java C2C remote US"
    assert posts[0].posted_at is None
    assert posts[0].email is None


def test_navigation_timeout_and_browser_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_page = MagicMock()
    mock_page.goto.side_effect = PlaywrightTimeoutError("Timeout 500ms exceeded")
    mock_context = MagicMock()
    mock_context.new_page.return_value = mock_page
    mock_browser = MagicMock()
    mock_browser.new_context.return_value = mock_context

    mock_pw = MagicMock()
    mock_pw.chromium.launch.return_value = mock_browser

    class _FakeSyncPlaywright:
        def __enter__(self) -> MagicMock:
            return mock_pw

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(browser_module, "sync_playwright", lambda: _FakeSyncPlaywright())

    collector = BrowserPostCollector(
        BrowserCollectorConfig(source_url="https://example.com/slow", timeout_ms=500)
    )
    with pytest.raises(CollectorError, match="timed out"):
        collector.collect()

    mock_page.close.assert_called_once()
    mock_context.close.assert_called_once()
    mock_browser.close.assert_called_once()


def test_sample_collector_remains_default() -> None:
    default_collector = get_collector()
    assert isinstance(default_collector, SamplePostCollector)
    posts = default_collector.collect()
    assert len(posts) >= 10
