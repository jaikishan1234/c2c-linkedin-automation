"""Multi-candidate batch orchestration with daily limits and safe test/dry-run modes (Phase 10).

The batch never dispatches real SMTP email: real deliveries stay in the single,
explicitly approved `/api/outreach/send` flow. A batch run is either a read-only
dry run (collect/filter/persist/prepare drafts) or a simulated (mock) run that
records `mock_sent` outreach without consuming the real daily delivery budget.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from automation.collector import CollectorError, PostCollector, get_collector
from database.service import (
    CandidateValidationError,
    DEFAULT_CLIENTS_DIR,
    DatabaseServiceError,
    DuplicateOutreachError,
    get_candidate_by_id,
    is_duplicate_outreach,
    list_candidates,
    record_outreach,
    save_leads,
    validate_resume_paths,
)
from database.models import Candidate
from services.delivery_limits import (
    DeliveryLimitSettings,
    daily_delivery_usage,
)
from services.email_service import (
    EmailSendError,
    EmailSendResult,
    EmailSettings,
    EmailValidationError,
    generate_message_id,
    is_valid_email_syntax,
    send_email,
)
from services.email_templates import render_email_template
from services.pipeline import run_lead_pipeline

logger = logging.getLogger(__name__)

DEFAULT_PER_CANDIDATE_LIMIT = 10
MIN_PER_CANDIDATE_LIMIT = 1
MAX_PER_CANDIDATE_LIMIT = 50


class BatchRunError(Exception):
    """Base class for batch orchestration failures."""


class BatchConfirmationError(BatchRunError):
    """Raised when a non-dry-run batch is requested without explicit approval."""


class BatchCandidateSummary(BaseModel):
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


class BatchRunResult(BaseModel):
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
    per_candidate_limit: int = DEFAULT_PER_CANDIDATE_LIMIT
    customize_resumes: bool = False
    candidates: list[BatchCandidateSummary] = Field(default_factory=list)
    total_leads_extracted: int = 0
    total_leads_inserted: int = 0
    total_pending_recruiters: int = 0
    total_drafts_prepared: int = 0
    total_simulated_sends: int = 0


def resolve_per_candidate_limit(value: int | None = None) -> int:
    """Resolve the per-candidate dispatch cap from an argument or the environment."""
    if value is None:
        raw = os.getenv("BATCH_PER_CANDIDATE_LIMIT", str(DEFAULT_PER_CANDIDATE_LIMIT)).strip()
        try:
            value = int(raw)
        except ValueError:
            value = DEFAULT_PER_CANDIDATE_LIMIT
    return min(max(int(value), MIN_PER_CANDIDATE_LIMIT), MAX_PER_CANDIDATE_LIMIT)


def _resolve_throttle(seconds: float | None) -> float:
    if seconds is not None:
        return max(float(seconds), 0.0)
    return DeliveryLimitSettings.from_env().throttle_seconds


def _select_candidates(
    db: Session,
    candidate_ids: Sequence[int] | None,
) -> tuple[list[Candidate], list[BatchCandidateSummary]]:
    """Return (active candidates to process, summaries for invalid selections)."""
    active = list_candidates(db, active_only=True)
    if candidate_ids is None:
        return active, []

    wanted = list(dict.fromkeys(int(value) for value in candidate_ids))
    by_id = {candidate.id: candidate for candidate in active}
    selected: list[Candidate] = []
    missing: list[BatchCandidateSummary] = []
    for candidate_id in wanted:
        candidate = by_id.get(candidate_id)
        if candidate is None:
            candidate = get_candidate_by_id(db, candidate_id)
            missing.append(
                BatchCandidateSummary(
                    candidate_id=candidate_id,
                    candidate_name=candidate.name if candidate is not None else "",
                    status="error",
                    errors=[
                        f"Candidate #{candidate_id} is "
                        + ("inactive" if candidate is not None else "unknown")
                        + "; it was skipped."
                    ],
                )
            )
            continue
        selected.append(candidate)
    return selected, missing


def _pending_recruiters(
    db: Session,
    candidate: Candidate,
    leads: Sequence[object],
    *,
    limit: int,
) -> tuple[list[tuple[str, str, str | None]], int]:
    """Return pending (email, recruiter name, role) tuples and a skipped count."""
    queue: list[tuple[str, str, str | None]] = []
    seen: set[str] = set()
    skipped = 0
    for lead in leads:
        email = getattr(lead, "email", None) or getattr(lead, "recruiter_email", None)
        normalized = (email or "").strip().lower()
        if not normalized or not is_valid_email_syntax(normalized) or normalized in seen:
            continue
        if is_duplicate_outreach(
            db,
            candidate_id=candidate.id,
            recruiter_email=normalized,
            include_mock=True,
        ):
            skipped += 1
            continue
        seen.add(normalized)
        if len(queue) >= limit:
            continue
        queue.append(
            (
                normalized,
                getattr(lead, "recruiter_name", None) or getattr(lead, "name", None) or "",
                getattr(lead, "job_category", None) or getattr(lead, "role", None),
            )
        )
    return queue, skipped


def _newest_customized_resume(
    output_dir: Path | None,
    slug: str,
    suffix: str,
    *,
    since: float | None = None,
) -> Path | None:
    """Return the newest tailored resume written for this candidate, if any."""
    if output_dir is None:
        return None
    try:
        matches = [
            path
            for path in Path(output_dir).glob(f"{(slug or 'candidate').lower()}_Resume_*{suffix}")
            if since is None or path.stat().st_mtime >= since
        ]
    except OSError:  # pragma: no cover - unreadable output directory
        return None
    if not matches:
        return None
    return max(matches, key=lambda path: path.stat().st_mtime)


def _customize_resume_for_candidate(
    candidate: Candidate,
    leads: Sequence[object],
    *,
    role: str | None,
    clients_dir: Path,
    resume_output_dir: Path | None,
    customize_fn: Callable[..., object] | None = None,
) -> tuple[str, list[str]]:
    """Tailor one candidate's resume for draft preparation; raise on failure.

    The caller isolates failures per candidate, so an LLM/Word problem never
    aborts the batch or affects other candidates.
    """
    job_description = ""
    jd_keywords: list[str] = []
    for lead in leads:
        text = (getattr(lead, "post_content", None) or "").strip()
        if text:
            job_description = text
            jd_keywords = list(getattr(lead, "jd_keywords", None) or [])
            break

    runner = customize_fn
    if runner is None:
        from services.resume_customizer import customize_resume

        runner = customize_resume

    started = time.time()
    try:
        result = runner(
            candidate=candidate,
            job_category=role or candidate.primary_role,
            location=candidate.location,
            jd_keywords=jd_keywords,
            job_description=job_description or None,
            clients_dir=clients_dir,
            output_dir=resume_output_dir,
            compile_pdf=True,
        )
    except Exception as exc:
        # A Word/PDF compilation failure can still leave a usable DOCX behind.
        fallback = _newest_customized_resume(
            resume_output_dir,
            candidate.slug or "candidate",
            ".docx",
            since=started,
        )
        if fallback is None:
            raise
        return str(fallback), [
            "AI resume customization produced a DOCX, but PDF compilation failed "
            f"({exc}); compile it or attach it separately before sending."
        ]

    output = getattr(result, "output_pdf", None) or getattr(result, "output_docx", None)
    if not output:
        raise BatchRunError("Resume customization returned no output document.")
    warnings = list(getattr(result, "warnings", None) or [])
    if not getattr(result, "output_pdf", None):
        warnings.append(
            "The AI-customized resume was saved as a DOCX; only a compiled PDF can be "
            "attached to an email."
        )
    return str(output), warnings


def _draft_for(candidate: Candidate, email: str, recruiter_name: str, role: str | None):
    """Render the deterministic outreach draft for one pending recruiter."""
    return render_email_template(
        recruiter_name=recruiter_name,
        job_category=role or candidate.primary_role,
        location=candidate.location,
        sender_name=candidate.name,
        candidate_name=candidate.name,
        candidate_role=candidate.primary_role,
        candidate_experience=candidate.experience,
        candidate_location=candidate.location,
        candidate_work_auth=candidate.work_auth,
        candidate_availability=candidate.availability,
    )


def _process_candidate(
    db: Session,
    candidate: Candidate,
    *,
    source: str,
    collector: PostCollector | None,
    collector_factory: Callable[..., PostCollector] | None,
    dry_run: bool,
    simulated: bool,
    per_candidate_limit: int,
    max_age_hours: float | None,
    clients_dir: Path,
    email_settings: EmailSettings,
    sleep_fn: Callable[[float], None],
    throttle_seconds: float,
    reference_time: datetime | None,
    customize_resumes: bool = False,
    resume_output_dir: Path | None = None,
    customize_fn: Callable[..., object] | None = None,
) -> BatchCandidateSummary:
    """Process one candidate, isolating failures to this candidate."""
    summary = BatchCandidateSummary(
        candidate_id=candidate.id,
        candidate_name=candidate.name,
        search_roles=list(candidate.search_roles or [candidate.primary_role]),
        exclusion_keywords=list(candidate.exclusion_keywords or []),
        resume_configured=bool(candidate.resume_candidates),
    )

    # 1. Validate candidate resume configuration before any work.
    try:
        validate_resume_paths(candidate.resume_candidates, clients_dir=clients_dir)
    except CandidateValidationError as exc:
        summary.status = "configuration_error"
        summary.errors.append(str(exc))
        return summary
    summary.resume_validated = summary.resume_configured
    if not summary.resume_configured:
        summary.warnings.append(
            "No resume configured for this candidate; real delivery would require one."
        )

    # 2. Candidate-specific collection/filtering (search roles + exclusions).
    exclude_keywords = list(candidate.exclusion_keywords or [])
    exclude_w2 = any(keyword.strip().lower() == "w2" for keyword in exclude_keywords)
    active_collector = collector
    if active_collector is None:
        factory = collector_factory or get_collector
        active_collector = factory(
            source,
            target_roles=summary.search_roles,
        )
    leads = run_lead_pipeline(
        collector=active_collector,
        source=source,
        exclude_keywords=exclude_keywords or None,
        exclude_w2=exclude_w2,
        target_roles=summary.search_roles,
        max_age_hours=max_age_hours,
        reference_time=reference_time,
    )
    summary.leads_extracted = len(leads)

    saved = save_leads(db, leads)
    summary.leads_inserted = saved.inserted_count
    summary.leads_duplicate = saved.duplicate_count

    # 3. Pending recruiters not yet contacted by *this* candidate.
    queue, skipped = _pending_recruiters(
        db,
        candidate,
        leads,
        limit=per_candidate_limit,
    )
    summary.pending_recruiters = len(queue)
    summary.skipped_already_contacted = skipped

    # 4. Optional AI resume customization for the prepared drafts (off by default).
    if customize_resumes and queue:
        summary.ai_customization_requested = True
        try:
            customized_resume, customization_warnings = _customize_resume_for_candidate(
                candidate,
                leads,
                role=queue[0][2],
                clients_dir=clients_dir,
                resume_output_dir=resume_output_dir,
                customize_fn=customize_fn,
            )
        except Exception as exc:  # noqa: BLE001 - isolated per candidate
            summary.warnings.append(
                "AI resume customization failed for this candidate; the configured resume "
                f"is kept for its drafts ({exc})."
            )
        else:
            summary.resume_customized = True
            summary.customized_resume = customized_resume
            summary.warnings.extend(customization_warnings)

    if dry_run or not simulated:
        # Dry run and real-mode batches only prepare drafts; nothing is dispatched.
        summary.drafts_prepared = len(queue)
        summary.status = "blocked_real_mode" if not dry_run else "dry_run"
        if not dry_run:
            summary.warnings.append(
                "Real delivery is never performed by a batch run; each email must be reviewed and "
                "sent individually via the approved outreach flow."
            )
        return summary

    # 5. Simulated (mock) deliveries only — never touches the real daily limit.
    dispatched = 0
    for index, (email, recruiter_name, role) in enumerate(queue):
        draft = _draft_for(candidate, email, recruiter_name, role)
        if index > 0 and throttle_seconds > 0:
            sleep_fn(throttle_seconds)
        try:
            result: EmailSendResult = send_email(
                recipient=email,
                subject=draft.subject,
                body=draft.body,
                confirmed=True,
                settings=email_settings,
                clients_dir=clients_dir,
            )
        except (EmailSendError, EmailValidationError) as exc:
            summary.errors.append(f"Simulated send to {email} failed: {exc}")
            continue
        if result.status != "mock_sent":
            summary.errors.append(
                f"Unexpected non-simulated result for {email}; batch dispatch stopped."
            )
            break
        try:
            record_outreach(
                db,
                recruiter_email=result.recipient,
                subject=result.subject,
                email_sent_status="mock_sent",
                candidate_id=candidate.id,
                recruiter_name=recruiter_name or None,
                role=role,
                post_url=None,
                candidate_name=candidate.name,
                message_id=generate_message_id(email_settings.email_from),
            )
        except DuplicateOutreachError:
            # Reuses the Phase 6/7 dedup guarantee under concurrent batches.
            summary.skipped_already_contacted += 1
            continue
        dispatched += 1
    summary.simulated_sends = dispatched
    summary.drafts_prepared = len(queue)
    summary.status = "simulated"
    return summary


def run_batch(
    db: Session,
    *,
    candidate_ids: Sequence[int] | None = None,
    source: Literal["sample", "browser", "linkedin"] = "sample",
    dry_run: bool = True,
    confirmed: bool = False,
    daily_limit: int | None = None,
    per_candidate_limit: int | None = None,
    throttle_seconds: float | None = None,
    max_age_hours: float | None = 24,
    clients_dir: Path | None = None,
    collector: PostCollector | None = None,
    collector_factory: Callable[..., PostCollector] | None = None,
    email_settings: EmailSettings | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    now: datetime | None = None,
    reference_time: datetime | None = None,
    customize_resumes: bool = False,
    resume_output_dir: Path | None = None,
    customize_fn: Callable[..., object] | None = None,
) -> BatchRunResult:
    """Run the multi-candidate batch workflow with per-candidate summaries."""
    if not dry_run and not confirmed:
        raise BatchConfirmationError(
            "Batch confirmation is required: set confirmed=true (or keep dry_run=true)."
        )

    settings = email_settings or EmailSettings.from_env()
    limit_settings = DeliveryLimitSettings.from_env()
    active_daily_limit = (
        limit_settings.daily_limit if daily_limit is None else max(int(daily_limit), 0)
    )
    usage = daily_delivery_usage(db, limit=active_daily_limit, now=now)
    simulated = settings.mock_mode or not settings.smtp_enabled
    throttle = _resolve_throttle(throttle_seconds)
    limit_per_candidate = resolve_per_candidate_limit(per_candidate_limit)
    clients_dir_path = clients_dir or DEFAULT_CLIENTS_DIR

    candidates, invalid = _select_candidates(db, candidate_ids)
    summaries: list[BatchCandidateSummary] = list(invalid)

    for candidate in candidates:
        try:
            summaries.append(
                _process_candidate(
                    db,
                    candidate,
                    source=source,
                    collector=collector,
                    collector_factory=collector_factory,
                    dry_run=dry_run,
                    simulated=simulated,
                    per_candidate_limit=limit_per_candidate,
                    max_age_hours=max_age_hours,
                    clients_dir=clients_dir_path,
                    email_settings=settings,
                    sleep_fn=sleep_fn,
                    throttle_seconds=throttle,
                    reference_time=reference_time,
                    customize_resumes=customize_resumes,
                    resume_output_dir=resume_output_dir,
                    customize_fn=customize_fn,
                )
            )
        except (CollectorError, DatabaseServiceError, CandidateValidationError) as exc:
            logger.warning("Batch candidate %s failed: %s", candidate.id, exc)
            summaries.append(
                BatchCandidateSummary(
                    candidate_id=candidate.id,
                    candidate_name=candidate.name,
                    status="error",
                    search_roles=list(candidate.search_roles or [candidate.primary_role]),
                    errors=[str(exc)],
                )
            )
        except Exception as exc:  # noqa: BLE001 - one candidate must not abort the batch
            logger.warning("Batch candidate %s failed unexpectedly: %s", candidate.id, exc)
            summaries.append(
                BatchCandidateSummary(
                    candidate_id=candidate.id,
                    candidate_name=candidate.name,
                    status="error",
                    search_roles=list(candidate.search_roles or [candidate.primary_role]),
                    errors=[f"Unexpected failure: {exc}"],
                )
            )

    mode: Literal["dry_run", "simulated", "real_blocked"] = "dry_run"
    if not dry_run:
        mode = "simulated" if simulated else "real_blocked"

    return BatchRunResult(
        mode=mode,
        source=source,
        confirmed=confirmed,
        real_dispatch_blocked=True,
        daily_limit=active_daily_limit,
        real_sent_today=usage.real_sent,
        remaining_real_deliveries=usage.remaining,
        simulated_deliveries=simulated and not dry_run,
        throttle_seconds=throttle,
        per_candidate_limit=limit_per_candidate,
        customize_resumes=customize_resumes,
        candidates=summaries,
        total_leads_extracted=sum(item.leads_extracted for item in summaries),
        total_leads_inserted=sum(item.leads_inserted for item in summaries),
        total_pending_recruiters=sum(item.pending_recruiters for item in summaries),
        total_drafts_prepared=sum(item.drafts_prepared for item in summaries),
        total_simulated_sends=sum(item.simulated_sends for item in summaries),
    )
