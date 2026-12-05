from datetime import datetime, timezone

from services.pipeline import run_lead_pipeline


def test_run_lead_pipeline_with_sample_data() -> None:
    ref = datetime(2026, 12, 5, 1, 0, tzinfo=timezone.utc)
    leads = run_lead_pipeline(
        include_keywords=["Java", "C2C"],
        exclude_keywords=["No C2C"],
        max_age_hours=24,
        us_only=True,
        reference_time=ref,
    )

    lead_ids = {lead.post_id for lead in leads}
    assert "fict-001" in lead_ids
    assert "fict-002" in lead_ids
    assert "fict-006" not in lead_ids  # W2 only ("No C2C")
    assert "fict-009" not in lead_ids  # Older than 24 hours
    assert "fict-010" not in lead_ids  # Non-US (London, UK)
    assert "fict-011" not in lead_ids  # Invalid date

    # fict-002 has email=None in JSON but an email embedded in content
    fict_002 = next(lead for lead in leads if lead.post_id == "fict-002")
    assert fict_002.email == "marcus.cole@apexbench-fictional.example"

    # fict-012 has no email anywhere -> must remain None
    fict_012 = next(lead for lead in leads if lead.post_id == "fict-012")
    assert fict_012.email is None
    assert fict_012.recruiter_name is None
    assert fict_012.company is None
