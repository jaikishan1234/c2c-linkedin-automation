from tests.conftest import ASGITestClient


def test_health_endpoint(api_client: ASGITestClient) -> None:
    resp = api_client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_import_list_and_retrieve_leads(api_client: ASGITestClient) -> None:
    payload = {
        "leads": [
            {
                "post_url": "https://example.com/posts/api-1",
                "recruiter_name": "Marcus Cole",
                "recruiter_email": "marcus@example.com",
                "company": "Apex Bench",
                "job_category": "Java Developer C2C",
                "location": "Austin, TX",
                "post_content": "Java C2C requirement",
                "posted_at": "2026-12-04T18:30:00Z",
            },
            {
                "post_url": None,
                "recruiter_name": "Unknown",
                "job_category": "Hotlist",
                "location": "Chicago, IL",
            },
        ]
    }
    import_resp = api_client.post("/api/leads/import", json_body=payload)
    assert import_resp.status_code == 201
    import_data = import_resp.json()
    assert import_data["inserted_count"] == 2
    assert import_data["duplicate_count"] == 0

    list_resp = api_client.get("/api/leads", params={"job_category": "Java"})
    assert list_resp.status_code == 200
    list_data = list_resp.json()
    assert list_data["total"] == 1
    lead_id = list_data["items"][0]["id"]

    detail_resp = api_client.get(f"/api/leads/{lead_id}")
    assert detail_resp.status_code == 200
    assert detail_resp.json()["recruiter_email"] == "marcus@example.com"


def test_get_missing_lead_returns_404(api_client: ASGITestClient) -> None:
    resp = api_client.get("/api/leads/99999")
    assert resp.status_code == 404


def test_invalid_import_requests_return_422(api_client: ASGITestClient) -> None:
    empty_resp = api_client.post("/api/leads/import", json_body={"leads": []})
    assert empty_resp.status_code == 422

    bad_email_resp = api_client.post(
        "/api/leads/import",
        json_body={
            "leads": [
                {
                    "recruiter_email": "not-an-email",
                    "job_category": "C2C",
                }
            ]
        },
    )
    assert bad_email_resp.status_code == 422


def test_pipeline_run_persists_leads_and_skips_duplicates(api_client: ASGITestClient) -> None:
    run_payload = {
        "include_keywords": ["Java", "C2C"],
        "exclude_keywords": ["No C2C"],
        "max_age_hours": 24,
        "us_only": True,
        "reference_time": "2026-12-05T01:00:00Z",
    }

    first_run = api_client.post("/api/pipeline/run", json_body=run_payload)
    assert first_run.status_code == 200
    first_data = first_run.json()
    assert first_data["extracted_count"] > 0
    assert first_data["inserted_count"] == first_data["extracted_count"]
    assert first_data["duplicate_count"] == 0

    second_run = api_client.post("/api/pipeline/run", json_body=run_payload)
    assert second_run.status_code == 200
    second_data = second_run.json()
    assert second_data["inserted_count"] == 0
    assert second_data["duplicate_count"] == second_data["extracted_count"]

    stored = api_client.get("/api/leads")
    assert stored.status_code == 200
    assert stored.json()["total"] == first_data["inserted_count"]
