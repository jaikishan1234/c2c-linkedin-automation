"""FastAPI routes for AI resume customization (Phase 8)."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from database.connection import get_db
from database.service import DatabaseServiceError, get_candidate_by_id, get_lead_by_id
from routes.candidates import get_clients_dir
from routes.schemas import ResumeCustomizeRequest, ResumeCustomizeResponse
from services.llm_client import LLMError
from services.resume_customizer import (
    ResumeConversionError,
    ResumeCustomizationError,
    ResumeValidationError,
    customize_resume,
    default_output_dir,
)

router = APIRouter()


def get_resume_output_dir() -> Path:
    """Return the protected directory where customized resumes are written."""
    return default_output_dir()


@router.post("/customize", response_model=ResumeCustomizeResponse)
def customize_candidate_resume(
    payload: ResumeCustomizeRequest,
    db: Session = Depends(get_db),
    clients_dir: Path = Depends(get_clients_dir),
    output_dir: Path = Depends(get_resume_output_dir),
) -> ResumeCustomizeResponse:
    """Tailor a candidate resume for a job description and save a separate copy."""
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

    job_category = payload.job_category
    location = payload.location
    job_description = payload.job_description
    jd_keywords = list(payload.jd_keywords)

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
        job_category = job_category or lead.job_category
        location = location or lead.location
        job_description = job_description or lead.post_content
        if not jd_keywords:
            jd_keywords = list(lead.jd_keywords or [])

    try:
        result = customize_resume(
            candidate=candidate,
            resume_path=payload.resume_path,
            job_category=job_category,
            location=location,
            jd_keywords=jd_keywords,
            job_description=job_description,
            clients_dir=clients_dir,
            output_dir=output_dir,
            compile_pdf=payload.compile_pdf,
        )
    except ResumeValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except (ResumeConversionError, LLMError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except ResumeCustomizationError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    return ResumeCustomizeResponse(**result.model_dump())
