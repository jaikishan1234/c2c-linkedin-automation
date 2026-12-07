"""Authorized LinkedIn API/provider collector adapter.

This module does NOT implement LinkedIn scraping, browser login, or anti-bot bypass.
Live collection requires approved API credentials and an authorized provider adapter
supplied by the organization.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Protocol

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from automation.collector import CollectorError, PostCollector, RawJobPost

load_dotenv()


class LinkedInProviderConfig(BaseModel):
    """Configuration for an approved LinkedIn API or authorized data provider."""

    provider_name: str = ""
    api_base_url: str = ""
    client_id: str = ""
    client_secret: str = ""
    access_token: str = ""
    target_roles: list[str] = Field(default_factory=list)

    @classmethod
    def from_env(cls) -> LinkedInProviderConfig:
        """Load LinkedIn provider configuration from environment variables."""
        return cls(
            provider_name=os.getenv("LINKEDIN_PROVIDER", "").strip(),
            api_base_url=os.getenv("LINKEDIN_API_BASE_URL", "").strip(),
            client_id=os.getenv("LINKEDIN_CLIENT_ID", "").strip(),
            client_secret=os.getenv("LINKEDIN_CLIENT_SECRET", "").strip(),
            access_token=os.getenv("LINKEDIN_ACCESS_TOKEN", "").strip(),
        )

    def missing_requirements(self) -> list[str]:
        """Return a list of missing configuration items required for live collection."""
        missing: list[str] = []
        if not self.provider_name:
            missing.append("LINKEDIN_PROVIDER")
        if not self.api_base_url:
            missing.append("LINKEDIN_API_BASE_URL")
        has_token = bool(self.access_token)
        has_client_creds = bool(self.client_id and self.client_secret)
        if not (has_token or has_client_creds):
            missing.append("LINKEDIN_ACCESS_TOKEN (or LINKEDIN_CLIENT_ID and LINKEDIN_CLIENT_SECRET)")
        return missing

    def is_configured(self) -> bool:
        """Return True when minimum provider and credential settings are present."""
        return len(self.missing_requirements()) == 0


class LinkedInProviderAdapter(Protocol):
    """Protocol for an approved LinkedIn API/provider implementation."""

    def fetch_posts(self, config: LinkedInProviderConfig) -> list[RawJobPost]:
        """Fetch and normalize job posts from the authorized provider."""


class LinkedInPostCollector(PostCollector):
    """Collector adapter for future authorized LinkedIn API/provider integrations."""

    def __init__(
        self,
        config: LinkedInProviderConfig | None = None,
        *,
        provider: LinkedInProviderAdapter | None = None,
        target_roles: Sequence[str] | None = None,
    ) -> None:
        self.config = config or LinkedInProviderConfig.from_env()
        if target_roles is not None:
            cleaned_roles = [
                role.strip()
                for role in target_roles
                if isinstance(role, str) and role.strip()
            ]
            self.config = self.config.model_copy(
                update={"target_roles": cleaned_roles}
            )
        self.provider = provider

    def collect(self) -> list[RawJobPost]:
        """Validate approved configuration and delegate to the registered provider adapter."""
        missing = self.config.missing_requirements()
        if missing:
            missing_str = ", ".join(missing)
            raise CollectorError(
                "LinkedIn live collection requires approved API credentials and provider "
                f"configuration before it can run. Missing: {missing_str}. "
                "Use the default 'sample' source for local development."
            )

        if self.provider is None:
            raise CollectorError(
                f"LinkedIn provider '{self.config.provider_name}' is configured, but no "
                "approved LinkedIn API/provider adapter is registered yet."
            )

        return self.provider.fetch_posts(self.config)
