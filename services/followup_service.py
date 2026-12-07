"""Threaded follow-up eligibility, preview and operator-approved dispatch (Phase 9).

Eligibility mirrors the company spec: a record must be a successfully sent email
(``email_sent_status == "sent"``) with a recorded ``Message-ID``, no reply, no
previous follow-up, and at least ``FOLLOWUP_DELAY_DAYS`` days elapsed. Mock,
failed, sending and uncertain records are never followed up. An expired in-flight
reservation is treated as ``uncertain`` (never retried), because the process may
have crashed after SMTP accepted the message. Counters are only updated after a
successful send, using an atomic conditional UPDATE so two concurrent dispatches
cannot double-record a follow-up.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel
from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from database.models import OutreachHistory
from database.service import DatabaseServiceError, get_candidate_by_id, get_outreach_by_id
from services.email_service import (
    EmailSendError,
    EmailSendResult,
    EmailSettings,
    EmailValidationError,
    send_email,
)
from services.email_templates import render_followup_template

logger = logging.getLogger(__name__)

DEFAULT_FOLLOWUP_DELAY_DAYS = 7
MIN_FOLLOWUP_DELAY_DAYS = 1
MAX_FOLLOWUP_DELAY_DAYS = 365
DEFAULT_RESERVATION_TIMEOUT_MINUTES = 15
MIN_RESERVATION_TIMEOUT_MINUTES = 1
MAX_RESERVATION_TIMEOUT_MINUTES = 1440

# Follow-up states that may be (re)reserved. "sending" is in flight, "sent" is a
# completed real follow-up, "uncertain" may already have been delivered (including
# an expired ``sending`` reservation) and must be reconciled before any retry.
RETRIABLE_FOLLOWUP_STATES: tuple[str | None, ...] = (None, "failed", "mock_sent")


class FollowUpError(Exception):
    """Base class for follow-up failures."""


class FollowUpConfirmationError(FollowUpError):
    """Raised when a follow-up is dispatched without explicit operator approval."""


class FollowUpNotEligibleError(FollowUpError):
    """Raised when a record does not satisfy the follow-up eligibility rules."""


class FollowUpNotFoundError(FollowUpError):
    """Raised when the outreach record does not exist."""


class FollowUpSendError(FollowUpError):
    """Raised when the follow-up email itself fails to send."""

    def __init__(
        self,
        message: str,
        *,
        uncertain_delivery: bool = False,
        followup_status: str | None = None,
    ) -> None:
        super().__init__(message)
        self.uncertain_delivery = uncertain_delivery
        self.followup_status = followup_status


class FollowUpSettings(BaseModel):
    """Follow-up configuration loaded from the environment."""

    delay_days: int = DEFAULT_FOLLOWUP_DELAY_DAYS
    reservation_timeout_minutes: int = DEFAULT_RESERVATION_TIMEOUT_MINUTES

    @classmethod
    def from_env(cls) -> FollowUpSettings:
        raw = os.getenv("FOLLOWUP_DELAY_DAYS", str(DEFAULT_FOLLOWUP_DELAY_DAYS)).strip()
        try:
            value = int(raw)
        except ValueError:
            value = DEFAULT_FOLLOWUP_DELAY_DAYS
        timeout_raw = os.getenv(
            "FOLLOWUP_RESERVATION_TIMEOUT_MINUTES",
            str(DEFAULT_RESERVATION_TIMEOUT_MINUTES),
        ).strip()
        try:
            timeout = int(timeout_raw)
        except ValueError:
            timeout = DEFAULT_RESERVATION_TIMEOUT_MINUTES
        return cls(
            delay_days=min(max(value, MIN_FOLLOWUP_DELAY_DAYS), MAX_FOLLOWUP_DELAY_DAYS),
            reservation_timeout_minutes=min(
                max(timeout, MIN_RESERVATION_TIMEOUT_MINUTES),
                MAX_RESERVATION_TIMEOUT_MINUTES,
            ),
        )


class FollowUpCandidate(BaseModel):
    """One outreach record that is eligible for a follow-up."""

    outreach_id: int
    candidate_id: int | None = None
    candidate_name: str | None = None
    recruiter_name: str | None = None
    recruiter_email: str
    subject: str
    message_id: str | None = None
    sent_at: datetime
    days_waiting: int
    role: str | None = None
    post_url: str | None = None
    followup_count: int = 0
    followup_status: str | None = None
    replied: int = 0


class FollowUpPreview(BaseModel):
    """Threaded follow-up preview shown to the operator before approval."""

    outreach_id: int
    recipient_email: str
    subject: str
    body: str
    in_reply_to: str | None = None
    references: str | None = None
    candidate_name: str | None = None
    days_waiting: int
    eligible: bool
    attachment_path: str | None = None


class FollowUpSendResult(BaseModel):
    """Outcome of an approved follow-up dispatch."""

    outreach_id: int
    status: str
    mode: str
    recipient: str
    subject: str
    message: str
    message_id: str | None = None
    followup_status: str
    simulated: bool = False
    followup_count: int
    last_followup_at: datetime | None = None


def _as_aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _naive_utc(value: datetime) -> datetime:
    """SQLite stores naive UTC timestamps, so comparisons use naive UTC."""
    return _as_aware(value).astimezone(timezone.utc).replace(tzinfo=None)


def _now(now: datetime | None = None) -> datetime:
    return _as_aware(now) if now is not None else datetime.now(timezone.utc)


def resolve_delay_days(
    delay_days: int | None = None,
    settings: FollowUpSettings | None = None,
) -> int:
    """Resolve the effective delay in days, clamped to a safe range."""
    if delay_days is not None:
        value = delay_days
    elif settings is not None:
        value = settings.delay_days
    else:
        value = FollowUpSettings.from_env().delay_days
    return min(max(int(value), MIN_FOLLOWUP_DELAY_DAYS), MAX_FOLLOWUP_DELAY_DAYS)


def resolve_reservation_timeout(
    minutes: int | None = None,
    settings: FollowUpSettings | None = None,
) -> int:
    """Resolve how long an in-flight reservation blocks other dispatches."""
    if minutes is not None:
        value = minutes
    elif settings is not None:
        value = settings.reservation_timeout_minutes
    else:
        value = FollowUpSettings.from_env().reservation_timeout_minutes
    return min(
        max(int(value), MIN_RESERVATION_TIMEOUT_MINUTES),
        MAX_RESERVATION_TIMEOUT_MINUTES,
    )


def _reservation_expired(
    record: OutreachHistory,
    *,
    now: datetime | None = None,
    settings: FollowUpSettings | None = None,
) -> bool:
    """Return True when an in-flight reservation has outlived its timeout."""
    reserved_at = record.followup_reserved_at
    if reserved_at is None:
        return False
    timeout_minutes = resolve_reservation_timeout(None, settings)
    return _as_aware(reserved_at) <= _now(now) - timedelta(minutes=timeout_minutes)


def _followup_state(
    record: OutreachHistory,
    *,
    now: datetime | None = None,
    settings: FollowUpSettings | None = None,
) -> str | None:
    """Return the effective follow-up state.

    An expired ``sending`` reservation becomes ``uncertain`` rather than retriable:
    the process may have crashed after SMTP accepted the message.
    """
    status = (record.followup_status or "").strip().lower() or None
    if status != "sending":
        return status
    if _reservation_expired(record, now=now, settings=settings):
        return "uncertain"
    return status


def _expire_stale_reservation(
    db: Session,
    record: OutreachHistory,
    *,
    now: datetime | None = None,
    settings: FollowUpSettings | None = None,
) -> None:
    """Persist an expired in-flight reservation as ``uncertain`` for reconciliation."""
    if (record.followup_status or "").strip().lower() != "sending":
        return
    if not _reservation_expired(record, now=now, settings=settings):
        return
    reserved_at = record.followup_reserved_at
    try:
        db.execute(
            update(OutreachHistory)
            .where(
                OutreachHistory.id == record.id,
                OutreachHistory.followup_status == "sending",
                OutreachHistory.followup_reserved_at == reserved_at,
            )
            .values(followup_status="uncertain")
        )
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise DatabaseServiceError(
            f"Failed to expire a stale follow-up reservation for outreach {record.id}: {exc}"
        ) from exc
    db.refresh(record)
    logger.warning(
        "Stale follow-up reservation marked uncertain | outreach=%s | reserved_at=%s",
        record.id,
        reserved_at,
    )


def days_waiting(record: OutreachHistory, *, now: datetime | None = None) -> int:
    """Return how many whole days have elapsed since the outreach was sent."""
    elapsed = _now(now) - _as_aware(record.timestamp)
    return max(elapsed.days, 0)


def is_eligible(
    record: OutreachHistory,
    *,
    delay_days: int | None = None,
    settings: FollowUpSettings | None = None,
    now: datetime | None = None,
) -> bool:
    """Return True when a record may receive exactly one follow-up."""
    if record.email_sent_status != "sent":
        return False
    if record.replied or record.followup_count:
        return False
    if not record.message_id or not record.recruiter_email:
        return False
    active_delay = resolve_delay_days(delay_days, settings)
    if _now(now) - _as_aware(record.timestamp) < timedelta(days=active_delay):
        return False
    return _followup_state(record, now=now, settings=settings) in RETRIABLE_FOLLOWUP_STATES


def find_eligible_followups(
    db: Session,
    *,
    delay_days: int | None = None,
    settings: FollowUpSettings | None = None,
    now: datetime | None = None,
    limit: int = 50,
) -> list[OutreachHistory]:
    """Return outreach records that are eligible for a follow-up right now."""
    active_delay = resolve_delay_days(delay_days, settings)
    cutoff = _naive_utc(_now(now)) - timedelta(days=active_delay)
    stmt = (
        select(OutreachHistory)
        .where(
            OutreachHistory.email_sent_status == "sent",
            OutreachHistory.replied == 0,
            OutreachHistory.followup_count == 0,
            OutreachHistory.message_id.is_not(None),
            OutreachHistory.timestamp <= cutoff,
        )
        .order_by(OutreachHistory.timestamp.asc(), OutreachHistory.id.asc())
    )
    try:
        rows = list(db.scalars(stmt).all())
    except SQLAlchemyError as exc:
        raise DatabaseServiceError(f"Failed to query follow-up candidates: {exc}") from exc
    eligible: list[OutreachHistory] = []
    for record in rows:
        _expire_stale_reservation(db, record, now=now, settings=settings)
        if is_eligible(record, delay_days=delay_days, settings=settings, now=now):
            eligible.append(record)
    return eligible[:limit]


def build_followup_candidate(
    record: OutreachHistory,
    *,
    now: datetime | None = None,
) -> FollowUpCandidate:
    """Serialize an eligible record for the dashboard/API listing."""
    return FollowUpCandidate(
        outreach_id=record.id,
        candidate_id=record.candidate_id,
        candidate_name=record.candidate,
        recruiter_name=record.recruiter_name,
        recruiter_email=record.recruiter_email,
        subject=record.subject,
        message_id=record.message_id,
        sent_at=_as_aware(record.timestamp),
        days_waiting=days_waiting(record, now=now),
        role=record.role,
        post_url=record.post_url,
        followup_count=record.followup_count,
        followup_status=record.followup_status,
        replied=record.replied,
    )


def _reply_subject(subject: str) -> str:
    cleaned = subject.strip()
    if cleaned.lower().startswith("re:"):
        return cleaned
    return f"Re: {cleaned}"


def _value_proposition(candidate: object | None, record: OutreachHistory) -> str:
    """Deterministic, fact-only value proposition built from stored profile data."""
    role = ""
    experience = ""
    availability = ""
    if candidate is not None:
        role = (getattr(candidate, "primary_role", "") or "").strip()
        experience = (getattr(candidate, "experience", "") or "").strip()
        availability = (getattr(candidate, "availability", "") or "").strip()
    role = role or (record.role or "").strip() or "consultant"

    sentence = f"My background as a {role}"
    if experience:
        sentence += f" with {experience} of experience"
    sentence += " aligns closely with the requirements you shared."
    if availability:
        sentence += f" I am available {availability}."
    return sentence


def build_followup_preview(
    db: Session,
    record: OutreachHistory,
    *,
    settings: EmailSettings | None = None,
    followup_settings: FollowUpSettings | None = None,
    delay_days: int | None = None,
    sender_name: str | None = None,
    attachment_path: str | None = None,
    now: datetime | None = None,
) -> FollowUpPreview:
    """Build the threaded follow-up preview from the original outreach record."""
    candidate = None
    if record.candidate_id is not None:
        try:
            candidate = get_candidate_by_id(db, record.candidate_id)
        except DatabaseServiceError as exc:
            raise FollowUpError(str(exc)) from exc

    email_settings = settings or EmailSettings.from_env()
    resolved_sender = (
        sender_name
        or (getattr(candidate, "name", None) if candidate is not None else None)
        or record.candidate
        or email_settings.sender_name
    )
    body = render_followup_template(
        recruiter_name=record.recruiter_name,
        job_category=record.role,
        sender_name=resolved_sender,
        value_prop=_value_proposition(candidate, record),
    )
    return FollowUpPreview(
        outreach_id=record.id,
        recipient_email=record.recruiter_email,
        subject=_reply_subject(record.subject),
        body=body,
        in_reply_to=record.message_id,
        references=record.message_id,
        candidate_name=getattr(candidate, "name", None) or record.candidate,
        days_waiting=days_waiting(record, now=now),
        eligible=is_eligible(
            record,
            delay_days=delay_days,
            settings=followup_settings,
            now=now,
        ),
        attachment_path=attachment_path,
    )


def _reserve_followup(
    db: Session,
    outreach_id: int,
    *,
    reserved_at: datetime,
    delay_days: int,
    timeout_minutes: int,
) -> bool:
    """Atomically claim the follow-up slot *before* SMTP dispatch (Phase 7 pattern)."""
    cutoff = reserved_at - timedelta(days=delay_days)
    try:
        result = db.execute(
            update(OutreachHistory)
            .where(
                OutreachHistory.id == outreach_id,
                OutreachHistory.email_sent_status == "sent",
                OutreachHistory.replied == 0,
                OutreachHistory.followup_count == 0,
                OutreachHistory.message_id.is_not(None),
                OutreachHistory.timestamp <= cutoff,
                # Expired reservations are never reservable again: they may already
                # have been delivered and must be reconciled by an operator first.
                or_(
                    OutreachHistory.followup_status.is_(None),
                    OutreachHistory.followup_status.in_(("failed", "mock_sent")),
                ),
            )
            .values(followup_status="sending", followup_reserved_at=reserved_at)
        )
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise DatabaseServiceError(
            f"Failed to reserve a follow-up for outreach {outreach_id}: {exc}"
        ) from exc
    return result.rowcount == 1


def _finalize_followup(
    db: Session,
    outreach_id: int,
    *,
    outcome: str,
    reserved_at: datetime,
    completed_at: datetime,
) -> int:
    """Close our own reservation, updating real counters only for confirmed delivery."""
    values: dict[str, object] = {
        "followup_status": outcome,
        "followup_reserved_at": completed_at,
    }
    if outcome == "sent":
        values["followup_count"] = OutreachHistory.followup_count + 1
        values["last_followup_at"] = completed_at
    try:
        result = db.execute(
            update(OutreachHistory)
            .where(
                OutreachHistory.id == outreach_id,
                OutreachHistory.followup_status == "sending",
                OutreachHistory.followup_reserved_at == reserved_at,
            )
            .values(**values)
        )
        if result.rowcount != 1:
            db.rollback()
            raise FollowUpError(
                f"Follow-up reservation for outreach {outreach_id} changed while dispatching; "
                "the delivery state needs manual review."
            )
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise DatabaseServiceError(
            f"Failed to finalize follow-up for outreach {outreach_id}: {exc}"
        ) from exc

    followup_count = db.scalar(
        select(OutreachHistory.followup_count).where(OutreachHistory.id == outreach_id)
    )
    return int(followup_count or 0)


def send_followup(
    db: Session,
    *,
    outreach_id: int,
    confirmed: bool = False,
    subject: str | None = None,
    body: str | None = None,
    sender_name: str | None = None,
    settings: EmailSettings | None = None,
    followup_settings: FollowUpSettings | None = None,
    delay_days: int | None = None,
    clients_dir: Path | None = None,
    resume_output_dir: Path | None = None,
    attachment_path: str | None = None,
    cc: Sequence[str] | None = None,
    bcc: Sequence[str] | None = None,
    now: datetime | None = None,
) -> FollowUpSendResult:
    """Dispatch one operator-approved follow-up with threading headers."""
    if not confirmed:
        raise FollowUpConfirmationError(
            "Explicit operator approval (confirmed=true) is required before sending a follow-up."
        )

    try:
        record = get_outreach_by_id(db, outreach_id)
    except DatabaseServiceError as exc:
        raise FollowUpError(str(exc)) from exc
    if record is None:
        raise FollowUpNotFoundError(f"Outreach record {outreach_id} not found.")

    # Persist an expired reservation as uncertain before eligibility is judged.
    _expire_stale_reservation(db, record, now=now, settings=followup_settings)

    if not is_eligible(
        record,
        delay_days=delay_days,
        settings=followup_settings,
        now=now,
    ):
        if _followup_state(record, now=now, settings=followup_settings) == "uncertain":
            raise FollowUpNotEligibleError(
                f"Outreach record {outreach_id} has an uncertain follow-up delivery; its "
                "delivery status must be reconciled manually before it can be retried."
            )
        raise FollowUpNotEligibleError(
            f"Outreach record {outreach_id} is not eligible for a follow-up: it requires a "
            "successfully sent email with a Message-ID, no recorded reply, no completed "
            "follow-up, no follow-up awaiting confirmation, and at least "
            f"{resolve_delay_days(delay_days, followup_settings)} days elapsed."
        )

    preview = build_followup_preview(
        db,
        record,
        settings=settings,
        followup_settings=followup_settings,
        delay_days=delay_days,
        sender_name=sender_name,
        attachment_path=attachment_path,
        now=now,
    )
    final_subject = (subject or preview.subject).strip()
    final_body = (body or preview.body).strip()
    if not final_subject or not final_body:
        raise FollowUpError("Follow-up subject and body cannot be empty.")

    # Reserve the follow-up slot *before* dispatch so concurrent requests cannot both send.
    reservation_time = _naive_utc(_now(now))
    reserved = _reserve_followup(
        db,
        record.id,
        reserved_at=reservation_time,
        delay_days=resolve_delay_days(delay_days, followup_settings),
        timeout_minutes=resolve_reservation_timeout(None, followup_settings),
    )
    if not reserved:
        raise FollowUpNotEligibleError(
            f"Outreach record {outreach_id} could not be reserved for a follow-up: another "
            "request is already dispatching one, or the record is no longer eligible."
        )
    db.refresh(record)

    try:
        result: EmailSendResult = send_email(
            recipient=record.recruiter_email,
            subject=final_subject,
            body=final_body,
            confirmed=True,
            settings=settings,
            cc=cc,
            bcc=bcc,
            attachment_path=attachment_path,
            attachment_candidate_name=preview.candidate_name,
            clients_dir=clients_dir,
            resume_output_dir=resume_output_dir,
            in_reply_to=record.message_id,
            references=record.message_id,
        )
    except EmailSendError as exc:
        outcome = "uncertain" if exc.uncertain_delivery else "failed"
        _finalize_followup(
            db,
            record.id,
            outcome=outcome,
            reserved_at=reservation_time,
            completed_at=_naive_utc(_now(now)),
        )
        raise FollowUpSendError(
            str(exc),
            uncertain_delivery=exc.uncertain_delivery,
            followup_status=outcome,
        ) from exc
    except EmailValidationError as exc:
        _finalize_followup(
            db,
            record.id,
            outcome="failed",
            reserved_at=reservation_time,
            completed_at=_naive_utc(_now(now)),
        )
        raise FollowUpError(str(exc)) from exc

    # Confirmed real delivery increments the counters; simulated sends never do.
    outcome = "sent" if result.status == "sent" else "mock_sent"
    followup_count = _finalize_followup(
        db,
        record.id,
        outcome=outcome,
        reserved_at=reservation_time,
        completed_at=_naive_utc(_now(now)),
    )
    db.refresh(record)
    simulated = result.mode == "mock"

    logger.info(
        "Follow-up dispatched | outreach=%s | mode=%s | state=%s | recipient=%s",
        record.id,
        result.mode,
        outcome,
        result.recipient,
    )
    return FollowUpSendResult(
        outreach_id=record.id,
        status=result.status,
        mode=result.mode,
        recipient=result.recipient,
        subject=result.subject,
        message=result.message,
        message_id=result.message_id,
        followup_status=outcome,
        simulated=simulated,
        followup_count=followup_count,
        last_followup_at=None if simulated else record.last_followup_at,
    )
