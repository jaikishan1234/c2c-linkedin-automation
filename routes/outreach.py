"""FastAPI routes for email template preview and user-approved outreach."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from database.connection import get_db
from database.service import (
    DatabaseServiceError,
    DuplicateOutreachError,
    finalize_outreach,
    get_candidate_by_id,
    get_lead_by_id,
    get_outreach_by_id,
    is_duplicate_outreach,
    list_outreach_history,
    record_outreach,
    reserve_outreach,
)
from routes.candidates import get_clients_dir
from routes.resumes import get_resume_output_dir
from routes.schemas import (
    EmailPreviewRequest,
    EmailPreviewResponse,
    EmailSendRequest,
    EmailSendResponse,
    FollowUpCandidateResponse,
    FollowUpEligibleListResponse,
    FollowUpPreviewRequest,
    FollowUpPreviewResponse,
    FollowUpSendRequest,
    FollowUpSendResponse,
    OutreachHistoryListResponse,
    OutreachHistoryResponse,
    ReplySyncRequest,
    ReplySyncResponse,
)
from services.email_service import (
    EmailSendError,
    EmailSettings,
    EmailValidationError,
    generate_message_id,
    is_valid_email_syntax,
    resolve_default_bcc,
    resolve_default_cc,
    send_email,
)
from services.delivery_limits import (
    DeliveryLimitError,
    DeliveryLimitExceededError,
    DeliveryLimitSettings,
    claim_daily_delivery,
    release_daily_delivery,
    throttle_real_send,
)
from services.followup_service import (
    FollowUpConfirmationError,
    FollowUpError,
    FollowUpNotEligibleError,
    FollowUpNotFoundError,
    FollowUpSendError,
    build_followup_candidate,
    build_followup_preview,
    find_eligible_followups,
    send_followup,
)
from services.imap_reply_detector import (
    ImapConfigurationError,
    ImapConnectionError,
    sync_replies,
)
from services.email_templates import render_email_template
from services.extraction import extract_jd_keywords

router = APIRouter()
logger = logging.getLogger(__name__)


def _release_daily_slot_quietly(db: Session) -> None:
    """Return a claimed daily slot after a definite pre-send failure."""
    try:
        release_daily_delivery(db)
    except DeliveryLimitError as exc:  # pragma: no cover - defensive
        logger.warning("Could not release a daily delivery slot: %s", exc)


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
    stored_keywords: list[str] = []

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
        stored_keywords = list(lead.jd_keywords or [])

    candidate = None
    if payload.candidate_id is not None:
        try:
            candidate = get_candidate_by_id(db, payload.candidate_id)
        except DatabaseServiceError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=str(exc),
            ) from exc
        if candidate is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Candidate with id {payload.candidate_id} not found",
            )

    jd_keywords = stored_keywords or extract_jd_keywords(post_content)
    settings = EmailSettings.from_env()
    rendered = render_email_template(
        recruiter_name=recruiter_name,
        job_category=job_category,
        location=location,
        sender_name=payload.sender_name or (candidate.name if candidate else settings.sender_name),
        jd_keywords=jd_keywords,
        candidate_name=candidate.name if candidate else None,
        candidate_role=candidate.primary_role if candidate else None,
        candidate_experience=candidate.experience if candidate else None,
        candidate_location=candidate.location if candidate else None,
        candidate_work_auth=candidate.work_auth if candidate else None,
        candidate_availability=candidate.availability if candidate else None,
    )

    return EmailPreviewResponse(
        subject=rendered.subject,
        body=rendered.body,
        recipient_email=recruiter_email,
        is_valid_recipient=is_valid_email_syntax(recruiter_email),
        jd_keywords=jd_keywords,
        cc=resolve_default_cc(
            settings,
            candidate_email=getattr(candidate, "email", None) if candidate else None,
            recipient=recruiter_email,
        ),
        bcc=resolve_default_bcc(settings),
    )


@router.post("/send", response_model=EmailSendResponse)
def dispatch_email(
    payload: EmailSendRequest,
    db: Session = Depends(get_db),
    clients_dir: Path = Depends(get_clients_dir),
    resume_output_dir: Path = Depends(get_resume_output_dir),
) -> EmailSendResponse:
    """Send (mock by default) a single user-reviewed email and log outreach history."""
    settings = EmailSettings.from_env()
    is_mock = settings.mock_mode or not settings.smtp_enabled
    candidate_name: str | None = None
    candidate_email: str | None = None
    recruiter_name = payload.recruiter_name
    role = payload.role
    post_url = payload.post_url

    try:
        if payload.candidate_id is not None:
            candidate = get_candidate_by_id(db, payload.candidate_id)
            if candidate is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Candidate with id {payload.candidate_id} not found",
                )
            candidate_name = candidate.name
            candidate_email = candidate.email
            role = role or candidate.primary_role

        if payload.lead_id is not None:
            lead = get_lead_by_id(db, payload.lead_id)
            if lead is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Lead with id {payload.lead_id} not found",
                )
            recruiter_name = recruiter_name or lead.recruiter_name
            post_url = post_url or lead.post_url
            role = role or lead.role or lead.job_category

        # Configured candidate/team-lead CC is visible in the preview and merged here.
        cc_recipients = resolve_default_cc(
            settings,
            candidate_email=candidate_email,
            recipient=payload.recipient_email,
        )
        for address in payload.cc or []:
            cleaned = str(address).strip()
            if cleaned and cleaned not in cc_recipients:
                cc_recipients.append(cleaned)

        if is_mock:
            if payload.candidate_id is not None and payload.recipient_email:
                if is_duplicate_outreach(
                    db,
                    candidate_id=payload.candidate_id,
                    recruiter_email=payload.recipient_email,
                    include_mock=True,
                ):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            f"Outreach already recorded for candidate #{payload.candidate_id} "
                            f"and '{payload.recipient_email.strip().lower()}'."
                        ),
                    )

            result = send_email(
                recipient=payload.recipient_email,
                subject=payload.subject,
                body=payload.body,
                confirmed=payload.confirmed,
                settings=settings,
                cc=cc_recipients,
                bcc=payload.bcc,
                attachment_path=payload.attachment_path,
                attachment_candidate_name=candidate_name,
                clients_dir=clients_dir,
                resume_output_dir=resume_output_dir,
            )
            outreach = record_outreach(
                db,
                recruiter_email=result.recipient,
                subject=result.subject,
                email_sent_status=result.status,
                lead_id=payload.lead_id,
                candidate_id=payload.candidate_id,
                recruiter_name=recruiter_name,
                role=role,
                post_url=post_url,
                candidate_name=candidate_name,
            )
        else:
            if not payload.recipient_email or not is_valid_email_syntax(payload.recipient_email):
                raise EmailValidationError("Valid recipient email address is required.")

            # Claim a real-delivery slot atomically; concurrent requests cannot bypass it.
            daily_limit = DeliveryLimitSettings.from_env().daily_limit
            claim_daily_delivery(db, limit=daily_limit)

            msg_id = generate_message_id(settings.email_from)
            try:
                reservation = reserve_outreach(
                    db,
                    recruiter_email=payload.recipient_email,
                    subject=payload.subject,
                    lead_id=payload.lead_id,
                    candidate_id=payload.candidate_id,
                    recruiter_name=recruiter_name,
                    role=role,
                    post_url=post_url,
                    candidate_name=candidate_name,
                    message_id=msg_id,
                )
            except Exception:
                _release_daily_slot_quietly(db)
                raise
            # Space real deliveries; concurrent approvals share this gate.
            throttle_real_send()
            try:
                result = send_email(
                    recipient=payload.recipient_email,
                    subject=payload.subject,
                    body=payload.body,
                    confirmed=payload.confirmed,
                    settings=settings,
                    cc=cc_recipients,
                    bcc=payload.bcc,
                    attachment_path=payload.attachment_path,
                    attachment_candidate_name=candidate_name,
                    clients_dir=clients_dir,
                    resume_output_dir=resume_output_dir,
                    message_id=msg_id,
                )
            except EmailValidationError:
                finalize_outreach(db, reservation.id, email_sent_status="failed")
                _release_daily_slot_quietly(db)
                raise
            except EmailSendError as exc:
                finalize_outreach(
                    db,
                    reservation.id,
                    email_sent_status="uncertain" if exc.uncertain_delivery else "failed",
                )
                if not exc.uncertain_delivery:
                    # A possibly delivered message keeps its slot; a definite failure releases it.
                    _release_daily_slot_quietly(db)
                raise

            outreach = finalize_outreach(
                db,
                reservation.id,
                email_sent_status=result.status,
                message_id=result.message_id,
            )
    except DeliveryLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
    except DeliveryLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except EmailValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except DuplicateOutreachError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except EmailSendError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except DatabaseServiceError as exc:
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
        outreach_id=outreach.id,
        message_id=outreach.message_id,
    )


@router.get("/history", response_model=OutreachHistoryListResponse)
def get_outreach_history(
    candidate_id: int | None = Query(default=None),
    lead_id: int | None = Query(default=None),
    recruiter_email: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> OutreachHistoryListResponse:
    """List recorded outreach history entries with optional filters."""
    try:
        items = list_outreach_history(
            db,
            candidate_id=candidate_id,
            lead_id=lead_id,
            recruiter_email=recruiter_email,
            status=status_filter,
            limit=limit,
            offset=offset,
        )
        return OutreachHistoryListResponse(
            total=len(items),
            items=[OutreachHistoryResponse.model_validate(item) for item in items],
        )
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc


@router.get("/history/{outreach_id}", response_model=OutreachHistoryResponse)
def retrieve_outreach_record(
    outreach_id: int,
    db: Session = Depends(get_db),
) -> OutreachHistoryResponse:
    """Retrieve a single outreach history record by ID."""
    try:
        record = get_outreach_by_id(db, outreach_id)
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Outreach record with id {outreach_id} not found",
        )
    return OutreachHistoryResponse.model_validate(record)


@router.get("/followups/eligible", response_model=FollowUpEligibleListResponse)
def list_eligible_followups(
    delay_days: int | None = Query(default=None, ge=1, le=365),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> FollowUpEligibleListResponse:
    """List sent outreach records that are due for one threaded follow-up."""
    try:
        records = find_eligible_followups(db, delay_days=delay_days, limit=limit)
        items = [
            FollowUpCandidateResponse(**build_followup_candidate(record).model_dump())
            for record in records
        ]
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    return FollowUpEligibleListResponse(total=len(items), items=items)


@router.post("/followups/preview", response_model=FollowUpPreviewResponse)
def preview_followup(
    payload: FollowUpPreviewRequest,
    db: Session = Depends(get_db),
    clients_dir: Path = Depends(get_clients_dir),
    resume_output_dir: Path = Depends(get_resume_output_dir),
) -> FollowUpPreviewResponse:
    """Render the threaded follow-up preview for operator review."""
    try:
        record = get_outreach_by_id(db, payload.outreach_id)
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Outreach record with id {payload.outreach_id} not found",
        )
    if not record.message_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Outreach record has no recorded Message-ID, so a threaded follow-up "
                "cannot be generated."
            ),
        )

    try:
        preview = build_followup_preview(
            db,
            record,
            clients_dir=clients_dir,
            resume_output_dir=resume_output_dir,
        )
    except FollowUpError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    return FollowUpPreviewResponse(**preview.model_dump())


@router.post("/followups/send", response_model=FollowUpSendResponse)
def dispatch_followup(
    payload: FollowUpSendRequest,
    db: Session = Depends(get_db),
    clients_dir: Path = Depends(get_clients_dir),
    resume_output_dir: Path = Depends(get_resume_output_dir),
) -> FollowUpSendResponse:
    """Send one explicitly approved follow-up with threading headers."""
    try:
        result = send_followup(
            db,
            outreach_id=payload.outreach_id,
            confirmed=payload.confirmed,
            subject=payload.subject,
            body=payload.body,
            attachment_path=payload.attachment_path,
            cc=payload.cc,
            bcc=payload.bcc,
            clients_dir=clients_dir,
            resume_output_dir=resume_output_dir,
        )
    except DeliveryLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
    except DeliveryLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except FollowUpConfirmationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except FollowUpNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except FollowUpNotEligibleError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except FollowUpSendError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except FollowUpError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    return FollowUpSendResponse(**result.model_dump())


@router.post("/sync-replies", response_model=ReplySyncResponse)
def synchronize_replies(
    payload: ReplySyncRequest | None = None,
    db: Session = Depends(get_db),
) -> ReplySyncResponse:
    """Synchronize recruiter replies from Gmail IMAP (read-only)."""
    request_payload = payload or ReplySyncRequest()
    try:
        result = sync_replies(
            db,
            lookback_days=request_payload.lookback_days,
            message_limit=request_payload.limit or 200,
        )
    except (ImapConfigurationError, ImapConnectionError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    return ReplySyncResponse(**result.model_dump())
