"""Per-candidate resume customizer hooks (company spec section 8.2).

A candidate profile may set ``customizer_key`` to select a dedicated hook for a
resume template whose structure the default extractor cannot parse cleanly.
Hooks receive the already-validated rewrite, so they cannot bypass the
no-fabrication checks performed before they run.

Hook signature::

    def hook(document, content, rewrite) -> list[str]:
        '''Apply the rewrite to ``document`` and return operator warnings.'''
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

CustomizerHook = Callable[[Any, Any, Any], list[str]]

_REGISTRY: dict[str, CustomizerHook] = {}


def register_customizer(key: str, hook: CustomizerHook) -> None:
    """Register a customizer hook under a stable, case-insensitive key."""
    cleaned = key.strip().lower()
    if not cleaned:
        raise ValueError("Customizer key cannot be empty.")
    _REGISTRY[cleaned] = hook


def get_customizer(key: str | None) -> CustomizerHook | None:
    """Return the hook registered for ``key``, or None for the default customizer."""
    if not key:
        return None
    return _REGISTRY.get(key.strip().lower())


def unregister_customizer(key: str) -> None:
    """Remove a previously registered customizer hook, if present."""
    _REGISTRY.pop(key.strip().lower(), None)


def available_customizers() -> list[str]:
    """Return the registered customizer keys."""
    return sorted(_REGISTRY)
