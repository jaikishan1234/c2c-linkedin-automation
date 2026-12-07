"""Recruiter, company, email, job category, URL, and JD keyword extraction service."""

from __future__ import annotations

import re
from collections.abc import Sequence
from urllib.parse import unquote, urlsplit, urlunsplit

from pydantic import BaseModel, Field

from automation.collector import RawJobPost

_EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_MAILTO_PATTERN = re.compile(r"mailto:([^\s<>\"'?#]+)", re.IGNORECASE)
_URL_PATTERN = re.compile(r"https?://[^\s<>\"']+")
_PROFILE_SLUG_PATTERN = re.compile(r"/in/([^/?#\s]+)", re.IGNORECASE)
_CONTENT_LINKEDIN_PROFILE_PATTERN = re.compile(
    r"https?://(?:[A-Za-z0-9-]+\.)?linkedin\.com/in/([^/?#\s]+)",
    re.IGNORECASE,
)
_W2_PATTERN = re.compile(r"\bw2\b", re.IGNORECASE)
_SALES_PATTERN = re.compile(r"\b(?:sales|account\s+executive)\b", re.IGNORECASE)
_TRAILING_HEX_ID_PATTERN = re.compile(r"^(?=.*\d)[a-f0-9]{6,}$", re.IGNORECASE)

JD_KEYWORDS: tuple[str, ...] = (
    "Java",
    "Python",
    "JavaScript",
    "TypeScript",
    "Go",
    "Golang",
    "C#",
    ".NET",
    "Scala",
    "Kotlin",
    "Ruby",
    "Rust",
    "SQL",
    "Node.js",
    "Spring Boot",
    "Spring Cloud",
    "Spring",
    "Hibernate",
    "JPA",
    "FastAPI",
    "Django",
    "Flask",
    "Express",
    "NestJS",
    "ASP.NET",
    "GraphQL",
    "REST API",
    "Microservices",
    "gRPC",
    "React",
    "Angular",
    "Vue",
    "Next.js",
    "Redux",
    "HTML5",
    "CSS3",
    "Tailwind CSS",
    "AWS",
    "AWS Lambda",
    "Azure",
    "GCP",
    "Google Cloud",
    "Kubernetes",
    "Docker",
    "Terraform",
    "Ansible",
    "Helm",
    "OpenShift",
    "CloudFormation",
    "Serverless",
    "Jenkins",
    "GitHub Actions",
    "GitLab CI",
    "CI/CD",
    "ArgoCD",
    "Maven",
    "Gradle",
    "PostgreSQL",
    "MySQL",
    "Oracle",
    "SQL Server",
    "MongoDB",
    "DynamoDB",
    "Cassandra",
    "Redis",
    "Elasticsearch",
    "Snowflake",
    "BigQuery",
    "Redshift",
    "Kafka",
    "RabbitMQ",
    "ActiveMQ",
    "Apache Spark",
    "Spark",
    "Flink",
    "Airflow",
    "Databricks",
    "PyTorch",
    "TensorFlow",
    "Scikit-learn",
    "LangChain",
    "Pandas",
    "NumPy",
    "ETL",
    "Prometheus",
    "Grafana",
    "Datadog",
    "Splunk",
    "ELK",
    "JUnit",
    "Mockito",
    "Selenium",
    "Playwright",
    "Cypress",
)

_KEYWORD_INDEX: dict[str, int] = {kw: idx for idx, kw in enumerate(JD_KEYWORDS)}
_KEYWORD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (
        kw,
        re.compile(rf"(?<![A-Za-z0-9]){re.escape(kw)}(?![A-Za-z0-9])", re.IGNORECASE),
    )
    for kw in sorted(JD_KEYWORDS, key=len, reverse=True)
)


class ExtractedLead(BaseModel):
    """Structured lead fields extracted from a filtered job post."""

    post_id: str
    recruiter_name: str | None = None
    company: str | None = None
    email: str | None = None
    job_category: str
    post_url: str | None = None
    location: str | None = None
    post_content: str | None = None
    posted_at: str | None = None
    is_fictional: bool = False
    jd_keywords: list[str] = Field(default_factory=list)


def _clean_optional(value: str | None) -> str | None:
    if not value:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def _extract_email_from_mailto(raw: str | None) -> str | None:
    if not raw:
        return None
    match = _MAILTO_PATTERN.search(raw)
    if not match:
        return None
    candidate = unquote(match.group(1)).strip().rstrip(".,;)")
    return candidate if _EMAIL_PATTERN.fullmatch(candidate) else None


def _extract_email_from_text(raw: str | None) -> str | None:
    if not raw:
        return None
    match = _EMAIL_PATTERN.search(raw)
    return match.group(0) if match else None


def extract_email(post: RawJobPost) -> str | None:
    """Return a validated email, prioritizing mailto links/fields over text fallback."""
    mailto_field = _clean_optional(getattr(post, "mailto", None))
    if mailto_field:
        parsed_mailto = _extract_email_from_mailto(mailto_field)
        if parsed_mailto:
            return parsed_mailto
        plain_mailto = _extract_email_from_text(mailto_field)
        if plain_mailto:
            return plain_mailto

    explicit_email = _clean_optional(post.email)
    if explicit_email and explicit_email.lower().startswith("mailto:"):
        parsed_explicit_mailto = _extract_email_from_mailto(explicit_email)
        if parsed_explicit_mailto:
            return parsed_explicit_mailto

    content_mailto = _extract_email_from_mailto(post.content)
    if content_mailto:
        return content_mailto

    if explicit_email:
        parsed_explicit = _extract_email_from_text(explicit_email)
        if parsed_explicit:
            return parsed_explicit

    return _extract_email_from_text(post.content)


def _name_from_profile_slug(slug: str) -> str | None:
    cleaned = unquote(slug).strip().strip("/")
    if not cleaned:
        return None

    tokens = [part for part in re.split(r"[-_\s]+", cleaned) if part]
    while tokens and (tokens[-1].isdigit() or _TRAILING_HEX_ID_PATTERN.match(tokens[-1])):
        tokens.pop()

    name_tokens = [token for token in tokens if any(ch.isalpha() for ch in token)]
    if not name_tokens:
        return None
    return " ".join(token.capitalize() for token in name_tokens)


def extract_recruiter_name(post: RawJobPost) -> str | None:
    """Return explicit recruiter name or parse it from supplied /in/ profile metadata."""
    explicit = _clean_optional(post.recruiter_name)
    if explicit:
        return explicit

    for candidate in (getattr(post, "recruiter_profile_url", None), post.post_url):
        cleaned = _clean_optional(candidate)
        if not cleaned:
            continue
        match = _PROFILE_SLUG_PATTERN.search(cleaned)
        if match:
            parsed = _name_from_profile_slug(match.group(1))
            if parsed:
                return parsed

    if post.content:
        content_match = _CONTENT_LINKEDIN_PROFILE_PATTERN.search(post.content)
        if content_match:
            parsed = _name_from_profile_slug(content_match.group(1))
            if parsed:
                return parsed

    return None


def normalize_post_url(url: str | None) -> str | None:
    """Normalize an HTTP(S) post URL by stripping query/fragment while preserving identity."""
    cleaned = _clean_optional(url)
    if not cleaned:
        return None

    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    if scheme not in {"http", "https"} or not netloc:
        return None

    path = parsed.path.rstrip("/") or "/" if parsed.path else ""
    if path == "/":
        path = ""
    return urlunsplit((scheme, netloc, path, "", ""))


def extract_post_url(post: RawJobPost) -> str | None:
    """Return a normalized explicit post URL or first valid URL in post content."""
    explicit = normalize_post_url(post.post_url)
    if explicit:
        return explicit

    if not post.content:
        return None

    for match in _URL_PATTERN.finditer(post.content):
        candidate = match.group(0).rstrip(".,;)")
        normalized = normalize_post_url(candidate)
        if normalized:
            return normalized
    return None


def extract_jd_keywords(content: str | None, *, limit: int = 3) -> list[str]:
    """Identify up to `limit` non-overlapping technology keywords from a job description."""
    if not content or not content.strip() or limit <= 0:
        return []

    occupied_spans: list[tuple[int, int]] = []
    matches: list[tuple[str, int, int]] = []

    for keyword, pattern in _KEYWORD_PATTERNS:
        kw_spans: list[tuple[int, int]] = []
        for match in pattern.finditer(content):
            start, end = match.span()
            if any(start >= occ_start and end <= occ_end for occ_start, occ_end in occupied_spans):
                continue
            kw_spans.append((start, end))

        if kw_spans:
            occupied_spans.extend(kw_spans)
            matches.append((keyword, len(kw_spans), kw_spans[0][0]))

    matches.sort(key=lambda item: (-item[1], item[2], _KEYWORD_INDEX[item[0]]))
    return [keyword for keyword, _count, _first_pos in matches[:limit]]


def classify_job_category(content: str) -> str:
    """Classify a job post into a category based on post content."""
    text = content.lower()
    has_c2c = "c2c" in text or "corp-to-corp" in text or "corp to corp" in text

    if "hotlist" in text:
        return "Hotlist"
    if "bench sales" in text:
        return "Bench Sales"
    if "bench" in text:
        return "Bench"
    if "java" in text and has_c2c:
        return "Java Developer C2C"
    if has_c2c:
        return "C2C"
    if _W2_PATTERN.search(text):
        return "W2"
    if "full-time" in text or "full time" in text or "direct hire" in text:
        return "Full-Time"
    if _SALES_PATTERN.search(text):
        return "Sales"
    return "Other"


def extract_lead(post: RawJobPost) -> ExtractedLead:
    """Extract structured lead fields from a single RawJobPost without inventing data."""
    return ExtractedLead(
        post_id=post.post_id,
        recruiter_name=extract_recruiter_name(post),
        company=_clean_optional(post.company),
        email=extract_email(post),
        job_category=classify_job_category(post.content),
        post_url=extract_post_url(post),
        location=_clean_optional(post.location),
        post_content=_clean_optional(post.content),
        posted_at=_clean_optional(post.posted_at),
        is_fictional=post.is_fictional,
        jd_keywords=extract_jd_keywords(post.content),
    )


def extract_leads(posts: Sequence[RawJobPost]) -> list[ExtractedLead]:
    """Extract structured leads from a sequence of RawJobPost objects."""
    return [extract_lead(post) for post in posts]
