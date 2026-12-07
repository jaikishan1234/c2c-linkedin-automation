"""Streamlit dashboard entrypoint for C2C LinkedIn Job Lead Automation."""

from __future__ import annotations

import streamlit as st

from frontend.api_client import BackendClient, BackendClientError
from frontend.components import (
    render_analytics_dashboard,
    render_batch_processing,
    render_candidate_management,
    render_email_outreach,
    render_followup_center,
    render_filters,
    render_lead_details,
    render_lead_table,
    render_overview,
    render_resume_customization,
)


def _parse_keywords(raw: str) -> list[str] | None:
    items = [part.strip() for part in raw.split(",") if part.strip()]
    return items if items else None


def main() -> None:
    st.set_page_config(
        page_title="C2C LinkedIn Automation",
        layout="wide",
    )

    client = BackendClient()

    st.title("C2C LinkedIn Automation")
    st.caption("Review collected C2C job leads, filter opportunities, and run the sample pipeline.")

    with st.sidebar:
        st.header("Backend & Pipeline")
        is_healthy = client.check_health()
        if is_healthy:
            st.success(f"API Connected ({client.base_url})")
        else:
            st.error(f"API Offline ({client.base_url})")

        if st.button("Refresh Leads", use_container_width=True):
            st.rerun()

        st.divider()
        st.subheader("Run Lead Pipeline")

        candidates: list[dict] = []
        if is_healthy:
            try:
                candidates = client.fetch_candidates(active_only=True)
            except BackendClientError:
                candidates = []

        candidate_options: dict[str, dict | None] = {"Manual (No Candidate)": None}
        for candidate in candidates:
            label = f"{candidate['name']} ({candidate['primary_role']})"
            candidate_options[label] = candidate

        selected_candidate_label = st.selectbox(
            "Active Candidate",
            options=list(candidate_options.keys()),
            index=0,
        )
        selected_candidate = candidate_options[selected_candidate_label]
        selected_candidate_id = int(selected_candidate["id"]) if selected_candidate else None

        default_target_roles = (
            ", ".join(selected_candidate.get("search_roles") or [selected_candidate["primary_role"]])
            if selected_candidate
            else "Java Developer"
        )
        default_excludes = (
            ", ".join(selected_candidate.get("exclusion_keywords") or [])
            if selected_candidate
            else ""
        )
        default_exclude_w2 = (
            any(kw.strip().lower() == "w2" for kw in (selected_candidate.get("exclusion_keywords") or []))
            if selected_candidate
            else False
        )

        source_choice = st.selectbox(
            "Data Source",
            options=["sample", "browser", "linkedin"],
            index=0,
            help=(
                "'sample' loads fictional sample_posts.json; 'browser' reads BROWSER_SOURCE_URL "
                "(permitted URL or saved HTML) and can use a local browser session file; "
                "'linkedin' uses the authorized API/provider adapter. Live LinkedIn browser "
                "login and scraping remain disabled."
            ),
        )
        include_raw = st.text_input(
            "Include Keywords (comma-separated)",
            value="Java Developer, C2C",
        )
        exclude_raw = st.text_input(
            "Additional Exclude Keywords (comma-separated)",
            value=default_excludes,
        )
        target_roles_raw = st.text_input(
            "Target Roles (comma-separated)",
            value=default_target_roles,
        )
        strict_c2c = st.checkbox(
            "Strict C2C exclusions (bench/hotlist/full-time)",
            value=True,
        )
        exclude_w2 = st.checkbox(
            "Exclude W2 roles",
            value=default_exclude_w2,
        )
        max_age_hours = st.number_input(
            "Max Age (hours)",
            min_value=1,
            max_value=720,
            value=24,
            step=1,
        )
        us_only = st.checkbox("US-based opportunities only", value=True)

        if st.button("Run Pipeline", type="primary", use_container_width=True):
            try:
                result = client.run_pipeline(
                    source=source_choice,
                    candidate_id=selected_candidate_id,
                    include_keywords=_parse_keywords(include_raw),
                    exclude_keywords=_parse_keywords(exclude_raw),
                    strict_c2c=strict_c2c,
                    exclude_w2=exclude_w2,
                    target_roles=_parse_keywords(target_roles_raw),
                    max_age_hours=float(max_age_hours),
                    us_only=us_only,
                )
                st.session_state["pipeline_feedback"] = (
                    "success",
                    (
                        f"Pipeline completed: {result.get('extracted_count', 0)} extracted, "
                        f"{result.get('inserted_count', 0)} inserted, "
                        f"{result.get('duplicate_count', 0)} duplicates skipped."
                    ),
                )
                st.rerun()
            except BackendClientError as exc:
                st.session_state["pipeline_feedback"] = ("error", str(exc))

    feedback = st.session_state.pop("pipeline_feedback", None)
    if feedback:
        level, message = feedback
        if level == "success":
            st.success(message)
        else:
            st.error(message)

    search, job_category, location = render_filters()

    try:
        leads = client.fetch_leads(
            job_category=job_category or None,
            location=location or None,
            search=search or None,
        )
    except BackendClientError as exc:
        st.error(
            f"Could not fetch leads from the FastAPI backend: {exc}. "
            "Ensure the FastAPI server is running and try clicking Refresh Leads."
        )
        return

    render_overview(leads)
    st.divider()
    render_lead_table(leads)
    st.divider()
    render_lead_details(leads, client)
    st.divider()
    render_resume_customization(leads, client, candidate_id=selected_candidate_id)
    st.divider()
    render_email_outreach(leads, client, candidate_id=selected_candidate_id)
    st.divider()
    render_followup_center(client)
    st.divider()
    render_analytics_dashboard(client, candidates)
    st.divider()
    render_batch_processing(client, candidates)
    st.divider()
    render_candidate_management(client)


if __name__ == "__main__":
    main()
