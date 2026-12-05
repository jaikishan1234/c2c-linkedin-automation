"""Composable C2C job-post data pipeline (collection -> filtering -> extraction)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from automation.collector import PostCollector, get_collector
from services.extraction import ExtractedLead, extract_leads
from services.filtering import filter_posts


def run_lead_pipeline(
    *,
    collector: PostCollector | None = None,
    source: str = "sample",
    include_keywords: Sequence[str] | None = None,
    exclude_keywords: Sequence[str] | None = None,
    match_all_keywords: bool = False,
    max_age_hours: float | None = 24,
    us_only: bool = True,
    deduplicate: bool = True,
    reference_time: datetime | None = None,
) -> list[ExtractedLead]:
    """Collect, filter, and extract job leads without UI or web framework coupling."""
    active_collector = collector or get_collector(source)
    raw_posts = active_collector.collect()
    filtered_posts = filter_posts(
        raw_posts,
        include_keywords=include_keywords,
        exclude_keywords=exclude_keywords,
        match_all_keywords=match_all_keywords,
        max_age_hours=max_age_hours,
        us_only=us_only,
        deduplicate=deduplicate,
        reference_time=reference_time,
    )
    return extract_leads(filtered_posts)
