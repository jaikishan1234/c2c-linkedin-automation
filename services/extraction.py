"""Recruiter, company, email, job category, and URL extraction service."""

from __future__ import annotations

import re
from collections.abc import Sequence

from pydantic import BaseModel

from automation.collector import RawJobPost

_EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_URL_PATTERN = re.compile(r"https?://[^\s<>\"']+")
_W2_PATTERN = re.compile(r"\bw2\b", re.IGNORECASE)
_SALES_PATTERN = re.compile(r"\b(?:sales|account\s+executive)\b", re.IGNORECASE)


class ExtractedLead(BaseModel):
    """Structured lead fields extracted from a filtered job post."""

    post_id: str
    recruiter_name: str | None = None
    company: str | None = None
    email: str | None = None
    job_category: str
    post_url: str | None = None
    location: str | None = None
    post_content: str | None = None
    posted_at: str | None = None
    is_fictional: bool = False


def _clean_optional(value: str | None) -> str | None:
    if not value:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def extract_email(post: RawJobPost) -> str | None:
    """Return an explicit or content-embedded email address, or None if absent."""
    if post.email:
        match = _EMAIL_PATTERN.search(post.email)
        if match:
            return match.group(0)

    match = _EMAIL_PATTERN.search(post.content)
    return match.group(0) if match else None


def extract_post_url(post: RawJobPost) -> str | None:
    """Return an explicit post URL or one found in post content, or None."""
    explicit = _clean_optional(post.post_url)
    if explicit:
        return explicit

    match = _URL_PATTERN.search(post.content)
    return match.group(0).rstrip(".,;)") if match else None


def classify_job_category(content: str) -> str:
    """Classify a job post into a category based on post content."""
    text = content.lower()
    has_c2c = "c2c" in text or "corp-to-corp" in text or "corp to corp" in text

    if "hotlist" in text:
        return "Hotlist"
    if "bench sales" in text:
        return "Bench Sales"
    if "bench" in text:
        return "Bench"
    if "java" in text and has_c2c:
        return "Java Developer C2C"
    if has_c2c:
        return "C2C"
    if _W2_PATTERN.search(text):
        return "W2"
    if "full-time" in text or "full time" in text or "direct hire" in text:
        return "Full-Time"
    if _SALES_PATTERN.search(text):
        return "Sales"
    return "Other"


def extract_lead(post: RawJobPost) -> ExtractedLead:
    """Extract structured lead fields from a single RawJobPost without inventing data."""
    return ExtractedLead(
        post_id=post.post_id,
        recruiter_name=_clean_optional(post.recruiter_name),
        company=_clean_optional(post.company),
        email=extract_email(post),
        job_category=classify_job_category(post.content),
        post_url=extract_post_url(post),
        location=_clean_optional(post.location),
        post_content=_clean_optional(post.content),
        posted_at=_clean_optional(post.posted_at),
        is_fictional=post.is_fictional,
    )


def extract_leads(posts: Sequence[RawJobPost]) -> list[ExtractedLead]:
    """Extract structured leads from a sequence of RawJobPost objects."""
    return [extract_lead(post) for post in posts]
