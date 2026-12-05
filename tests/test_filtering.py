from datetime import datetime, timezone

from automation.collector import RawJobPost
from services.filtering import (
    deduplicate_posts,
    filter_posts,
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
