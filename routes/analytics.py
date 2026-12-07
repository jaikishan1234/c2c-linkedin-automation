"""FastAPI routes for outreach analytics, the HTML report, and CSV exports (Phase 10)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from database.connection import get_db
from database.service import DatabaseServiceError
from routes.schemas import AnalyticsResponse
from services.analytics import (
    build_analytics,
    build_analytics_report_html,
    build_leads_csv,
    build_outreach_csv,
)

router = APIRouter()


@router.get("", response_model=AnalyticsResponse)
def get_analytics(
    candidate_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
) -> AnalyticsResponse:
    """Return lead/outreach funnel metrics with real and simulated deliveries separated."""
    try:
        summary = build_analytics(db, candidate_id=candidate_id)
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    return AnalyticsResponse.model_validate(summary.model_dump())


@router.get("/report.html", response_class=HTMLResponse)
def get_analytics_report(
    candidate_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Render the standalone dark-themed analytics report with escaped content."""
    try:
        summary = build_analytics(db, candidate_id=candidate_id)
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    html = build_analytics_report_html(summary)
    return HTMLResponse(
        content=html,
        headers={
            "Content-Disposition": 'attachment; filename="analytics_report.html"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.get("/export/leads.csv")
def export_leads(
    db: Session = Depends(get_db),
) -> Response:
    """Export collected leads as the spec-aligned recruiters.csv file."""
    try:
        content = build_leads_csv(db)
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="recruiters.csv"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.get("/export/outreach.csv")
def export_outreach(
    candidate_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
) -> Response:
    """Export outreach history as the spec-aligned email_sent_history.csv file."""
    try:
        content = build_outreach_csv(db, candidate_id=candidate_id)
    except DatabaseServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="email_sent_history.csv"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )
