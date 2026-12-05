"""Email validation, mock sending (default), and optional SMTP dispatch."""

from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage
from typing import Literal

from dotenv import load_dotenv
from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel

load_dotenv()

logger = logging.getLogger(__name__)

_PLACEHOLDER_DOMAINS = frozenset({
    "example.com",
    "example.org",
    "example.net",
})


class EmailValidationError(Exception):
    """Raised when an email address, confirmation, or payload is invalid."""


class EmailSendError(Exception):
    """Raised when SMTP dispatch fails."""


class EmailSettings(BaseModel):
    """Runtime email configuration loaded from environment variables."""

    mock_mode: bool = True
    smtp_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    email_from: str = ""
    sender_name: str = "Consulting Team"

    @classmethod
    def from_env(cls) -> EmailSettings:
        """Load email settings from environment; mock mode is enabled by default."""
        mock_raw = os.getenv("EMAIL_MOCK_MODE", "true").strip().lower()
        smtp_raw = os.getenv("SMTP_ENABLED", "false").strip().lower()
        port_raw = os.getenv("SMTP_PORT", "587").strip()
        try:
            port = int(port_raw) if port_raw else 587
        except ValueError:
            port = 587

        return cls(
            mock_mode=mock_raw not in {"false", "0", "no"},
            smtp_enabled=smtp_raw in {"true", "1", "yes"},
            smtp_host=os.getenv("SMTP_HOST", "").strip(),
            smtp_port=port,
            smtp_user=os.getenv("SMTP_USER", "").strip(),
            smtp_password=os.getenv("SMTP_PASSWORD", "").strip(),
            email_from=os.getenv("EMAIL_FROM", "").strip(),
            sender_name=os.getenv("SENDER_NAME", "Consulting Team").strip() or "Consulting Team",
        )


class EmailSendResult(BaseModel):
    """Result of a simulated or SMTP-dispatched email."""

    status: Literal["mock_sent", "sent"]
    mode: Literal["mock", "smtp"]
    recipient: str
    subject: str
    body: str
    message: str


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


def send_email(
    *,
    recipient: str | None,
    subject: str,
    body: str,
    confirmed: bool = False,
    settings: EmailSettings | None = None,
) -> EmailSendResult:
    """Simulate (default) or send an email after explicit user confirmation."""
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
        )

    if is_fictional_or_placeholder_email(normalized_recipient):
        raise EmailValidationError(
            f"Refusing to send real email to fictional or placeholder address: {normalized_recipient}"
        )

    if not active.smtp_host or not active.email_from:
        raise EmailSendError("SMTP_HOST and EMAIL_FROM must be configured for real SMTP sending.")

    msg = EmailMessage()
    msg["From"] = active.email_from
    msg["To"] = normalized_recipient
    msg["Subject"] = clean_subject
    msg.set_content(clean_body)

    try:
        with smtplib.SMTP(active.smtp_host, active.smtp_port, timeout=15) as server:
            server.starttls()
            if active.smtp_user and active.smtp_password:
                server.login(active.smtp_user, active.smtp_password)
            server.send_message(msg)
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailSendError(f"SMTP send failed: {exc}") from exc

    logger.info(
        "Email sent via SMTP | recipient=%s | subject=%r",
        normalized_recipient,
        clean_subject,
    )
    return EmailSendResult(
        status="sent",
        mode="smtp",
        recipient=normalized_recipient,
        subject=clean_subject,
        body=clean_body,
        message=f"Email sent to {normalized_recipient}.",
    )
