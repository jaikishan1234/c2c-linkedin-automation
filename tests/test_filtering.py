from datetime import datetime, timezone

from automation.collector import RawJobPost
from services.filtering import (
    DEFAULT_C2C_KEYWORDS,
    DEFAULT_EXCLUDE_KEYWORDS,
    deduplicate_posts,
    filter_posts,
    is_domain_mismatch,
    is_us_location,
    is_within_last_hours,
    matches_keywords,
    parse_post_datetime,
)


def _make_post(
    post_id: str = "p1",
    *,
    content: str = "Java Developer C2C role",
    posted_at: str | None = "2026-12-04T20:00:00Z",
    location: str | None = "Dallas, TX",
    post_url: str | None = None,
) -> RawJobPost:
    return RawJobPost(
        post_id=post_id,
        content=content,
        posted_at=posted_at,
        location=location,
        post_url=post_url,
        is_fictional=True,
    )


def test_parse_post_datetime_handles_valid_missing_and_invalid() -> None:
    assert parse_post_datetime("2026-12-04T20:00:00Z") == datetime(2026, 12, 4, 20, 0, tzinfo=timezone.utc)
    assert parse_post_datetime("2026-12-04T20:00:00") == datetime(2026, 12, 4, 20, 0, tzinfo=timezone.utc)
    assert parse_post_datetime(None) is None
    assert parse_post_datetime("   ") is None
    assert parse_post_datetime("not-a-date") is None


def test_is_within_last_hours_boundaries() -> None:
    ref = datetime(2026, 12, 5, 1, 0, tzinfo=timezone.utc)
    assert is_within_last_hours("2026-12-04T01:01:00Z", max_age_hours=24, reference_time=ref) is True
    assert is_within_last_hours("2026-12-04T01:00:00Z", max_age_hours=24, reference_time=ref) is True
    assert is_within_last_hours("2026-12-04T00:59:00Z", max_age_hours=24, reference_time=ref) is False
    assert is_within_last_hours("2026-12-05T02:00:00Z", max_age_hours=24, reference_time=ref) is False
    assert is_within_last_hours("invalid-date", max_age_hours=24, reference_time=ref) is False
    assert is_within_last_hours(None, max_age_hours=24, reference_time=ref) is False


def test_is_us_location() -> None:
    assert is_us_location("Dallas, TX (Remote - US)") is True
    assert is_us_location("Remote, United States") is True
    assert is_us_location("Remote - USA") is True
    assert is_us_location("Seattle, WA") is True
    assert is_us_location("London, UK") is False
    assert is_us_location("Toronto, Canada") is False
    assert is_us_location("Bengaluru, India") is False
    assert is_us_location("") is False
    assert is_us_location(None) is False


def test_matches_keywords_include_and_exclude() -> None:
    post = _make_post(content="Senior Java Developer C2C opportunity")
    assert matches_keywords(post, include_keywords=["java", "python"]) is True
    assert matches_keywords(post, include_keywords=["java", "python"], match_all=True) is False
    assert matches_keywords(post, include_keywords=["java", "c2c"], match_all=True) is True
    assert matches_keywords(post, include_keywords=["java"], exclude_keywords=["c2c"]) is False


def test_deduplicate_posts_by_id_and_url() -> None:
    p1 = _make_post("p1", post_url="https://example.com/1")
    p1_dup_id = _make_post("P1", post_url="https://example.com/other")
    p2_dup_url = _make_post("p2", post_url="https://example.com/1")
    p3 = _make_post("p3", post_url="https://example.com/3")

    unique = deduplicate_posts([p1, p1_dup_id, p2_dup_url, p3])
    assert [p.post_id for p in unique] == ["p1", "p3"]


def test_filter_posts_combines_all_rules() -> None:
    ref = datetime(2026, 12, 5, 1, 0, tzinfo=timezone.utc)
    posts = [
        _make_post("ok", posted_at="2026-12-04T20:00:00Z", location="Austin, TX", content="Java Developer C2C"),
        _make_post("ok", posted_at="2026-12-04T20:00:00Z", location="Austin, TX", content="Java Developer C2C"),
        _make_post("old", posted_at="2026-12-01T20:00:00Z", location="Austin, TX", content="Java Developer C2C"),
        _make_post("uk", posted_at="2026-12-04T20:00:00Z", location="London, UK", content="Java Developer C2C"),
        _make_post("bad_date", posted_at="bad-date", location="Austin, TX", content="Java Developer C2C"),
        _make_post("w2_only", posted_at="2026-12-04T20:00:00Z", location="Austin, TX", content="Java W2 only"),
    ]

    filtered = filter_posts(
        posts,
        include_keywords=["C2C"],
        exclude_keywords=["no c2c"],
        max_age_hours=24,
        us_only=True,
        reference_time=ref,
    )
    assert [p.post_id for p in filtered] == ["ok"]


def test_parse_relative_timestamps_and_recency() -> None:
    ref = datetime(2026, 12, 5, 1, 0, tzinfo=timezone.utc)
    assert is_within_last_hours("3h", max_age_hours=24, reference_time=ref) is True
    assert is_within_last_hours("45 minutes ago", max_age_hours=24, reference_time=ref) is True
    assert is_within_last_hours("1d", max_age_hours=24, reference_time=ref) is True
    assert is_within_last_hours("just now", max_age_hours=24, reference_time=ref) is True
    assert is_within_last_hours("2d", max_age_hours=24, reference_time=ref) is False


def test_us_location_content_fallback_and_non_us_indicators() -> None:
    assert is_us_location("Dallas TX") is True
    assert is_us_location("Plano") is True
    assert is_us_location("Noida, India") is False
    assert is_us_location(None, content="Hiring Java Developer C2C in Austin, TX") is True
    assert is_us_location(None, content="Hiring Java Developer C2C in Noida, India") is False
    assert is_us_location("Remote", content="Position based in Pune, India") is False


def test_strict_c2c_bench_and_hotlist_exclusions() -> None:
    assert "C2C" in DEFAULT_C2C_KEYWORDS
    assert "hotlist" in DEFAULT_EXCLUDE_KEYWORDS

    bench_post = _make_post(content="Marketing my consultant - Java Developer on my bench")
    available_post = _make_post(content="Candidate available immediately for Java C2C")
    hotlist_post = _make_post(content="Weekly Hotlist of Java and QA consultants")
    valid_c2c = _make_post(content="Urgent Java Developer C2C role in Dallas, TX")

    assert matches_keywords(bench_post, include_keywords=["Java"], strict_c2c=True) is False
    assert matches_keywords(available_post, include_keywords=["Java"], strict_c2c=True) is False
    assert matches_keywords(hotlist_post, include_keywords=["Java"], strict_c2c=True) is False
    assert matches_keywords(valid_c2c, include_keywords=["Java", "C2C"], strict_c2c=True) is True


def test_w2_exclusion_is_configurable() -> None:
    w2_post = _make_post(content="Java Developer C2C or W2 in Austin, TX")
    assert matches_keywords(w2_post, include_keywords=["Java"], exclude_w2=False) is True
    assert matches_keywords(w2_post, include_keywords=["Java"], exclude_w2=True) is False


def test_domain_mismatch_filtering() -> None:
    qa_post = _make_post("qa-1", content="Urgent QA Automation SDET C2C role in Plano, TX")
    devops_post = _make_post("devops-1", content="Senior DevOps SRE C2C Engineer in Dallas, TX")
    java_post = _make_post("java-1", content="Senior Java Developer C2C in Dallas, TX")

    assert is_domain_mismatch(qa_post.content, target_roles=["Java Developer"]) is True
    assert is_domain_mismatch(devops_post.content, target_roles=["Java Developer"]) is True
    assert is_domain_mismatch(java_post.content, target_roles=["Java Developer"]) is False
    assert is_domain_mismatch(qa_post.content, target_roles=None) is False

    filtered = filter_posts(
        [qa_post, devops_post, java_post],
        target_roles=["Java Developer"],
        max_age_hours=None,
    )
    assert [p.post_id for p in filtered] == ["java-1"]


def test_strict_c2c_requires_c2c_and_avoids_bench_substring_false_positives() -> None:
    non_c2c_post = _make_post("non-c2c", content="Senior Java Developer in Dallas, TX")
    benchmark_c2c_post = _make_post(
        "bench-fp",
        content="Senior Java Developer C2C for API benchmarking in Dallas, TX",
    )

    assert matches_keywords(non_c2c_post, strict_c2c=True) is False
    assert matches_keywords(non_c2c_post, strict_c2c=False) is True
    assert matches_keywords(benchmark_c2c_post, strict_c2c=True) is True
