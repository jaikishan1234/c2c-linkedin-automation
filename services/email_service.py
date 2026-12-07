"""Email validation, mock sending (default), and Gmail SMTP dispatch."""

from __future__ import annotations

import logging
import os
import re
import smtplib
import time
import unicodedata
from collections.abc import Sequence
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, Field

from database.service import CandidateValidationError, DEFAULT_CLIENTS_DIR, validate_resume_paths

load_dotenv()

logger = logging.getLogger(__name__)

_PLACEHOLDER_DOMAINS = frozenset({
    "example.com",
    "example.org",
    "example.net",
})


class EmailValidationError(Exception):
    """Raised when an email address, confirmation, attachment, or payload is invalid."""


class EmailSendError(Exception):
    """Raised when SMTP dispatch fails or has an uncertain delivery outcome."""

    def __init__(self, message: str, *, uncertain_delivery: bool = False) -> None:
        super().__init__(message)
        self.uncertain_delivery = uncertain_delivery


class EmailSettings(BaseModel):
    """Runtime email configuration loaded from environment variables."""

    mock_mode: bool = True
    smtp_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_ssl_port: int = 465
    smtp_user: str = ""
    smtp_password: str = ""
    email_from: str = ""
    sender_name: str = "Consulting Team"
    admin_bcc_email: str | None = None
    # Optional, operator-visible CC defaults (company spec: CC candidate + lead).
    candidate_cc_enabled: bool = True
    team_lead_cc_email: str | None = None

    @classmethod
    def from_env(cls) -> EmailSettings:
        """Load email settings from environment; mock mode is enabled by default."""
        mock_raw = os.getenv("EMAIL_MOCK_MODE", "true").strip().lower()
        smtp_raw = os.getenv("SMTP_ENABLED", "false").strip().lower()
        port_raw = os.getenv("SMTP_PORT", "587").strip()
        ssl_port_raw = os.getenv("SMTP_SSL_PORT", "465").strip()
        try:
            port = int(port_raw) if port_raw else 587
        except ValueError:
            port = 587
        try:
            ssl_port = int(ssl_port_raw) if ssl_port_raw else 465
        except ValueError:
            ssl_port = 465

        gmail_email = os.getenv("GMAIL_EMAIL", "").strip()
        gmail_app_password = os.getenv("GMAIL_APP_PASSWORD", "").strip()
        smtp_user = os.getenv("SMTP_USER", "").strip() or gmail_email
        smtp_password = os.getenv("SMTP_PASSWORD", "").strip() or gmail_app_password
        email_from = os.getenv("EMAIL_FROM", "").strip() or gmail_email or smtp_user
        smtp_host = os.getenv("SMTP_HOST", "").strip() or (
            "smtp.gmail.com" if (gmail_email or gmail_app_password) else ""
        )
        admin_bcc = os.getenv("ADMIN_BCC_EMAIL", "").strip() or None
        cc_candidate_raw = os.getenv("CC_CANDIDATE", "true").strip().lower()
        team_lead_cc = os.getenv("TEAM_LEAD_CC_EMAIL", "").strip() or None

        return cls(
            mock_mode=mock_raw not in {"false", "0", "no"},
            smtp_enabled=smtp_raw in {"true", "1", "yes"},
            smtp_host=smtp_host,
            smtp_port=port,
            smtp_ssl_port=ssl_port,
            smtp_user=smtp_user,
            smtp_password=smtp_password,
            email_from=email_from,
            sender_name=os.getenv("SENDER_NAME", "Consulting Team").strip() or "Consulting Team",
            admin_bcc_email=admin_bcc,
            candidate_cc_enabled=cc_candidate_raw not in {"false", "0", "no"},
            team_lead_cc_email=team_lead_cc,
        )


class EmailSendResult(BaseModel):
    """Result of a simulated or SMTP-dispatched email."""

    status: Literal["mock_sent", "sent"]
    mode: Literal["mock", "smtp"]
    recipient: str
    subject: str
    body: str
    message: str
    message_id: str | None = None
    in_reply_to: str | None = None
    references: str | None = None
    cc: list[str] = Field(default_factory=list)
    bcc: list[str] = Field(default_factory=list)
    attachment_filename: str | None = None


def is_valid_email_syntax(email: str | None) -> bool:
    """Return True if email is non-empty and syntactically valid."""
    if not email or not isinstance(email, str) or not email.strip():
        return False
    try:
        validate_email(email.strip(), check_deliverability=False)
        return True
    except EmailNotValidError:
        return False


def validate_recipient_email(email: str | None) -> str:
    """Validate recipient email syntax and return normalized address."""
    if not email or not isinstance(email, str) or not email.strip():
        raise EmailValidationError("Recipient email address is missing.")
    try:
        info = validate_email(email.strip(), check_deliverability=False)
        return info.normalized
    except EmailNotValidError as exc:
        raise EmailValidationError(f"Invalid recipient email address: {exc}") from exc


def _normalize_email_list(addresses: Sequence[str] | str | None) -> list[str]:
    if not addresses:
        return []
    raw_items = [addresses] if isinstance(addresses, str) else list(addresses)
    normalized: list[str] = []
    for item in raw_items:
        for part in str(item).split(","):
            cleaned = part.strip()
            if not cleaned:
                continue
            addr = validate_recipient_email(cleaned)
            if addr not in normalized:
                normalized.append(addr)
    return normalized


def resolve_default_cc(
    settings: EmailSettings,
    *,
    candidate_email: str | None = None,
    recipient: str | None = None,
) -> list[str]:
    """Return the configured default CC recipients for operator review.

    The candidate address is only added when ``CC_CANDIDATE`` is enabled, the
    stored address is syntactically valid, and it is neither a reserved
    fictional/testing domain nor the primary recipient; the optional team lead
    address (``TEAM_LEAD_CC_EMAIL``) is added when configured. Admin BCC handling
    stays separate so it continues to work unchanged.
    """
    recipients: list[str] = []
    primary = (recipient or "").strip().lower()
    if (
        settings.candidate_cc_enabled
        and candidate_email
        and is_valid_email_syntax(candidate_email)
        and not is_fictional_or_placeholder_email(candidate_email)
    ):
        candidate_address = validate_recipient_email(candidate_email)
        if candidate_address.lower() != primary:
            recipients.append(candidate_address)
    if settings.team_lead_cc_email:
        for address in _normalize_email_list(settings.team_lead_cc_email):
            if address not in recipients and address.lower() != primary:
                recipients.append(address)
    return recipients


def resolve_default_bcc(settings: EmailSettings) -> list[str]:
    """Return the configured admin BCC recipients for operator review."""
    if not settings.admin_bcc_email:
        return []
    return _normalize_email_list(settings.admin_bcc_email)


def is_fictional_or_placeholder_email(email: str) -> bool:
    """Return True for reserved fictional/test domains such as *.example or example.com."""
    domain = email.rsplit("@", maxsplit=1)[-1].lower()
    return (
        domain.endswith(".example")
        or domain == "example"
        or domain.endswith(".invalid")
        or domain.endswith(".test")
        or domain in _PLACEHOLDER_DOMAINS
    )


def generate_message_id(email_from: str | None = None) -> str:
    """Generate a unique RFC-2822 Message-ID for threaded follow-ups."""
    domain: str | None = None
    if email_from and "@" in email_from:
        domain = email_from.rsplit("@", maxsplit=1)[-1].strip() or None
    return make_msgid(domain=domain)


def sanitize_attachment_filename(
    candidate_name: str | None = None,
    *,
    timestamp: int | None = None,
) -> str:
    """Build an ASCII-safe timestamped PDF attachment filename."""
    ts = int(time.time()) if timestamp is None else timestamp
    ascii_name = (
        unicodedata.normalize("NFKD", candidate_name or "")
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    safe_prefix = re.sub(r"[^A-Za-z0-9]+", "_", ascii_name).strip("_") or "Candidate"
    return f"{safe_prefix}_Resume_{ts}.pdf"


def resolve_validated_pdf_attachment(
    attachment_path: str,
    *,
    clients_dir: Path | None = None,
    resume_output_dir: Path | None = None,
) -> Path:
    """Validate that an attachment is an existing PDF inside a permitted directory.

    Permitted roots are the clients resume directory and, when provided, the
    protected resume-output directory holding AI-customized resumes.
    """
    roots: list[Path] = [(clients_dir or DEFAULT_CLIENTS_DIR).resolve()]
    if resume_output_dir is not None:
        roots.append(resume_output_dir.resolve())

    first_error: str | None = None
    for allowed_root in roots:
        try:
            validated = validate_resume_paths([attachment_path], clients_dir=allowed_root)
        except CandidateValidationError as exc:
            if first_error is None:
                first_error = str(exc)
            continue

        rel_or_abs = Path(validated[0])
        if rel_or_abs.suffix.lower() != ".pdf":
            raise EmailValidationError(
                f"Only PDF attachments are supported for email outreach: {attachment_path}"
            )

        if rel_or_abs.is_absolute():
            return rel_or_abs.resolve()
        if rel_or_abs.parts and rel_or_abs.parts[0].lower() == allowed_root.name.lower():
            return (allowed_root.parent / rel_or_abs).resolve()
        return (allowed_root / rel_or_abs).resolve()

    suffix = (
        ""
        if resume_output_dir is None
        else " Customized resumes must be stored in the resume output directory."
    )
    raise EmailValidationError(f"{first_error or 'Invalid attachment path.'}{suffix}")


def _send_with_starttls(
    msg: EmailMessage,
    host: str,
    port: int,
    user: str,
    password: str,
) -> None:
    send_attempted = False
    try:
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.starttls()
            if user and password:
                server.login(user, password)
            send_attempted = True
            server.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        raise EmailSendError(f"SMTP authentication failed: {exc}", uncertain_delivery=False) from exc
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailSendError(
            f"SMTP send failed: {exc}",
            uncertain_delivery=send_attempted,
        ) from exc


def _send_with_ssl(
    msg: EmailMessage,
    host: str,
    port: int,
    user: str,
    password: str,
) -> None:
    send_attempted = False
    try:
        with smtplib.SMTP_SSL(host, port, timeout=15) as server:
            if user and password:
                server.login(user, password)
            send_attempted = True
            server.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        raise EmailSendError(f"SMTP SSL authentication failed: {exc}", uncertain_delivery=False) from exc
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailSendError(
            f"SMTP SSL send failed: {exc}",
            uncertain_delivery=send_attempted,
        ) from exc


def send_email(
    *,
    recipient: str | None,
    subject: str,
    body: str,
    confirmed: bool = False,
    settings: EmailSettings | None = None,
    cc: Sequence[str] | str | None = None,
    bcc: Sequence[str] | str | None = None,
    attachment_path: str | None = None,
    attachment_candidate_name: str | None = None,
    clients_dir: Path | None = None,
    resume_output_dir: Path | None = None,
    message_id: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> EmailSendResult:
    """Simulate (default) or send an email via Gmail SMTP after explicit user confirmation."""
    if not confirmed:
        raise EmailValidationError("Explicit user confirmation is required before sending.")

    normalized_recipient = validate_recipient_email(recipient)
    clean_subject = subject.strip()
    clean_body = body.strip()
    if not clean_subject:
        raise EmailValidationError("Email subject cannot be empty.")
    if not clean_body:
        raise EmailValidationError("Email body cannot be empty.")

    active = settings or EmailSettings.from_env()
    cc_list = _normalize_email_list(cc)
    bcc_list = _normalize_email_list(bcc)
    if active.admin_bcc_email:
        for admin_addr in _normalize_email_list(active.admin_bcc_email):
            if admin_addr not in bcc_list:
                bcc_list.append(admin_addr)

    resolved_pdf: Path | None = None
    attachment_filename: str | None = None
    if attachment_path and attachment_path.strip():
        resolved_pdf = resolve_validated_pdf_attachment(
            attachment_path.strip(),
            clients_dir=clients_dir,
            resume_output_dir=resume_output_dir,
        )
        attachment_filename = sanitize_attachment_filename(attachment_candidate_name)

    if active.mock_mode or not active.smtp_enabled:
        logger.info(
            "Mock email simulated | recipient=%s | subject=%r | body_length=%d",
            normalized_recipient,
            clean_subject,
            len(clean_body),
        )
        return EmailSendResult(
            status="mock_sent",
            mode="mock",
            recipient=normalized_recipient,
            subject=clean_subject,
            body=clean_body,
            message=f"Mock email simulated for {normalized_recipient} (no external SMTP contacted).",
            message_id=None,
            in_reply_to=in_reply_to,
            references=references,
            cc=cc_list,
            bcc=bcc_list,
            attachment_filename=attachment_filename,
        )

    for addr in [normalized_recipient, *cc_list, *bcc_list]:
        if is_fictional_or_placeholder_email(addr):
            raise EmailValidationError(
                f"Refusing to send real email to fictional or placeholder address: {addr}"
            )

    if not active.smtp_host or not active.email_from:
        raise EmailSendError("SMTP_HOST and EMAIL_FROM (or GMAIL_EMAIL) must be configured for real SMTP sending.")

    msg_id = message_id or generate_message_id(active.email_from)
    msg = EmailMessage()
    msg["From"] = active.email_from
    msg["To"] = normalized_recipient
    if cc_list:
        msg["Cc"] = ", ".join(cc_list)
    if bcc_list:
        msg["Bcc"] = ", ".join(bcc_list)
    msg["Subject"] = clean_subject
    msg["Message-ID"] = msg_id
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references
    msg.set_content(clean_body)

    if resolved_pdf is not None and attachment_filename is not None:
        msg.add_attachment(
            resolved_pdf.read_bytes(),
            maintype="application",
            subtype="pdf",
            filename=attachment_filename,
        )

    if active.smtp_port == 465:
        _send_with_ssl(msg, active.smtp_host, active.smtp_port, active.smtp_user, active.smtp_password)
    elif active.smtp_port == 587:
        try:
            _send_with_starttls(
                msg,
                active.smtp_host,
                active.smtp_port,
                active.smtp_user,
                active.smtp_password,
            )
        except EmailSendError as exc:
            if exc.uncertain_delivery or "authentication failed" in str(exc).lower():
                raise
            logger.warning(
                "STARTTLS on %s:%s failed before send; falling back to SSL on port %s",
                active.smtp_host,
                active.smtp_port,
                active.smtp_ssl_port,
            )
            _send_with_ssl(
                msg,
                active.smtp_host,
                active.smtp_ssl_port,
                active.smtp_user,
                active.smtp_password,
            )
    else:
        _send_with_starttls(
            msg,
            active.smtp_host,
            active.smtp_port,
            active.smtp_user,
            active.smtp_password,
        )

    logger.info(
        "Email sent via SMTP | recipient=%s | subject=%r | message_id=%s",
        normalized_recipient,
        clean_subject,
        msg_id,
    )
    return EmailSendResult(
        status="sent",
        mode="smtp",
        recipient=normalized_recipient,
        subject=clean_subject,
        body=clean_body,
        message=f"Email sent to {normalized_recipient}.",
        message_id=msg_id,
        in_reply_to=in_reply_to,
        references=references,
        cc=cc_list,
        bcc=bcc_list,
        attachment_filename=attachment_filename,
    )
