"""Configurable daily real-delivery limits and throttling safeguards (Phase 10).

Only real (SMTP) deliveries consume the daily counter. Simulated (mock) deliveries
never touch it, so dry runs and test batches cannot exhaust the live budget.

Real deliveries are additionally spaced by a process-wide throttle
(``EMAIL_THROTTLE_SECONDS``, default 3 seconds) so concurrent requests cannot
fire several Gmail messages back to back.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel
from sqlalchemy import case, select, update
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from database.models import DailyDeliveryCounter

logger = logging.getLogger(__name__)

DEFAULT_DAILY_DELIVERY_LIMIT = 50
MIN_DAILY_DELIVERY_LIMIT = 0
MAX_DAILY_DELIVERY_LIMIT = 1000
DEFAULT_THROTTLE_SECONDS = 3.0
MAX_THROTTLE_SECONDS = 60.0
DEFAULT_REAL_THROTTLE_SECONDS = 3.0
MAX_REAL_THROTTLE_SECONDS = 60.0

_CLAIM_RETRIES = 3


class DeliveryLimitError(Exception):
    """Base class for daily delivery limit failures."""


class DeliveryLimitExceededError(DeliveryLimitError):
    """Raised when the configured daily real-delivery limit is already used up."""


class DeliveryLimitSettings(BaseModel):
    """Daily delivery limit and throttling configuration loaded from the environment.

    ``throttle_seconds`` spaces simulated batch deliveries
    (``BATCH_THROTTLE_SECONDS``); ``real_throttle_seconds`` spaces real SMTP
    deliveries (``EMAIL_THROTTLE_SECONDS``, default 3 seconds).
    """

    daily_limit: int = DEFAULT_DAILY_DELIVERY_LIMIT
    throttle_seconds: float = DEFAULT_THROTTLE_SECONDS
    real_throttle_seconds: float = DEFAULT_REAL_THROTTLE_SECONDS

    @classmethod
    def from_env(cls) -> DeliveryLimitSettings:
        raw_limit = os.getenv("DAILY_DELIVERY_LIMIT", str(DEFAULT_DAILY_DELIVERY_LIMIT)).strip()
        try:
            limit = int(raw_limit)
        except ValueError:
            limit = DEFAULT_DAILY_DELIVERY_LIMIT
        raw_throttle = os.getenv("BATCH_THROTTLE_SECONDS", str(DEFAULT_THROTTLE_SECONDS)).strip()
        try:
            throttle = float(raw_throttle)
        except ValueError:
            throttle = DEFAULT_THROTTLE_SECONDS
        raw_real_throttle = os.getenv(
            "EMAIL_THROTTLE_SECONDS", str(DEFAULT_REAL_THROTTLE_SECONDS)
        ).strip()
        try:
            real_throttle = float(raw_real_throttle)
        except ValueError:
            real_throttle = DEFAULT_REAL_THROTTLE_SECONDS
        return cls(
            daily_limit=min(max(limit, MIN_DAILY_DELIVERY_LIMIT), MAX_DAILY_DELIVERY_LIMIT),
            throttle_seconds=min(max(throttle, 0.0), MAX_THROTTLE_SECONDS),
            real_throttle_seconds=min(max(real_throttle, 0.0), MAX_REAL_THROTTLE_SECONDS),
        )


class DailyDeliveryUsage(BaseModel):
    """Current daily real-delivery usage for the configured limit."""

    day: str
    real_sent: int
    limit: int
    remaining: int


def _utc_day(now: datetime | None = None) -> str:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).date().isoformat()


def _naive_utc(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def daily_delivery_usage(
    db: Session,
    *,
    limit: int | None = None,
    now: datetime | None = None,
) -> DailyDeliveryUsage:
    """Return today's real-delivery usage without modifying it."""
    active_limit = (
        DeliveryLimitSettings.from_env().daily_limit if limit is None else max(int(limit), 0)
    )
    day = _utc_day(now)
    try:
        current = db.scalar(
            select(DailyDeliveryCounter.real_sent).where(DailyDeliveryCounter.day == day)
        )
    except SQLAlchemyError as exc:
        raise DeliveryLimitError(f"Failed to read daily delivery usage: {exc}") from exc
    used = int(current or 0)
    return DailyDeliveryUsage(
        day=day,
        real_sent=used,
        limit=active_limit,
        remaining=max(active_limit - used, 0),
    )


def claim_daily_delivery(
    db: Session,
    *,
    limit: int | None = None,
    now: datetime | None = None,
) -> DailyDeliveryUsage:
    """Atomically claim one real delivery slot for today, or raise on the limit.

    The claim is a single conditional UPDATE (``real_sent < limit``), so two
    concurrent requests can never both consume the last remaining slot.
    """
    active_limit = (
        DeliveryLimitSettings.from_env().daily_limit if limit is None else max(int(limit), 0)
    )
    day = _utc_day(now)
    moment = now or datetime.now(timezone.utc)
    if active_limit <= 0:
        raise DeliveryLimitExceededError(
            f"Daily real delivery limit is 0 for {day}; no email can be dispatched today."
        )

    claim_stmt = (
        update(DailyDeliveryCounter)
        .where(
            DailyDeliveryCounter.day == day,
            DailyDeliveryCounter.real_sent < active_limit,
        )
        .values(real_sent=DailyDeliveryCounter.real_sent + 1, updated_at=_naive_utc(moment))
    )

    for attempt in range(_CLAIM_RETRIES):
        try:
            result = db.execute(claim_stmt)
            db.commit()
            if result.rowcount == 1:
                return daily_delivery_usage(db, limit=active_limit, now=now)

            # No counter row yet for today: create it with the first claim.
            try:
                db.add(
                    DailyDeliveryCounter(
                        day=day,
                        real_sent=1,
                        updated_at=_naive_utc(moment),
                    )
                )
                db.commit()
                return daily_delivery_usage(db, limit=active_limit, now=now)
            except IntegrityError:
                # Another request created the row first; retry the conditional claim.
                db.rollback()
                continue
        except OperationalError as exc:
            db.rollback()
            if attempt == _CLAIM_RETRIES - 1:
                raise DeliveryLimitError(
                    f"Failed to claim a daily delivery slot: {exc}"
                ) from exc
            time.sleep(0.05 * (attempt + 1))
        except SQLAlchemyError as exc:
            db.rollback()
            raise DeliveryLimitError(f"Failed to claim a daily delivery slot: {exc}") from exc

    usage = daily_delivery_usage(db, limit=active_limit, now=now)
    raise DeliveryLimitExceededError(
        f"Daily real delivery limit of {active_limit} reached for {day}; "
        f"{usage.real_sent} real email(s) already dispatched."
    )


def release_daily_delivery(db: Session, *, now: datetime | None = None) -> DailyDeliveryUsage:
    """Return a claimed slot after a definite pre-send failure (never after 'uncertain')."""
    day = _utc_day(now)
    try:
        db.execute(
            update(DailyDeliveryCounter)
            .where(DailyDeliveryCounter.day == day)
            .values(
                real_sent=case(
                    (DailyDeliveryCounter.real_sent > 0, DailyDeliveryCounter.real_sent - 1),
                    else_=0,
                ),
                updated_at=_naive_utc(now or datetime.now(timezone.utc)),
            )
        )
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise DeliveryLimitError(f"Failed to release a daily delivery slot: {exc}") from exc
    return daily_delivery_usage(db, now=now)


class RealSendThrottle:
    """Process-wide gate that spaces real SMTP deliveries.

    The lock is held while waiting, so two concurrent requests cannot dispatch
    inside the same throttle window: each dispatch starts at least ``seconds``
    after the previous one. The gate is intentionally per-process; separate
    installations sharing one Gmail account need their own deployment limits.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_dispatch: float | None = None

    def wait(
        self,
        seconds: float,
        *,
        sleep_fn: Callable[[float], None] | None = None,
        monotonic: Callable[[], float] | None = None,
    ) -> float:
        """Block until the throttle window has elapsed; return seconds waited."""
        if seconds <= 0:
            return 0.0
        clock = monotonic or time.monotonic
        sleeper = sleep_fn or time.sleep
        waited = 0.0
        with self._lock:
            now = clock()
            if self._last_dispatch is not None:
                remaining = seconds - (now - self._last_dispatch)
                if remaining > 0:
                    sleeper(remaining)
                    waited = remaining
            self._last_dispatch = clock()
        return waited

    def reset(self) -> None:
        """Clear the recorded dispatch time (used by tests and manual resets)."""
        with self._lock:
            self._last_dispatch = None


_REAL_SEND_THROTTLE = RealSendThrottle()


def throttle_real_send(
    seconds: float | None = None,
    *,
    sleep_fn: Callable[[float], None] | None = None,
    monotonic: Callable[[], float] | None = None,
) -> float:
    """Wait for the real-delivery throttle window and return seconds waited."""
    active = (
        DeliveryLimitSettings.from_env().real_throttle_seconds
        if seconds is None
        else max(float(seconds), 0.0)
    )
    return _REAL_SEND_THROTTLE.wait(active, sleep_fn=sleep_fn, monotonic=monotonic)


def reset_real_send_throttle() -> None:
    """Reset the process-wide real-delivery throttle (tests only)."""
    _REAL_SEND_THROTTLE.reset()


def seconds_until_next_day(now: datetime | None = None) -> int:
    """Return whole seconds remaining until the next UTC day boundary."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    moment = moment.astimezone(timezone.utc)
    tomorrow = (moment + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(int((tomorrow - moment).total_seconds()), 0)
