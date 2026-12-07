"""Outreach analytics, dark-themed HTML report, and spec-aligned CSV exports (Phase 10)."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import datetime, timezone

from jinja2 import Template
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from database.models import Candidate, Lead, OutreachHistory
from database.service import DatabaseServiceError, normalize_email
from services.delivery_limits import DailyDeliveryUsage, DeliveryLimitSettings, daily_delivery_usage

REAL_SENT_STATUSES = frozenset({"sent"})
REAL_FAILED_STATUSES = frozenset({"failed"})
REAL_UNCERTAIN_STATUSES = frozenset({"uncertain"})
REAL_IN_FLIGHT_STATUSES = frozenset({"sending"})
SIMULATED_STATUSES = frozenset({"mock_sent"})

# Company specification (Section 4.1 / 4.2) CSV headers.
LEADS_CSV_COLUMNS: tuple[str, ...] = (
    "recruiter_name",
    "recruiter_email",
    "role",
    "post_url",
    "job_description",
    "email_sent_status",
    "timestamp",
)
OUTREACH_CSV_COLUMNS: tuple[str, ...] = (
    "recruiter_name",
    "recruiter_email",
    "role",
    "post_url",
    "candidate",
    "email_sent_status",
    "timestamp",
    "subject",
    "message_id",
    "followup_count",
    "last_followup_at",
)

# OWASP-style CSV formula injection guard.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


class DeliveryBreakdown(BaseModel):
    """Real (or simulated) delivery counters and derived reply rate."""

    sent: int = 0
    failed: int = 0
    uncertain: int = 0
    in_flight: int = 0
    followups: int = 0
    replies: int = 0
    reply_rate: float = 0.0


class SimulatedBreakdown(BaseModel):
    """Simulated delivery counters, never mixed with real delivery statistics."""

    sends: int = 0
    replies: int = 0
    reply_rate: float = 0.0


class CandidateAnalytics(BaseModel):
    """Per-candidate outreach funnel."""

    candidate_id: int | None = None
    candidate_name: str = ""
    real: DeliveryBreakdown = Field(default_factory=DeliveryBreakdown)
    simulated: SimulatedBreakdown = Field(default_factory=SimulatedBreakdown)


class AnalyticsSummary(BaseModel):
    """Aggregated lead/outreach analytics for the dashboard and HTML report."""

    generated_at: datetime
    scope: str = "All candidates"
    leads_total: int = 0
    leads_with_email: int = 0
    unique_recruiters: int = 0
    real: DeliveryBreakdown = Field(default_factory=DeliveryBreakdown)
    simulated: SimulatedBreakdown = Field(default_factory=SimulatedBreakdown)
    candidates: list[CandidateAnalytics] = Field(default_factory=list)
    daily_delivery: DailyDeliveryUsage | None = None


def _reply_rate(replies: int, sends: int) -> float:
    """Return a rounded percentage, guarding zero denominators."""
    if sends <= 0:
        return 0.0
    return round((replies / sends) * 100, 2)


def _rate(part: int, total: int) -> float:
    if total <= 0:
        return 0.0
    return round((part / total) * 100, 2)


def _aggregate(
    records: list[OutreachHistory],
) -> tuple[DeliveryBreakdown, SimulatedBreakdown]:
    real = DeliveryBreakdown()
    simulated = SimulatedBreakdown()
    for record in records:
        status = (record.email_sent_status or "").strip().lower()
        if status in SIMULATED_STATUSES:
            simulated.sends += 1
            simulated.replies += int(record.replied or 0)
            continue
        if status in REAL_SENT_STATUSES:
            real.sent += 1
            real.replies += int(record.replied or 0)
        elif status in REAL_FAILED_STATUSES:
            real.failed += 1
        elif status in REAL_UNCERTAIN_STATUSES:
            real.uncertain += 1
        elif status in REAL_IN_FLIGHT_STATUSES:
            real.in_flight += 1
        # Defensive: count counter drift without double-counting replies for failed rows.
        real.followups += int(record.followup_count or 0)

    real.reply_rate = _reply_rate(real.replies, real.sent)
    simulated.reply_rate = _reply_rate(simulated.replies, simulated.sends)
    return real, simulated


def _load_leads(db: Session) -> list[Lead]:
    try:
        return list(db.scalars(select(Lead).order_by(Lead.id.asc())).all())
    except SQLAlchemyError as exc:
        raise DatabaseServiceError(f"Failed to query leads for analytics: {exc}") from exc


def _load_outreach(db: Session, *, candidate_id: int | None = None) -> list[OutreachHistory]:
    try:
        stmt = select(OutreachHistory)
        if candidate_id is not None:
            stmt = stmt.where(OutreachHistory.candidate_id == candidate_id)
        return list(
            db.scalars(stmt.order_by(OutreachHistory.timestamp.desc(), OutreachHistory.id.desc())).all()
        )
    except SQLAlchemyError as exc:
        raise DatabaseServiceError(
            f"Failed to query outreach history for analytics: {exc}"
        ) from exc


def _load_candidates(db: Session) -> list[Candidate]:
    try:
        return list(db.scalars(select(Candidate).order_by(Candidate.name.asc())).all())
    except SQLAlchemyError as exc:
        raise DatabaseServiceError(f"Failed to query candidates for analytics: {exc}") from exc


def build_analytics(
    db: Session,
    *,
    candidate_id: int | None = None,
    now: datetime | None = None,
) -> AnalyticsSummary:
    """Aggregate lead and outreach funnel metrics, keeping real and simulated apart."""
    leads = _load_leads(db)
    records = _load_outreach(db, candidate_id=candidate_id)
    candidates = _load_candidates(db)

    real, simulated = _aggregate(records)

    recruiter_emails: set[str] = set()
    for lead in leads:
        normalized = normalize_email(lead.recruiter_email)
        if normalized:
            recruiter_emails.add(normalized)
    for record in records:
        normalized = normalize_email(record.recruiter_email)
        if normalized:
            recruiter_emails.add(normalized)

    per_candidate: dict[int | None, list[OutreachHistory]] = defaultdict(list)
    for record in records:
        per_candidate[record.candidate_id].append(record)

    name_by_id = {candidate.id: candidate.name for candidate in candidates}
    candidate_rows: list[CandidateAnalytics] = []
    for key in sorted(per_candidate, key=lambda value: (value is None, value or 0)):
        rows = per_candidate[key]
        row_real, row_simulated = _aggregate(rows)
        fallback_name = next(
            (row.candidate for row in rows if row.candidate),
            "Unassigned",
        )
        candidate_rows.append(
            CandidateAnalytics(
                candidate_id=key,
                candidate_name=name_by_id.get(key, fallback_name) if key is not None else fallback_name,
                real=row_real,
                simulated=row_simulated,
            )
        )

    scope = "All candidates"
    if candidate_id is not None:
        scope = name_by_id.get(candidate_id, f"Candidate #{candidate_id}")

    try:
        daily = daily_delivery_usage(
            db,
            limit=DeliveryLimitSettings.from_env().daily_limit,
            now=now,
        )
    except Exception:  # pragma: no cover - analytics must not fail on limit read errors
        daily = None

    leads_with_email = sum(1 for lead in leads if normalize_email(lead.recruiter_email))

    return AnalyticsSummary(
        generated_at=now or datetime.now(timezone.utc),
        scope=scope,
        leads_total=len(leads),
        leads_with_email=leads_with_email,
        unique_recruiters=len(recruiter_emails),
        real=real,
        simulated=simulated,
        candidates=candidate_rows,
        daily_delivery=daily,
    )


_REPORT_TEMPLATE = Template(
    """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>C2C Outreach Analytics</title>
<style>
  :root {
    --bg: #0b1220;
    --panel: #131c31;
    --panel-alt: #1a2440;
    --border: #24314d;
    --text: #e6edf7;
    --muted: #93a4c4;
    --accent: #38bdf8;
    --good: #34d399;
    --warn: #fbbf24;
    --bad: #f87171;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    padding: 32px;
    background: radial-gradient(circle at top left, #14213d 0%, var(--bg) 55%);
    color: var(--text);
    font-family: "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  }
  header { margin-bottom: 28px; }
  h1 { margin: 0 0 6px; font-size: 28px; letter-spacing: 0.4px; }
  .subtitle { color: var(--muted); font-size: 14px; }
  .grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
    gap: 16px;
    margin-bottom: 28px;
  }
  .card {
    background: linear-gradient(160deg, var(--panel-alt), var(--panel));
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 18px 20px;
  }
  .card .label { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: 0.8px; }
  .card .value { font-size: 30px; font-weight: 600; margin-top: 8px; }
  .section { margin-bottom: 28px; }
  .section h2 { font-size: 18px; margin: 0 0 12px; color: var(--accent); }
  .panel {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 18px 20px;
  }
  table { width: 100%; border-collapse: collapse; font-size: 14px; }
  th, td { text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--border); }
  th { color: var(--muted); font-weight: 600; text-transform: uppercase; font-size: 11px; letter-spacing: 0.7px; }
  tr:last-child td { border-bottom: none; }
  .good { color: var(--good); }
  .warn { color: var(--warn); }
  .bad { color: var(--bad); }
  .note { color: var(--muted); font-size: 13px; line-height: 1.6; }
  footer { color: var(--muted); font-size: 12px; margin-top: 32px; }
</style>
</head>
<body>
  <header>
    <h1>C2C Outreach Analytics</h1>
    <div class="subtitle">Scope: {{ summary.scope }} &middot; Generated {{ generated_at }} (UTC)</div>
  </header>

  <div class="grid">
    <div class="card"><div class="label">Collected Leads</div><div class="value">{{ summary.leads_total }}</div></div>
    <div class="card"><div class="label">Leads With Email</div><div class="value">{{ summary.leads_with_email }}</div></div>
    <div class="card"><div class="label">Unique Recruiters</div><div class="value">{{ summary.unique_recruiters }}</div></div>
    <div class="card"><div class="label">Successful Sends</div><div class="value good">{{ summary.real.sent }}</div></div>
    <div class="card"><div class="label">Failed Sends</div><div class="value bad">{{ summary.real.failed }}</div></div>
    <div class="card"><div class="label">Uncertain Deliveries</div><div class="value warn">{{ summary.real.uncertain }}</div></div>
    <div class="card"><div class="label">Follow-Ups Sent</div><div class="value">{{ summary.real.followups }}</div></div>
    <div class="card"><div class="label">Replies</div><div class="value">{{ summary.real.replies }}</div></div>
    <div class="card"><div class="label">Real Reply Rate</div><div class="value">{{ summary.real.reply_rate }}%</div></div>
  </div>

  <div class="section">
    <h2>Simulated (Test) Deliveries — Separate From Real Statistics</h2>
    <div class="panel">
      <table>
        <tr><th>Simulated Sends</th><th>Recorded Replies</th><th>Simulated Reply Rate</th><th>Counted Against Real Daily Limit</th></tr>
        <tr><td>{{ summary.simulated.sends }}</td><td>{{ summary.simulated.replies }}</td><td>{{ summary.simulated.reply_rate }}%</td><td>No</td></tr>
      </table>
    </div>
  </div>

  <div class="section">
    <h2>Per-Candidate Breakdown</h2>
    <div class="panel">
      {% if summary.candidates %}
      <table>
        <tr>
          <th>Candidate</th><th>Real Sent</th><th>Failed</th><th>Uncertain</th>
          <th>Follow-Ups</th><th>Replies</th><th>Reply Rate</th><th>Simulated Sends</th>
        </tr>
        {% for row in summary.candidates %}
        <tr>
          <td>{{ row.candidate_name }}</td>
          <td>{{ row.real.sent }}</td>
          <td>{{ row.real.failed }}</td>
          <td>{{ row.real.uncertain }}</td>
          <td>{{ row.real.followups }}</td>
          <td>{{ row.real.replies }}</td>
          <td>{{ row.real.reply_rate }}%</td>
          <td>{{ row.simulated.sends }}</td>
        </tr>
        {% endfor %}
      </table>
      {% else %}
      <p class="note">No outreach activity recorded yet.</p>
      {% endif %}
    </div>
  </div>

  {% if summary.daily_delivery %}
  <div class="section">
    <h2>Daily Delivery Limit</h2>
    <div class="panel note">
      {{ summary.daily_delivery.real_sent }} of {{ summary.daily_delivery.limit }} real deliveries used on
      {{ summary.daily_delivery.day }} (UTC); {{ summary.daily_delivery.remaining }} remaining.
      Simulated sends are excluded from this limit.
    </div>
  </div>
  {% endif %}

  <div class="section">
    <h2>How These Numbers Are Counted</h2>
    <div class="panel note">
      Successful sends, failures, uncertain deliveries, follow-ups and reply rates include real (SMTP)
      outreach only. Simulated sends are reported separately and never affect real delivery limits.
      Reply rate = replies &divide; successful real sends, and is reported as 0% when there are no sends.
    </div>
  </div>

  <footer>C2C LinkedIn Automation &middot; generated from local SQLite records</footer>
</body>
</html>
""",
    autoescape=True,
)


def build_analytics_report_html(summary: AnalyticsSummary) -> str:
    """Render the premium dark-themed HTML report (autoescaped untrusted content)."""
    generated_at = summary.generated_at
    if generated_at.tzinfo is None:
        generated_at = generated_at.replace(tzinfo=timezone.utc)
    return _REPORT_TEMPLATE.render(
        summary=summary,
        generated_at=generated_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
    )


def csv_safe(value: object) -> str:
    """Guard CSV cells against spreadsheet formula injection."""
    if value is None:
        return ""
    text = str(value)
    if text.startswith(_FORMULA_PREFIXES):
        return f"'{text}"
    return text


def _format_timestamp(value: datetime | None) -> str:
    if value is None:
        return ""
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _write_csv(columns: tuple[str, ...], rows: list[dict[str, object]]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(columns), lineterminator="\r\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({name: csv_safe(row.get(name)) for name in columns})
    return buffer.getvalue()


def export_leads_csv(leads: list[Lead]) -> str:
    """Serialize collected leads to the recruiters.csv schema from the company spec."""
    rows = [
        {
            "recruiter_name": lead.recruiter_name,
            "recruiter_email": lead.recruiter_email,
            "role": lead.role or lead.job_category,
            "post_url": lead.post_url,
            "job_description": lead.post_content,
            "email_sent_status": lead.email_sent_status or "pending",
            "timestamp": _format_timestamp(lead.created_at),
        }
        for lead in leads
    ]
    return _write_csv(LEADS_CSV_COLUMNS, rows)


def export_outreach_csv(records: list[OutreachHistory]) -> str:
    """Serialize outreach history to the email_sent_history.csv schema from the company spec."""
    rows = [
        {
            "recruiter_name": record.recruiter_name,
            "recruiter_email": record.recruiter_email,
            "role": record.role,
            "post_url": record.post_url,
            "candidate": record.candidate,
            "email_sent_status": record.email_sent_status,
            "timestamp": _format_timestamp(record.timestamp),
            "subject": record.subject,
            "message_id": record.message_id,
            "followup_count": record.followup_count,
            "last_followup_at": _format_timestamp(record.last_followup_at),
        }
        for record in records
    ]
    return _write_csv(OUTREACH_CSV_COLUMNS, rows)


def build_leads_csv(db: Session) -> str:
    """Render the leads CSV export from the database."""
    return export_leads_csv(_load_leads(db))


def build_outreach_csv(db: Session, *, candidate_id: int | None = None) -> str:
    """Render the outreach history CSV export from the database."""
    return export_outreach_csv(_load_outreach(db, candidate_id=candidate_id))


def reply_rate_percent(part: int, total: int) -> float:
    """Public helper used by the dashboard for denominator-safe rates."""
    return _rate(part, total)
