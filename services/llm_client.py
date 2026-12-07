"""Structured-JSON LLM client with Gemini -> OpenRouter -> Groq fallback.

Model IDs are never hard-coded: each provider is only used when both its API key
and its model name are configured through environment variables, so retired or
renamed models in company documentation cannot silently break the pipeline.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import requests
from dotenv import load_dotenv
from pydantic import BaseModel, Field

load_dotenv()

DEFAULT_PROVIDER_ORDER = ("gemini", "openrouter", "groq")
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_GROQ_BASE_URL = "https://api.groq.com/openai/v1"

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class LLMError(Exception):
    """Base class for LLM client failures."""


class LLMConfigurationError(LLMError):
    """Raised when no usable provider configuration is available."""


class LLMProviderError(LLMError):
    """Raised when a single provider request or response parsing fails."""


class LLMUnavailableError(LLMError):
    """Raised when every configured provider fails."""

    def __init__(self, message: str, *, attempts: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.attempts = list(attempts)


@dataclass(frozen=True)
class LLMProviderConfig:
    """One configured provider (API key + model resolved from the environment)."""

    name: str
    api_key: str
    model: str
    base_url: str


@dataclass
class LLMResult:
    """Structured JSON returned by the first provider that succeeded."""

    provider: str
    model: str
    payload: dict[str, Any]
    raw_text: str
    attempts: list[str] = field(default_factory=list)


class LLMSettings(BaseModel):
    """LLM configuration loaded from environment variables."""

    provider_order: list[str] = Field(default_factory=lambda: list(DEFAULT_PROVIDER_ORDER))
    gemini_api_key: str = ""
    gemini_model: str = ""
    gemini_base_url: str = DEFAULT_GEMINI_BASE_URL
    openrouter_api_key: str = ""
    openrouter_model: str = ""
    openrouter_base_url: str = DEFAULT_OPENROUTER_BASE_URL
    groq_api_key: str = ""
    groq_model: str = ""
    groq_base_url: str = DEFAULT_GROQ_BASE_URL
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    temperature: float = 0.2

    @classmethod
    def from_env(cls) -> LLMSettings:
        """Load provider keys, models and endpoints from the environment."""
        raw_order = os.getenv("LLM_PROVIDER_ORDER", "").strip()
        order = (
            [name.strip().lower() for name in raw_order.split(",") if name.strip()]
            if raw_order
            else list(DEFAULT_PROVIDER_ORDER)
        )
        known_order = [name for name in order if name in DEFAULT_PROVIDER_ORDER] or list(
            DEFAULT_PROVIDER_ORDER
        )

        def _env(name: str, fallback: str = "") -> str:
            return os.getenv(name, "").strip() or fallback

        try:
            timeout = float(_env("LLM_TIMEOUT_SECONDS", str(DEFAULT_TIMEOUT_SECONDS)))
        except ValueError:
            timeout = DEFAULT_TIMEOUT_SECONDS
        try:
            temperature = float(_env("LLM_TEMPERATURE", "0.2"))
        except ValueError:
            temperature = 0.2

        return cls(
            provider_order=known_order,
            gemini_api_key=_env("GEMINI_API_KEY"),
            gemini_model=_env("GEMINI_MODEL"),
            gemini_base_url=_env("GEMINI_API_BASE_URL", DEFAULT_GEMINI_BASE_URL),
            openrouter_api_key=_env("OPENROUTER_API_KEY"),
            openrouter_model=_env("OPENROUTER_MODEL"),
            openrouter_base_url=_env("OPENROUTER_API_BASE_URL", DEFAULT_OPENROUTER_BASE_URL),
            groq_api_key=_env("GROQ_API_KEY"),
            groq_model=_env("GROQ_MODEL"),
            groq_base_url=_env("GROQ_API_BASE_URL", DEFAULT_GROQ_BASE_URL),
            timeout_seconds=max(1.0, timeout),
            temperature=temperature,
        )

    def provider(self, name: str) -> LLMProviderConfig | None:
        """Return the provider config when both API key and model are configured."""
        mapping = {
            "gemini": (self.gemini_api_key, self.gemini_model, self.gemini_base_url),
            "openrouter": (
                self.openrouter_api_key,
                self.openrouter_model,
                self.openrouter_base_url,
            ),
            "groq": (self.groq_api_key, self.groq_model, self.groq_base_url),
        }
        entry = mapping.get(name)
        if entry is None:
            return None
        api_key, model, base_url = entry
        if not api_key or not model:
            return None
        return LLMProviderConfig(
            name=name,
            api_key=api_key,
            model=model,
            base_url=base_url.rstrip("/"),
        )

    def available_providers(self) -> list[LLMProviderConfig]:
        """Return configured providers in fallback order."""
        providers: list[LLMProviderConfig] = []
        for name in self.provider_order:
            config = self.provider(name)
            if config is not None:
                providers.append(config)
        return providers


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse a JSON object from an LLM response, tolerating code fences."""
    cleaned = _FENCE_RE.sub("", raw_text.strip()).strip()
    if not cleaned:
        raise LLMProviderError("Provider returned an empty response.")
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise LLMProviderError("Provider response did not contain a JSON object.")
    try:
        payload = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMProviderError(f"Provider returned invalid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise LLMProviderError("Provider returned JSON that is not an object.")
    return payload


def _post_json(
    url: str,
    *,
    headers: dict[str, str],
    body: dict[str, Any],
    params: dict[str, str] | None,
    timeout: float,
) -> dict[str, Any]:
    """POST a JSON body and return the decoded JSON response."""
    try:
        response = requests.post(
            url,
            headers=headers,
            json=body,
            params=params,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise LLMProviderError(f"Provider request failed: {exc}") from exc

    if not response.ok:
        detail = (response.text or "").strip()[:300]
        raise LLMProviderError(
            f"Provider returned HTTP {response.status_code}: {detail or 'no response body'}"
        )
    try:
        data = response.json()
    except ValueError as exc:
        raise LLMProviderError("Provider returned a non-JSON HTTP response.") from exc
    if not isinstance(data, dict):
        raise LLMProviderError("Provider returned JSON that is not an object.")
    return data


def _call_gemini(
    config: LLMProviderConfig,
    prompt: str,
    *,
    settings: LLMSettings,
) -> str:
    data = _post_json(
        f"{config.base_url}/v1beta/models/{config.model}:generateContent",
        headers={"content-type": "application/json"},
        body={
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": settings.temperature,
                "responseMimeType": "application/json",
            },
        },
        params={"key": config.api_key},
        timeout=settings.timeout_seconds,
    )
    try:
        parts = data["candidates"][0]["content"]["parts"]
        return "".join(str(part.get("text", "")) for part in parts)
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMProviderError("Gemini response did not include generated text.") from exc


def _call_openai_compatible(
    config: LLMProviderConfig,
    prompt: str,
    *,
    settings: LLMSettings,
) -> str:
    data = _post_json(
        f"{config.base_url}/chat/completions",
        headers={
            "content-type": "application/json",
            "authorization": f"Bearer {config.api_key}",
        },
        body={
            "model": config.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": settings.temperature,
            "response_format": {"type": "json_object"},
        },
        params=None,
        timeout=settings.timeout_seconds,
    )
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMProviderError(
            f"{config.name} response did not include message content."
        ) from exc
    return str(content)


def generate_structured_json(
    prompt: str,
    *,
    settings: LLMSettings | None = None,
) -> LLMResult:
    """Return a validated JSON object from the first provider that succeeds.

    Providers are tried in ``LLM_PROVIDER_ORDER``; unconfigured providers are
    skipped. Every failure is recorded so callers can report which providers
    were attempted.
    """
    active = settings or LLMSettings.from_env()
    providers = active.available_providers()
    if not providers:
        raise LLMConfigurationError(
            "No LLM provider is configured. Set an API key and model for at least one of "
            "GEMINI, OPENROUTER, or GROQ."
        )

    attempts: list[str] = []
    for config in providers:
        try:
            if config.name == "gemini":
                raw_text = _call_gemini(config, prompt, settings=active)
            else:
                raw_text = _call_openai_compatible(config, prompt, settings=active)
            payload = _extract_json_object(raw_text)
            return LLMResult(
                provider=config.name,
                model=config.model,
                payload=payload,
                raw_text=raw_text,
                attempts=attempts,
            )
        except LLMProviderError as exc:
            attempts.append(f"{config.name}: {exc}")
            continue

    raise LLMUnavailableError(
        "All configured LLM providers failed: " + "; ".join(attempts),
        attempts=attempts,
    )
