"""Configurable email templates kept separate from email-sending logic."""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_SUBJECT_TEMPLATE = "Regarding {{job_category}} Opportunity"

DEFAULT_BODY_TEMPLATE = """Hi {{recruiter_name}},

I came across your post regarding the {{job_category}} opportunity in {{location}}.

I would like to connect and discuss this opportunity further. Please let me know if you could share additional details.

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


def render_email_template(
    *,
    recruiter_name: str | None = None,
    job_category: str | None = None,
    location: str | None = None,
    sender_name: str | None = None,
    template: EmailTemplate | None = None,
) -> RenderedEmail:
    """Render subject and body templates with safe fallbacks for missing fields."""
    active = template or EmailTemplate()
    replacements = {
        "{{recruiter_name}}": _fallback(recruiter_name, "Hiring Team"),
        "{{job_category}}": _fallback(job_category, "C2C"),
        "{{location}}": _fallback(location, "your listed location"),
        "{{sender_name}}": _fallback(sender_name, "Consulting Team"),
    }

    subject = active.subject_template
    body = active.body_template
    for token, value in replacements.items():
        subject = subject.replace(token, value)
        body = body.replace(token, value)

    return RenderedEmail(subject=subject.strip(), body=body.strip())
