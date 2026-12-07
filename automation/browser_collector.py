"""Playwright Chromium collector for explicitly permitted web sources.

This module never implements LinkedIn login, scraping, or anti-bot/CAPTCHA bypass.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from urllib.parse import urljoin, urlparse

from dotenv import load_dotenv
from playwright.sync_api import ElementHandle
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright
from pydantic import BaseModel, Field

from automation.browser_session import load_session_state
from automation.collector import CollectorError, PostCollector, RawJobPost

load_dotenv()


class BrowserSelectors(BaseModel):
    """Configurable CSS selectors for extracting job post fields from rendered HTML."""

    item_selector: str = Field(default=".job-post", min_length=1)
    content_selector: str = Field(default=".post-content", min_length=1)
    post_id_attr: str = "data-post-id"
    post_id_selector: str | None = None
    posted_at_selector: str | None = ".posted-at"
    location_selector: str | None = ".location"
    recruiter_name_selector: str | None = ".recruiter-name"
    company_selector: str | None = ".company"
    email_selector: str | None = ".recruiter-email"
    post_url_selector: str | None = "a.post-url"


class BrowserCollectorConfig(BaseModel):
    """Configuration for Playwright Chromium collection."""

    source_url: str = ""
    headless: bool = True
    timeout_ms: int = Field(default=15000, ge=500)
    source_name: str = "browser"
    selectors: BrowserSelectors = Field(default_factory=BrowserSelectors)
    session_file: Path | None = None
    required_session_cookies: tuple[str, ...] = ()

    @classmethod
    def from_env(cls, source_url: str | None = None) -> BrowserCollectorConfig:
        """Build configuration from environment variables."""
        resolved_url = (source_url or os.getenv("BROWSER_SOURCE_URL", "")).strip()
        headless_raw = os.getenv("BROWSER_HEADLESS", "true").strip().lower()
        timeout_raw = os.getenv("BROWSER_TIMEOUT_MS", "15000").strip()
        try:
            timeout_ms = int(timeout_raw) if timeout_raw else 15000
        except ValueError:
            timeout_ms = 15000

        session_raw = os.getenv("BROWSER_SESSION_FILE", "").strip()
        session_file = Path(session_raw).expanduser() if session_raw else None
        required_cookies = tuple(
            part.strip()
            for part in os.getenv("BROWSER_REQUIRED_SESSION_COOKIES", "").split(",")
            if part.strip()
        )

        selectors = BrowserSelectors(
            item_selector=os.getenv("BROWSER_ITEM_SELECTOR", ".job-post").strip() or ".job-post",
            content_selector=os.getenv("BROWSER_CONTENT_SELECTOR", ".post-content").strip() or ".post-content",
            posted_at_selector=os.getenv("BROWSER_POSTED_AT_SELECTOR", ".posted-at").strip() or None,
            location_selector=os.getenv("BROWSER_LOCATION_SELECTOR", ".location").strip() or None,
            recruiter_name_selector=os.getenv("BROWSER_RECRUITER_NAME_SELECTOR", ".recruiter-name").strip() or None,
            company_selector=os.getenv("BROWSER_COMPANY_SELECTOR", ".company").strip() or None,
            email_selector=os.getenv("BROWSER_EMAIL_SELECTOR", ".recruiter-email").strip() or None,
            post_url_selector=os.getenv("BROWSER_POST_URL_SELECTOR", "a.post-url").strip() or None,
        )

        return cls(
            source_url=resolved_url,
            headless=headless_raw not in {"false", "0", "no"},
            timeout_ms=timeout_ms,
            selectors=selectors,
            session_file=session_file,
            required_session_cookies=required_cookies,
        )


def _validate_permitted_url(url: str) -> str:
    cleaned = url.strip()
    if not cleaned:
        raise CollectorError("BROWSER_SOURCE_URL must be configured for browser collection.")

    # Allow local saved HTML files to be specified as a filesystem path or file:// URI.
    candidate_path = Path(cleaned)
    if candidate_path.suffix.lower() in {".html", ".htm"} and candidate_path.exists():
        return candidate_path.resolve().as_uri()

    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https", "file"}:
        raise CollectorError(
            f"Unsupported URL scheme for browser collector: '{parsed.scheme or 'none'}'"
        )
    host = (parsed.hostname or "").lower()
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        raise CollectorError(
            "Automated collection from LinkedIn domains is not permitted."
        )
    return cleaned


def _extract_text(element: ElementHandle, selector: str | None) -> str | None:
    if not selector:
        return None
    target = element.query_selector(selector)
    if target is None:
        return None
    text = target.inner_text().strip()
    return text if text else None


def _extract_url(element: ElementHandle, selector: str | None, base_url: str) -> str | None:
    if not selector:
        return None
    target = element.query_selector(selector)
    if target is None:
        return None
    href = target.get_attribute("href")
    raw_url = href.strip() if href else target.inner_text().strip()
    if not raw_url:
        return None
    return urljoin(base_url, raw_url)


class BrowserPostCollector(PostCollector):
    """Collects job posts from a permitted web page using Playwright Chromium."""

    def __init__(self, config: BrowserCollectorConfig) -> None:
        self.config = config

    def collect(self) -> list[RawJobPost]:
        """Launch Chromium, render source_url, extract elements, and normalize to RawJobPost."""
        target_url = _validate_permitted_url(self.config.source_url)
        selectors = self.config.selectors
        posts: list[RawJobPost] = []

        session_state = None
        if self.config.session_file is not None:
            session_state = load_session_state(
                self.config.session_file,
                required_cookie_names=self.config.required_session_cookies,
            )

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=self.config.headless)
            context = None
            page = None
            try:
                context = (
                    browser.new_context(storage_state=session_state)
                    if session_state is not None
                    else browser.new_context()
                )
                page = context.new_page()
                page.set_default_timeout(self.config.timeout_ms)
                page.goto(target_url, wait_until="domcontentloaded", timeout=self.config.timeout_ms)

                elements = page.query_selector_all(selectors.item_selector)
                for idx, element in enumerate(elements):
                    content = _extract_text(element, selectors.content_selector)
                    if not content:
                        continue

                    post_id = (
                        element.get_attribute(selectors.post_id_attr)
                        or _extract_text(element, selectors.post_id_selector)
                    )
                    if not post_id:
                        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:12]
                        post_id = f"{self.config.source_name}-{idx}-{digest}"

                    posts.append(
                        RawJobPost(
                            post_id=post_id.strip(),
                            content=content,
                            is_fictional=False,
                            source=self.config.source_name,
                            posted_at=_extract_text(element, selectors.posted_at_selector),
                            location=_extract_text(element, selectors.location_selector),
                            recruiter_name=_extract_text(element, selectors.recruiter_name_selector),
                            company=_extract_text(element, selectors.company_selector),
                            email=_extract_text(element, selectors.email_selector),
                            post_url=_extract_url(element, selectors.post_url_selector, target_url),
                        )
                    )
            except PlaywrightTimeoutError as exc:
                raise CollectorError(
                    f"Navigation timed out for {target_url} after {self.config.timeout_ms}ms"
                ) from exc
            except PlaywrightError as exc:
                raise CollectorError(f"Browser collection failed for {target_url}: {exc}") from exc
            finally:
                if page is not None:
                    page.close()
                if context is not None:
                    context.close()
                browser.close()

        return posts
