"""Reusable Streamlit UI components for the lead dashboard."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pandas as pd
import streamlit as st

from frontend.api_client import BackendClient, BackendClientError


def _display_value(value: Any, fallback: str = "—") -> str:
    if value is None:
        return fallback
    text = str(value).strip()
    return text if text else fallback


def compute_overview_metrics(leads: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute summary counts and job category breakdown from lead records."""
    total_leads = len(leads)
    with_email = sum(1 for lead in leads if _display_value(lead.get("recruiter_email"), "") != "")
    without_email = total_leads - with_email
    categories = Counter(
        _display_value(lead.get("job_category"), "Other") for lead in leads
    )
    sorted_categories = dict(sorted(categories.items(), key=lambda item: (-item[1], item[0])))

    return {
        "total_leads": total_leads,
        "with_email": with_email,
        "without_email": without_email,
        "category_counts": sorted_categories,
    }


def render_overview(leads: list[dict[str, Any]]) -> None:
    """Render overview KPI metrics and job category summary."""
    metrics = compute_overview_metrics(leads)

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Total Leads", metrics["total_leads"])
    col2.metric("With Recruiter Email", metrics["with_email"])
    col3.metric("Without Recruiter Email", metrics["without_email"])
    col4.metric("Job Categories", len(metrics["category_counts"]))

    category_counts: dict[str, int] = metrics["category_counts"]
    if category_counts:
        with st.expander("Job Category Summary", expanded=True):
            summary_df = pd.DataFrame(
                [
                    {"Job Category": category, "Count": count}
                    for category, count in category_counts.items()
                ]
            )
            st.dataframe(summary_df, use_container_width=True, hide_index=True)


def _clear_filter_state() -> None:
    st.session_state["filter_search"] = ""
    st.session_state["filter_category"] = ""
    st.session_state["filter_location"] = ""


def render_filters() -> tuple[str, str, str]:
    """Render search and filter controls and return (search, category, location)."""
    if "filter_search" not in st.session_state:
        st.session_state["filter_search"] = ""
    if "filter_category" not in st.session_state:
        st.session_state["filter_category"] = ""
    if "filter_location" not in st.session_state:
        st.session_state["filter_location"] = ""

    col_search, col_cat, col_loc, col_clear = st.columns([3, 2, 2, 1])

    with col_search:
        search = st.text_input(
            "Search",
            key="filter_search",
            placeholder="Recruiter, email, company, or post content...",
        )
    with col_cat:
        job_category = st.text_input(
            "Job Category",
            key="filter_category",
            placeholder="e.g. Java Developer C2C, Hotlist",
        )
    with col_loc:
        location = st.text_input(
            "Location",
            key="filter_location",
            placeholder="e.g. TX, Remote, Chicago",
        )
    with col_clear:
        st.write("")
        st.write("")
        st.button("Clear Filters", on_click=_clear_filter_state, use_container_width=True)

    return search.strip(), job_category.strip(), location.strip()


def format_leads_dataframe(leads: list[dict[str, Any]]) -> pd.DataFrame:
    """Convert raw API lead dictionaries into a display-ready DataFrame."""
    rows = [
        {
            "ID": lead.get("id"),
            "Recruiter Name": _display_value(lead.get("recruiter_name")),
            "Recruiter Email": _display_value(lead.get("recruiter_email")),
            "Company": _display_value(lead.get("company")),
            "Job Category": _display_value(lead.get("job_category")),
            "Location": _display_value(lead.get("location")),
            "Posted Date": _display_value(lead.get("posted_at")),
        }
        for lead in leads
    ]
    return pd.DataFrame(rows)


def render_lead_table(leads: list[dict[str, Any]]) -> None:
    """Render the lead listing table or an empty-state notice."""
    st.subheader("Collected Leads")
    if not leads:
        st.info("No leads match the current filters. Try clearing filters or running the pipeline.")
        return

    df = format_leads_dataframe(leads)
    st.dataframe(df, use_container_width=True, hide_index=True)


def render_lead_details(leads: list[dict[str, Any]], client: BackendClient) -> None:
    """Allow selecting a lead and viewing its full details and clickable post URL."""
    st.subheader("Lead Details")
    if not leads:
        st.caption("Select a lead once leads are loaded.")
        return

    options: dict[str, int] = {}
    for lead in leads:
        lead_id = int(lead["id"])
        category = _display_value(lead.get("job_category"), "Other")
        company = _display_value(lead.get("company"), "Unknown Company")
        recruiter = _display_value(lead.get("recruiter_name"), "Unknown Recruiter")
        label = f"#{lead_id} — {category} | {company} | {recruiter}"
        options[label] = lead_id

    selected_label = st.selectbox("Select a lead to inspect", list(options.keys()))
    selected_id = options[selected_label]

    try:
        detail = client.fetch_lead_by_id(selected_id)
    except BackendClientError as exc:
        st.error(f"Could not load details for lead #{selected_id}: {exc}")
        return

    info_col1, info_col2 = st.columns(2)
    with info_col1:
        st.markdown(f"**Recruiter:** {_display_value(detail.get('recruiter_name'))}")
        st.markdown(f"**Email:** {_display_value(detail.get('recruiter_email'))}")
        st.markdown(f"**Company:** {_display_value(detail.get('company'))}")
    with info_col2:
        st.markdown(f"**Category:** {_display_value(detail.get('job_category'))}")
        st.markdown(f"**Location:** {_display_value(detail.get('location'))}")
        st.markdown(f"**Posted At:** {_display_value(detail.get('posted_at'))}")

    post_url = _display_value(detail.get("post_url"), "")
    if post_url:
        st.link_button("Open Original Post", post_url)
    else:
        st.caption("No post URL available for this lead.")

    st.text_area(
        "Full Post Content",
        value=_display_value(detail.get("post_content"), "No post content recorded."),
        height=160,
        disabled=True,
    )


def render_email_outreach(leads: list[dict[str, Any]], client: BackendClient) -> None:
    """Render email template preview, editing, and user-approved sending controls."""
    st.subheader("Email Preview & Outreach")
    if not leads:
        st.caption("Load or run the pipeline to select a lead for email preview.")
        return

    options: dict[str, int] = {}
    for lead in leads:
        lead_id = int(lead["id"])
        category = _display_value(lead.get("job_category"), "Other")
        company = _display_value(lead.get("company"), "Unknown Company")
        recruiter = _display_value(lead.get("recruiter_name"), "Unknown Recruiter")
        label = f"#{lead_id} — {category} | {company} | {recruiter}"
        options[label] = lead_id

    col_select, col_sender = st.columns([3, 2])
    with col_select:
        selected_label = st.selectbox(
            "Select lead for outreach",
            list(options.keys()),
            key="outreach_lead_select",
        )
        selected_id = options[selected_label]
    with col_sender:
        sender_name = st.text_input(
            "Sender Name",
            key="outreach_sender_name",
            placeholder="Your Name / Consulting Team",
        )

    if st.session_state.get("outreach_loaded_lead_id") != selected_id:
        try:
            preview = client.preview_email(
                lead_id=selected_id,
                sender_name=sender_name.strip() or None,
            )
            st.session_state["outreach_loaded_lead_id"] = selected_id
            st.session_state["outreach_recipient"] = preview.get("recipient_email") or ""
            st.session_state["outreach_is_valid_recipient"] = bool(
                preview.get("is_valid_recipient", False)
            )
            st.session_state["outreach_subject"] = preview.get("subject", "")
            st.session_state["outreach_body"] = preview.get("body", "")
            st.session_state["outreach_confirmed"] = False
        except BackendClientError as exc:
            st.error(f"Could not generate email preview: {exc}")
            return

    if st.button("Regenerate Preview from Template", key="outreach_regen_btn"):
        try:
            preview = client.preview_email(
                lead_id=selected_id,
                sender_name=sender_name.strip() or None,
            )
            st.session_state["outreach_recipient"] = preview.get("recipient_email") or ""
            st.session_state["outreach_is_valid_recipient"] = bool(
                preview.get("is_valid_recipient", False)
            )
            st.session_state["outreach_subject"] = preview.get("subject", "")
            st.session_state["outreach_body"] = preview.get("body", "")
            st.session_state["outreach_confirmed"] = False
        except BackendClientError as exc:
            st.error(f"Could not regenerate email preview: {exc}")

    recipient = st.session_state.get("outreach_recipient", "")
    is_valid_recipient = bool(st.session_state.get("outreach_is_valid_recipient", False))

    if not recipient:
        st.warning("Recruiter email is missing for this lead. Sending is disabled.")
    elif not is_valid_recipient:
        st.warning(f"Recruiter email '{recipient}' is invalid. Sending is disabled.")
    else:
        st.info(f"Recipient: **{recipient}**")

    edited_subject = st.text_input("Email Subject", key="outreach_subject")
    edited_body = st.text_area("Email Body", key="outreach_body", height=220)

    with st.expander("Rendered Email Preview", expanded=True):
        st.markdown(f"**To:** {_display_value(recipient, 'No valid recipient')}")
        st.markdown(f"**Subject:** {_display_value(edited_subject)}")
        st.text(edited_body)

    confirmed = st.checkbox(
        "I have reviewed this email and confirm sending.",
        key="outreach_confirmed",
    )

    can_send = bool(
        is_valid_recipient
        and edited_subject.strip()
        and edited_body.strip()
        and confirmed
    )

    if st.button("Send Email", type="primary", disabled=not can_send, key="outreach_send_btn"):
        try:
            result = client.send_outreach_email(
                recipient_email=recipient,
                subject=edited_subject,
                body=edited_body,
                confirmed=True,
            )
            st.success(result.get("message", "Email processed."))
        except BackendClientError as exc:
            st.error(f"Email send failed: {exc}")
