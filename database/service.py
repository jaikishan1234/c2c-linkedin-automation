"""Reusable SQLite database operations for storing and querying leads."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from database.models import Lead


class DatabaseServiceError(Exception):
    """Raised when a database operation fails."""


class LeadInput(BaseModel):
    """Normalized input payload for persisting a lead."""

    post_id: str | None = None
    post_url: str | None = None
    recruiter_name: str | None = None
    recruiter_email: str | None = None
    company: str | None = None
    job_category: str
    location: str | None = None
    post_content: str | None = None
    posted_at: str | None = None


class SaveLeadsResult(BaseModel):
    """Insertion and duplicate statistics returned by save_leads."""

    total_received: int
    inserted_count: int
    duplicate_count: int
    inserted_ids: list[int]


def _normalize_optional(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = value.strip()
    return cleaned if cleaned else None


def _coerce_lead_input(item: LeadInput | BaseModel) -> LeadInput:
    if isinstance(item, LeadInput):
        return item

    # Support ExtractedLead (uses `email`) as well as API request models (`recruiter_email`).
    data = item.model_dump()
    if "recruiter_email" not in data and "email" in data:
        data["recruiter_email"] = data.pop("email")
    return LeadInput.model_validate(data)


def save_leads(db: Session, leads: Sequence[LeadInput | BaseModel]) -> SaveLeadsResult:
    """Persist leads while preventing duplicate post_url (and post_id when URL is missing)."""
    normalized_items = [_coerce_lead_input(item) for item in leads]
    total_received = len(normalized_items)

    if total_received == 0:
        return SaveLeadsResult(
            total_received=0,
            inserted_count=0,
            duplicate_count=0,
            inserted_ids=[],
        )

    candidate_urls = {
        url for item in normalized_items if (url := _normalize_optional(item.post_url)) is not None
    }
    candidate_post_ids = {
        pid
        for item in normalized_items
        if _normalize_optional(item.post_url) is None
        and (pid := _normalize_optional(item.post_id)) is not None
    }

    try:
        existing_urls: set[str] = set()
        if candidate_urls:
            existing_urls = set(
                db.scalars(select(Lead.post_url).where(Lead.post_url.in_(candidate_urls))).all()
            )

        existing_post_ids: set[str] = set()
        if candidate_post_ids:
            existing_post_ids = set(
                db.scalars(select(Lead.post_id).where(Lead.post_id.in_(candidate_post_ids))).all()
            )

        new_records: list[Lead] = []
        duplicate_count = 0

        for item in normalized_items:
            url = _normalize_optional(item.post_url)
            post_id = _normalize_optional(item.post_id)

            if url is not None:
                if url in existing_urls:
                    duplicate_count += 1
                    continue
                existing_urls.add(url)
            elif post_id is not None:
                if post_id in existing_post_ids:
                    duplicate_count += 1
                    continue
                existing_post_ids.add(post_id)

            new_records.append(
                Lead(
                    post_id=post_id,
                    post_url=url,
                    recruiter_name=_normalize_optional(item.recruiter_name),
                    recruiter_email=_normalize_optional(item.recruiter_email),
                    company=_normalize_optional(item.company),
                    job_category=item.job_category.strip(),
                    location=_normalize_optional(item.location),
                    post_content=_normalize_optional(item.post_content),
                    posted_at=_normalize_optional(item.posted_at),
                )
            )

        if new_records:
            db.add_all(new_records)
            db.commit()
            for record in new_records:
                db.refresh(record)

        return SaveLeadsResult(
            total_received=total_received,
            inserted_count=len(new_records),
            duplicate_count=duplicate_count,
            inserted_ids=[record.id for record in new_records],
        )
    except SQLAlchemyError as exc:
        db.rollback()
        raise DatabaseServiceError(f"Failed to save leads: {exc}") from exc


def get_leads(
    db: Session,
    *,
    job_category: str | None = None,
    location: str | None = None,
    search: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[Lead]:
    """Retrieve stored leads with optional category, location, and text search filters."""
    try:
        stmt = select(Lead)

        if job_category and job_category.strip():
            stmt = stmt.where(Lead.job_category.ilike(f"%{job_category.strip()}%"))

        if location and location.strip():
            stmt = stmt.where(Lead.location.ilike(f"%{location.strip()}%"))

        if search and search.strip():
            term = f"%{search.strip()}%"
            stmt = stmt.where(
                or_(
                    Lead.recruiter_name.ilike(term),
                    Lead.recruiter_email.ilike(term),
                    Lead.company.ilike(term),
                    Lead.post_content.ilike(term),
                    Lead.location.ilike(term),
                )
            )

        stmt = stmt.order_by(Lead.created_at.desc(), Lead.id.desc()).offset(offset).limit(limit)
        return list(db.scalars(stmt).all())
    except SQLAlchemyError as exc:
        raise DatabaseServiceError(f"Failed to query leads: {exc}") from exc


def get_lead_by_id(db: Session, lead_id: int) -> Lead | None:
    """Retrieve a single lead by primary key ID, or None if not found."""
    try:
        return db.get(Lead, lead_id)
    except SQLAlchemyError as exc:
        raise DatabaseServiceError(f"Failed to fetch lead {lead_id}: {exc}") from exc
