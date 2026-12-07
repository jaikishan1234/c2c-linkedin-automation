"""Pydantic request and response schemas for FastAPI routes."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class LeadCreateRequest(BaseModel):
    """Schema for manually importing a lead record."""

    post_id: str | None = None
    post_url: str | None = None
    recruiter_name: str | None = None
    recruiter_email: EmailStr | None = None
    company: str | None = None
    job_category: str = Field(min_length=1, max_length=100)
    role: str | None = None
    email_sent_status: str | None = None
    jd_keywords: list[str] = Field(default_factory=list)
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
    role: str | None = None
    email_sent_status: str | None = None
    location: str | None = None
    post_content: str | None = None
    posted_at: str | None = None
    jd_keywords: list[str] = Field(default_factory=list)
    created_at: datetime

    @field_validator("jd_keywords", mode="before")
    @classmethod
    def _coerce_none_keywords(cls, value: list[str] | None) -> list[str]:
        return list(value) if value else []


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
    """Optional configuration overrides for executing the lead pipeline."""

    source: Literal["sample", "browser", "linkedin"] = "sample"
    candidate_id: int | None = None
    include_keywords: list[str] | None = None
    exclude_keywords: list[str] | None = None
    match_all_keywords: bool = False
    strict_c2c: bool = True
    exclude_w2: bool = False
    target_roles: list[str] | None = None
    max_age_hours: float | None = Field(default=24, gt=0)
    us_only: bool = True
    reference_time: datetime | None = None


class PipelineRunResponse(BaseModel):
    """Summary of pipeline extraction and database persistence."""

    extracted_count: int
    inserted_count: int
    duplicate_count: int
    inserted_ids: list[int]


class EmailPreviewRequest(BaseModel):
    """Request payload for rendering an email preview from a lead or custom fields."""

    lead_id: int | None = None
    candidate_id: int | None = None
    recruiter_name: str | None = None
    recruiter_email: str | None = None
    job_category: str | None = None
    location: str | None = None
    post_content: str | None = None
    sender_name: str | None = None


class EmailPreviewResponse(BaseModel):
    """Rendered email subject/body plus the CC and BCC the send would use."""

    subject: str
    body: str
    recipient_email: str | None = None
    is_valid_recipient: bool
    jd_keywords: list[str] = Field(default_factory=list)
    cc: list[str] = Field(default_factory=list)
    bcc: list[str] = Field(default_factory=list)


class EmailSendRequest(BaseModel):
    """Explicitly confirmed single-recipient email send request."""

    recipient_email: str | None = None
    subject: str = Field(min_length=1)
    body: str = Field(min_length=1)
    confirmed: bool = False
    lead_id: int | None = None
    candidate_id: int | None = None
    recruiter_name: str | None = None
    role: str | None = None
    post_url: str | None = None
    cc: list[str] = Field(default_factory=list)
    bcc: list[str] = Field(default_factory=list)
    attachment_path: str | None = None


class EmailSendResponse(BaseModel):
    """Result of a simulated or SMTP-dispatched email."""

    status: str
    mode: str
    recipient: str
    subject: str
    message: str
    outreach_id: int | None = None
    message_id: str | None = None


class OutreachHistoryResponse(BaseModel):
    """Serialized outreach history record returned by API endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    lead_id: int | None = None
    candidate_id: int | None = None
    recruiter_name: str | None = None
    recruiter_email: str
    role: str | None = None
    post_url: str | None = None
    candidate: str | None = None
    email_sent_status: str
    timestamp: datetime
    subject: str
    message_id: str | None = None
    followup_count: int
    last_followup_at: datetime | None = None
    replied: int


class OutreachHistoryListResponse(BaseModel):
    """Response wrapper for querying outreach history."""

    total: int
    items: list[OutreachHistoryResponse]


class FollowUpCandidateResponse(BaseModel):
    """One outreach record currently eligible for a follow-up."""

    outreach_id: int
    candidate_id: int | None = None
    candidate_name: str | None = None
    recruiter_name: str | None = None
    recruiter_email: str
    subject: str
    message_id: str | None = None
    sent_at: datetime
    days_waiting: int
    role: str | None = None
    post_url: str | None = None
    followup_count: int = 0
    followup_status: str | None = None
    replied: int = 0


class FollowUpEligibleListResponse(BaseModel):
    """Response wrapper for eligible follow-ups."""

    total: int
    items: list[FollowUpCandidateResponse]


class FollowUpPreviewRequest(BaseModel):
    """Request payload for previewing a threaded follow-up."""

    outreach_id: int


class FollowUpPreviewResponse(BaseModel):
    """Threaded follow-up preview with In-Reply-To/References headers."""

    outreach_id: int
    recipient_email: str
    subject: str
    body: str
    in_reply_to: str | None = None
    references: str | None = None
    candidate_name: str | None = None
    days_waiting: int
    eligible: bool
    attachment_path: str | None = None
    attachment_source: str | None = None
    value_prop: str = ""
    value_prop_source: str = "deterministic"
    cc: list[str] = Field(default_factory=list)
    bcc: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class FollowUpSendRequest(BaseModel):
    """Explicitly approved follow-up dispatch request."""

    outreach_id: int
    confirmed: bool = False
    subject: str | None = None
    body: str | None = None
    attachment_path: str | None = None
    cc: list[str] = Field(default_factory=list)
    bcc: list[str] = Field(default_factory=list)


class FollowUpSendResponse(BaseModel):
    """Result of an approved follow-up dispatch."""

    outreach_id: int
    status: str
    mode: str
    recipient: str
    subject: str
    message: str
    message_id: str | None = None
    followup_status: str
    simulated: bool = False
    followup_count: int
    last_followup_at: datetime | None = None


class ReplySyncRequest(BaseModel):
    """Optional overrides for an IMAP reply synchronization run."""

    lookback_days: int | None = Field(default=None, ge=1, le=365)
    limit: int | None = Field(default=None, ge=1, le=500)


class ReplySyncResponse(BaseModel):
    """Result of a read-only Gmail IMAP reply synchronization."""

    mailbox: str
    searched_since: str
    window_source: str = "lookback_fallback"
    window_clamped: bool = False
    messages_scanned: int
    malformed_messages: int = 0
    ambiguous_messages: int = 0
    matched_outreach_ids: list[int] = Field(default_factory=list)
    updated_outreach_ids: list[int] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class ResumeCustomizeRequest(BaseModel):
    """Request payload for tailoring a candidate resume to a job description."""

    candidate_id: int
    resume_path: str | None = None
    lead_id: int | None = None
    job_category: str | None = None
    location: str | None = None
    job_description: str | None = None
    jd_keywords: list[str] = Field(default_factory=list)
    compile_pdf: bool = False


class ResumeCustomizeResponse(BaseModel):
    """Customized resume paths plus the reviewable rewrite diff."""

    candidate_id: int | None = None
    candidate_name: str = ""
    original_resume: str
    output_docx: str
    output_pdf: str | None = None
    provider: str
    model: str
    job_category: str | None = None
    jd_keywords: list[str] = Field(default_factory=list)
    source_summary: str | None = None
    source_paragraphs: list[str] = Field(default_factory=list)
    source_skills: list[str] = Field(default_factory=list)
    rewritten_summary: str = ""
    rewritten_paragraphs: list[str] = Field(default_factory=list)
    rewritten_skills: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class CandidateCreateRequest(BaseModel):
    """Payload for registering a new client candidate profile."""

    slug: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=255)
    email: EmailStr
    phone: str | None = None
    linkedin: str | None = None
    location: str | None = None
    relocation: str | None = None
    work_auth: str | None = None
    availability: str | None = None
    experience: str | None = None
    primary_role: str = Field(min_length=1, max_length=255)
    search_roles: list[str] = Field(default_factory=list)
    exclusion_keywords: list[str] = Field(default_factory=list)
    resume_candidates: list[str] = Field(default_factory=list)
    customizer_key: str | None = None
    is_active: bool = True


class CandidateUpdateRequest(BaseModel):
    """Payload for updating an existing client candidate profile."""

    slug: str | None = Field(default=None, min_length=1, max_length=100)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    email: EmailStr | None = None
    phone: str | None = None
    linkedin: str | None = None
    location: str | None = None
    relocation: str | None = None
    work_auth: str | None = None
    availability: str | None = None
    experience: str | None = None
    primary_role: str | None = Field(default=None, min_length=1, max_length=255)
    search_roles: list[str] | None = None
    exclusion_keywords: list[str] | None = None
    resume_candidates: list[str] | None = None
    customizer_key: str | None = None
    is_active: bool | None = None


class CandidateResponse(BaseModel):
    """Serialized candidate profile returned by API endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    slug: str
    name: str
    email: str
    phone: str | None = None
    linkedin: str | None = None
    location: str | None = None
    relocation: str | None = None
    work_auth: str | None = None
    availability: str | None = None
    experience: str | None = None
    primary_role: str
    search_roles: list[str] = Field(default_factory=list)
    exclusion_keywords: list[str] = Field(default_factory=list)
    resume_candidates: list[str] = Field(default_factory=list)
    customizer_key: str | None = None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class CandidateListResponse(BaseModel):
    """Response wrapper for querying stored candidates."""

    total: int
    items: list[CandidateResponse]


class DeliveryBreakdownResponse(BaseModel):
    """Real or simulated delivery counters with a denominator-safe reply rate."""

    sent: int = 0
    failed: int = 0
    uncertain: int = 0
    in_flight: int = 0
    followups: int = 0
    replies: int = 0
    reply_rate: float = 0.0


class SimulatedBreakdownResponse(BaseModel):
    """Simulated delivery counters, reported separately from real statistics."""

    sends: int = 0
    replies: int = 0
    reply_rate: float = 0.0


class CandidateAnalyticsResponse(BaseModel):
    """Per-candidate outreach funnel."""

    candidate_id: int | None = None
    candidate_name: str = ""
    real: DeliveryBreakdownResponse = Field(default_factory=DeliveryBreakdownResponse)
    simulated: SimulatedBreakdownResponse = Field(default_factory=SimulatedBreakdownResponse)


class DailyDeliveryResponse(BaseModel):
    """Today's real-delivery usage against the configured daily limit."""

    day: str
    real_sent: int
    limit: int
    remaining: int


class AnalyticsResponse(BaseModel):
    """Aggregated lead and outreach analytics."""

    generated_at: datetime
    scope: str = "All candidates"
    leads_total: int = 0
    leads_with_email: int = 0
    unique_recruiters: int = 0
    real: DeliveryBreakdownResponse = Field(default_factory=DeliveryBreakdownResponse)
    simulated: SimulatedBreakdownResponse = Field(default_factory=SimulatedBreakdownResponse)
    candidates: list[CandidateAnalyticsResponse] = Field(default_factory=list)
    daily_delivery: DailyDeliveryResponse | None = None


class BatchRunRequest(BaseModel):
    """Multi-candidate batch request; dry_run is the safe default."""

    candidate_ids: list[int] | None = Field(default=None, max_length=100)
    source: Literal["sample", "browser", "linkedin"] = "sample"
    dry_run: bool = True
    confirmed: bool = False
    daily_limit: int | None = Field(default=None, ge=0, le=1000)
    per_candidate_limit: int | None = Field(default=None, ge=1, le=50)
    throttle_seconds: float | None = Field(default=None, ge=0, le=60)
    max_age_hours: float | None = Field(default=24, gt=0)
    customize_resumes: bool = False


class BatchCandidateSummaryResponse(BaseModel):
    """Per-candidate outcome of a batch run."""

    candidate_id: int
    candidate_name: str = ""
    status: str = "completed"
    search_roles: list[str] = Field(default_factory=list)
    exclusion_keywords: list[str] = Field(default_factory=list)
    resume_configured: bool = False
    resume_validated: bool = False
    leads_extracted: int = 0
    leads_inserted: int = 0
    leads_duplicate: int = 0
    pending_recruiters: int = 0
    drafts_prepared: int = 0
    ai_customization_requested: bool = False
    resume_customized: bool = False
    customized_resume: str | None = None
    simulated_sends: int = 0
    skipped_already_contacted: int = 0
    skipped_daily_limit: int = 0
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class BatchRunResponse(BaseModel):
    """Aggregate outcome of a multi-candidate batch run."""

    mode: Literal["dry_run", "simulated", "real_blocked"]
    source: str
    confirmed: bool = False
    real_dispatch_blocked: bool = True
    daily_limit: int = 0
    real_sent_today: int = 0
    remaining_real_deliveries: int = 0
    simulated_deliveries: bool = False
    throttle_seconds: float = 0.0
    per_candidate_limit: int = 10
    customize_resumes: bool = False
    candidates: list[BatchCandidateSummaryResponse] = Field(default_factory=list)
    total_leads_extracted: int = 0
    total_leads_inserted: int = 0
    total_pending_recruiters: int = 0
    total_drafts_prepared: int = 0
    total_simulated_sends: int = 0
