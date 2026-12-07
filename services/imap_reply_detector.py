"""Read-only Gmail IMAP reply detection for outreach records (Phase 9).

The mailbox is opened read-only with ``BODY.PEEK`` header fetches, so messages
are never modified or marked as read. Replies are matched only by message
threading identifiers (``In-Reply-To``/``References`` containing the recorded
``Message-ID``) or, as a constrained fallback, by a normalized sender address
*and* a normalized ``Re: <original subject>`` subject. Sender address alone is
never enough, so unrelated mail is not attributed to an outreach record.
"""

from __future__ import annotations

import email
import imaplib
import logging
import os
import re
import socket
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime

from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from database.models import OutreachHistory
from database.service import DatabaseServiceError, normalize_email

logger = logging.getLogger(__name__)

DEFAULT_IMAP_HOST = "imap.gmail.com"
DEFAULT_IMAP_PORT = 993
DEFAULT_MAILBOX = "INBOX"
DEFAULT_LOOKBACK_DAYS = 30
MIN_LOOKBACK_DAYS = 1
MAX_LOOKBACK_DAYS = 365
# Hard safeguard on the search span when anchoring on old pending sends.
MAX_SEARCH_SPAN_DAYS = 365
DEFAULT_TIMEOUT_SECONDS = 30.0
FETCH_BATCH_SIZE = 100
HEADER_FIELDS = (
    "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID IN-REPLY-TO REFERENCES FROM SUBJECT DATE)])"
)

_MONTH_ABBREVIATIONS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)
_MESSAGE_ID_RE = re.compile(r"<[^>]+>")
_SUBJECT_PREFIX_RE = re.compile(r"^\s*(?:re|fw|fwd)\s*:\s*", re.IGNORECASE)


class ImapError(Exception):
    """Base class for IMAP reply-sync failures."""


class ImapConfigurationError(ImapError):
    """Raised when Gmail IMAP credentials are missing."""


class ImapConnectionError(ImapError):
    """Raised when connecting, authenticating, or querying the mailbox fails."""


class ImapSettings(BaseModel):
    """Gmail IMAP configuration loaded from existing environment variables."""

    host: str = DEFAULT_IMAP_HOST
    port: int = DEFAULT_IMAP_PORT
    mailbox: str = DEFAULT_MAILBOX
    username: str = ""
    app_password: str = ""
    lookback_days: int = DEFAULT_LOOKBACK_DAYS
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS

    @classmethod
    def from_env(cls) -> ImapSettings:
        def _env(name: str, fallback: str = "") -> str:
            return os.getenv(name, "").strip() or fallback

        try:
            port = int(_env("IMAP_PORT", str(DEFAULT_IMAP_PORT)))
        except ValueError:
            port = DEFAULT_IMAP_PORT
        try:
            lookback = int(_env("REPLY_LOOKBACK_DAYS", str(DEFAULT_LOOKBACK_DAYS)))
        except ValueError:
            lookback = DEFAULT_LOOKBACK_DAYS
        try:
            timeout = float(_env("IMAP_TIMEOUT_SECONDS", str(DEFAULT_TIMEOUT_SECONDS)))
        except ValueError:
            timeout = DEFAULT_TIMEOUT_SECONDS

        return cls(
            host=_env("IMAP_HOST", DEFAULT_IMAP_HOST),
            port=port,
            mailbox=_env("IMAP_MAILBOX", DEFAULT_MAILBOX),
            username=_env("GMAIL_EMAIL") or _env("SMTP_USER"),
            app_password=_env("GMAIL_APP_PASSWORD") or _env("SMTP_PASSWORD"),
            lookback_days=min(max(lookback, MIN_LOOKBACK_DAYS), MAX_LOOKBACK_DAYS),
            timeout_seconds=max(1.0, timeout),
        )


class ReplySyncResult(BaseModel):
    """Summary of one read-only mailbox synchronization."""

    mailbox: str
    searched_since: str
    window_source: str = "lookback_fallback"
    window_clamped: bool = False
    messages_scanned: int
    malformed_messages: int = 0
    ambiguous_messages: int = 0
    matched_outreach_ids: list[int] = Field(default_factory=list)
    updated_outreach_ids: list[int] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class ReplyMessage:
    """Threading metadata parsed from one mailbox message header block."""

    message_id: str | None
    thread_ids: frozenset[str]
    sender: str | None
    subject: str | None
    sent_at: datetime | None = None


def normalize_message_id(value: str | None) -> str | None:
    """Normalize a Message-ID for comparison (no angle brackets, lowercase)."""
    if not value:
        return None
    cleaned = value.strip().strip("<>").strip().lower()
    return cleaned or None


def extract_message_ids(value: str | None) -> frozenset[str]:
    """Extract every referenced Message-ID from an In-Reply-To/References header."""
    if not value:
        return frozenset()
    matches = _MESSAGE_ID_RE.findall(value)
    if not matches:
        matches = value.split()
    return frozenset(
        normalized
        for normalized in (normalize_message_id(item) for item in matches)
        if normalized
    )


def normalize_subject(value: str | None) -> str:
    """Strip repeated Re:/Fw: prefixes and normalize whitespace/case."""
    if not value:
        return ""
    cleaned = " ".join(value.split())
    while True:
        stripped = _SUBJECT_PREFIX_RE.sub("", cleaned, count=1)
        if stripped == cleaned:
            break
        cleaned = stripped
    return cleaned.strip().lower()


def _decode_header_value(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:  # pragma: no cover - malformed encoded words
        return value


def parse_reply_message(raw_headers: bytes) -> ReplyMessage | None:
    """Parse a raw header block; return None when it cannot be understood."""
    if not raw_headers:
        return None
    try:
        message = email.message_from_bytes(raw_headers)
    except Exception:
        return None

    message_id = normalize_message_id(message.get("Message-ID"))
    thread_ids = extract_message_ids(message.get("In-Reply-To")) | extract_message_ids(
        message.get("References")
    )
    sender = normalize_email(parseaddr(_decode_header_value(message.get("From")))[1])
    subject = normalize_subject(_decode_header_value(message.get("Subject")))
    sent_at: datetime | None = None
    raw_date = message.get("Date")
    if raw_date:
        try:
            sent_at = _as_aware(parsedate_to_datetime(raw_date))
        except (TypeError, ValueError, OverflowError):
            sent_at = None

    if not message_id and not thread_ids and not sender:
        return None
    return ReplyMessage(
        message_id=message_id,
        thread_ids=thread_ids,
        sender=sender,
        subject=subject,
        sent_at=sent_at,
    )


def _message_matches_thread(message: ReplyMessage, record: OutreachHistory) -> bool:
    """Exact threading identifier match (highest confidence, never ambiguous)."""
    record_message_id = normalize_message_id(record.message_id)
    return bool(record_message_id and record_message_id in message.thread_ids)


def _message_matches_sender_and_subject(
    message: ReplyMessage,
    record: OutreachHistory,
) -> bool:
    """Fallback match: same sender, same Re: subject, and sent after dispatch."""
    if not message.sender or not message.subject:
        return False
    if message.sender != normalize_email(record.recruiter_email):
        return False
    if message.subject != normalize_subject(record.subject):
        return False
    if message.sent_at is None:
        return False
    return message.sent_at >= _as_aware(record.timestamp)


def matches_outreach(message: ReplyMessage, record: OutreachHistory) -> bool:
    """Return True only when the message plausibly replies to this outreach."""
    return _message_matches_thread(message, record) or _message_matches_sender_and_subject(
        message, record
    )


def _as_aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _now(now: datetime | None = None) -> datetime:
    return _as_aware(now) if now is not None else datetime.now(timezone.utc)


def clamp_lookback_days(value: int | None) -> int:
    """Clamp the configurable lookback window to a bounded range."""
    if value is None:
        return DEFAULT_LOOKBACK_DAYS
    return min(max(int(value), MIN_LOOKBACK_DAYS), MAX_LOOKBACK_DAYS)


def resolve_search_window(
    pending: list[OutreachHistory],
    *,
    lookback_days: int,
    now: datetime | None = None,
) -> tuple[datetime, str, bool]:
    """Return (search cutoff, window source, clamped) for the IMAP ``SINCE`` search.

    The window starts at the oldest still-unreplied successful send, so a reply
    to an older campaign is never skipped. ``REPLY_LOOKBACK_DAYS`` is only the
    fallback when nothing is pending, and a ``MAX_SEARCH_SPAN_DAYS`` safeguard
    stops a long-dormant record from forcing an unbounded mailbox scan (the
    clamp is reported in the sync result and its errors).
    """
    moment = _now(now)
    if not pending:
        return moment - timedelta(days=lookback_days), "lookback_fallback", False
    oldest = min(_as_aware(record.timestamp) for record in pending)
    safeguard = moment - timedelta(days=MAX_SEARCH_SPAN_DAYS)
    if oldest < safeguard:
        return safeguard, "oldest_pending", True
    return oldest, "oldest_pending", False


def lookup_cutoff(
    pending: list[OutreachHistory],
    *,
    lookback_days: int,
    now: datetime | None = None,
) -> datetime:
    """Return the IMAP search cutoff for the current pending outreach records."""
    cutoff, _, _ = resolve_search_window(pending, lookback_days=lookback_days, now=now)
    return cutoff


def imap_since_date(value: datetime) -> str:
    """Format an IMAP ``SINCE`` date without relying on the system locale."""
    aware = value.astimezone(timezone.utc) if value.tzinfo else value
    return f"{aware.day:02d}-{_MONTH_ABBREVIATIONS[aware.month - 1]}-{aware.year}"


def _safe_logout(mail: object | None) -> None:
    """Always release the IMAP connection without masking the original error."""
    if mail is None:
        return
    try:
        mail.logout()  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover - defensive
        try:
            mail.shutdown()  # type: ignore[attr-defined]
        except Exception:
            pass


def _fetch_reply_messages(
    settings: ImapSettings,
    since_label: str,
    *,
    message_limit: int,
    imap_factory: object | None = None,
) -> tuple[list[ReplyMessage], int, int, list[str]]:
    """Fetch and parse header blocks since ``since_label``; always log out."""
    factory = imap_factory or imaplib.IMAP4_SSL
    messages: list[ReplyMessage] = []
    errors: list[str] = []
    scanned = 0
    malformed = 0
    mail = None

    try:
        mail = factory(  # type: ignore[operator]
            settings.host,
            settings.port,
            timeout=settings.timeout_seconds,
        )
        mail.login(settings.username, settings.app_password)
        status, _ = mail.select(settings.mailbox, readonly=True)
        if status != "OK":
            raise ImapConnectionError(
                f"Could not open mailbox '{settings.mailbox}' in read-only mode."
            )

        status, data = mail.search(None, "SINCE", since_label)
        if status != "OK":
            raise ImapConnectionError("IMAP SEARCH failed for the reply lookback window.")

        raw_ids = data[0].split() if data and data[0] else []
        if message_limit > 0 and len(raw_ids) > message_limit:
            raw_ids = raw_ids[-message_limit:]

        for start in range(0, len(raw_ids), FETCH_BATCH_SIZE):
            batch = b",".join(raw_ids[start : start + FETCH_BATCH_SIZE])
            status, fetched = mail.fetch(batch, HEADER_FIELDS)
            if status != "OK":
                errors.append("IMAP FETCH failed for one batch of headers.")
                continue
            for item in fetched or []:
                if not (isinstance(item, tuple) and len(item) >= 2):
                    continue
                raw_headers = item[1] or b""
                scanned += 1
                parsed = parse_reply_message(raw_headers)
                if parsed is None:
                    malformed += 1
                    continue
                messages.append(parsed)
    except imaplib.IMAP4.error as exc:
        raise ImapConnectionError(
            f"IMAP connection or authentication failed: {exc}"
        ) from exc
    except (OSError, socket.timeout) as exc:
        raise ImapConnectionError(f"IMAP connection failed: {exc}") from exc
    finally:
        _safe_logout(mail)

    return messages, scanned, malformed, errors


def sync_replies(
    db: Session,
    *,
    settings: ImapSettings | None = None,
    lookback_days: int | None = None,
    message_limit: int = 200,
    now: datetime | None = None,
    imap_factory: object | None = None,
) -> ReplySyncResult:
    """Read recent mailbox headers and idempotently flag matched outreach as replied."""
    active = settings or ImapSettings.from_env()
    if not active.username or not active.app_password:
        raise ImapConfigurationError(
            "GMAIL_EMAIL and GMAIL_APP_PASSWORD must be configured for IMAP reply sync."
        )

    try:
        pending = list(
            db.scalars(
                select(OutreachHistory)
                .where(
                    OutreachHistory.email_sent_status == "sent",
                    OutreachHistory.replied == 0,
                )
                .order_by(OutreachHistory.timestamp.asc(), OutreachHistory.id.asc())
            ).all()
        )
    except SQLAlchemyError as exc:
        raise DatabaseServiceError(f"Failed to load pending outreach records: {exc}") from exc

    effective_lookback = clamp_lookback_days(
        lookback_days if lookback_days is not None else active.lookback_days
    )
    cutoff, window_source, window_clamped = resolve_search_window(
        pending,
        lookback_days=effective_lookback,
        now=now,
    )
    since_label = imap_since_date(cutoff)

    messages, scanned, malformed, errors = _fetch_reply_messages(
        active,
        since_label,
        message_limit=message_limit,
        imap_factory=imap_factory,
    )
    if window_clamped:
        errors.append(
            "The oldest pending outreach is more than "
            f"{MAX_SEARCH_SPAN_DAYS} days old; the mailbox search was clamped to that "
            "safeguard, so older replies may need a manual check."
        )

    # 1. Exact threading identifiers always win and cannot be ambiguous.
    thread_matched: set[int] = {
        record.id
        for record in pending
        if any(_message_matches_thread(message, record) for message in messages)
    }

    # 2. Only messages without any threading match may use the sender/subject fallback.
    orphaned = [
        message
        for message in messages
        if not any(_message_matches_thread(message, record) for record in pending)
    ]
    fallback_matched: set[int] = set()
    ambiguous = 0
    for message in orphaned:
        candidates = [
            record
            for record in pending
            if record.id not in thread_matched
            and record.id not in fallback_matched
            and _message_matches_sender_and_subject(message, record)
        ]
        if not candidates:
            continue
        if len(candidates) > 1:
            ambiguous += 1
            errors.append(
                "Ambiguous reply skipped: sender/subject matched multiple outreach records. "
                "Threading headers are required to attribute it safely."
            )
            continue
        fallback_matched.add(candidates[0].id)

    matched = [
        record.id for record in pending if record.id in thread_matched | fallback_matched
    ]
    updated: list[int] = []
    try:
        for record_id in matched:
            result = db.execute(
                update(OutreachHistory)
                .where(OutreachHistory.id == record_id, OutreachHistory.replied == 0)
                .values(replied=1)
            )
            if result.rowcount:
                updated.append(record_id)
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise DatabaseServiceError(f"Failed to update reply status: {exc}") from exc

    logger.info(
        "IMAP reply sync | mailbox=%s | since=%s | scanned=%d | updated=%s",
        active.mailbox,
        since_label,
        scanned,
        updated,
    )
    return ReplySyncResult(
        mailbox=active.mailbox,
        searched_since=since_label,
        window_source=window_source,
        window_clamped=window_clamped,
        messages_scanned=scanned,
        malformed_messages=malformed,
        ambiguous_messages=ambiguous,
        matched_outreach_ids=matched,
        updated_outreach_ids=updated,
        errors=errors,
    )
