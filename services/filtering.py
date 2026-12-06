"""Post filtering service (strict C2C rules, domain match, US location, 24h recency, and dedup)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone

from automation.collector import RawJobPost

DEFAULT_C2C_KEYWORDS: tuple[str, ...] = (
    "C2C",
    "Corp-to-Corp",
    "Corp to Corp",
)

DEFAULT_BENCH_EXCLUSIONS: tuple[str, ...] = (
    "hotlist",
    "on my bench",
    "candidate available",
    "marketing my consultant",
    "available consultants",
    "bench sales",
    "bench",
)

DEFAULT_EMPLOYMENT_EXCLUSIONS: tuple[str, ...] = (
    "fulltime",
    "full-time",
    "full time",
)

DEFAULT_EXCLUDE_KEYWORDS: tuple[str, ...] = (
    *DEFAULT_BENCH_EXCLUSIONS,
    *DEFAULT_EMPLOYMENT_EXCLUSIONS,
)

_W2_EXCLUSION_PATTERN = re.compile(r"\bw2\b", re.IGNORECASE)
_C2C_ELIGIBILITY_PATTERN = re.compile(r"\b(?:c2c|corp[- ]to[- ]corp)\b", re.IGNORECASE)

US_STATE_CODES = frozenset({
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
    "DC",
})

_NON_US_PATTERN = re.compile(
    r"\b(?:uk|united\s+kingdom|london|canada|toronto|vancouver|montreal|"
    r"india|bengaluru|bangalore|hyderabad|pune|noida|mumbai|chennai|delhi|"
    r"gurgaon|gurugram|germany|berlin|australia|sydney|melbourne|emea|europe|"
    r"dubai|uae|singapore|mexico|philippines|manila|ireland|dublin)\b",
    re.IGNORECASE,
)

_US_COUNTRY_PATTERN = re.compile(
    r"\b(?:united\s+states|u\.s\.a\.?|usa|u\.s\.|us)\b",
    re.IGNORECASE,
)

_US_MAJOR_CITIES_PATTERN = re.compile(
    r"\b(?:new\s+york|nyc|los\s+angeles|chicago|houston|phoenix|philadelphia|"
    r"san\s+antonio|san\s+diego|dallas|san\s+jose|austin|jacksonville|"
    r"fort\s+worth|columbus|charlotte|san\s+francisco|indianapolis|seattle|"
    r"denver|boston|nashville|detroit|portland|atlanta|miami|minneapolis|"
    r"tampa|raleigh|jersey\s+city|plano|irving|reston|herndon|mclean|"
    r"hartford|stamford)\b",
    re.IGNORECASE,
)

# Matches ", TX" or "Dallas TX" without matching generic lowercase words.
_US_STATE_ABBR_PATTERN = re.compile(r"(?:,\s*|\s+)([A-Z]{2})\b")

_RELATIVE_TIME_PATTERN = re.compile(
    r"^\s*(?:(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|w|wk|wks|week|weeks)(?:\s+ago)?|just\s+now)\s*$",
    re.IGNORECASE,
)

_DOMAIN_FAMILIES: dict[str, tuple[str, ...]] = {
    "java": ("java", "j2ee", "spring boot", "spring"),
    "python": ("python", "django", "fastapi", "flask"),
    "react": ("react", "reactjs", "frontend", "front-end", "ui developer"),
    "angular": ("angular", "angularjs"),
    "dotnet": (".net", "dotnet", "c#"),
    "data": ("data scientist", "data engineer", "machine learning", "ml engineer", "ai engineer"),
    "devops": ("devops", "sre", "site reliability", "platform engineer"),
    "qa": ("qa", "quality assurance", "sdet", "test engineer", "automation tester"),
    "salesforce": ("salesforce", "sfdc", "apex"),
    "sap": ("sap", "abap", "s/4hana"),
    "servicenow": ("servicenow",),
    "workday": ("workday",),
}


def parse_post_datetime(
    value: str | None,
    *,
    reference_time: datetime | None = None,
) -> datetime | None:
    """Parse an ISO-8601 or relative age timestamp into a UTC-aware datetime."""
    if not value or not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None

    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        rel_match = _RELATIVE_TIME_PATTERN.match(cleaned)
        if not rel_match:
            return None
        ref = reference_time or datetime.now(timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        else:
            ref = ref.astimezone(timezone.utc)

        amount_raw, unit_raw = rel_match.groups()
        if amount_raw is None:
            return ref
        amount = int(amount_raw)
        unit = unit_raw.lower()
        if unit.startswith("m"):
            return ref - timedelta(minutes=amount)
        if unit.startswith("h"):
            return ref - timedelta(hours=amount)
        if unit.startswith("d"):
            return ref - timedelta(days=amount)
        if unit.startswith("w"):
            return ref - timedelta(weeks=amount)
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
    ref = reference_time or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    else:
        ref = ref.astimezone(timezone.utc)

    parsed = parse_post_datetime(posted_at, reference_time=ref)
    if parsed is None:
        return False

    age = ref - parsed
    return timedelta(0) <= age <= timedelta(hours=max_age_hours)


def _has_us_indicator(text: str) -> bool:
    if _US_COUNTRY_PATTERN.search(text):
        return True
    if _US_MAJOR_CITIES_PATTERN.search(text):
        return True
    for match in _US_STATE_ABBR_PATTERN.finditer(text):
        if match.group(1) in US_STATE_CODES:
            return True
    return False


def is_us_location(location: str | None, *, content: str | None = None) -> bool:
    """Return True if location (or fallback post content) indicates a US-based opportunity."""
    loc_text = location.strip() if isinstance(location, str) else ""
    body_text = content.strip() if isinstance(content, str) else ""

    if not loc_text and not body_text:
        return False

    if loc_text and _NON_US_PATTERN.search(loc_text):
        return False
    if body_text and _NON_US_PATTERN.search(body_text):
        return False

    if loc_text and _has_us_indicator(loc_text):
        return True
    if body_text and _has_us_indicator(body_text):
        return True

    return False


def _extract_title_segment(content: str) -> str:
    """Extract the leading lines likely to declare the job title."""
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    return " ".join(lines[:3]).lower()


def _domains_for_text(text: str) -> set[str]:
    lowered = text.lower()
    matched: set[str] = set()
    for domain, tokens in _DOMAIN_FAMILIES.items():
        for token in tokens:
            if re.search(rf"(?<!\w){re.escape(token)}(?!\w)", lowered):
                matched.add(domain)
                break
    return matched


def is_domain_mismatch(
    content: str,
    target_roles: Sequence[str] | None = None,
) -> bool:
    """Return True when a post's declared job title targets a different engineering domain."""
    if not target_roles:
        return False

    target_domains: set[str] = set()
    for role in target_roles:
        if role and role.strip():
            target_domains.update(_domains_for_text(role))

    if not target_domains:
        return False

    title_text = _extract_title_segment(content)
    post_domains = _domains_for_text(title_text)
    if not post_domains:
        return False

    return len(post_domains & target_domains) == 0


def _term_in_text(term: str, text: str) -> bool:
    """Match exclusion terms on word boundaries to avoid false positives like 'benchmark'."""
    normalized = term.strip().lower()
    if not normalized:
        return False
    return re.search(rf"(?<!\w){re.escape(normalized)}(?!\w)", text) is not None


def matches_keywords(
    post: RawJobPost,
    *,
    include_keywords: Sequence[str] | None = None,
    exclude_keywords: Sequence[str] | None = None,
    match_all: bool = False,
    strict_c2c: bool = True,
    exclude_w2: bool = False,
    target_roles: Sequence[str] | None = None,
) -> bool:
    """Check whether post content passes strict C2C exclusions, domain check, and include rules."""
    text = post.content.lower()

    if strict_c2c and not _C2C_ELIGIBILITY_PATTERN.search(text):
        return False

    effective_excludes: list[str] = []
    if strict_c2c:
        effective_excludes.extend(DEFAULT_EXCLUDE_KEYWORDS)
    if exclude_keywords:
        effective_excludes.extend(exclude_keywords)

    for kw in effective_excludes:
        if _term_in_text(kw, text):
            return False

    if exclude_w2 and _W2_EXCLUSION_PATTERN.search(text):
        return False

    if is_domain_mismatch(post.content, target_roles=target_roles):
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
    strict_c2c: bool = True,
    exclude_w2: bool = False,
    target_roles: Sequence[str] | None = None,
    max_age_hours: float | None = 24,
    us_only: bool = True,
    deduplicate: bool = True,
    reference_time: datetime | None = None,
) -> list[RawJobPost]:
    """Filter collected posts by deduplication, recency, US location, and strict C2C rules."""
    candidates = deduplicate_posts(posts) if deduplicate else list(posts)
    results: list[RawJobPost] = []

    for post in candidates:
        if max_age_hours is not None and not is_within_last_hours(
            post.posted_at,
            max_age_hours=max_age_hours,
            reference_time=reference_time,
        ):
            continue

        if us_only and not is_us_location(post.location, content=post.content):
            continue

        if not matches_keywords(
            post,
            include_keywords=include_keywords,
            exclude_keywords=exclude_keywords,
            match_all=match_all_keywords,
            strict_c2c=strict_c2c,
            exclude_w2=exclude_w2,
            target_roles=target_roles,
        ):
            continue

        results.append(post)

    return results
