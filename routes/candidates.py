"""FastAPI routes for managing client candidate profiles."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from database.connection import get_db
from database.service import (
    DEFAULT_CLIENTS_DIR,
    CandidateValidationError,
    DatabaseServiceError,
    create_candidate,
    delete_candidate,
    get_candidate_by_id,
    list_candidates,
    update_candidate,
)
from routes.schemas import (
    CandidateCreateRequest,
    CandidateListResponse,
    CandidateResponse,
    CandidateUpdateRequest,
)

router = APIRouter()


def get_clients_dir() -> Path:
    """Return the permitted directory for candidate resume files."""
    return DEFAULT_CLIENTS_DIR


@router.get("", response_model=CandidateListResponse)
def get_candidates(
    active_only: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> CandidateListResponse:
    """List registered client candidates."""
    try:
        items = list_candidates(db, active_only=active_only)
        return CandidateListResponse(
            total=len(items),
            items=[CandidateResponse.model_validate(item) for item in items],
        )
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc


@router.post("", response_model=CandidateResponse, status_code=status.HTTP_201_CREATED)
def register_candidate(
    payload: CandidateCreateRequest,
    db: Session = Depends(get_db),
    clients_dir: Path = Depends(get_clients_dir),
) -> CandidateResponse:
    """Create a new candidate profile with resume path validation."""
    try:
        candidate = create_candidate(db, payload, clients_dir=clients_dir)
        return CandidateResponse.model_validate(candidate)
    except CandidateValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc


@router.get("/{candidate_id}", response_model=CandidateResponse)
def retrieve_candidate(
    candidate_id: int,
    db: Session = Depends(get_db),
) -> CandidateResponse:
    """Retrieve a single candidate by ID."""
    try:
        candidate = get_candidate_by_id(db, candidate_id)
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Candidate with id {candidate_id} not found",
        )
    return CandidateResponse.model_validate(candidate)


@router.put("/{candidate_id}", response_model=CandidateResponse)
@router.patch("/{candidate_id}", response_model=CandidateResponse)
def modify_candidate(
    candidate_id: int,
    payload: CandidateUpdateRequest,
    db: Session = Depends(get_db),
    clients_dir: Path = Depends(get_clients_dir),
) -> CandidateResponse:
    """Update an existing candidate profile."""
    try:
        candidate = update_candidate(db, candidate_id, payload, clients_dir=clients_dir)
    except CandidateValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Candidate with id {candidate_id} not found",
        )
    return CandidateResponse.model_validate(candidate)


@router.delete("/{candidate_id}")
def remove_candidate(
    candidate_id: int,
    db: Session = Depends(get_db),
) -> dict[str, int | bool]:
    """Delete a candidate profile by ID."""
    try:
        deleted = delete_candidate(db, candidate_id)
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Candidate with id {candidate_id} not found",
        )
    return {"deleted": True, "id": candidate_id}
