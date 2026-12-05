"""Pydantic request and response schemas for FastAPI routes."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class LeadCreateRequest(BaseModel):
    """Schema for manually importing a lead record."""

    post_id: str | None = None
    post_url: str | None = None
    recruiter_name: str | None = None
    recruiter_email: EmailStr | None = None
    company: str | None = None
    job_category: str = Field(min_length=1, max_length=100)
    location: str | None = None
    post_content: str | None = None
    posted_at: str | None = None


class LeadImportRequest(BaseModel):
    """Batch lead import payload."""

    leads: list[LeadCreateRequest] = Field(min_length=1)


class LeadResponse(BaseModel):
    """Serialized lead record returned by API endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    post_id: str | None = None
    post_url: str | None = None
    recruiter_name: str | None = None
    recruiter_email: str | None = None
    company: str | None = None
    job_category: str
    location: str | None = None
    post_content: str | None = None
    posted_at: str | None = None
    created_at: datetime


class LeadListResponse(BaseModel):
    """Response wrapper for querying stored leads."""

    total: int
    items: list[LeadResponse]


class LeadImportResponse(BaseModel):
    """Insertion and duplicate statistics for imported leads."""

    total_received: int
    inserted_count: int
    duplicate_count: int
    inserted_ids: list[int]


class PipelineRunRequest(BaseModel):
    """Optional configuration overrides for executing the sample-data pipeline."""

    include_keywords: list[str] | None = None
    exclude_keywords: list[str] | None = None
    match_all_keywords: bool = False
    max_age_hours: float | None = Field(default=24, gt=0)
    us_only: bool = True
    reference_time: datetime | None = None


class PipelineRunResponse(BaseModel):
    """Summary of pipeline extraction and database persistence."""

    extracted_count: int
    inserted_count: int
    duplicate_count: int
    inserted_ids: list[int]
