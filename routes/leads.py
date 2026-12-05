"""FastAPI routes for querying and importing leads."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from database.connection import get_db
from database.service import DatabaseServiceError, get_lead_by_id, get_leads, save_leads
from routes.schemas import (
    LeadImportRequest,
    LeadImportResponse,
    LeadListResponse,
    LeadResponse,
)

router = APIRouter()


@router.get("", response_model=LeadListResponse)
def list_leads(
    job_category: str | None = Query(default=None),
    location: str | None = Query(default=None),
    search: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> LeadListResponse:
    """List or search persisted leads."""
    try:
        leads = get_leads(
            db,
            job_category=job_category,
            location=location,
            search=search,
            limit=limit,
            offset=offset,
        )
        return LeadListResponse(
            total=len(leads),
            items=[LeadResponse.model_validate(lead) for lead in leads],
        )
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc


@router.get("/{lead_id}", response_model=LeadResponse)
def retrieve_lead(
    lead_id: int,
    db: Session = Depends(get_db),
) -> LeadResponse:
    """Retrieve a single lead by its database ID."""
    try:
        lead = get_lead_by_id(db, lead_id)
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    if lead is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Lead with id {lead_id} not found",
        )
    return LeadResponse.model_validate(lead)


@router.post(
    "/import",
    response_model=LeadImportResponse,
    status_code=status.HTTP_201_CREATED,
)
def import_leads(
    payload: LeadImportRequest,
    db: Session = Depends(get_db),
) -> LeadImportResponse:
    """Validate and persist a batch of leads with duplicate detection."""
    try:
        result = save_leads(db, payload.leads)
        return LeadImportResponse.model_validate(result.model_dump())
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
