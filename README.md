# C2C LinkedIn Automation

A modular Python application for collecting, filtering, extracting, storing, and reviewing C2C (Corp-to-Corp) job leads with user-approved email outreach.

> **Important Notice:** The current data pipeline uses fictional sample data ([`data/sample_posts.json`](data/sample_posts.json)) and does **not** perform live LinkedIn scraping or automated LinkedIn login.

## Features

- **Sample Data Pipeline:** Loads and validates structured JSON job posts (`automation/collector.py`).
- **Configurable Filtering:** Filters posts by include/exclude keywords, posting recency (default: last 24 hours), US location, and duplicate detection (`services/filtering.py`).
- **Lead Extraction:** Extracts recruiter name, company, email address, job category (Java Developer C2C, Bench, Bench Sales, Sales, W2, Full-Time, Hotlist), and post URL without inventing missing fields (`services/extraction.py`).
- **SQLite Persistence:** Stores leads in a local SQLite database with duplicate prevention on `post_url` and `post_id` (`database/`).
- **FastAPI Backend:** Exposes REST endpoints for health checks, querying/importing leads, running the pipeline, and email preview/dispatch (`main.py`, `routes/`).
- **Streamlit Dashboard:** Provides KPI overview metrics, category breakdown, search & filters, lead detail inspection, pipeline execution, and email preview/sending (`app.py`, `frontend/`).
- **Safe Email Outreach:** Mock email mode is enabled by default, requires explicit user confirmation before sending, and blocks real SMTP dispatch to `.example` / placeholder addresses (`services/email_service.py`).
- **Threaded Follow-Ups & Reply Sync:** Detects successfully sent outreach with no reply and no prior follow-up, waits the configurable interval (`FOLLOWUP_DELAY_DAYS`, default 7), renders a threaded `Re:` preview carrying `In-Reply-To`/`References` from the stored `Message-ID`, reserves each follow-up atomically before SMTP dispatch so concurrent requests cannot double-send, dispatches only after explicit approval, and syncs recruiter replies read-only from Gmail IMAP 993 (`services/followup_service.py`, `services/imap_reply_detector.py`).
- **Analytics, Batch Processing & Delivery Safeguards:** Aggregates lead and outreach funnel metrics per candidate and overall, exports a standalone dark-themed `analytics_report.html` plus spec-aligned `recruiters.csv`/`email_sent_history.csv`, and runs multi-candidate batches in safe dry-run or simulated mode with per-candidate summaries, resume-configuration validation, configurable per-candidate caps, throttling, and an atomically enforced daily real-delivery limit (`services/analytics.py`, `services/batch_runner.py`, `services/delivery_limits.py`).
- **AI Resume Customization:** Tailors the selected candidate's own resume to a job description through a configurable Gemini -> OpenRouter -> Groq chain, validates the structured JSON against anti-fabrication rules, rewrites DOCX text run-by-run to keep fonts and styles, and writes the result to the protected `scratch/` directory (`services/resume_customizer.py`, `services/llm_client.py`).

## Technology Stack

- **Python 3.13**
- **FastAPI** & **Uvicorn** (Backend API)
- **Streamlit** & **Pandas** (Interactive Dashboard)
- **SQLAlchemy** & **SQLite** (Persistence)
- **Pydantic** & **email-validator** (Validation & Schemas)
- **python-dotenv** & **Requests** (Configuration & HTTP client)
- **python-docx** & **pdf2docx** (DOCX parsing/writing and PDF-to-DOCX conversion)
- **docx2pdf** + **pywin32** (optional DOCX-to-PDF via Microsoft Word COM on Windows)
- **pypdf** (PDF resume sanity checks)
- **pytest** (Automated Testing)

## Architecture Overview

```text
[ data/sample_posts.json ]
           │
           ▼
[ automation/collector.py ] ──► [ services/filtering.py ] ──► [ services/extraction.py ]
                                                                          │
                                                                          ▼
[ Streamlit UI (app.py) ] ◄──── HTTP/JSON ────► [ FastAPI (main.py / routes/) ]
                                                          │
                                                          ▼
                                               [ SQLite (database/) ]
```

- **Backend & Services** are decoupled from Streamlit so the pipeline and database layer can be tested and invoked independently.
- **Email Templates** (`services/email_templates.py`) are separated from **Email Dispatch** (`services/email_service.py`) so official templates can be swapped in easily.

## Project Directory Structure

```text
c2c-linkedin-automation/
├── .env.example
├── .gitignore
├── README.md
├── app.py                     # Streamlit dashboard entrypoint
├── main.py                    # FastAPI application entrypoint
├── requirements.txt
├── automation/
│   ├── __init__.py
│   └── collector.py           # PostCollector interface & JSON sample loader
├── data/
│   ├── .gitkeep
│   └── sample_posts.json      # Fictional sample job posts
├── database/
│   ├── __init__.py
│   ├── connection.py          # SQLite engine, session & startup init_db()
│   ├── models.py              # SQLAlchemy Lead model
│   └── service.py             # Reusable CRUD, search & duplicate stats
├── frontend/
│   ├── __init__.py
│   ├── api_client.py          # HTTP client for FastAPI backend
│   └── components.py          # Streamlit overview, table, filters & outreach UI
├── routes/
│   ├── __init__.py
│   ├── leads.py               # /api/leads endpoints
│   ├── analytics.py           # /api/analytics endpoints (metrics, HTML report, CSV)
│   ├── outreach.py            # /api/outreach endpoints
│   ├── resumes.py             # /api/resumes endpoints
│   ├── pipeline.py            # /api/pipeline endpoints
│   └── schemas.py             # Pydantic request/response schemas
├── services/
│   ├── __init__.py
│   ├── email_service.py       # Mock-default sender & SMTP safeguards
│   ├── email_templates.py     # Configurable subject/body templates
│   ├── llm_client.py          # Gemini/OpenRouter/Groq structured-JSON fallback chain
│   ├── lock_util.py           # File lock & Word COM serialization
│   ├── resume_customizer.py   # DOCX/PDF resume tailoring pipeline
│   ├── customizers/           # Per-candidate resume customizer hooks
│   ├── analytics.py           # Funnel metrics, dark HTML report & CSV exports
│   ├── batch_runner.py        # Multi-candidate dry-run/simulated batch workflow
│   ├── delivery_limits.py     # Atomic daily real-delivery limit & throttling config
│   ├── followup_service.py    # Follow-up eligibility, preview & approved dispatch
│   ├── imap_reply_detector.py # Read-only Gmail IMAP reply synchronization
│   ├── extraction.py          # Lead field extraction & classification
│   ├── filtering.py           # Date, US location, keyword & dedup filters
│   └── pipeline.py            # Composable pipeline orchestration
└── tests/
    ├── __init__.py
    ├── conftest.py            # Isolated temp SQLite & ASGI test client
    ├── test_api.py
    ├── test_collector.py
    ├── test_database.py
    ├── test_email.py
    ├── test_extraction.py
    ├── test_filtering.py
    ├── test_health.py
    ├── test_analytics.py
    ├── test_batch.py
    └── test_integration.py
```

## Installation and Setup (Windows PowerShell)

1. **Create and activate a virtual environment** (if not already present):
   ```powershell
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   ```

2. **Install dependencies:**
   ```powershell
   .\venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

3. **Configure environment variables:**
   Copy `.env.example` to `.env` and adjust values as needed (never commit `.env`):
   ```powershell
   Copy-Item .env.example .env
   ```

## Running the Application

Start the FastAPI backend and Streamlit dashboard in two separate PowerShell terminals:

- **Terminal 1 — FastAPI Backend:**
  ```powershell
  .\venv\Scripts\uvicorn.exe main:app --host 127.0.0.1 --port 8000 --reload
  ```
  API docs are available at `http://127.0.0.1:8000/docs`.

- **Terminal 2 — Streamlit Dashboard:**
  ```powershell
  .\venv\Scripts\streamlit.exe run app.py
  ```

## API Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/health` | Health check (`{"status": "ok"}`). |
| `GET` | `/api/leads` | List/search leads (`job_category`, `location`, `search`, `limit`, `offset`). |
| `GET` | `/api/leads/{lead_id}` | Retrieve a single lead by ID (`404` if missing). |
| `POST` | `/api/leads/import` | Import a batch of leads with duplicate detection (`201`). |
| `POST` | `/api/pipeline/run` | Execute the sample-data pipeline and persist extracted leads. |
| `POST` | `/api/outreach/preview` | Render email subject/body preview for a lead or custom fields. |
| `POST` | `/api/outreach/send` | Simulate (mock) or send a single user-confirmed email (`confirmed=true`). |
| `POST` | `/api/resumes/customize` | Tailor a candidate resume to a lead/job description and return the reviewable rewrite plus output paths. |
| `GET` | `/api/outreach/followups/eligible` | List sent outreach records that are due for one follow-up. |
| `POST` | `/api/outreach/followups/preview` | Render the threaded follow-up preview (original subject + Message-ID headers). |
| `POST` | `/api/outreach/followups/send` | Send one explicitly approved follow-up (`confirmed=true`). |
| `POST` | `/api/outreach/sync-replies` | Read-only Gmail IMAP reply synchronization with a bounded lookback window. |
| `GET` | `/api/analytics` | Lead/outreach funnel metrics (optional `candidate_id`) with real and simulated deliveries separated. |
| `GET` | `/api/analytics/report.html` | Standalone dark-themed analytics report (`analytics_report.html`), autoescaped and downloadable. |
| `GET` | `/api/analytics/export/leads.csv` | Export collected leads as `recruiters.csv` (formula-injection guarded). |
| `GET` | `/api/analytics/export/outreach.csv` | Export outreach history as `email_sent_history.csv` (formula-injection guarded). |
| `POST` | `/api/pipeline/batch` | Multi-candidate batch run (dry run by default; batch never dispatches real email). |

## AI Resume Customization (Phase 8)

`POST /api/resumes/customize` reads the selected candidate's existing resume from `clients/`, extracts the professional summary, project/experience paragraphs and skills, asks the configured LLM chain for structured JSON, validates it, and saves a new DOCX (and optionally a PDF) in `scratch/`. Original resumes are never modified, and the Streamlit dashboard shows the original-versus-tailored diff for review before attaching the PDF to an email.

- **No fabrication:** prompts and validators reject invented employers, employment years, technologies, and skills. Job-description keywords may only be emphasized when they already appear in the resume, and the number of experience paragraphs must match the original.
- **Provider fallback:** providers are tried in `LLM_PROVIDER_ORDER` (default `gemini,openrouter,groq`). A provider is skipped unless both its API key and its model name are set, so no model ID from the company documentation is assumed to still exist.
- **Configuration:** `GEMINI_API_KEY`/`GEMINI_MODEL`, `OPENROUTER_API_KEY`/`OPENROUTER_MODEL`, `GROQ_API_KEY`/`GROQ_MODEL` (optional `*_API_BASE_URL`, `LLM_TIMEOUT_SECONDS`, `LLM_TEMPERATURE`), plus `RESUME_OUTPUT_DIR` (default `./scratch`).
- **Conversions:** PDF resumes need `pdf2docx`; DOCX-to-PDF needs Windows with licensed Microsoft Word, `docx2pdf`, and `pywin32`. Word COM calls are serialized through `services/lock_util.py`, and Word is released through COM instead of `taskkill`.
- **Customizer hooks:** a candidate can set `customizer_key` to register a per-template hook in `services/customizers/__init__.py`; hooks run only after the anti-fabrication validation passes.

## Threaded Follow-Ups & IMAP Reply Detection (Phase 9)

`GET /api/outreach/followups/eligible`, `POST /api/outreach/followups/preview`, `POST /api/outreach/followups/send`, and `POST /api/outreach/sync-replies` back the dashboard's Follow-Up Center.

- **Eligibility:** only `email_sent_status == "sent"` records with a recorded `Message-ID`, `replied == 0`, `followup_count == 0`, and at least `FOLLOWUP_DELAY_DAYS` elapsed. Mock, failed, sending, and uncertain records are never followed up.
- **Threading:** the subject becomes `Re: <original subject>` (never double-prefixed) and the message carries `In-Reply-To`/`References` set to the original `Message-ID`.
- **Reservation state machine:** a per-record `followup_status` (`None -> sending -> sent | failed | uncertain | mock_sent`) is claimed with a conditional UPDATE *before* SMTP, so only one concurrent request can dispatch. `sent` increments `followup_count` and sets `last_followup_at`; `mock_sent` records the simulation without touching real counters and leaves the record eligible for a real follow-up; `failed` (definite pre-send failure) is retriable; `uncertain` blocks retries because the message may already have been delivered. A `sending` reservation older than `FOLLOWUP_RESERVATION_TIMEOUT_MINUTES` (default 15) is transitioned to `uncertain`, never retried: the process may have crashed after SMTP accepted the message, so an operator must reconcile the delivery status first.
- **Reply sync:** opens `IMAP_HOST:IMAP_PORT` (default `imap.gmail.com:993`) with SSL, selects `IMAP_MAILBOX` read-only, searches `SINCE` within `REPLY_LOOKBACK_DAYS` (bounded 1–365, default 30), fetches headers in batches with `BODY.PEEK` (never marking mail as read), and always logs out. Matching prioritises exact `In-Reply-To`/`References` hits on the stored `Message-ID`; a normalized sender plus normalized `Re:` subject is only a fallback, requires a message date at or after the original dispatch, and is skipped (reported as ambiguous) when it would match more than one outreach record. Sender alone never matches. Updates are idempotent (`replied = 1` only when it was 0).
- **Configuration:** `GMAIL_EMAIL` and `GMAIL_APP_PASSWORD` (already required for SMTP) plus `FOLLOWUP_DELAY_DAYS`, `FOLLOWUP_RESERVATION_TIMEOUT_MINUTES`, `IMAP_HOST`, `IMAP_PORT`, `IMAP_MAILBOX`, `REPLY_LOOKBACK_DAYS`, `IMAP_TIMEOUT_SECONDS`.
- **Spec alignment:** the PDF describes eligibility as sent *exactly* X days ago; this implementation treats it as *at least* X days elapsed so a missed scheduler window does not silently drop a follow-up. The PDF's AI-generated value proposition is deliberately deferred — the body uses a deterministic, fact-only sentence built from the stored candidate profile (no paid LLM call, no fabrication).
- **Safety:** mock email mode stays the default, follow-up content is generated deterministically from stored profile data, and no bulk or unsolicited outreach is performed.

## Analytics & Batch Processing (Phase 10)

`GET /api/analytics`, `GET /api/analytics/report.html`, the two CSV export routes, and `POST /api/pipeline/batch` back the dashboard's analytics and batch sections.

- **Metrics:** collected leads, leads with an email, unique recruiters, successful real sends, failed sends, uncertain deliveries, follow-ups, replies, and a denominator-safe real reply rate. Every division is guarded, so empty databases report `0%` rather than failing.
- **Real vs simulated:** successful/failed/uncertain deliveries, follow-ups, and reply rates count real (SMTP) records only. Simulated (`mock_sent`) sends are reported separately with their own rate, and the HTML report states this explicitly.
- **HTML report:** `GET /api/analytics/report.html` renders a standalone premium dark-themed page from Jinja2 with `autoescape=True`; recruiter and candidate strings are escaped before they reach the markup.
- **CSV exports:** headers follow the company specification — `recruiters.csv` (`recruiter_name, recruiter_email, role, post_url, job_description, email_sent_status, timestamp`) and `email_sent_history.csv` (`recruiter_name, recruiter_email, role, post_url, candidate, email_sent_status, timestamp, subject, message_id, followup_count, last_followup_at`). Cells beginning with `=`, `+`, `-`, `@`, tab, or carriage return are prefixed with `'` to block spreadsheet formula injection.
- **Batch mode:** select any number of active candidates. Each candidate uses its own `search_roles` and `exclusion_keywords`, and its configured resume paths are validated before any work (a missing resume is reported for that candidate only). Failures are isolated per candidate and returned in the per-candidate summary.
- **Safety:** `dry_run` is the default and only collects/filters/persists leads and prepares drafts. With mock email mode (the default), `dry_run=false` plus `confirmed=true` records simulated (`mock_sent`) deliveries with a throttle delay between them. A batch never dispatches real SMTP email — in real mode it reports `blocked_real_mode` and leaves each delivery to the individually reviewed `/api/outreach/send` flow. Batch simulated sends never consume the real daily budget.
- **Daily limits:** `DAILY_DELIVERY_LIMIT` (default 50) caps real deliveries per UTC day. The slot is claimed with a single conditional `UPDATE` before SMTP, so concurrent requests cannot both take the last slot; the API returns `429` when the budget is exhausted. Definite pre-send failures release their slot, while uncertain deliveries keep it.
- **Throttling:** `BATCH_THROTTLE_SECONDS` (default 3) delays between consecutive simulated batch deliveries, and `BATCH_PER_CANDIDATE_LIMIT` (default 10) caps the per-candidate queue.

## Implementation Status (as verified in this repository)

| Area | Status | Notes |
| :--- | :--- | :--- |
| Sample pipeline, filtering, extraction, SQLite persistence | Implemented and mock-tested | `data/sample_posts.json` fixtures only. |
| FastAPI backend, Streamlit dashboard | Implemented; HTTP routes tested, UI not browser-automated | Streamlit widgets compile and import; interactions were not clicked through. |
| Email preview/send (mock mode) | Implemented and mock-tested | Mock mode is the default; `.example` addresses are blocked outside it. |
| Real SMTP delivery | Implemented, **not live-tested** | Requires `GMAIL_EMAIL`/`GMAIL_APP_PASSWORD` and `SMTP_ENABLED=true`; blocked in tests. |
| AI resume customization | Implemented, mock-tested | LLM providers and Word/PDF conversions are mocked; no paid calls in tests. |
| PDF/DOCX conversions | Partially available | `pdf2docx`/`docx2pdf` are optional; DOCX-to-PDF needs Windows + Microsoft Word. |
| Follow-ups and IMAP reply sync | Implemented, mock-tested | IMAP/SMTP servers are never contacted by the test suite. |
| Analytics, HTML report, CSV exports | Implemented and mock-tested | Verified against temporary SQLite databases. |
| Batch processing | Implemented, dry-run/simulated tested | Real batch dispatch is intentionally blocked. |
| Live LinkedIn collection | **Blocked** | Needs an approved provider/API and credentials from the company. |

## Running Tests

Run the full test suite (all tests use isolated temporary SQLite databases and mock email sending):

```powershell
.\venv\Scripts\python.exe -m pytest -v
```

Run a specific test file (e.g., end-to-end integration tests):

```powershell
.\venv\Scripts\python.exe -m pytest tests\test_integration.py -v
```

## How Mock Email Sending Works

- `EMAIL_MOCK_MODE=true` and `SMTP_ENABLED=false` are enabled by default in `EmailSettings`.
- In mock mode, `send_email()` validates the recipient address and explicit `confirmed=True` flag, logs the simulated email metadata (without credentials), and returns `status: "mock_sent"` without contacting any external SMTP server.
- Even if real SMTP is explicitly enabled via environment variables, `services/email_service.py` blocks sending to `.example`, `example.com`, `.invalid`, and `.test` domains.

## LinkedIn Integration Status

`automation/linkedin_collector.py` provides `LinkedInPostCollector` (implementing `PostCollector`) and `LinkedInProviderAdapter` as an authorization-ready adapter. **No live LinkedIn scraping, browser login automation, or unapproved API endpoints are implemented.**

To enable live LinkedIn collection later without changing filtering, extraction, database, or dashboard code, the internship company will need to provide:

1. **Approved Provider / Integration Method:** Name of the authorized LinkedIn API or approved data provider (`LINKEDIN_PROVIDER`).
2. **Base Endpoint & Documentation:** Approved API base URL (`LINKEDIN_API_BASE_URL`), endpoint paths, and response schema.
3. **Credentials & Scopes:** Either an OAuth access token (`LINKEDIN_ACCESS_TOKEN`) or client credentials (`LINKEDIN_CLIENT_ID` and `LINKEDIN_CLIENT_SECRET`) with approved read permissions.
4. **Provider Adapter Implementation:** A concrete `LinkedInProviderAdapter` matching the company's approved API contract.

## Current Limitations

- **Fictional Sample Data Only:** Data collection currently reads from [`data/sample_posts.json`](data/sample_posts.json); no live LinkedIn login or scraping is implemented.
- **Rule-Based Extraction & Filtering:** Category classification and US location matching use keyword and regex rules, which may classify ambiguous text conservatively as `"Other"` or non-US.
- **Single-Email Outreach Only:** Bulk email sending is intentionally not implemented; each email requires individual review and confirmation.
- **No Persistent Outreach Audit Table Yet:** Simulated email sends are logged via Python `logging` and returned in the API response rather than stored in a separate database table.
- **AI Customization Requires Configuration:** no LLM provider is called until an API key and model are configured, and paid requests are never made by the test suite (all LLM responses and conversions are mocked).
- **Style Preservation Limits:** rewritten paragraphs keep their paragraph style and the first run's font/color, but a paragraph mixing several fonts collapses to its first run's formatting.
- **Optional Document Converters:** `pdf2docx` and `docx2pdf` are declared in `requirements.txt`; PDF compilation still requires Windows, Microsoft Word, and `pywin32`.
- **Follow-Ups Are Manual:** one approved real follow-up per outreach record; there is no automated or bulk follow-up sending. Simulated sends are recorded separately (`followup_status = mock_sent`) and never consume real eligibility. An uncertain SMTP outcome blocks automatic retries (state `uncertain`), as does a follow-up reservation that expired without a recorded result, and both need delivery status reconciled manually before the record can be followed up again.
- **Reply Matching Is Conservative:** threaded replies and `Re:`-subject replies from the same recruiter address are detected; replies sent from a different address without threading headers are not attributed to the outreach.
- **LLM Value Proposition Not Wired:** the company spec suggests an AI-written follow-up value proposition; this implementation uses a deterministic, fact-only sentence from the stored candidate profile to avoid paid calls and fabrication.
- **Batch Mode Is Test/Simulated Only:** the company PDF describes an automated batch that dispatches outreach for every candidate. This implementation deliberately keeps real delivery out of batch runs (each real email needs individual review), so a real-mode batch reports `blocked_real_mode` and prepares drafts instead.
- **Lead Counts Are Global:** leads are stored once regardless of candidate, so per-candidate analytics cover outreach activity while lead totals stay repository-wide.
- **Reply Rates Depend on IMAP Sync:** replies only become visible after `POST /api/outreach/sync-replies` runs against a configured mailbox; without IMAP credentials the reply counters stay at zero.
- **Delivery Limits Are Process-Scoped Through SQLite:** the daily counter lives in the local database, so it protects concurrent requests on one installation, not several machines sharing separate databases.
- **Daily Limit Covers Initial Outreach:** `DAILY_DELIVERY_LIMIT` is enforced on the real initial-outreach flow (`POST /api/outreach/send`). Threaded follow-ups remain individually approved through the Phase 9 endpoint and are not yet counted against the daily budget.
- **Analytics Are Local and Read-Only:** metrics are computed on demand from the local SQLite tables; there is no scheduled snapshot history, and the HTML/CSV files are generated in memory for download rather than written to disk.
