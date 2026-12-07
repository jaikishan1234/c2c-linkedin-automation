"""Reusable SQLite database operations for storing and querying leads."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from database.models import Candidate, Lead, OutreachHistory

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CLIENTS_DIR = PROJECT_ROOT / "clients"
ALLOWED_RESUME_EXTENSIONS = {".docx", ".pdf"}


class DatabaseServiceError(Exception):
    """Raised when a database operation fails."""


class CandidateValidationError(DatabaseServiceError):
    """Raised when candidate data or resume paths fail validation."""


class DuplicateOutreachError(DatabaseServiceError):
    """Raised when outreach to the same recruiter email was already recorded for a candidate."""


class LeadInput(BaseModel):
    """Normalized input payload for persisting a lead."""

    post_id: str | None = None
    post_url: str | None = None
    recruiter_name: str | None = None
    recruiter_email: str | None = None
    company: str | None = None
    job_category: str
    role: str | None = None
    email_sent_status: str | None = None
    jd_keywords: list[str] = Field(default_factory=list)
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
                    role=_normalize_optional(item.role),
                    email_sent_status=_normalize_optional(item.email_sent_status) or "pending",
                    jd_keywords=_normalize_str_list(item.jd_keywords),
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


def _normalize_str_list(values: Sequence[str] | None) -> list[str]:
    if not values:
        return []
    cleaned: list[str] = []
    for item in values:
        stripped = item.strip()
        if stripped and stripped not in cleaned:
            cleaned.append(stripped)
    return cleaned


def validate_resume_paths(
    resume_paths: Sequence[str] | None,
    *,
    clients_dir: Path | None = None,
) -> list[str]:
    """Validate local DOCX/PDF resume references strictly within the permitted clients directory."""
    if not resume_paths:
        return []

    allowed_root = (clients_dir or DEFAULT_CLIENTS_DIR).resolve()
    validated: list[str] = []
    for raw_path in resume_paths:
        cleaned = raw_path.strip()
        if not cleaned:
            raise CandidateValidationError("Resume path cannot be empty.")

        candidate_path = Path(cleaned)
        if ".." in candidate_path.parts:
            raise CandidateValidationError(f"Invalid resume path '{cleaned}': '..' is not allowed.")

        if candidate_path.suffix.lower() not in ALLOWED_RESUME_EXTENSIONS:
            raise CandidateValidationError(
                f"Unsupported resume format for '{cleaned}'. Only .docx and .pdf are supported."
            )

        if candidate_path.is_absolute():
            resolved = candidate_path.resolve()
        elif candidate_path.parts and candidate_path.parts[0].lower() == allowed_root.name.lower():
            resolved = (allowed_root.parent / candidate_path).resolve()
        else:
            resolved = (allowed_root / candidate_path).resolve()

        if not resolved.is_relative_to(allowed_root) or resolved == allowed_root:
            raise CandidateValidationError(
                f"Resume path '{cleaned}' must reside inside the permitted clients directory."
            )

        if not resolved.is_file():
            raise CandidateValidationError(f"Resume file not found: {cleaned}")

        validated.append(cleaned)
    return validated


def create_candidate(
    db: Session,
    payload: BaseModel | dict[str, Any],
    *,
    clients_dir: Path | None = None,
) -> Candidate:
    """Create and persist a new Candidate record."""
    data = payload.model_dump() if isinstance(payload, BaseModel) else dict(payload)
    slug = (data.get("slug") or "").strip().lower()
    if not slug:
        raise CandidateValidationError("Candidate slug is required.")

    primary_role = (data.get("primary_role") or "").strip()
    if not primary_role:
        raise CandidateValidationError("Candidate primary_role is required.")

    search_roles = _normalize_str_list(data.get("search_roles")) or [primary_role]
    exclusion_keywords = _normalize_str_list(data.get("exclusion_keywords"))
    resume_candidates = validate_resume_paths(data.get("resume_candidates"), clients_dir=clients_dir)

    existing = get_candidate_by_slug(db, slug)
    if existing is not None:
        raise CandidateValidationError(f"Candidate with slug '{slug}' already exists.")

    candidate = Candidate(
        slug=slug,
        name=data["name"].strip(),
        email=str(data["email"]).strip(),
        phone=_normalize_optional(data.get("phone")),
        linkedin=_normalize_optional(data.get("linkedin")),
        location=_normalize_optional(data.get("location")),
        relocation=_normalize_optional(data.get("relocation")),
        work_auth=_normalize_optional(data.get("work_auth")),
        availability=_normalize_optional(data.get("availability")),
        experience=_normalize_optional(data.get("experience")),
        primary_role=primary_role,
        search_roles=search_roles,
        exclusion_keywords=exclusion_keywords,
        resume_candidates=resume_candidates,
        customizer_key=_normalize_optional(data.get("customizer_key")),
        is_active=bool(data.get("is_active", True)),
    )
    try:
        db.add(candidate)
        db.commit()
        db.refresh(candidate)
        return candidate
    except IntegrityError as exc:
        db.rollback()
        raise CandidateValidationError(f"Candidate with slug '{slug}' already exists.") from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise DatabaseServiceError(f"Failed to create candidate: {exc}") from exc


def list_candidates(db: Session, *, active_only: bool = False) -> list[Candidate]:
    """List candidate profiles ordered by name."""
    try:
        stmt = select(Candidate)
        if active_only:
            stmt = stmt.where(Candidate.is_active.is_(True))
        stmt = stmt.order_by(Candidate.name.asc(), Candidate.id.asc())
        return list(db.scalars(stmt).all())
    except SQLAlchemyError as exc:
        raise DatabaseServiceError(f"Failed to list candidates: {exc}") from exc


def get_candidate_by_id(db: Session, candidate_id: int) -> Candidate | None:
    """Retrieve a single candidate by ID, or None if not found."""
    try:
        return db.get(Candidate, candidate_id)
    except SQLAlchemyError as exc:
        raise DatabaseServiceError(f"Failed to fetch candidate {candidate_id}: {exc}") from exc


def get_candidate_by_slug(db: Session, slug: str) -> Candidate | None:
    """Retrieve a single candidate by normalized slug, or None if not found."""
    cleaned = slug.strip().lower()
    if not cleaned:
        return None
    try:
        return db.scalars(select(Candidate).where(Candidate.slug == cleaned)).first()
    except SQLAlchemyError as exc:
        raise DatabaseServiceError(f"Failed to fetch candidate '{cleaned}': {exc}") from exc


def update_candidate(
    db: Session,
    candidate_id: int,
    payload: BaseModel | dict[str, Any],
    *,
    clients_dir: Path | None = None,
) -> Candidate | None:
    """Update an existing candidate profile, returning None if not found."""
    candidate = get_candidate_by_id(db, candidate_id)
    if candidate is None:
        return None

    data = payload.model_dump(exclude_unset=True) if isinstance(payload, BaseModel) else dict(payload)
    if "slug" in data and data["slug"] is not None:
        new_slug = data["slug"].strip().lower()
        if not new_slug:
            raise CandidateValidationError("Candidate slug cannot be empty.")
        existing = get_candidate_by_slug(db, new_slug)
        if existing is not None and existing.id != candidate_id:
            raise CandidateValidationError(f"Candidate with slug '{new_slug}' already exists.")
        candidate.slug = new_slug

    if "name" in data and data["name"] is not None:
        candidate.name = data["name"].strip()
    if "email" in data and data["email"] is not None:
        candidate.email = str(data["email"]).strip()
    for optional_field in (
        "phone",
        "linkedin",
        "location",
        "relocation",
        "work_auth",
        "availability",
        "experience",
        "customizer_key",
    ):
        if optional_field in data:
            setattr(candidate, optional_field, _normalize_optional(data[optional_field]))

    if "primary_role" in data and data["primary_role"] is not None:
        primary_role = data["primary_role"].strip()
        if not primary_role:
            raise CandidateValidationError("Candidate primary_role cannot be empty.")
        candidate.primary_role = primary_role

    if "search_roles" in data and data["search_roles"] is not None:
        candidate.search_roles = _normalize_str_list(data["search_roles"]) or [candidate.primary_role]
    if "exclusion_keywords" in data and data["exclusion_keywords"] is not None:
        candidate.exclusion_keywords = _normalize_str_list(data["exclusion_keywords"])
    if "resume_candidates" in data and data["resume_candidates"] is not None:
        candidate.resume_candidates = validate_resume_paths(
            data["resume_candidates"],
            clients_dir=clients_dir,
        )
    if "is_active" in data and data["is_active"] is not None:
        candidate.is_active = bool(data["is_active"])

    try:
        db.commit()
        db.refresh(candidate)
        return candidate
    except IntegrityError as exc:
        db.rollback()
        raise CandidateValidationError(f"Candidate update failed due to duplicate slug.") from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise DatabaseServiceError(f"Failed to update candidate {candidate_id}: {exc}") from exc


def delete_candidate(db: Session, candidate_id: int) -> bool:
    """Delete a candidate by ID. Returns True if deleted, False if not found."""
    candidate = get_candidate_by_id(db, candidate_id)
    if candidate is None:
        return False
    try:
        db.delete(candidate)
        db.commit()
        return True
    except SQLAlchemyError as exc:
        db.rollback()
        raise DatabaseServiceError(f"Failed to delete candidate {candidate_id}: {exc}") from exc


def _is_unique_constraint_violation(exc: IntegrityError) -> bool:
    """Return True when an IntegrityError is a uniqueness conflict rather than a FK violation."""
    message = str(getattr(exc, "orig", exc)).lower()
    if "foreign key" in message:
        return False
    return any(marker in message for marker in ("unique", "duplicate key"))


def normalize_email(email: str | None) -> str | None:
    """Trim and lowercase an email address for consistent candidate-level deduplication."""
    cleaned = _normalize_optional(email)
    return cleaned.lower() if cleaned else None


def is_duplicate_outreach(
    db: Session,
    *,
    candidate_id: int | None,
    recruiter_email: str | None,
    include_mock: bool = False,
) -> bool:
    """Return True if outreach for (candidate_id, normalized recruiter_email) already exists."""
    normalized = normalize_email(recruiter_email)
    if candidate_id is None or not normalized:
        return False

    statuses = (
        ("sending", "sent", "uncertain", "mock_sent")
        if include_mock
        else ("sending", "sent", "uncertain")
    )
    try:
        stmt = select(OutreachHistory.id).where(
            OutreachHistory.candidate_id == candidate_id,
            OutreachHistory.recruiter_email == normalized,
            OutreachHistory.email_sent_status.in_(statuses),
        )
        return db.scalars(stmt).first() is not None
    except SQLAlchemyError as exc:
        raise DatabaseServiceError(f"Failed to check outreach deduplication: {exc}") from exc


def record_outreach(
    db: Session,
    *,
    recruiter_email: str,
    subject: str,
    email_sent_status: str,
    lead_id: int | None = None,
    candidate_id: int | None = None,
    recruiter_name: str | None = None,
    role: str | None = None,
    post_url: str | None = None,
    candidate_name: str | None = None,
    message_id: str | None = None,
    timestamp: datetime | None = None,
) -> OutreachHistory:
    """Persist an outreach history record and update associated lead status if applicable."""
    normalized_email = normalize_email(recruiter_email)
    if not normalized_email:
        raise DatabaseServiceError("Recruiter email is required to record outreach.")

    status_value = email_sent_status.strip().lower()
    if candidate_id is not None and status_value in {"sent", "mock_sent"}:
        if is_duplicate_outreach(
            db,
            candidate_id=candidate_id,
            recruiter_email=normalized_email,
            include_mock=(status_value == "mock_sent"),
        ):
            raise DuplicateOutreachError(
                f"Outreach already recorded for candidate #{candidate_id} and '{normalized_email}'."
            )

    resolved_candidate_name = _normalize_optional(candidate_name)
    if candidate_id is not None and not resolved_candidate_name:
        candidate_obj = get_candidate_by_id(db, candidate_id)
        if candidate_obj is not None:
            resolved_candidate_name = candidate_obj.name

    record = OutreachHistory(
        lead_id=lead_id,
        candidate_id=candidate_id,
        recruiter_name=_normalize_optional(recruiter_name),
        recruiter_email=normalized_email,
        role=_normalize_optional(role),
        post_url=_normalize_optional(post_url),
        candidate=resolved_candidate_name,
        email_sent_status=status_value,
        timestamp=timestamp or datetime.now(timezone.utc),
        subject=subject.strip(),
        message_id=_normalize_optional(message_id),
        followup_count=0,
        replied=0,
    )

    try:
        db.add(record)
        if lead_id is not None:
            lead = db.get(Lead, lead_id)
            if lead is not None and (
                status_value in {"sent", "failed"}
                or lead.email_sent_status in {None, "pending"}
            ):
                lead.email_sent_status = status_value
        db.commit()
        db.refresh(record)
        return record
    except IntegrityError as exc:
        db.rollback()
        if _is_unique_constraint_violation(exc):
            raise DuplicateOutreachError(
                f"Outreach already recorded for candidate #{candidate_id} and '{normalized_email}'."
            ) from exc
        raise DatabaseServiceError(f"Failed to record outreach history: {exc}") from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise DatabaseServiceError(f"Failed to record outreach history: {exc}") from exc


def list_outreach_history(
    db: Session,
    *,
    candidate_id: int | None = None,
    lead_id: int | None = None,
    recruiter_email: str | None = None,
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[OutreachHistory]:
    """Query outreach history records with optional candidate, lead, email, and status filters."""
    try:
        stmt = select(OutreachHistory)
        if candidate_id is not None:
            stmt = stmt.where(OutreachHistory.candidate_id == candidate_id)
        if lead_id is not None:
            stmt = stmt.where(OutreachHistory.lead_id == lead_id)
        if normalized_email := normalize_email(recruiter_email):
            stmt = stmt.where(OutreachHistory.recruiter_email == normalized_email)
        if status and status.strip():
            stmt = stmt.where(OutreachHistory.email_sent_status == status.strip().lower())

        stmt = (
            stmt.order_by(OutreachHistory.timestamp.desc(), OutreachHistory.id.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(db.scalars(stmt).all())
    except SQLAlchemyError as exc:
        raise DatabaseServiceError(f"Failed to query outreach history: {exc}") from exc


def get_outreach_by_id(db: Session, outreach_id: int) -> OutreachHistory | None:
    """Retrieve a single outreach history record by ID, or None if not found."""
    try:
        return db.get(OutreachHistory, outreach_id)
    except SQLAlchemyError as exc:
        raise DatabaseServiceError(f"Failed to fetch outreach record {outreach_id}: {exc}") from exc


def reserve_outreach(
    db: Session,
    *,
    recruiter_email: str,
    subject: str,
    lead_id: int | None = None,
    candidate_id: int | None = None,
    recruiter_name: str | None = None,
    role: str | None = None,
    post_url: str | None = None,
    candidate_name: str | None = None,
    message_id: str | None = None,
) -> OutreachHistory:
    """Atomically reserve an outreach slot ('sending') before real SMTP dispatch."""
    normalized_email = normalize_email(recruiter_email)
    if not normalized_email:
        raise DatabaseServiceError("Recruiter email is required to reserve outreach.")

    resolved_candidate_name = _normalize_optional(candidate_name)
    if candidate_id is not None and not resolved_candidate_name:
        candidate_obj = get_candidate_by_id(db, candidate_id)
        if candidate_obj is not None:
            resolved_candidate_name = candidate_obj.name

    record = OutreachHistory(
        lead_id=lead_id,
        candidate_id=candidate_id,
        recruiter_name=_normalize_optional(recruiter_name),
        recruiter_email=normalized_email,
        role=_normalize_optional(role),
        post_url=_normalize_optional(post_url),
        candidate=resolved_candidate_name,
        email_sent_status="sending",
        timestamp=datetime.now(timezone.utc),
        subject=subject.strip(),
        message_id=_normalize_optional(message_id),
        followup_count=0,
        replied=0,
    )
    try:
        db.add(record)
        db.commit()
        db.refresh(record)
        return record
    except IntegrityError as exc:
        db.rollback()
        if _is_unique_constraint_violation(exc):
            raise DuplicateOutreachError(
                f"Outreach already in progress or sent for candidate #{candidate_id} and '{normalized_email}'."
            ) from exc
        raise DatabaseServiceError(f"Failed to reserve outreach slot: {exc}") from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise DatabaseServiceError(f"Failed to reserve outreach slot: {exc}") from exc


def finalize_outreach(
    db: Session,
    outreach_id: int,
    *,
    email_sent_status: str,
    message_id: str | None = None,
) -> OutreachHistory:
    """Update a reserved outreach record to 'sent', 'failed', or 'uncertain'."""
    record = get_outreach_by_id(db, outreach_id)
    if record is None:
        raise DatabaseServiceError(f"Outreach reservation {outreach_id} not found.")

    status_value = email_sent_status.strip().lower()
    record.email_sent_status = status_value
    if message_id:
        record.message_id = message_id.strip()

    try:
        if record.lead_id is not None and status_value in {"sent", "failed", "uncertain"}:
            lead = db.get(Lead, record.lead_id)
            if lead is not None:
                lead.email_sent_status = status_value
        db.commit()
        db.refresh(record)
        return record
    except SQLAlchemyError as exc:
        db.rollback()
        raise DatabaseServiceError(f"Failed to finalize outreach {outreach_id}: {exc}") from exc
