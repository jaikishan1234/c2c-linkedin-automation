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


def render_resume_customization(
    leads: list[dict[str, Any]],
    client: BackendClient,
    *,
    candidate_id: int | None = None,
) -> None:
    """Render AI resume tailoring with an operator review step before outreach."""
    st.subheader("AI Resume Customization")
    if candidate_id is None:
        st.caption("Select an active candidate in the sidebar to tailor a resume.")
        return
    if not leads:
        st.caption("Load or run the pipeline to tailor a resume against a lead's job description.")
        return

    options: dict[str, int] = {}
    for lead in leads:
        lead_id = int(lead["id"])
        category = _display_value(lead.get("job_category"), "Other")
        company = _display_value(lead.get("company"), "Unknown Company")
        options[f"#{lead_id} — {category} | {company}"] = lead_id

    col_lead, col_pdf = st.columns([3, 2])
    with col_lead:
        selected_label = st.selectbox(
            "Select lead for resume tailoring",
            list(options.keys()),
            key="resume_lead_select",
        )
        selected_id = options[selected_label]
    with col_pdf:
        compile_pdf = st.checkbox(
            "Also compile PDF (requires Microsoft Word)",
            value=False,
            key="resume_compile_pdf",
        )

    if st.button("Customize Resume with AI", type="primary", key="resume_customize_btn"):
        try:
            result = client.customize_resume(
                candidate_id=candidate_id,
                lead_id=selected_id,
                compile_pdf=compile_pdf,
            )
        except BackendClientError as exc:
            st.session_state.pop("resume_customization_result", None)
            st.error(f"Resume customization failed: {exc}")
        else:
            st.session_state["resume_customization_result"] = result

    result = st.session_state.get("resume_customization_result")
    if not result:
        st.caption(
            "No customized resume yet. Customization writes a new file and never edits the original."
        )
        return

    st.success(f"Customized resume saved: {result.get('output_docx')}")
    st.caption(
        f"Provider: {_display_value(result.get('provider'))} | "
        f"Model: {_display_value(result.get('model'))} | "
        f"Original preserved: {_display_value(result.get('original_resume'))}"
    )

    for warning in result.get("warnings") or []:
        st.warning(warning)

    with st.expander("Review summary changes", expanded=True):
        col_before, col_after = st.columns(2)
        with col_before:
            st.markdown("**Original summary**")
            st.text(_display_value(result.get("source_summary"), "No summary section"))
        with col_after:
            st.markdown("**Tailored summary**")
            st.text(_display_value(result.get("rewritten_summary"), "No rewritten summary"))

    with st.expander("Review experience and skills", expanded=False):
        source_paragraphs = result.get("source_paragraphs") or []
        rewritten_paragraphs = result.get("rewritten_paragraphs") or []
        for index in range(max(len(source_paragraphs), len(rewritten_paragraphs))):
            st.markdown(f"**Paragraph {index + 1}**")
            st.text(
                _display_value(
                    source_paragraphs[index] if index < len(source_paragraphs) else None
                )
            )
            st.text(
                _display_value(
                    rewritten_paragraphs[index] if index < len(rewritten_paragraphs) else None
                )
            )
        st.markdown("**Skills**")
        st.text(", ".join(result.get("rewritten_skills") or []) or "No skills rewritten")

    output_pdf = result.get("output_pdf")
    if output_pdf:
        if st.button("Use customized PDF for the email below", key="resume_attach_btn"):
            st.session_state["outreach_attachment"] = output_pdf
            st.success(
                "Attachment path set in the Email Preview & Outreach section below. "
                "Review the email before sending."
            )
    else:
        st.info(
            "Enable 'Also compile PDF' (Microsoft Word required) to attach the tailored resume "
            "to an email."
        )


def render_email_outreach(
    leads: list[dict[str, Any]],
    client: BackendClient,
    *,
    candidate_id: int | None = None,
) -> None:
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

    preview_key = (selected_id, candidate_id)
    if st.session_state.get("outreach_loaded_key") != preview_key:
        try:
            preview = client.preview_email(
                lead_id=selected_id,
                candidate_id=candidate_id,
                sender_name=sender_name.strip() or None,
            )
            st.session_state["outreach_loaded_key"] = preview_key
            st.session_state["outreach_recipient"] = preview.get("recipient_email") or ""
            st.session_state["outreach_is_valid_recipient"] = bool(
                preview.get("is_valid_recipient", False)
            )
            st.session_state["outreach_subject"] = preview.get("subject", "")
            st.session_state["outreach_body"] = preview.get("body", "")
            st.session_state["outreach_jd_keywords"] = preview.get("jd_keywords") or []
            st.session_state["outreach_cc"] = ", ".join(preview.get("cc") or [])
            st.session_state["outreach_bcc"] = ", ".join(preview.get("bcc") or [])
            st.session_state["outreach_confirmed"] = False
        except BackendClientError as exc:
            st.error(f"Could not generate email preview: {exc}")
            return

    if st.button("Regenerate Preview from Template", key="outreach_regen_btn"):
        try:
            preview = client.preview_email(
                lead_id=selected_id,
                candidate_id=candidate_id,
                sender_name=sender_name.strip() or None,
            )
            st.session_state["outreach_recipient"] = preview.get("recipient_email") or ""
            st.session_state["outreach_is_valid_recipient"] = bool(
                preview.get("is_valid_recipient", False)
            )
            st.session_state["outreach_subject"] = preview.get("subject", "")
            st.session_state["outreach_body"] = preview.get("body", "")
            st.session_state["outreach_jd_keywords"] = preview.get("jd_keywords") or []
            st.session_state["outreach_confirmed"] = False
        except BackendClientError as exc:
            st.error(f"Could not regenerate email preview: {exc}")

    jd_keywords = st.session_state.get("outreach_jd_keywords") or []
    if jd_keywords:
        st.caption(f"Matched JD Keywords: {', '.join(jd_keywords)}")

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

    col_cc, col_bcc, col_attach = st.columns(3)
    with col_cc:
        cc_raw = st.text_input("CC (comma-separated)", key="outreach_cc")
    with col_bcc:
        bcc_raw = st.text_input("BCC (comma-separated)", key="outreach_bcc")
    with col_attach:
        attachment_path = st.text_input(
            "PDF Resume Attachment (clients/...)",
            key="outreach_attachment",
            placeholder="clients/candidate_resume.pdf",
        )

    with st.expander("Rendered Email Preview", expanded=True):
        st.markdown(f"**To:** {_display_value(recipient, 'No valid recipient')}")
        st.markdown(f"**Cc:** {_display_value(cc_raw.strip(), 'none')}")
        st.markdown(f"**Bcc:** {_display_value(bcc_raw.strip(), 'none')}")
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
                lead_id=selected_id,
                candidate_id=candidate_id,
                cc=_split_csv(cc_raw),
                bcc=_split_csv(bcc_raw),
                attachment_path=attachment_path.strip() or None,
            )
            st.success(result.get("message", "Email processed."))
        except BackendClientError as exc:
            st.error(f"Email send failed: {exc}")


def _split_csv(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


def render_followup_center(client: BackendClient) -> None:
    """Render reply synchronization and operator-approved follow-up controls."""
    st.subheader("Follow-Up Center")

    feedback = st.session_state.pop("followup_feedback", None)
    if feedback:
        st.success(feedback)

    col_sync, col_result = st.columns([2, 3])
    with col_sync:
        lookback_days = st.number_input(
            "Reply lookback (days)",
            min_value=1,
            max_value=365,
            value=30,
            step=1,
            key="reply_lookback_days",
        )
        if st.button("Sync Replies (IMAP)", key="sync_replies_btn"):
            try:
                result = client.sync_replies(lookback_days=int(lookback_days))
            except BackendClientError as exc:
                st.error(f"Reply synchronization failed: {exc}")
            else:
                st.session_state["reply_sync_result"] = result
    with col_result:
        sync_result = st.session_state.get("reply_sync_result")
        if sync_result:
            updated_ids = sync_result.get("updated_outreach_ids") or []
            st.success(
                f"Mailbox '{_display_value(sync_result.get('mailbox'))}' scanned since "
                f"{_display_value(sync_result.get('searched_since'))}: "
                f"{sync_result.get('messages_scanned', 0)} message(s), "
                f"{len(updated_ids)} outreach record(s) marked replied."
            )
            if updated_ids:
                st.caption(f"Updated outreach IDs: {', '.join(str(i) for i in updated_ids)}")
            for error in sync_result.get("errors") or []:
                st.warning(error)
        else:
            st.caption(
                "Reply sync opens Gmail IMAP read-only (INBOX) and never modifies messages."
            )

    try:
        eligible = client.fetch_eligible_followups()
    except BackendClientError as exc:
        st.error(f"Could not load eligible follow-ups: {exc}")
        return

    if not eligible:
        st.info(
            "No follow-ups are due. A record becomes eligible only after a successfully sent "
            "email with a Message-ID, no reply, and no previous follow-up."
        )
        return

    st.markdown("**Eligible follow-ups**")
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Outreach ID": item.get("outreach_id"),
                    "Recipient": _display_value(item.get("recruiter_email")),
                    "Candidate": _display_value(item.get("candidate_name")),
                    "Subject": _display_value(item.get("subject")),
                    "Days Waiting": item.get("days_waiting"),
                    "Replied": item.get("replied"),
                    "Follow-ups": item.get("followup_count"),
                    "Follow-Up State": _display_value(item.get("followup_status"), "none"),
                }
                for item in eligible
            ]
        ),
        use_container_width=True,
        hide_index=True,
    )

    options = {
        f"#{item.get('outreach_id')} — {_display_value(item.get('recruiter_email'))} | "
        f"{_display_value(item.get('subject'))}": item
        for item in eligible
    }
    selected_label = st.selectbox(
        "Select follow-up",
        list(options.keys()),
        key="followup_select",
    )
    selected = options[selected_label]
    selected_id = int(selected["outreach_id"])

    if st.button("Load Follow-Up Preview", key="followup_preview_btn"):
        try:
            preview = client.preview_followup(selected_id)
        except BackendClientError as exc:
            st.error(f"Could not load follow-up preview: {exc}")
        else:
            st.session_state["followup_preview"] = preview
            st.session_state["followup_confirmed"] = False

    preview = st.session_state.get("followup_preview")
    if not preview or preview.get("outreach_id") != selected_id:
        st.caption("Load the preview to review the threaded email before approving it.")
        return

    st.caption(
        f"In-Reply-To: {_display_value(preview.get('in_reply_to'))} | "
        f"References: {_display_value(preview.get('references'))}"
    )
    st.info(f"Recipient: **{_display_value(preview.get('recipient_email'))}**")
    st.caption(
        f"Cc: {', '.join(preview.get('cc') or []) or 'none'} | "
        f"Bcc: {', '.join(preview.get('bcc') or []) or 'none'}"
    )
    st.caption(
        "Value proposition source: "
        f"{_display_value(preview.get('value_prop_source'), 'deterministic')}"
    )
    if preview.get("attachment_path"):
        st.caption(
            f"Attachment selected for review ({_display_value(preview.get('attachment_source'))}): "
            f"{preview['attachment_path']}"
        )
    for warning in preview.get("warnings") or []:
        st.warning(warning)

    subject = st.text_input(
        "Follow-up Subject",
        value=_display_value(preview.get("subject"), ""),
        key=f"followup_subject_{selected_id}",
    )
    body = st.text_area(
        "Follow-up Body",
        value=_display_value(preview.get("body"), ""),
        height=220,
        key=f"followup_body_{selected_id}",
    )
    attachment_path = st.text_input(
        "PDF Attachment (optional)",
        key="followup_attachment",
        placeholder="clients/alex_resume.pdf or scratch/alex_Resume_...pdf",
    )
    confirmed = st.checkbox(
        "I have reviewed this follow-up and approve sending it.",
        key="followup_confirmed",
    )

    if st.button(
        "Send Follow-Up",
        type="primary",
        disabled=not confirmed,
        key="followup_send_btn",
    ):
        try:
            result = client.send_followup(
                outreach_id=selected_id,
                confirmed=True,
                subject=subject.strip() or None,
                body=body.strip() or None,
                attachment_path=attachment_path.strip()
                or preview.get("attachment_path")
                or None,
            )
        except BackendClientError as exc:
            st.error(f"Follow-up send failed: {exc}")
        else:
            feedback = result.get("message", "Follow-up processed.")
            if result.get("simulated"):
                feedback = (
                    f"{feedback} Simulated send recorded separately: real follow-up counters "
                    "and eligibility are unchanged."
                )
            st.session_state["followup_feedback"] = feedback
            st.session_state.pop("followup_preview", None)
            st.rerun()


def render_analytics_dashboard(
    client: BackendClient,
    candidates: list[dict[str, Any]] | None = None,
) -> None:
    """Render candidate-specific/overall analytics, the HTML report, and CSV exports."""
    st.subheader("Outreach Analytics")

    scope_options: dict[str, int | None] = {"All candidates": None}
    for candidate in candidates or []:
        scope_options[
            f"#{candidate.get('id')} — {_display_value(candidate.get('name'))} "
            f"({_display_value(candidate.get('primary_role'))})"
        ] = int(candidate["id"])

    scope_label = st.selectbox(
        "Analytics scope",
        list(scope_options.keys()),
        key="analytics_scope",
    )
    candidate_id = scope_options[scope_label]

    try:
        summary = client.fetch_analytics(candidate_id=candidate_id)
    except BackendClientError as exc:
        st.error(f"Could not load analytics: {exc}")
        return

    real = summary.get("real") or {}
    simulated = summary.get("simulated") or {}
    daily = summary.get("daily_delivery") or {}

    row_one = st.columns(5)
    row_one[0].metric("Collected Leads", summary.get("leads_total", 0))
    row_one[1].metric("Unique Recruiters", summary.get("unique_recruiters", 0))
    row_one[2].metric("Successful Sends", real.get("sent", 0))
    row_one[3].metric("Failed Sends", real.get("failed", 0))
    row_one[4].metric("Uncertain Deliveries", real.get("uncertain", 0))

    row_two = st.columns(5)
    row_two[0].metric("Follow-Ups Sent", real.get("followups", 0))
    row_two[1].metric("Replies", real.get("replies", 0))
    row_two[2].metric("Real Reply Rate", f"{real.get('reply_rate', 0.0)}%")
    row_two[3].metric("Simulated Sends (Test)", simulated.get("sends", 0))
    row_two[4].metric("Simulated Reply Rate", f"{simulated.get('reply_rate', 0.0)}%")

    if daily:
        st.caption(
            f"Real deliveries today: {daily.get('real_sent', 0)}/{daily.get('limit', 0)} "
            f"({daily.get('remaining', 0)} remaining). Simulated sends are excluded from this limit."
        )
    st.caption(
        "Real and simulated delivery statistics are kept separate; reply rate uses successful "
        "real sends as the denominator and is 0% when there are none."
    )

    rows = summary.get("candidates") or []
    if rows:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Candidate": _display_value(item.get("candidate_name")),
                        "Real Sent": (item.get("real") or {}).get("sent", 0),
                        "Failed": (item.get("real") or {}).get("failed", 0),
                        "Uncertain": (item.get("real") or {}).get("uncertain", 0),
                        "Follow-Ups": (item.get("real") or {}).get("followups", 0),
                        "Replies": (item.get("real") or {}).get("replies", 0),
                        "Reply Rate": f"{(item.get('real') or {}).get('reply_rate', 0.0)}%",
                        "Simulated": (item.get("simulated") or {}).get("sends", 0),
                    }
                    for item in rows
                ]
            ),
            use_container_width=True,
            hide_index=True,
        )
    else:
        st.info("No outreach activity recorded yet; collected lead counters are shown above.")

    with st.expander("Exports (HTML report and CSV)", expanded=False):
        export_choice = st.selectbox(
            "Export",
            ["analytics_report.html", "recruiters.csv", "email_sent_history.csv"],
            key="analytics_export_choice",
        )
        if st.button("Prepare Export", key="analytics_export_prepare"):
            try:
                if export_choice == "analytics_report.html":
                    content = client.fetch_analytics_report(candidate_id=candidate_id)
                elif export_choice == "recruiters.csv":
                    content = client.export_leads_csv()
                else:
                    content = client.export_outreach_csv(candidate_id=candidate_id)
            except BackendClientError as exc:
                st.error(f"Could not prepare export: {exc}")
            else:
                st.session_state["analytics_export"] = {
                    "name": export_choice,
                    "content": content,
                }

        prepared = st.session_state.get("analytics_export")
        if prepared:
            mime = "text/html" if prepared["name"].endswith(".html") else "text/csv"
            st.download_button(
                f"Download {prepared['name']}",
                data=prepared["content"],
                file_name=prepared["name"],
                mime=mime,
                key="analytics_export_download",
            )


def render_batch_processing(
    client: BackendClient,
    candidates: list[dict[str, Any]] | None = None,
) -> None:
    """Render the safe multi-candidate dry-run/simulated batch workflow."""
    st.subheader("Batch Processing (Test / Dry Run)")

    active_candidates = [c for c in (candidates or []) if c.get("is_active", True)]
    if not active_candidates:
        st.info(
            "Register at least one active candidate before running a batch. "
            "Batch mode never dispatches real email."
        )
        return

    labels = {
        f"#{candidate.get('id')} — {_display_value(candidate.get('name'))} "
        f"({_display_value(candidate.get('primary_role'))})": int(candidate["id"])
        for candidate in active_candidates
    }
    selected_labels = st.multiselect(
        "Active candidates to include",
        list(labels.keys()),
        key="batch_candidates",
    )

    batch_source = st.selectbox(
        "Batch data source",
        options=["sample", "browser", "linkedin"],
        index=0,
        key="batch_source",
        help=(
            "'sample' loads fictional sample_posts.json (default); 'browser' reads "
            "BROWSER_SOURCE_URL and may use a local browser session; 'linkedin' uses "
            "the authorized API/provider adapter, not live browser collection."
        ),
    )

    col_a, col_b, col_c = st.columns(3)
    with col_a:
        dry_run = st.checkbox(
            "Dry run (collect, filter, prepare drafts only)",
            value=True,
            key="batch_dry_run",
        )
    with col_b:
        per_candidate_limit = st.number_input(
            "Max recruiters per candidate",
            min_value=1,
            max_value=50,
            value=10,
            step=1,
            key="batch_per_candidate",
        )
    with col_c:
        daily_limit = st.number_input(
            "Daily real-delivery limit",
            min_value=0,
            max_value=1000,
            value=50,
            step=1,
            key="batch_daily_limit",
        )

    customize_resumes = st.checkbox(
        "Customize each candidate's resume with AI while preparing drafts (optional)",
        value=False,
        key="batch_customize_resumes",
    )

    throttle_seconds = st.number_input(
        "Throttle between simulated sends (seconds)",
        min_value=0.0,
        max_value=60.0,
        value=3.0,
        step=0.5,
        key="batch_throttle",
    )

    confirmed = st.checkbox(
        "I understand batch mode is simulated/test-only and never sends real email.",
        value=False,
        key="batch_confirmed",
    )

    can_run = bool(selected_labels) and (dry_run or confirmed)
    if st.button("Run Batch", type="primary", disabled=not can_run, key="batch_run"):
        try:
            result = client.run_batch(
                {
                    "candidate_ids": [labels[label] for label in selected_labels],
                    "source": batch_source,
                    "dry_run": dry_run,
                    "confirmed": confirmed,
                    "daily_limit": int(daily_limit),
                    "per_candidate_limit": int(per_candidate_limit),
                    "throttle_seconds": float(throttle_seconds),
                    "customize_resumes": customize_resumes,
                }
            )
        except BackendClientError as exc:
            st.error(f"Batch run failed: {exc}")
        else:
            st.session_state["batch_result"] = result

    result = st.session_state.get("batch_result")
    if not result:
        st.caption(
            "Dry runs persist leads and show per-candidate draft counts. Mock email mode allows "
            "simulated deliveries (recorded separately from real sends); real delivery requires "
            "individual review and approval."
        )
        return

    st.success(
        f"Batch {result.get('mode')} run complete: "
        f"{result.get('total_leads_extracted', 0)} leads extracted, "
        f"{result.get('total_drafts_prepared', 0)} drafts prepared, "
        f"{result.get('total_simulated_sends', 0)} simulated sends."
    )
    st.caption(
        f"Real deliveries today: {result.get('real_sent_today', 0)}/"
        f"{result.get('daily_limit', 0)} "
        f"({result.get('remaining_real_deliveries', 0)} remaining). "
        "Batch runs never dispatch real email."
    )

    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Candidate": _display_value(item.get("candidate_name")),
                    "Status": _display_value(item.get("status")),
                    "Leads": item.get("leads_extracted", 0),
                    "New Leads": item.get("leads_inserted", 0),
                    "Pending": item.get("pending_recruiters", 0),
                    "Drafts": item.get("drafts_prepared", 0),
                    "Simulated": item.get("simulated_sends", 0),
                    "Skipped (Contacted)": item.get("skipped_already_contacted", 0),
                    "AI Resume": "yes" if item.get("resume_customized") else "no",
                }
                for item in result.get("candidates") or []
            ]
        ),
        use_container_width=True,
        hide_index=True,
    )

    for item in result.get("candidates") or []:
        for warning in item.get("warnings") or []:
            st.warning(f"{_display_value(item.get('candidate_name'))}: {warning}")
        for error in item.get("errors") or []:
            st.error(f"{_display_value(item.get('candidate_name'))}: {error}")


def render_candidate_management(client: BackendClient) -> None:
    """Render candidate profile listing, creation, editing, and deletion controls."""
    st.subheader("Candidate Profiles")

    try:
        candidates = client.fetch_candidates()
    except BackendClientError as exc:
        st.error(f"Could not load candidate profiles: {exc}")
        return

    if candidates:
        rows = [
            {
                "ID": c.get("id"),
                "Slug": _display_value(c.get("slug")),
                "Name": _display_value(c.get("name")),
                "Email": _display_value(c.get("email")),
                "Primary Role": _display_value(c.get("primary_role")),
                "Search Roles": ", ".join(c.get("search_roles") or []) or "—",
                "Exclusions": ", ".join(c.get("exclusion_keywords") or []) or "—",
                "Resumes": ", ".join(c.get("resume_candidates") or []) or "—",
                "Active": bool(c.get("is_active", True)),
            }
            for c in candidates
        ]
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
    else:
        st.info("No candidate profiles registered yet. Add one below to configure pipeline roles.")

    with st.expander("Add New Candidate", expanded=not bool(candidates)):
        with st.form("add_candidate_form"):
            col1, col2 = st.columns(2)
            with col1:
                slug = st.text_input("Slug *", placeholder="jane_doe")
                name = st.text_input("Full Name *", placeholder="Jane Doe")
                email = st.text_input("Email *", placeholder="janedoe@example.com")
                phone = st.text_input("Phone", placeholder="555-019-2834")
                linkedin = st.text_input("LinkedIn URL", placeholder="https://www.linkedin.com/in/janedoe")
                location = st.text_input("Location", placeholder="Dallas, TX")
            with col2:
                primary_role = st.text_input("Primary Role *", placeholder="Java Developer")
                search_roles_raw = st.text_input(
                    "Search Roles (comma-separated)",
                    placeholder="Java Developer, Backend Engineer",
                )
                exclusions_raw = st.text_input(
                    "Exclusion Keywords (comma-separated)",
                    placeholder="hotlist, fulltime, available consultants",
                )
                resumes_raw = st.text_input(
                    "Resume Paths (.docx/.pdf, comma-separated)",
                    placeholder="clients/jane_doe_resume.docx",
                )
                work_auth = st.text_input("Work Authorization", placeholder="H1B / USC / GC")
                relocation = st.text_input("Relocation", placeholder="Yes")

            col3, col4, col5 = st.columns(3)
            with col3:
                availability = st.text_input("Availability", placeholder="Immediate")
            with col4:
                experience = st.text_input("Experience", placeholder="5+ Years")
            with col5:
                customizer_key = st.text_input("Customizer Key (optional)", placeholder="default")

            submitted = st.form_submit_button("Create Candidate", type="primary")
            if submitted:
                payload = {
                    "slug": slug.strip(),
                    "name": name.strip(),
                    "email": email.strip(),
                    "phone": phone.strip() or None,
                    "linkedin": linkedin.strip() or None,
                    "location": location.strip() or None,
                    "relocation": relocation.strip() or None,
                    "work_auth": work_auth.strip() or None,
                    "availability": availability.strip() or None,
                    "experience": experience.strip() or None,
                    "primary_role": primary_role.strip(),
                    "search_roles": _split_csv(search_roles_raw),
                    "exclusion_keywords": _split_csv(exclusions_raw),
                    "resume_candidates": _split_csv(resumes_raw),
                    "customizer_key": customizer_key.strip() or None,
                    "is_active": True,
                }
                try:
                    client.create_candidate(payload)
                    st.success(f"Candidate '{name.strip()}' created.")
                    st.rerun()
                except BackendClientError as exc:
                    st.error(f"Could not create candidate: {exc}")

    if candidates:
        with st.expander("Manage Existing Candidate", expanded=False):
            options = {
                f"#{c['id']} — {c['name']} ({c['primary_role']})": c
                for c in candidates
            }
            selected_label = st.selectbox(
                "Select candidate to edit or delete",
                list(options.keys()),
                key="manage_candidate_select",
            )
            selected = options[selected_label]

            with st.form(f"edit_candidate_form_{selected['id']}"):
                col_a, col_b = st.columns(2)
                with col_a:
                    edit_name = st.text_input("Full Name", value=selected.get("name") or "")
                    edit_email = st.text_input("Email", value=selected.get("email") or "")
                    edit_primary = st.text_input("Primary Role", value=selected.get("primary_role") or "")
                    edit_active = st.checkbox("Active", value=bool(selected.get("is_active", True)))
                with col_b:
                    edit_roles = st.text_input(
                        "Search Roles (comma-separated)",
                        value=", ".join(selected.get("search_roles") or []),
                    )
                    edit_exclusions = st.text_input(
                        "Exclusion Keywords (comma-separated)",
                        value=", ".join(selected.get("exclusion_keywords") or []),
                    )
                    edit_resumes = st.text_input(
                        "Resume Paths (comma-separated)",
                        value=", ".join(selected.get("resume_candidates") or []),
                    )
                update_btn = st.form_submit_button("Save Changes")
                if update_btn:
                    try:
                        client.update_candidate(
                            int(selected["id"]),
                            {
                                "name": edit_name.strip(),
                                "email": edit_email.strip(),
                                "primary_role": edit_primary.strip(),
                                "search_roles": _split_csv(edit_roles),
                                "exclusion_keywords": _split_csv(edit_exclusions),
                                "resume_candidates": _split_csv(edit_resumes),
                                "is_active": edit_active,
                            },
                        )
                        st.success("Candidate updated.")
                        st.rerun()
                    except BackendClientError as exc:
                        st.error(f"Could not update candidate: {exc}")

            if st.button(
                f"Delete Candidate #{selected['id']}",
                key=f"delete_candidate_{selected['id']}",
            ):
                try:
                    client.delete_candidate(int(selected["id"]))
                    st.success("Candidate deleted.")
                    st.rerun()
                except BackendClientError as exc:
                    st.error(f"Could not delete candidate: {exc}")
