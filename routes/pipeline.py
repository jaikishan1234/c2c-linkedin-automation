"""FastAPI routes for executing the sample-data lead pipeline."""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException, status
from sqlalchemy.orm import Session

from automation.collector import CollectorError
from database.connection import get_db
from database.service import DatabaseServiceError, get_candidate_by_id, save_leads
from routes.schemas import PipelineRunRequest, PipelineRunResponse
from services.pipeline import run_lead_pipeline

router = APIRouter()


@router.post("/run", response_model=PipelineRunResponse)
def execute_pipeline(
    payload: PipelineRunRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> PipelineRunResponse:
    """Run the sample-data collection/filtering/extraction pipeline and persist leads."""
    config = payload or PipelineRunRequest()
    try:
        target_roles = config.target_roles
        exclude_keywords = config.exclude_keywords
        exclude_w2 = config.exclude_w2

        if config.candidate_id is not None:
            candidate = get_candidate_by_id(db, config.candidate_id)
            if candidate is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Candidate with id {config.candidate_id} not found",
                )
            if not target_roles:
                target_roles = candidate.search_roles or [candidate.primary_role]
            if not exclude_keywords and candidate.exclusion_keywords:
                exclude_keywords = list(candidate.exclusion_keywords)
            elif exclude_keywords and candidate.exclusion_keywords:
                exclude_keywords = list(
                    dict.fromkeys([*candidate.exclusion_keywords, *exclude_keywords])
                )
            if any(kw.strip().lower() == "w2" for kw in (candidate.exclusion_keywords or [])):
                exclude_w2 = True

        extracted = run_lead_pipeline(
            source=config.source,
            include_keywords=config.include_keywords,
            exclude_keywords=exclude_keywords,
            match_all_keywords=config.match_all_keywords,
            strict_c2c=config.strict_c2c,
            exclude_w2=exclude_w2,
            target_roles=target_roles,
            max_age_hours=config.max_age_hours,
            us_only=config.us_only,
            reference_time=config.reference_time,
        )
        saved = save_leads(db, extracted)
        return PipelineRunResponse(
            extracted_count=len(extracted),
            inserted_count=saved.inserted_count,
            duplicate_count=saved.duplicate_count,
            inserted_ids=saved.inserted_ids,
        )
    except CollectorError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
