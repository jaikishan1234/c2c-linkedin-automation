from automation.collector import RawJobPost
from services.extraction import (
    JD_KEYWORDS,
    classify_job_category,
    extract_email,
    extract_jd_keywords,
    extract_lead,
    extract_post_url,
    extract_recruiter_name,
    normalize_post_url,
)


def test_extract_email_from_field_and_content() -> None:
    post_field = RawJobPost(
        post_id="e1",
        content="Send resume",
        email="recruiter@example.com",
        is_fictional=True,
    )
    assert extract_email(post_field) == "recruiter@example.com"

    post_content = RawJobPost(
        post_id="e2",
        content="Email resumes to talent@fictional-corp.example ASAP.",
        email=None,
        is_fictional=True,
    )
    assert extract_email(post_content) == "talent@fictional-corp.example"


def test_extract_email_prioritizes_mailto_with_validated_fallback() -> None:
    post_mailto_field = RawJobPost(
        post_id="e3",
        content="Fallback text email: fallback@example.com",
        email="explicit@example.com",
        mailto="mailto:priority@example.com?subject=Java%20C2C",
        is_fictional=True,
    )
    assert extract_email(post_mailto_field) == "priority@example.com"

    post_mailto_content = RawJobPost(
        post_id="e4",
        content="Reach out via info@example.com or mailto:direct@example.com?subject=Role",
        email=None,
        is_fictional=True,
    )
    assert extract_email(post_mailto_content) == "direct@example.com"

    post_malformed_mailto = RawJobPost(
        post_id="e5",
        content="Send resume to valid.fallback@example.com",
        mailto="mailto:not-an-email",
        email="bad-email",
        is_fictional=True,
    )
    assert extract_email(post_malformed_mailto) == "valid.fallback@example.com"


def test_extract_recruiter_name_from_structured_metadata_and_in_slug() -> None:
    explicit_post = RawJobPost(
        post_id="n1",
        content="Java C2C",
        recruiter_name="Elena Vance",
        recruiter_profile_url="https://www.linkedin.com/in/other-person-123456/",
        is_fictional=True,
    )
    assert extract_recruiter_name(explicit_post) == "Elena Vance"

    slug_post = RawJobPost(
        post_id="n2",
        content="Java C2C",
        recruiter_name=None,
        recruiter_profile_url="https://www.linkedin.com/in/marcus-cole-482910a3/?trk=feed",
        is_fictional=True,
    )
    assert extract_recruiter_name(slug_post) == "Marcus Cole"

    content_slug_post = RawJobPost(
        post_id="n3",
        content="Connect with https://linkedin.com/in/priya_nair_99 for C2C roles.",
        is_fictional=True,
    )
    assert extract_recruiter_name(content_slug_post) == "Priya Nair"

    malformed_slug_post = RawJobPost(
        post_id="n4",
        content="Java C2C",
        recruiter_profile_url="https://www.linkedin.com/in/123456/",
        is_fictional=True,
    )
    assert extract_recruiter_name(malformed_slug_post) is None


def test_normalize_and_extract_post_url_preserves_identity() -> None:
    assert (
        normalize_post_url(
            "HTTPS://www.Example.com/posts/fict-001/?utm_source=share&utm_medium=web#top"
        )
        == "https://www.example.com/posts/fict-001"
    )
    assert normalize_post_url("not-a-url") is None
    assert normalize_post_url("javascript:alert(1)") is None

    post_with_query = RawJobPost(
        post_id="u1",
        content="Java C2C",
        post_url="https://www.linkedin.com/posts/elena_java-c2c-activity-712345/?utm_source=share",
        is_fictional=True,
    )
    assert (
        extract_post_url(post_with_query)
        == "https://www.linkedin.com/posts/elena_java-c2c-activity-712345"
    )

    post_fallback_content = RawJobPost(
        post_id="u2",
        content="See full JD at https://example.com/posts/fict-999?ref=feed.",
        post_url="invalid-url",
        is_fictional=True,
    )
    assert extract_post_url(post_fallback_content) == "https://example.com/posts/fict-999"


def test_extract_jd_keywords_top_three_and_overlap_handling() -> None:
    assert len(JD_KEYWORDS) >= 60

    jd_text = (
        "Looking for a Senior Java Developer with Java 17, Spring Boot, "
        "PostgreSQL, and AWS experience. Must know Spring Boot and Java."
    )
    assert extract_jd_keywords(jd_text) == ["Java", "Spring Boot", "PostgreSQL"]

    overlap_text = "Building services with JavaScript, Google Cloud, and PostgreSQL."
    keywords = extract_jd_keywords(overlap_text)
    assert keywords == ["JavaScript", "Google Cloud", "PostgreSQL"]
    assert "Java" not in keywords
    assert "Go" not in keywords
    assert "SQL" not in keywords

    assert extract_jd_keywords(None) == []
    assert extract_jd_keywords("   ") == []
    assert extract_jd_keywords("Looking for a great communicator.") == []


def test_extract_lead_does_not_invent_missing_details() -> None:
    post = RawJobPost(
        post_id="missing-1",
        content="Need Java Developer C2C for remote US project. DM me.",
        recruiter_name=None,
        company=None,
        email=None,
        post_url=None,
        is_fictional=True,
    )
    lead = extract_lead(post)
    assert lead.recruiter_name is None
    assert lead.company is None
    assert lead.email is None
    assert lead.post_url is None
    assert lead.job_category == "Java Developer C2C"
    assert lead.jd_keywords == ["Java"]


def test_classify_job_categories() -> None:
    assert classify_job_category("Senior Java Developer C2C contract") == "Java Developer C2C"
    assert classify_job_category("Updated Weekly Hotlist for C2C") == "Hotlist"
    assert classify_job_category("Hiring Bench Sales Recruiter") == "Bench Sales"
    assert classify_job_category("Bench consultants available") == "Bench"
    assert classify_job_category("W2 Contract Only - Java") == "W2"
    assert classify_job_category("Full-Time Senior Java Engineer") == "Full-Time"
    assert classify_job_category("Enterprise Account Executive (Sales)") == "Sales"
