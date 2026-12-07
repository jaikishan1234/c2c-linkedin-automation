"""Data collection entrypoints for authorized sources and sample imports.

LinkedIn login and scraping are intentionally omitted at this stage.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

DEFAULT_SAMPLE_POSTS_PATH = Path(__file__).resolve().parent.parent / "data" / "sample_posts.json"


class CollectorError(Exception):
    """Raised when a post source cannot be read or parsed."""


class RawJobPost(BaseModel):
    """Validated representation of a collected job post before filtering/extraction."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    post_id: str = Field(min_length=1)
    content: str = Field(min_length=1)
    is_fictional: bool = False
    source: str = "unknown"
    posted_at: str | None = None
    location: str | None = None
    recruiter_name: str | None = None
    recruiter_profile_url: str | None = None
    company: str | None = None
    email: str | None = None
    mailto: str | None = None
    post_url: str | None = None


class PostCollector(ABC):
    """Interface for job-post collectors (sample files or future authorized APIs)."""

    @abstractmethod
    def collect(self) -> list[RawJobPost]:
        """Collect and validate job posts from the configured source."""


class SamplePostCollector(PostCollector):
    """Loads and validates fictional or exported job posts from a JSON file."""

    def __init__(
        self,
        source_path: Path | str = DEFAULT_SAMPLE_POSTS_PATH,
        *,
        skip_invalid: bool = False,
    ) -> None:
        self.source_path = Path(source_path)
        self.skip_invalid = skip_invalid

    def collect(self) -> list[RawJobPost]:
        """Read JSON array from disk and validate each item into a RawJobPost."""
        if not self.source_path.exists():
            raise CollectorError(f"Sample data file not found: {self.source_path}")

        try:
            raw_text = self.source_path.read_text(encoding="utf-8")
            payload = json.loads(raw_text)
        except OSError as exc:
            raise CollectorError(f"Failed to read {self.source_path}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise CollectorError(f"Invalid JSON in {self.source_path}: {exc}") from exc

        if not isinstance(payload, list):
            raise CollectorError(
                f"Expected a JSON array of posts in {self.source_path}, got {type(payload).__name__}"
            )

        posts: list[RawJobPost] = []
        for idx, item in enumerate(payload):
            if not isinstance(item, dict):
                if self.skip_invalid:
                    continue
                raise CollectorError(f"Record at index {idx} must be a JSON object")
            try:
                posts.append(RawJobPost.model_validate(item))
            except ValidationError as exc:
                if self.skip_invalid:
                    continue
                raise CollectorError(f"Invalid post record at index {idx}: {exc}") from exc

        return posts


def load_sample_posts(
    source_path: Path | str | None = None,
    *,
    skip_invalid: bool = False,
) -> list[RawJobPost]:
    """Load and validate sample posts from JSON."""
    path = Path(source_path) if source_path is not None else DEFAULT_SAMPLE_POSTS_PATH
    return SamplePostCollector(source_path=path, skip_invalid=skip_invalid).collect()


def get_collector(
    source: str = "sample",
    *,
    target_roles: Sequence[str] | None = None,
) -> PostCollector:
    """Return a configured PostCollector; defaults to SamplePostCollector.

    ``target_roles`` is passed to collectors that support role-specific
    collection. The sample and browser collectors ignore it; the retained
    LinkedIn provider adapter exposes it to an approved provider.
    """
    normalized = source.strip().lower()
    if normalized == "browser":
        from automation.browser_collector import BrowserCollectorConfig, BrowserPostCollector

        return BrowserPostCollector(BrowserCollectorConfig.from_env())
    if normalized == "linkedin":
        from automation.linkedin_collector import LinkedInPostCollector

        return LinkedInPostCollector(target_roles=target_roles)
    if normalized in {"sample", ""}:
        return SamplePostCollector()
    raise CollectorError(f"Unsupported collector source: '{source}'")
