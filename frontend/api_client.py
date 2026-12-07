"""HTTP client for communicating with the FastAPI backend."""

from __future__ import annotations

import os
from typing import Any

import requests
from dotenv import load_dotenv

load_dotenv()

DEFAULT_API_BASE_URL = "http://127.0.0.1:8000"


class BackendClientError(Exception):
    """Raised when the FastAPI backend is unreachable or returns an error."""


class BackendClient:
    """Thin wrapper around FastAPI endpoints for the Streamlit dashboard."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout: float = 10.0,
    ) -> None:
        resolved = base_url or os.getenv("API_BASE_URL") or DEFAULT_API_BASE_URL
        self.base_url = resolved.rstrip("/")
        self.timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        cleaned_params = (
            {k: v for k, v in params.items() if v is not None and v != ""}
            if params
            else None
        )
        effective_timeout = timeout if timeout is not None else self.timeout
        try:
            response = requests.request(
                method=method,
                url=url,
                params=cleaned_params,
                json=json_body,
                timeout=effective_timeout,
            )
        except requests.Timeout as exc:
            raise BackendClientError(
                f"Request to backend at {self.base_url} timed out after {effective_timeout:.0f}s."
            ) from exc
        except requests.ConnectionError as exc:
            raise BackendClientError(
                f"Cannot connect to backend at {self.base_url}. Ensure the FastAPI server is running."
            ) from exc
        except requests.RequestException as exc:
            raise BackendClientError(
                f"Backend request failed for {self.base_url}: {exc}"
            ) from exc

        if not response.ok:
            detail = response.text
            try:
                payload = response.json()
                if isinstance(payload, dict) and "detail" in payload:
                    detail = str(payload["detail"])
            except ValueError:
                pass
            raise BackendClientError(
                f"Backend returned HTTP {response.status_code}: {detail}"
            )

        try:
            return response.json()
        except ValueError as exc:
            raise BackendClientError("Backend returned invalid JSON.") from exc

    def _request_text(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> str:
        """Fetch a plain-text response (HTML report or CSV export)."""
        url = f"{self.base_url}{path}"
        cleaned_params = (
            {k: v for k, v in params.items() if v is not None and v != ""}
            if params
            else None
        )
        effective_timeout = timeout if timeout is not None else self.timeout
        try:
            response = requests.get(url, params=cleaned_params, timeout=effective_timeout)
        except requests.RequestException as exc:
            raise BackendClientError(f"Backend request failed for {url}: {exc}") from exc
        if not response.ok:
            raise BackendClientError(
                f"Backend returned HTTP {response.status_code}: {response.text}"
            )
        return response.text

    def fetch_analytics(self, candidate_id: int | None = None) -> dict[str, Any]:
        """Fetch aggregated analytics from GET /api/analytics."""
        data = self._request("GET", "/api/analytics", params={"candidate_id": candidate_id})
        if not isinstance(data, dict):
            raise BackendClientError("Unexpected response format from analytics.")
        return data

    def fetch_analytics_report(self, candidate_id: int | None = None) -> str:
        """Download the dark-themed HTML analytics report as text."""
        return self._request_text(
            "/api/analytics/report.html",
            params={"candidate_id": candidate_id},
        )

    def export_leads_csv(self) -> str:
        """Download the spec-aligned recruiters.csv export."""
        return self._request_text("/api/analytics/export/leads.csv")

    def export_outreach_csv(self, candidate_id: int | None = None) -> str:
        """Download the spec-aligned email_sent_history.csv export."""
        return self._request_text(
            "/api/analytics/export/outreach.csv",
            params={"candidate_id": candidate_id},
        )

    def run_batch(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Run the multi-candidate batch workflow via POST /api/pipeline/batch."""
        data = self._request(
            "POST",
            "/api/pipeline/batch",
            json_body=payload,
            timeout=max(self.timeout, 120.0),
        )
        if not isinstance(data, dict):
            raise BackendClientError("Unexpected response format from batch run.")
        return data

    def check_health(self) -> bool:
        """Return True if the FastAPI /health endpoint responds with status ok."""
        try:
            data = self._request("GET", "/health")
            return isinstance(data, dict) and data.get("status") == "ok"
        except BackendClientError:
            return False

    def fetch_leads(
        self,
        *,
        job_category: str | None = None,
        location: str | None = None,
        search: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Fetch leads from GET /api/leads with optional filters."""
        data = self._request(
            "GET",
            "/api/leads",
            params={
                "job_category": job_category,
                "location": location,
                "search": search,
                "limit": limit,
                "offset": offset,
            },
        )
        items = data.get("items", []) if isinstance(data, dict) else []
        return list(items)

    def fetch_lead_by_id(self, lead_id: int) -> dict[str, Any]:
        """Fetch a single lead from GET /api/leads/{lead_id}."""
        data = self._request("GET", f"/api/leads/{lead_id}")
        if not isinstance(data, dict):
            raise BackendClientError("Unexpected response format for lead details.")
        return data

    def run_pipeline(
        self,
        *,
        source: str = "sample",
        candidate_id: int | None = None,
        include_keywords: list[str] | None = None,
        exclude_keywords: list[str] | None = None,
        match_all_keywords: bool = False,
        strict_c2c: bool = True,
        exclude_w2: bool = False,
        target_roles: list[str] | None = None,
        max_age_hours: float | None = 24,
        us_only: bool = True,
    ) -> dict[str, Any]:
        """Trigger POST /api/pipeline/run with a PipelineRunRequest payload."""
        payload: dict[str, Any] = {
            "source": source,
            "candidate_id": candidate_id,
            "include_keywords": include_keywords or None,
            "exclude_keywords": exclude_keywords or None,
            "match_all_keywords": match_all_keywords,
            "strict_c2c": strict_c2c,
            "exclude_w2": exclude_w2,
            "target_roles": target_roles or None,
            "max_age_hours": max_age_hours,
            "us_only": us_only,
        }
        data = self._request(
            "POST",
            "/api/pipeline/run",
            json_body=payload,
            timeout=max(self.timeout, 30.0),
        )
        if not isinstance(data, dict):
            raise BackendClientError("Unexpected response format from pipeline run.")
        return data

    def preview_email(
        self,
        *,
        lead_id: int,
        candidate_id: int | None = None,
        sender_name: str | None = None,
    ) -> dict[str, Any]:
        """Generate an email subject/body preview via POST /api/outreach/preview."""
        payload: dict[str, Any] = {
            "lead_id": lead_id,
            "candidate_id": candidate_id,
            "sender_name": sender_name or None,
        }
        data = self._request("POST", "/api/outreach/preview", json_body=payload)
        if not isinstance(data, dict):
            raise BackendClientError("Unexpected response format from email preview.")
        return data

    def fetch_candidates(self, *, active_only: bool = False) -> list[dict[str, Any]]:
        """Fetch registered candidates from GET /api/candidates."""
        data = self._request(
            "GET",
            "/api/candidates",
            params={"active_only": active_only} if active_only else None,
        )
        items = data.get("items", []) if isinstance(data, dict) else []
        return list(items)

    def create_candidate(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create a candidate profile via POST /api/candidates."""
        data = self._request("POST", "/api/candidates", json_body=payload)
        if not isinstance(data, dict):
            raise BackendClientError("Unexpected response format from candidate creation.")
        return data

    def update_candidate(self, candidate_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """Update a candidate profile via PUT /api/candidates/{candidate_id}."""
        data = self._request("PUT", f"/api/candidates/{candidate_id}", json_body=payload)
        if not isinstance(data, dict):
            raise BackendClientError("Unexpected response format from candidate update.")
        return data

    def delete_candidate(self, candidate_id: int) -> dict[str, Any]:
        """Delete a candidate profile via DELETE /api/candidates/{candidate_id}."""
        data = self._request("DELETE", f"/api/candidates/{candidate_id}")
        if not isinstance(data, dict):
            raise BackendClientError("Unexpected response format from candidate deletion.")
        return data

    def fetch_eligible_followups(
        self,
        *,
        delay_days: int | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Fetch outreach records eligible for follow-up from the backend."""
        data = self._request(
            "GET",
            "/api/outreach/followups/eligible",
            params={"delay_days": delay_days, "limit": limit},
        )
        items = data.get("items", []) if isinstance(data, dict) else []
        return list(items)

    def preview_followup(self, outreach_id: int) -> dict[str, Any]:
        """Render a threaded follow-up preview via POST /api/outreach/followups/preview."""
        data = self._request(
            "POST",
            "/api/outreach/followups/preview",
            json_body={"outreach_id": outreach_id},
        )
        if not isinstance(data, dict):
            raise BackendClientError("Unexpected response format from follow-up preview.")
        return data

    def send_followup(
        self,
        *,
        outreach_id: int,
        confirmed: bool,
        subject: str | None = None,
        body: str | None = None,
        attachment_path: str | None = None,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
    ) -> dict[str, Any]:
        """Dispatch an approved follow-up via POST /api/outreach/followups/send."""
        payload: dict[str, Any] = {
            "outreach_id": outreach_id,
            "confirmed": confirmed,
            "subject": subject or None,
            "body": body or None,
            "attachment_path": attachment_path or None,
            "cc": cc or [],
            "bcc": bcc or [],
        }
        data = self._request("POST", "/api/outreach/followups/send", json_body=payload)
        if not isinstance(data, dict):
            raise BackendClientError("Unexpected response format from follow-up send.")
        return data

    def sync_replies(
        self,
        *,
        lookback_days: int | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Synchronize recruiter replies from Gmail IMAP (read-only)."""
        data = self._request(
            "POST",
            "/api/outreach/sync-replies",
            json_body={"lookback_days": lookback_days, "limit": limit},
            timeout=max(self.timeout, 120.0),
        )
        if not isinstance(data, dict):
            raise BackendClientError("Unexpected response format from reply sync.")
        return data

    def customize_resume(
        self,
        *,
        candidate_id: int,
        lead_id: int | None = None,
        resume_path: str | None = None,
        job_category: str | None = None,
        location: str | None = None,
        jd_keywords: list[str] | None = None,
        job_description: str | None = None,
        compile_pdf: bool = False,
    ) -> dict[str, Any]:
        """Tailor a candidate resume via POST /api/resumes/customize."""
        payload: dict[str, Any] = {
            "candidate_id": candidate_id,
            "lead_id": lead_id,
            "resume_path": resume_path or None,
            "job_category": job_category or None,
            "location": location or None,
            "job_description": job_description or None,
            "jd_keywords": jd_keywords or [],
            "compile_pdf": compile_pdf,
        }
        data = self._request(
            "POST",
            "/api/resumes/customize",
            json_body=payload,
            timeout=max(self.timeout, 180.0),
        )
        if not isinstance(data, dict):
            raise BackendClientError("Unexpected response format from resume customization.")
        return data

    def send_outreach_email(
        self,
        *,
        recipient_email: str,
        subject: str,
        body: str,
        confirmed: bool,
        lead_id: int | None = None,
        candidate_id: int | None = None,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        attachment_path: str | None = None,
    ) -> dict[str, Any]:
        """Send (mock by default) a confirmed email via POST /api/outreach/send."""
        payload: dict[str, Any] = {
            "recipient_email": recipient_email,
            "subject": subject,
            "body": body,
            "confirmed": confirmed,
            "lead_id": lead_id,
            "candidate_id": candidate_id,
            "cc": cc or [],
            "bcc": bcc or [],
            "attachment_path": attachment_path or None,
        }
        data = self._request("POST", "/api/outreach/send", json_body=payload)
        if not isinstance(data, dict):
            raise BackendClientError("Unexpected response format from email send.")
        return data
