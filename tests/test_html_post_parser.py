"""Tests for BeautifulSoup job-post HTML parsing into RawJobPost."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from automation.collector import RawJobPost
from automation.html_post_parser import (
    HtmlPostSelectors,
    parse_html_file,
    parse_html_posts,
)
from services.filtering import filter_posts

FIXTURE = Path(__file__).parent / "fixtures" / "local_auth" / "jobs.html"
REFERENCE_TIME = datetime(2026, 12, 5, 1, 0, tzinfo=timezone.utc)


def test_parses_fictional_html_into_raw_job_posts() -> None:
    posts = parse_html_file(
        str(FIXTURE),
        source="local_fixture",
        base_url="https://jobs.example.test/feed",
        selectors=HtmlPostSelectors(recruiter_profile_selector="a.profile"),
        is_fictional=True,
    )

    assert len(posts) == 4
    assert all(isinstance(post, RawJobPost) for post in posts)

    first = posts[0]
    assert first.post_id == "local-001"
    assert first.source == "local_fixture"
    assert first.is_fictional is True
    assert "Senior Java Developer C2C" in first.content
    assert first.posted_at == "2026-12-04T20:00:00Z"
    assert first.location == "Dallas, TX"
    assert first.recruiter_name == "Jordan Lee"
    assert first.company == "Fictional Staffing"
    assert first.email == "jordan.lee@fictional-staffing.example"
    assert first.mailto == "mailto:jordan.lee@fictional-staffing.example?subject=C2C"
    assert first.post_url == "https://jobs.example.test/jobs/local-001"
    assert first.recruiter_profile_url == "https://jobs.example.test/in/jordan-lee"

    empty_content = next(post for post in posts if post.post_id == "local-005") if any(
        post.post_id == "local-005" for post in posts
    ) else None
    assert empty_content is None


def test_parses_inline_html_and_derives_stable_fallback_ids() -> None:
    html = """
    <div class="job-post">
      <div class="post-content">Java C2C in Austin, TX</div>
    </div>
    """
    first = parse_html_posts(html, source="inline")
    second = parse_html_posts(html, source="inline")

    assert len(first) == 1
    assert first[0].post_id == second[0].post_id
    assert first[0].post_id.startswith("inline-0-")
    assert first[0].post_url is None
    assert first[0].mailto is None


def test_parsed_posts_preserve_existing_filtering_rules() -> None:
    posts = parse_html_posts(
        FIXTURE.read_text(encoding="utf-8"),
        source="local_fixture",
        base_url="https://jobs.example.test/feed",
    )

    filtered = filter_posts(
        posts,
        include_keywords=["Java", "C2C"],
        target_roles=["Java Developer"],
        max_age_hours=24,
        us_only=True,
        reference_time=REFERENCE_TIME,
    )

    assert [post.post_id for post in filtered] == ["local-001"]
