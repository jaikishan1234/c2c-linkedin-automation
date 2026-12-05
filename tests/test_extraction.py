from automation.collector import RawJobPost
from services.extraction import classify_job_category, extract_email, extract_lead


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


def test_classify_job_categories() -> None:
    assert classify_job_category("Senior Java Developer C2C contract") == "Java Developer C2C"
    assert classify_job_category("Updated Weekly Hotlist for C2C") == "Hotlist"
    assert classify_job_category("Hiring Bench Sales Recruiter") == "Bench Sales"
    assert classify_job_category("Bench consultants available") == "Bench"
    assert classify_job_category("W2 Contract Only - Java") == "W2"
    assert classify_job_category("Full-Time Senior Java Engineer") == "Full-Time"
    assert classify_job_category("Enterprise Account Executive (Sales)") == "Sales"
