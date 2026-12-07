"""FastAPI routes for email template preview and user-approved outreach."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from database.connection import get_db
from database.service import DatabaseServiceError, get_lead_by_id
from routes.schemas import (
    EmailPreviewRequest,
    EmailPreviewResponse,
    EmailSendRequest,
    EmailSendResponse,
)
from services.email_service import (
    EmailSendError,
    EmailSettings,
    EmailValidationError,
    is_valid_email_syntax,
    send_email,
)
from services.email_templates import render_email_template
from services.extraction import extract_jd_keywords

router = APIRouter()


@router.post("/preview", response_model=EmailPreviewResponse)
def preview_email(
    payload: EmailPreviewRequest,
    db: Session = Depends(get_db),
) -> EmailPreviewResponse:
    """Render an email subject and body preview from a stored lead or provided fields."""
    recruiter_name = payload.recruiter_name
    recruiter_email = payload.recruiter_email
    job_category = payload.job_category
    location = payload.location
    post_content = payload.post_content

    if payload.lead_id is not None:
        try:
            lead = get_lead_by_id(db, payload.lead_id)
        except DatabaseServiceError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=str(exc),
            ) from exc

        if lead is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Lead with id {payload.lead_id} not found",
            )
        recruiter_name = recruiter_name or lead.recruiter_name
        recruiter_email = recruiter_email or lead.recruiter_email
        job_category = job_category or lead.job_category
        location = location or lead.location
        post_content = post_content or lead.post_content

    settings = EmailSettings.from_env()
    rendered = render_email_template(
        recruiter_name=recruiter_name,
        job_category=job_category,
        location=location,
        sender_name=payload.sender_name or settings.sender_name,
    )

    return EmailPreviewResponse(
        subject=rendered.subject,
        body=rendered.body,
        recipient_email=recruiter_email,
        is_valid_recipient=is_valid_email_syntax(recruiter_email),
        jd_keywords=extract_jd_keywords(post_content),
    )


@router.post("/send", response_model=EmailSendResponse)
def dispatch_email(payload: EmailSendRequest) -> EmailSendResponse:
    """Send (mock by default) a single user-reviewed and confirmed email."""
    try:
        result = send_email(
            recipient=payload.recipient_email,
            subject=payload.subject,
            body=payload.body,
            confirmed=payload.confirmed,
        )
    except EmailValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except EmailSendError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    return EmailSendResponse(
        status=result.status,
        mode=result.mode,
        recipient=result.recipient,
        subject=result.subject,
        message=result.message,
    )
