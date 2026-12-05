"""Post filtering service (keywords, posting date, US location, and deduplication)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone

from automation.collector import RawJobPost

DEFAULT_C2C_KEYWORDS: tuple[str, ...] = (
    "Java Developer C2C",
    "Bench",
    "Sales",
    "W2",
    "Full-Time",
    "Hotlist",
)

US_STATE_CODES = frozenset({
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
    "DC",
})

_NON_US_PATTERN = re.compile(
    r"\b(?:uk|united\s+kingdom|london|canada|toronto|vancouver|india|bengaluru|"
    r"bangalore|hyderabad|pune|germany|berlin|australia|sydney|emea|europe)\b",
    re.IGNORECASE,
)

_US_COUNTRY_PATTERN = re.compile(
    r"\b(?:united\s+states|u\.s\.a\.?|usa|u\.s\.|us)\b",
    re.IGNORECASE,
)

# Matches ", TX" or ", NY (Remote)" without matching generic two-letter words.
_US_STATE_ABBR_PATTERN = re.compile(r",\s*([A-Z]{2})\b")


def parse_post_datetime(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp into a UTC-aware datetime, or None if invalid."""
    if not value or not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None

    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def is_within_last_hours(
    posted_at: str | None,
    *,
    max_age_hours: float = 24,
    reference_time: datetime | None = None,
) -> bool:
    """Return True if posted_at is valid and within max_age_hours of reference_time."""
    parsed = parse_post_datetime(posted_at)
    if parsed is None:
        return False

    ref = reference_time or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    else:
        ref = ref.astimezone(timezone.utc)

    age = ref - parsed
    return timedelta(0) <= age <= timedelta(hours=max_age_hours)


def is_us_location(location: str | None) -> bool:
    """Return True if the location string indicates a US-based opportunity."""
    if not location or not isinstance(location, str):
        return False

    cleaned = location.strip()
    if not cleaned:
        return False

    if _NON_US_PATTERN.search(cleaned):
        return False

    if _US_COUNTRY_PATTERN.search(cleaned):
        return True

    for match in _US_STATE_ABBR_PATTERN.finditer(cleaned):
        if match.group(1) in US_STATE_CODES:
            return True

    return False


def matches_keywords(
    post: RawJobPost,
    *,
    include_keywords: Sequence[str] | None = None,
    exclude_keywords: Sequence[str] | None = None,
    match_all: bool = False,
) -> bool:
    """Check whether post content matches include/exclude keyword rules."""
    text = post.content.lower()

    if exclude_keywords:
        for kw in exclude_keywords:
            normalized = kw.strip().lower()
            if normalized and normalized in text:
                return False

    if include_keywords:
        normalized_includes = [kw.strip().lower() for kw in include_keywords if kw.strip()]
        if normalized_includes:
            matcher = all if match_all else any
            return matcher(kw in text for kw in normalized_includes)

    return True


def deduplicate_posts(posts: Sequence[RawJobPost]) -> list[RawJobPost]:
    """Remove duplicate posts by post_id (and post_url when present), preserving order."""
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    unique: list[RawJobPost] = []

    for post in posts:
        pid = post.post_id.strip().lower()
        url = post.post_url.strip().lower() if post.post_url else None

        if pid in seen_ids:
            continue
        if url and url in seen_urls:
            continue

        seen_ids.add(pid)
        if url:
            seen_urls.add(url)
        unique.append(post)

    return unique


def filter_posts(
    posts: Sequence[RawJobPost],
    *,
    include_keywords: Sequence[str] | None = None,
    exclude_keywords: Sequence[str] | None = None,
    match_all_keywords: bool = False,
    max_age_hours: float | None = 24,
    us_only: bool = True,
    deduplicate: bool = True,
    reference_time: datetime | None = None,
) -> list[RawJobPost]:
    """Filter collected posts by deduplication, recency, US location, and keywords."""
    candidates = deduplicate_posts(posts) if deduplicate else list(posts)
    results: list[RawJobPost] = []

    for post in candidates:
        if max_age_hours is not None and not is_within_last_hours(
            post.posted_at,
            max_age_hours=max_age_hours,
            reference_time=reference_time,
        ):
            continue

        if us_only and not is_us_location(post.location):
            continue

        if not matches_keywords(
            post,
            include_keywords=include_keywords,
            exclude_keywords=exclude_keywords,
            match_all=match_all_keywords,
        ):
            continue

        results.append(post)

    return results
