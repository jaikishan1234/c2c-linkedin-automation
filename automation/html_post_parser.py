"""BeautifulSoup parsing of job-post HTML into the existing RawJobPost model.

The parser is deliberately site-agnostic and offline: it accepts an HTML string
and configurable CSS selectors. It performs no network requests, login, or
scraping, and it is suitable for saved HTML fixtures and permitted sources.
"""

from __future__ import annotations

import hashlib
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag
from bs4.element import AttributeValueList
from pydantic import BaseModel, Field

from automation.collector import CollectorError, RawJobPost


class HtmlPostSelectors(BaseModel):
    """CSS selectors used to map an HTML post card into RawJobPost fields."""

    item_selector: str = Field(default=".job-post", min_length=1)
    content_selector: str = Field(default=".post-content", min_length=1)
    post_id_attr: str = "data-post-id"
    post_id_selector: str | None = None
    posted_at_selector: str | None = ".posted-at"
    location_selector: str | None = ".location"
    recruiter_name_selector: str | None = ".recruiter-name"
    recruiter_profile_selector: str | None = None
    company_selector: str | None = ".company"
    email_selector: str | None = ".recruiter-email"
    mailto_selector: str | None = "a[href^='mailto:']"
    post_url_selector: str | None = "a.post-url"


def _clean_text(node: Tag | None) -> str | None:
    if node is None:
        return None
    text = node.get_text(" ", strip=True)
    return text if text else None


def _query_text(card: Tag, selector: str | None) -> str | None:
    if not selector:
        return None
    try:
        return _clean_text(card.select_one(selector))
    except Exception as exc:  # noqa: BLE001 - invalid user-supplied selector
        raise CollectorError(f"Invalid HTML post selector '{selector}': {exc}") from exc


def _query_attr(card: Tag, selector: str | None, attribute: str) -> str | None:
    if not selector:
        return None
    try:
        node = card.select_one(selector)
    except Exception as exc:  # noqa: BLE001 - invalid user-supplied selector
        raise CollectorError(f"Invalid HTML post selector '{selector}': {exc}") from exc
    if node is None:
        return None
    raw = node.get(attribute)
    if isinstance(raw, AttributeValueList):
        raw = " ".join(str(part) for part in raw)
    if isinstance(raw, str):
        cleaned = raw.strip()
        return cleaned if cleaned else None
    return None


def _resolve_url(raw: str | None, base_url: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if base_url:
        return urljoin(base_url, cleaned)
    return cleaned


def parse_html_posts(
    html: str,
    *,
    source: str = "html",
    base_url: str | None = None,
    selectors: HtmlPostSelectors | None = None,
    is_fictional: bool = False,
) -> list[RawJobPost]:
    """Parse HTML into RawJobPost records using the supplied CSS selectors.

    Cards without usable content are skipped rather than invented. A stable
    synthetic post ID is derived from the source, position, and content when the
    HTML does not provide one.
    """
    if not isinstance(html, str) or not html.strip():
        return []

    active_selectors = selectors or HtmlPostSelectors()
    soup = BeautifulSoup(html, "html.parser")
    try:
        cards = soup.select(active_selectors.item_selector)
    except Exception as exc:  # noqa: BLE001 - invalid user-supplied selector
        raise CollectorError(
            f"Invalid HTML post item selector '{active_selectors.item_selector}': {exc}"
        ) from exc

    posts: list[RawJobPost] = []
    for index, card in enumerate(cards):
        content = _query_text(card, active_selectors.content_selector)
        if not content:
            continue

        post_id = (
            card.get(active_selectors.post_id_attr)
            if active_selectors.post_id_attr
            else None
        )
        if not isinstance(post_id, str) or not post_id.strip():
            post_id = _query_text(card, active_selectors.post_id_selector)
        if not post_id:
            digest = hashlib.sha256(
                f"{source}:{index}:{content}".encode("utf-8")
            ).hexdigest()[:12]
            post_id = f"{source}-{index}-{digest}"

        mailto = _query_attr(card, active_selectors.mailto_selector, "href")
        post_url = _resolve_url(
            _query_attr(card, active_selectors.post_url_selector, "href"),
            base_url,
        )
        recruiter_profile_url = _resolve_url(
            _query_attr(
                card,
                active_selectors.recruiter_profile_selector,
                "href",
            ),
            base_url,
        )

        posts.append(
            RawJobPost(
                post_id=post_id.strip(),
                content=content,
                is_fictional=is_fictional,
                source=source,
                posted_at=_query_text(card, active_selectors.posted_at_selector),
                location=_query_text(card, active_selectors.location_selector),
                recruiter_name=_query_text(
                    card, active_selectors.recruiter_name_selector
                ),
                recruiter_profile_url=recruiter_profile_url,
                company=_query_text(card, active_selectors.company_selector),
                email=_query_text(card, active_selectors.email_selector),
                mailto=mailto,
                post_url=post_url,
            )
        )

    return posts


def parse_html_file(
    path: str,
    *,
    source: str = "html",
    base_url: str | None = None,
    selectors: HtmlPostSelectors | None = None,
    is_fictional: bool = False,
) -> list[RawJobPost]:
    """Read an HTML file from disk and parse it into RawJobPost records."""
    from pathlib import Path

    file_path = Path(path)
    try:
        html = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CollectorError(f"Failed to read HTML file {file_path}: {exc}") from exc
    return parse_html_posts(
        html,
        source=source,
        base_url=base_url or file_path.resolve().as_uri(),
        selectors=selectors,
        is_fictional=is_fictional,
    )
