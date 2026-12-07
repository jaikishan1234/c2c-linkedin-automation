"""Configurable email templates kept separate from email-sending logic."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

DEFAULT_SUBJECT_TEMPLATE = "Regarding {{job_category}} Opportunity"

DEFAULT_BODY_TEMPLATE = """Hi {{recruiter_name}},

I came across your post regarding the {{job_category}} opportunity in {{location}}.

I would like to connect and discuss this opportunity further. Please let me know if you could share additional details.

Thank you for your time.

Best regards,
{{sender_name}}"""


DEFAULT_FOLLOWUP_BODY_TEMPLATE = """Hi {{recruiter_name}},

I wanted to follow up on my earlier message about the {{job_category}} opportunity.

{{value_prop}}

If the role is still open, I would be glad to share more details or adjust my profile to your requirements.

Thank you for your time.

Best regards,
{{sender_name}}"""


@dataclass(frozen=True)
class EmailTemplate:
    """Subject and body template pair using {{placeholder}} tokens."""

    subject_template: str = DEFAULT_SUBJECT_TEMPLATE
    body_template: str = DEFAULT_BODY_TEMPLATE


@dataclass(frozen=True)
class RenderedEmail:
    """Rendered email subject and body ready for user review."""

    subject: str
    body: str


def _fallback(value: str | None, default: str) -> str:
    if not value:
        return default
    cleaned = value.strip()
    return cleaned if cleaned else default


def build_jd_hook(jd_keywords: Sequence[str] | None) -> str:
    """Build a contextual hook sentence from up to three extracted JD keywords."""
    cleaned = [kw.strip() for kw in (jd_keywords or []) if kw and kw.strip()][:3]
    if not cleaned:
        return ""
    if len(cleaned) == 1:
        joined = cleaned[0]
    elif len(cleaned) == 2:
        joined = f"{cleaned[0]} and {cleaned[1]}"
    else:
        joined = f"{cleaned[0]}, {cleaned[1]}, and {cleaned[2]}"
    return f"My hands-on experience with {joined} maps directly to what you are looking for."


def _build_candidate_summary(
    *,
    candidate_name: str | None = None,
    candidate_role: str | None = None,
    candidate_experience: str | None = None,
    candidate_location: str | None = None,
    candidate_work_auth: str | None = None,
    candidate_availability: str | None = None,
) -> str:
    details: list[str] = []
    if candidate_role and candidate_role.strip():
        details.append(f"Role: {candidate_role.strip()}")
    if candidate_experience and candidate_experience.strip():
        details.append(f"Experience: {candidate_experience.strip()}")
    if candidate_location and candidate_location.strip():
        details.append(f"Location: {candidate_location.strip()}")
    if candidate_work_auth and candidate_work_auth.strip():
        details.append(f"Work Auth: {candidate_work_auth.strip()}")
    if candidate_availability and candidate_availability.strip():
        details.append(f"Availability: {candidate_availability.strip()}")

    if not details:
        return ""
    header = (
        f"Candidate Profile ({candidate_name.strip()}):"
        if candidate_name and candidate_name.strip()
        else "Candidate Profile:"
    )
    return header + "\n" + " | ".join(details)


def render_followup_template(
    *,
    recruiter_name: str | None = None,
    job_category: str | None = None,
    sender_name: str | None = None,
    value_prop: str | None = None,
    body_template: str = DEFAULT_FOLLOWUP_BODY_TEMPLATE,
) -> str:
    """Render the follow-up body; the subject comes from the original outreach."""
    replacements = {
        "{{recruiter_name}}": _fallback(recruiter_name, "Hiring Team"),
        "{{job_category}}": _fallback(job_category, "C2C"),
        "{{sender_name}}": _fallback(sender_name, "Consulting Team"),
        "{{value_prop}}": _fallback(value_prop, "I remain interested in the role."),
    }
    body = body_template
    for token, value in replacements.items():
        body = body.replace(token, value)
    return body.strip()


def render_email_template(
    *,
    recruiter_name: str | None = None,
    job_category: str | None = None,
    location: str | None = None,
    sender_name: str | None = None,
    jd_keywords: Sequence[str] | None = None,
    candidate_name: str | None = None,
    candidate_role: str | None = None,
    candidate_experience: str | None = None,
    candidate_location: str | None = None,
    candidate_work_auth: str | None = None,
    candidate_availability: str | None = None,
    template: EmailTemplate | None = None,
) -> RenderedEmail:
    """Render subject and body templates with JD hooks and optional candidate details."""
    active = template or EmailTemplate()
    resolved_sender = _fallback(sender_name or candidate_name, "Consulting Team")
    replacements = {
        "{{recruiter_name}}": _fallback(recruiter_name, "Hiring Team"),
        "{{job_category}}": _fallback(job_category, "C2C"),
        "{{location}}": _fallback(location, "your listed location"),
        "{{sender_name}}": resolved_sender,
    }

    subject = active.subject_template
    body = active.body_template
    for token, value in replacements.items():
        subject = subject.replace(token, value)
        body = body.replace(token, value)

    extra_sections = [
        section
        for section in (
            build_jd_hook(jd_keywords),
            _build_candidate_summary(
                candidate_name=candidate_name,
                candidate_role=candidate_role,
                candidate_experience=candidate_experience,
                candidate_location=candidate_location,
                candidate_work_auth=candidate_work_auth,
                candidate_availability=candidate_availability,
            ),
        )
        if section
    ]
    if extra_sections:
        anchor = "I would like to connect and discuss this opportunity further."
        insertion = "\n\n".join(extra_sections)
        if anchor in body:
            body = body.replace(anchor, f"{insertion}\n\n{anchor}", 1)
        else:
            body = f"{body.rstrip()}\n\n{insertion}"

    return RenderedEmail(subject=subject.strip(), body=body.strip())
