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
import re
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel, Field
from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from database.models import OutreachHistory
from database.service import (
    DEFAULT_CLIENTS_DIR,
    CandidateValidationError,
    DatabaseServiceError,
    get_candidate_by_id,
    get_outreach_by_id,
    validate_resume_paths,
)
from services.delivery_limits import (
    DeliveryLimitSettings,
    claim_daily_delivery,
    release_daily_delivery,
    throttle_real_send,
)
from services.email_service import (
    EmailSendError,
    EmailSendResult,
    EmailSettings,
    EmailValidationError,
    resolve_default_bcc,
    resolve_default_cc,
    resolve_validated_pdf_attachment,
    send_email,
)
from services.email_templates import render_followup_template
from services.llm_client import (
    LLMError,
    LLMResult,
    LLMSettings,
    generate_structured_json,
)

logger = logging.getLogger(__name__)

DEFAULT_FOLLOWUP_DELAY_DAYS = 7
MIN_FOLLOWUP_DELAY_DAYS = 1
MAX_FOLLOWUP_DELAY_DAYS = 365
DEFAULT_RESERVATION_TIMEOUT_MINUTES = 15
MIN_RESERVATION_TIMEOUT_MINUTES = 1
MAX_RESERVATION_TIMEOUT_MINUTES = 1440
MAX_VALUE_PROP_CHARS = 320
MAX_VALUE_PROP_SENTENCES = 2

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
    """Follow-up configuration loaded from the environment.

    ``ai_value_prop`` (``FOLLOWUP_AI_VALUE_PROP``, enabled by default) asks the
    configured LLM chain for a short value-proposition sentence; when no provider
    is configured, or the response fails the anti-fabrication checks, the
    deterministic fact-only sentence is used instead.
    """

    delay_days: int = DEFAULT_FOLLOWUP_DELAY_DAYS
    reservation_timeout_minutes: int = DEFAULT_RESERVATION_TIMEOUT_MINUTES
    ai_value_prop: bool = True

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
        ai_raw = os.getenv("FOLLOWUP_AI_VALUE_PROP", "true").strip().lower()
        return cls(
            delay_days=min(max(value, MIN_FOLLOWUP_DELAY_DAYS), MAX_FOLLOWUP_DELAY_DAYS),
            reservation_timeout_minutes=min(
                max(timeout, MIN_RESERVATION_TIMEOUT_MINUTES),
                MAX_RESERVATION_TIMEOUT_MINUTES,
            ),
            ai_value_prop=ai_raw not in {"false", "0", "no"},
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
    attachment_source: str | None = None
    value_prop: str = ""
    value_prop_source: str = "deterministic"
    cc: list[str] = Field(default_factory=list)
    bcc: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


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
    facts = _profile_facts(candidate, record)
    role = facts.get("role", "consultant")

    sentence = f"My background as a {role}"
    if facts.get("experience"):
        sentence += f" with {facts['experience']} of experience"
    sentence += " aligns closely with the requirements you shared."
    if facts.get("availability"):
        sentence += f" I am available {facts['availability']}."
    return sentence


def _profile_facts(candidate: object | None, record: OutreachHistory) -> dict[str, str]:
    """Return the verified profile facts that a value proposition may use."""
    raw = {
        "role": (getattr(candidate, "primary_role", "") or "").strip()
        or (record.role or "").strip()
        or "consultant",
        "experience": (getattr(candidate, "experience", "") or "").strip(),
        "availability": (getattr(candidate, "availability", "") or "").strip(),
        "work_authorization": (getattr(candidate, "work_auth", "") or "").strip(),
        "location": (getattr(candidate, "location", "") or "").strip(),
        "target_role": (record.role or "").strip(),
    }
    return {key: value for key, value in raw.items() if value}


def _value_prop_prompt(facts: dict[str, str]) -> str:
    """Build the anti-fabrication prompt for the AI value proposition."""
    fact_lines = "\n".join(
        f"- {key.replace('_', ' ').capitalize()}: {value}" for key, value in facts.items()
    )
    return (
        "Write the value-proposition sentence(s) for a short follow-up email from a "
        "consultant to a recruiter.\n"
        "Rules:\n"
        "- 1 or 2 sentences, at most 320 characters.\n"
        "- Use ONLY the facts listed below. Never invent employers, clients, projects, "
        "certifications, skills, technologies, dates, or years of experience.\n"
        "- Do not claim the recruiter replied, that a role is confirmed, or that an "
        "interview is scheduled.\n"
        f"Facts:\n{fact_lines}\n"
        'Return strict JSON only: {"value_proposition": "<sentence(s)>"}'
    )


def _digit_tokens(value: str) -> set[str]:
    """Return standalone numbers (so role tags like ``C2C`` are not flagged)."""
    return set(re.findall(r"(?<![A-Za-z0-9])\d+(?![A-Za-z0-9])", value or ""))


def _validate_value_prop(text: str, facts: dict[str, str]) -> str:
    """Reject generated text that invents numbers or is the wrong shape."""
    cleaned = " ".join((text or "").split()).strip()
    if not cleaned:
        raise ValueError("the provider returned an empty value proposition")
    if len(cleaned) > MAX_VALUE_PROP_CHARS:
        raise ValueError("the provider returned a value proposition that is too long")
    sentence_ends = len(re.findall(r"[.!?](?:\s|$)", cleaned))
    if sentence_ends > MAX_VALUE_PROP_SENTENCES:
        raise ValueError("the provider returned more than two sentences")
    allowed_digits = _digit_tokens(" ".join(facts.values()))
    unverified = _digit_tokens(cleaned) - allowed_digits
    if unverified:
        raise ValueError(
            "the provider introduced unverified numbers ("
            + ", ".join(sorted(unverified))
            + ")"
        )
    return cleaned


def _prefer_openrouter(settings: LLMSettings) -> LLMSettings:
    """Use OpenRouter first when it is configured, as the company spec describes."""
    if settings.openrouter_api_key and settings.openrouter_model:
        order = [
            "openrouter",
            *[name for name in settings.provider_order if name != "openrouter"],
        ]
        return settings.model_copy(update={"provider_order": order})
    return settings


def _ai_value_proposition(
    facts: dict[str, str],
    *,
    llm_generate: Callable[..., LLMResult] | None = None,
    llm_settings: LLMSettings | None = None,
) -> str:
    """Ask the configured LLM chain for a validated, fact-only value proposition."""
    generator = llm_generate or generate_structured_json
    settings = _prefer_openrouter(llm_settings or LLMSettings.from_env())
    result = generator(_value_prop_prompt(facts), settings=settings)
    payload = getattr(result, "payload", None)
    if not isinstance(payload, dict):
        raise ValueError("the provider returned no JSON object")
    return _validate_value_prop(str(payload.get("value_proposition") or ""), facts)


def select_followup_attachment(
    candidate: object | None,
    *,
    clients_dir: Path | None = None,
    resume_output_dir: Path | None = None,
) -> tuple[str | None, str | None]:
    """Pick a validated PDF resume for operator review, or (None, None).

    The newest AI-customized PDF produced for this candidate in the protected
    output directory wins; otherwise the candidate's first configured PDF resume
    is used. Nothing is attached without an operator's approval of the preview.
    """
    if candidate is None:
        return None, None
    clients_root = (clients_dir or DEFAULT_CLIENTS_DIR).resolve()
    slug = (getattr(candidate, "slug", "") or "").strip().lower()

    if resume_output_dir is not None and slug:
        try:
            customized = sorted(
                Path(resume_output_dir).glob(f"{slug}_Resume_*.pdf"),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
        except OSError:  # pragma: no cover - unreadable output directory
            customized = []
        for path in customized:
            try:
                resolved = resolve_validated_pdf_attachment(
                    str(path),
                    clients_dir=clients_root,
                    resume_output_dir=Path(resume_output_dir),
                )
            except EmailValidationError:
                continue
            return str(resolved), "customized_resume"

    configured = [str(item) for item in (getattr(candidate, "resume_candidates", None) or [])]
    configured = [item for item in configured if item.strip().lower().endswith(".pdf")]
    if not configured:
        return None, None
    try:
        validated = validate_resume_paths(configured, clients_dir=clients_root)
    except CandidateValidationError:
        return None, None
    for item in validated:
        try:
            resolved = resolve_validated_pdf_attachment(
                item,
                clients_dir=clients_root,
                resume_output_dir=resume_output_dir,
            )
        except EmailValidationError:
            continue
        return str(resolved), "configured_resume"
    return None, None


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
    clients_dir: Path | None = None,
    resume_output_dir: Path | None = None,
    ai_value_prop: bool | None = None,
    llm_generate: Callable[..., LLMResult] | None = None,
    llm_settings: LLMSettings | None = None,
    cc: Sequence[str] | None = None,
) -> FollowUpPreview:
    """Build the threaded follow-up preview from the original outreach record."""
    candidate = None
    if record.candidate_id is not None:
        try:
            candidate = get_candidate_by_id(db, record.candidate_id)
        except DatabaseServiceError as exc:
            raise FollowUpError(str(exc)) from exc

    email_settings = settings or EmailSettings.from_env()
    active_followup_settings = followup_settings or FollowUpSettings.from_env()
    resolved_sender = (
        sender_name
        or (getattr(candidate, "name", None) if candidate is not None else None)
        or record.candidate
        or email_settings.sender_name
    )

    facts = _profile_facts(candidate, record)
    value_prop = _value_proposition(candidate, record)
    value_prop_source = "deterministic"
    warnings: list[str] = []
    ai_enabled = (
        active_followup_settings.ai_value_prop if ai_value_prop is None else ai_value_prop
    )
    if ai_enabled:
        try:
            value_prop = _ai_value_proposition(
                facts,
                llm_generate=llm_generate,
                llm_settings=llm_settings,
            )
            value_prop_source = "ai"
        except (LLMError, ValueError) as exc:
            warnings.append(
                "AI value proposition skipped; the deterministic fact-only sentence is "
                f"used instead ({exc})."
            )

    resolved_attachment = attachment_path
    attachment_source = "operator" if attachment_path else None
    if not resolved_attachment:
        resolved_attachment, attachment_source = select_followup_attachment(
            candidate,
            clients_dir=clients_dir,
            resume_output_dir=resume_output_dir,
        )
        if resolved_attachment:
            warnings.append(
                "Resume attached automatically for review "
                f"({attachment_source or 'candidate resume'}): {resolved_attachment}"
            )

    preview_cc = resolve_default_cc(
        email_settings,
        candidate_email=getattr(candidate, "email", None),
        recipient=record.recruiter_email,
    )
    for address in cc or []:
        cleaned = str(address).strip()
        if cleaned and cleaned not in preview_cc:
            preview_cc.append(cleaned)

    body = render_followup_template(
        recruiter_name=record.recruiter_name,
        job_category=record.role,
        sender_name=resolved_sender,
        value_prop=value_prop,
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
        attachment_path=resolved_attachment,
        attachment_source=attachment_source,
        value_prop=value_prop,
        value_prop_source=value_prop_source,
        cc=preview_cc,
        bcc=resolve_default_bcc(email_settings),
        warnings=warnings,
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
    ai_value_prop: bool | None = None,
    llm_generate: Callable[..., LLMResult] | None = None,
    llm_settings: LLMSettings | None = None,
    daily_limit: int | None = None,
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

    email_settings = settings or EmailSettings.from_env()
    simulated = email_settings.mock_mode or not email_settings.smtp_enabled

    # Real follow-ups consume the same atomic daily budget as initial outreach.
    claimed_daily_slot = False
    if not simulated:
        claim_daily_delivery(db, limit=daily_limit)
        claimed_daily_slot = True

    def _release_slot() -> None:
        nonlocal claimed_daily_slot
        if not claimed_daily_slot:
            return
        claimed_daily_slot = False
        try:
            release_daily_delivery(db)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Could not release a daily delivery slot: %s", exc)

    try:
        preview = build_followup_preview(
            db,
            record,
            settings=email_settings,
            followup_settings=followup_settings,
            delay_days=delay_days,
            sender_name=sender_name,
            attachment_path=attachment_path,
            now=now,
            clients_dir=clients_dir,
            resume_output_dir=resume_output_dir,
            # A caller-supplied body already carries the reviewed sentence.
            ai_value_prop=ai_value_prop if body is None else False,
            llm_generate=llm_generate,
            llm_settings=llm_settings,
            cc=cc,
        )
        final_subject = (subject or preview.subject).strip()
        final_body = (body or preview.body).strip()
        if not final_subject or not final_body:
            raise FollowUpError("Follow-up subject and body cannot be empty.")
        final_attachment = attachment_path or preview.attachment_path
        merged_cc = list(preview.cc)
        for address in cc or []:
            cleaned = str(address).strip()
            if cleaned and cleaned not in merged_cc:
                merged_cc.append(cleaned)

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
    except BaseException:
        # Nothing was dispatched yet, so the daily slot is returned.
        _release_slot()
        raise

    # Space real deliveries so concurrent approvals cannot burst-send.
    if not simulated:
        throttle_real_send()

    try:
        result: EmailSendResult = send_email(
            recipient=record.recruiter_email,
            subject=final_subject,
            body=final_body,
            confirmed=True,
            settings=email_settings,
            cc=merged_cc,
            bcc=bcc,
            attachment_path=final_attachment,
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
        if not exc.uncertain_delivery:
            _release_slot()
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
        _release_slot()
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
