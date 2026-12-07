"""Database models for collected job posts, leads, and outreach logs."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database.connection import Base


class Lead(Base):
    """Persisted job lead extracted from a collected post or manual import."""

    __tablename__ = "leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    # SQLite UNIQUE allows multiple NULLs while enforcing uniqueness for non-null URLs.
    post_url: Mapped[str | None] = mapped_column(String(512), nullable=True, unique=True, index=True)
    recruiter_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    recruiter_email: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    company: Mapped[str | None] = mapped_column(String(255), nullable=True)
    job_category: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    role: Mapped[str | None] = mapped_column(String(255), nullable=True)
    email_sent_status: Mapped[str | None] = mapped_column(String(50), nullable=True, index=True)
    jd_keywords: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    location: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    post_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    posted_at: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class Candidate(Base):
    """Registered client candidate profile, target roles, exclusions, and resume paths."""

    __tablename__ = "candidates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(100), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    phone: Mapped[str | None] = mapped_column(String(50), nullable=True)
    linkedin: Mapped[str | None] = mapped_column(String(512), nullable=True)
    location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    relocation: Mapped[str | None] = mapped_column(String(100), nullable=True)
    work_auth: Mapped[str | None] = mapped_column(String(100), nullable=True)
    availability: Mapped[str | None] = mapped_column(String(100), nullable=True)
    experience: Mapped[str | None] = mapped_column(String(100), nullable=True)
    primary_role: Mapped[str] = mapped_column(String(255), nullable=False)
    search_roles: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    exclusion_keywords: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    resume_candidates: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    customizer_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class OutreachHistory(Base):
    """Tracks email outreach attempts, message IDs, follow-ups, and replies."""

    __tablename__ = "outreach_history"
    __table_args__ = (
        Index("ix_outreach_candidate_email", "candidate_id", "recruiter_email"),
        Index(
            "uq_outreach_sent_candidate_email",
            "candidate_id",
            "recruiter_email",
            unique=True,
            sqlite_where=text(
                "candidate_id IS NOT NULL AND email_sent_status IN ('sending', 'sent', 'uncertain')"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    lead_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("leads.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    candidate_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("candidates.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    recruiter_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    recruiter_email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    role: Mapped[str | None] = mapped_column(String(255), nullable=True)
    post_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    candidate: Mapped[str | None] = mapped_column(String(255), nullable=True)
    email_sent_status: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )
    subject: Mapped[str] = mapped_column(String(512), nullable=False)
    message_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    followup_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_followup_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Follow-up delivery state machine: None -> sending (reserved) -> sent | failed | uncertain | mock_sent.
    followup_status: Mapped[str | None] = mapped_column(String(50), nullable=True)
    followup_reserved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    replied: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    lead: Mapped[Lead | None] = relationship("Lead")
    candidate_profile: Mapped[Candidate | None] = relationship("Candidate")


class DailyDeliveryCounter(Base):
    """Per-day counter of real (non-simulated) email deliveries.

    Enforced with a single conditional UPDATE so concurrent requests cannot exceed
    the configured daily delivery limit.
    """

    __tablename__ = "daily_delivery_counters"

    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    real_sent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
