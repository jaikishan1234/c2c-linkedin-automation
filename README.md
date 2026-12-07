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
- **Threaded Follow-Ups & Reply Sync:** Detects successfully sent outreach with no reply and no prior follow-up, waits the configurable interval (`FOLLOWUP_DELAY_DAYS`, default 7), renders a threaded `Re:` preview carrying `In-Reply-To`/`References` from the stored `Message-ID`, optionally asks the configured LLM chain (OpenRouter first) for a 1–2 sentence value proposition with a deterministic fact-only fallback, auto-selects a validated candidate PDF resume for the operator to review, reserves each follow-up atomically before SMTP dispatch so concurrent requests cannot double-send, dispatches only after explicit approval, and syncs recruiter replies read-only from Gmail IMAP 993 starting at the oldest unreplied send (`services/followup_service.py`, `services/imap_reply_detector.py`).
- **Analytics, Batch Processing & Delivery Safeguards:** Aggregates lead and outreach funnel metrics per candidate and overall, exports a standalone dark-themed `analytics_report.html` plus spec-aligned `recruiters.csv`/`email_sent_history.csv`, and runs multi-candidate batches in safe dry-run or simulated mode with per-candidate summaries, resume-configuration validation, configurable per-candidate caps, throttling, optional AI resume customization, a shared 3-second real-send throttle, and an atomically enforced daily real-delivery limit that also covers real follow-ups (`services/analytics.py`, `services/batch_runner.py`, `services/delivery_limits.py`).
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
- **beautifulsoup4** & **rich** (declared for specification alignment; see *Declared Dependencies and Current Usage* below — neither is imported at runtime today)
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
│   ├── collector.py           # PostCollector interface & JSON sample loader
│   ├── browser_collector.py   # Playwright collector for explicitly permitted URLs (blocks LinkedIn)
│   ├── browser_session.py     # Secure Playwright storage-state save/load/validate helpers
│   ├── html_post_parser.py    # BeautifulSoup HTML -> RawJobPost parser
│   └── linkedin_collector.py  # Credential-gated LinkedIn API/provider adapter stub (no scraping)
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
│   ├── candidates.py          # /api/candidates endpoints
│   ├── analytics.py           # /api/analytics endpoints (metrics, HTML report, CSV)
│   ├── outreach.py            # /api/outreach endpoints
│   ├── resumes.py             # /api/resumes endpoints
│   ├── pipeline.py            # /api/pipeline endpoints (run + safe batch)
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
    ├── test_followups.py
    ├── test_outreach_history.py
    ├── test_candidates.py
    ├── test_resume_customizer.py
    ├── test_browser_collector.py
    ├── test_browser_session.py
    ├── test_html_post_parser.py
    ├── test_browser_collection_integration.py
    ├── test_role_propagation.py
    ├── test_linkedin_collector.py
    ├── test_pipeline.py
    ├── test_analytics.py
    ├── test_batch.py
    ├── fixtures/local_auth/     # Fictional localhost login/feed/jobs pages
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
   `requirements.txt` declares `beautifulsoup4` and `rich` for specification alignment, and `pywin32` on Windows only. None of them changes the runtime behaviour described below (see *Declared Dependencies and Current Usage*).

3. **Install the Playwright Chromium browser** used by the permitted-source browser collector:
   ```powershell
   .\venv\Scripts\playwright.exe install chromium
   ```
   This downloads a Chromium build into the user profile. It is required before running
   `source="browser"`; the sample-data pipeline and every test work without it.

4. **Microsoft Word prerequisite (optional, DOCX-to-PDF only):** compiling a customized
   resume to PDF uses `docx2pdf`, which drives the *installed, licensed* Microsoft Word
   desktop application through COM automation. It therefore requires Windows with Word
   installed. Without Word, DOCX customization still works and the app reports the
   conversion failure instead of crashing; PDF-to-DOCX input conversion only needs
   `pdf2docx` and works cross-platform.

5. **Configure environment variables:**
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
- **Reply sync window:** the `SINCE` search starts at the **oldest still-unreplied successful send**, so a reply to an older campaign is not skipped. `REPLY_LOOKBACK_DAYS` (bounded 1–365, default 30) is used only when nothing is pending, and a 365-day hard safeguard clamps an ancient record (the sync result reports `window_source`, `window_clamped`, and an explanatory error).
- **Reply sync:** opens `IMAP_HOST:IMAP_PORT` (default `imap.gmail.com:993`) with SSL, selects `IMAP_MAILBOX` read-only, fetches headers in batches with `BODY.PEEK` (never marking mail as read), and always logs out. Matching prioritises exact `In-Reply-To`/`References` hits on the stored `Message-ID`; a normalized sender plus normalized `Re:` subject is only a fallback, requires a message date at or after the original dispatch, and is skipped (reported as ambiguous) when it would match more than one outreach record. Sender alone never matches. Updates are idempotent (`replied = 1` only when it was 0).
- **AI value proposition (optional):** with `FOLLOWUP_AI_VALUE_PROP=true` (default) the preview asks the configured LLM chain for one or two sentences, preferring OpenRouter when `OPENROUTER_API_KEY`/`OPENROUTER_MODEL` are set and falling back to the other configured providers. The prompt contains only stored profile facts, and the response is rejected (falling back to the deterministic sentence, with a warning on the preview) when it is too long, has more than two sentences, or introduces numbers that are absent from the profile. Set `FOLLOWUP_AI_VALUE_PROP=false` to keep the deterministic sentence only.
- **Resume attachment:** the preview automatically selects a PDF for review — the newest AI-customized `<slug>_Resume_*.pdf` in `RESUME_OUTPUT_DIR` for that candidate, otherwise the candidate's first configured PDF resume — and reports `attachment_source` and `warnings`. The operator can replace it in the UI; nothing is attached until the approved send.
- **Configuration:** `GMAIL_EMAIL` and `GMAIL_APP_PASSWORD` (already required for SMTP) plus `FOLLOWUP_DELAY_DAYS`, `FOLLOWUP_RESERVATION_TIMEOUT_MINUTES`, `FOLLOWUP_AI_VALUE_PROP`, `IMAP_HOST`, `IMAP_PORT`, `IMAP_MAILBOX`, `REPLY_LOOKBACK_DAYS`, `IMAP_TIMEOUT_SECONDS`. Real follow-ups share `EMAIL_THROTTLE_SECONDS` and `DAILY_DELIVERY_LIMIT` with initial outreach.
- **Spec alignment:** the PDF describes eligibility as sent *exactly* X days ago; this implementation treats it as *at least* X days elapsed so a missed scheduler window does not silently drop a follow-up. The deterministic sender is retained as the guaranteed fallback, so a missing or failing LLM configuration never blocks a follow-up or fabricates experience.
- **Safety:** mock email mode stays the default, follow-up content is generated deterministically from stored profile data, and no bulk or unsolicited outreach is performed.

## Analytics & Batch Processing (Phase 10)

`GET /api/analytics`, `GET /api/analytics/report.html`, the two CSV export routes, and `POST /api/pipeline/batch` back the dashboard's analytics and batch sections.

- **Metrics:** collected leads, leads with an email, unique recruiters, successful real sends, failed sends, uncertain deliveries, follow-ups, replies, and a denominator-safe real reply rate. Every division is guarded, so empty databases report `0%` rather than failing.
- **Real vs simulated:** successful/failed/uncertain deliveries, follow-ups, and reply rates count real (SMTP) records only. Simulated (`mock_sent`) sends are reported separately with their own rate, and the HTML report states this explicitly.
- **HTML report:** `GET /api/analytics/report.html` renders a standalone premium dark-themed page from Jinja2 with `autoescape=True`; recruiter and candidate strings are escaped before they reach the markup.
- **CSV exports:** headers follow the company specification — `recruiters.csv` (`recruiter_name, recruiter_email, role, post_url, job_description, email_sent_status, timestamp`) and `email_sent_history.csv` (`recruiter_name, recruiter_email, role, post_url, candidate, email_sent_status, timestamp, subject, message_id, followup_count, last_followup_at`). Cells beginning with `=`, `+`, `-`, `@`, tab, or carriage return are prefixed with `'` to block spreadsheet formula injection.
- **Batch mode:** select any number of active candidates. Each candidate uses its own `search_roles` and `exclusion_keywords`, and its configured resume paths are validated before any work (a missing resume is reported for that candidate only). Failures are isolated per candidate and returned in the per-candidate summary.
- **Safety:** `dry_run` is the default and only collects/filters/persists leads and prepares drafts. With mock email mode (the default), `dry_run=false` plus `confirmed=true` records simulated (`mock_sent`) deliveries with a throttle delay between them. A batch never dispatches real SMTP email — in real mode it reports `blocked_real_mode` and leaves each delivery to the individually reviewed `/api/outreach/send` flow. Batch simulated sends never consume the real daily budget.
- **Optional AI customization:** `customize_resumes` in the batch request (off by default, exposed as a dashboard checkbox) tailors each candidate's resume for its prepared drafts through the existing `customize_resume` service, records the output path (`customized_resume`) and per-candidate warnings, and isolates LLM/Word failures so one candidate never aborts the batch. Drafts and approvals stay unchanged.
- **Daily limits:** `DAILY_DELIVERY_LIMIT` (default 50) caps real deliveries per UTC day and now covers **both** initial outreach and real follow-ups. The slot is claimed with a single conditional `UPDATE` before SMTP, so concurrent requests cannot both take the last slot; the API returns `429` when the budget is exhausted. Definite pre-send failures release their slot, while uncertain deliveries keep it. Simulated sends never claim a slot.
- **Throttling:** `EMAIL_THROTTLE_SECONDS` (default 3) spaces real SMTP dispatches through a process-wide, lock-protected gate, so concurrent approved sends cannot burst; `BATCH_THROTTLE_SECONDS` (default 3) delays between consecutive simulated batch deliveries, and `BATCH_PER_CANDIDATE_LIMIT` (default 10) caps the per-candidate queue.
- **Recipient visibility:** `CC_CANDIDATE` (default true) CCs the selected candidate's own address, `TEAM_LEAD_CC_EMAIL` adds a lead recruiter, and `ADMIN_BCC_EMAIL` keeps the existing admin BCC. The preview endpoint and dashboard show the exact CC/BCC lists before approval; placeholder/fictional candidate domains and the primary recipient are never auto-CC'd.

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
| Batch processing | Implemented, dry-run/simulated tested | Real batch dispatch is intentionally blocked; optional AI resume customization is off by default. |
| Real-send throttle and CC/BCC | Implemented, mock-tested | 3-second process-wide gate, configurable candidate/team-lead CC, unchanged admin BCC. |
| Follow-up AI value proposition and resume attachment | Implemented, mock-tested | Provider responses and resumes are mocked; no live LLM call was made. |
| Local browser session management and HTML parsing | Implemented, localhost-tested | Atomic storage-state save/validate/expiry helpers and a site-agnostic BeautifulSoup parser. Fictional localhost fixtures only; no real login or scraping. |
| Live LinkedIn collection | **Blocked** | Needs an approved provider/API and credentials from the company. Playwright LinkedIn login/scraping remains intentionally unimplemented. |

**Status legend:** *Implemented* = code exists and its route/service contract is exercised by the suite. *Mock-tested* = verified against fake SMTP/IMAP/LLM/Word boundaries, never live services. *Live-tested* = nothing in this repository has been verified against real Gmail, a real LLM provider, or Microsoft Word. *Blocked* = requires company authorization or credentials not available here.

## Running Tests

Run the full test suite (all tests use isolated temporary SQLite databases and mock email sending):

```powershell
.\venv\Scripts\python.exe -m pytest -v
```

Run a specific test file (e.g., end-to-end integration tests):

```powershell
.\venv\Scripts\python.exe -m pytest tests\test_integration.py -v
```

Run the local Phase 2 building-block tests (no external network access):

```powershell
.\venv\Scripts\python.exe -m pytest tests\test_browser_session.py tests\test_html_post_parser.py tests\test_browser_collection_integration.py tests\test_role_propagation.py -v
```

## How Mock Email Sending Works

- `EMAIL_MOCK_MODE=true` and `SMTP_ENABLED=false` are enabled by default in `EmailSettings`.
- In mock mode, `send_email()` validates the recipient address and explicit `confirmed=True` flag, logs the simulated email metadata (without credentials), and returns `status: "mock_sent"` without contacting any external SMTP server.
- Even if real SMTP is explicitly enabled via environment variables, `services/email_service.py` blocks sending to `.example`, `example.com`, `.invalid`, and `.test` domains.

## LinkedIn Integration Status

`automation/linkedin_collector.py` provides `LinkedInPostCollector` (implementing `PostCollector`) and `LinkedInProviderAdapter` as an authorization-ready adapter. **No live LinkedIn scraping, browser login automation, CAPTCHA/2FA bypass, or unapproved API endpoints are implemented.** Live browser collection stays disabled until the company establishes platform permission.

The locally testable Phase 2 building blocks are implemented without contacting LinkedIn:

- `automation/browser_session.py` securely saves, loads, validates, and reports on Playwright storage-state files. Saves are atomic, required authentication cookies are configurable, expired sessions are rejected with actionable errors, and status objects never include cookie values.
- `automation/browser_collector.py` can optionally use a saved session file for explicitly permitted HTTP(S) sources. It still rejects `linkedin.com`.
- `automation/html_post_parser.py` parses saved or fetched HTML fixtures with BeautifulSoup into the existing `RawJobPost` model using configurable CSS selectors.
- Candidate-specific `target_roles` now flow from the pipeline/batch into the collector factory and the retained provider adapter. Sample remains the default batch source.

To enable live LinkedIn collection later without changing filtering, extraction, database, or dashboard code, the internship company will need to provide:

1. **Platform permission and written authorization** for the chosen collection method.
2. **Approved Provider / Integration Method:** Name of the authorized LinkedIn API or approved data provider (`LINKEDIN_PROVIDER`).
3. **Base Endpoint & Documentation:** Approved API base URL (`LINKEDIN_API_BASE_URL`), endpoint paths, and response schema.
4. **Credentials & Scopes:** Either an OAuth access token (`LINKEDIN_ACCESS_TOKEN`) or client credentials (`LINKEDIN_CLIENT_ID` and `LINKEDIN_CLIENT_SECRET`) with approved read permissions.
5. **Provider Adapter Implementation:** A concrete `LinkedInProviderAdapter` matching the company's approved API contract.

### Local Browser Session and HTML Parsing

- Configure `BROWSER_SESSION_FILE` to a Playwright storage-state file created through an authorized local workflow. The file contains authentication cookies and must never be committed or shared; `.gitignore` excludes `session.json`, temporary session files, `*.session.json`, and `sessions/`.
- `BROWSER_REQUIRED_SESSION_COOKIES` is a comma-separated list of cookie names that must be present and unexpired before collection starts. This is site-specific configuration and should only be set when permitted.
- `BrowserPostCollector` loads and validates the session before launching Chromium; a missing, malformed, or expired session raises an actionable `BrowserSessionError` before any navigation.
- `parse_html_posts()` / `parse_html_file()` provide offline BeautifulSoup parsing into `RawJobPost`; they make no network requests and never invent missing fields.
- The local integration tests serve fictional login, feed, and jobs pages from `127.0.0.1` and verify session capture, cookie-protected collection, expiry rejection, and downstream filtering/extraction.

## Current Limitations

- **Fictional Sample Data Only:** The default pipeline reads from [`data/sample_posts.json`](data/sample_posts.json); no live LinkedIn login or scraping is implemented.
- **Local Browser Session Primitives Only:** `automation/browser_session.py` and `automation/html_post_parser.py` are site-agnostic and verified against fictional localhost fixtures. They do not authenticate to, scrape, or bypass access controls on any real platform.
- **No Live LinkedIn Browser Flow:** The PDF's `linkedin_login.py` / `linkedin_scraper.py` Playwright flow remains intentionally unimplemented pending established platform permission. The authorization-gated provider adapter is still the live LinkedIn integration path.
- **Rule-Based Extraction & Filtering:** Category classification and US location matching use keyword and regex rules, which may classify ambiguous text conservatively as `"Other"` or non-US.
- **Single-Email Outreach Only:** Bulk email sending is intentionally not implemented; each email requires individual review and confirmation.
- **Outreach History Is Persisted, Not Searchable Historically:** every send attempt (including simulated ones) is written to the `outreach_history` table and queryable via `GET /api/outreach/history`; there is no separate external audit log or long-term archival store.
- **AI Customization Requires Configuration:** no LLM provider is called until an API key and model are configured, and paid requests are never made by the test suite (all LLM responses and conversions are mocked).
- **Style Preservation Limits:** rewritten paragraphs keep their paragraph style and the first run's font/color, but a paragraph mixing several fonts collapses to its first run's formatting.
- **Optional Document Converters:** `pdf2docx` and `docx2pdf` are declared in `requirements.txt`; PDF compilation still requires Windows, Microsoft Word, and `pywin32`.
- **Follow-Ups Are Manual:** one approved real follow-up per outreach record; there is no automated or bulk follow-up sending. Simulated sends are recorded separately (`followup_status = mock_sent`) and never consume real eligibility. An uncertain SMTP outcome blocks automatic retries (state `uncertain`), as does a follow-up reservation that expired without a recorded result, and both need delivery status reconciled manually before the record can be followed up again.
- **Reply Matching Is Conservative:** threaded replies and `Re:`-subject replies from the same recruiter address are detected; replies sent from a different address without threading headers are not attributed to the outreach.
- **AI Value Proposition Is Optional and Fact-Bound:** the follow-up sentence is AI-generated only when a provider is configured and `FOLLOWUP_AI_VALUE_PROP` is enabled; otherwise, or when the response fails the anti-fabrication check, the deterministic sentence is used. Live provider output has not been verified in this repository.
- **Batch Mode Is Test/Simulated Only:** the company PDF describes an automated batch that dispatches outreach for every candidate. This implementation deliberately keeps real delivery out of batch runs (each real email needs individual review), so a real-mode batch reports `blocked_real_mode` and prepares drafts instead.
- **Lead Counts Are Global:** leads are stored once regardless of candidate, so per-candidate analytics cover outreach activity while lead totals stay repository-wide.
- **Reply Rates Depend on IMAP Sync:** replies only become visible after `POST /api/outreach/sync-replies` runs against a configured mailbox; without IMAP credentials the reply counters stay at zero.
- **Delivery Limits Are Process-Scoped Through SQLite:** the daily counter lives in the local database, so it protects concurrent requests on one installation, not several machines sharing separate databases.
- **Daily Limit Is Process-Scoped and Shared:** `DAILY_DELIVERY_LIMIT` is enforced atomically for real initial outreach and real follow-ups on this installation. It does not coordinate several machines with separate SQLite files, and simulated sends never consume the budget.
- **Analytics Are Local and Read-Only:** metrics are computed on demand from the local SQLite tables; there is no scheduled snapshot history, and the HTML/CSV files are generated in memory for download rather than written to disk.

## Declared Dependencies and Current Usage

`requirements.txt` declares two libraries for specification alignment. `beautifulsoup4` now backs the offline HTML parser; `rich` remains declared but unused because operator output is delivered through FastAPI/Streamlit.

| Package | Intended purpose (PDF) | Current usage in this repository |
| :--- | :--- | :--- |
| `beautifulsoup4>=4.12.0` | Section 6.1 lists it for parsing scraped post HTML, e.g. `mailto:` anchors. | Used by `automation/html_post_parser.py` to parse saved/fetched HTML into `RawJobPost` with configurable CSS selectors. It makes no network requests and is exercised by local fixtures. |
| `rich>=13.0.0` | Listed for operator-facing console tables and progress in the PDF's CLI flow. | Output is delivered through FastAPI responses and the Streamlit dashboard, so no module imports `rich`. |
| `pywin32>=306` (Windows only) | Provides the `win32com` client that `docx2pdf` drives Microsoft Word with. | Used indirectly whenever `docx2pdf` converts a customized DOCX to PDF on Windows; the marker keeps the package out of non-Windows installs. |

Playwright's Chromium browser is a **post-install step**, not a pip package: run `.\venv\Scripts\playwright.exe install chromium` before using `source="browser"`. Microsoft Word is an **external prerequisite** for DOCX-to-PDF only: `docx2pdf` automates the installed licensed Word application through COM, so that conversion requires Windows plus Word. PDF input resumes only need `pdf2docx`.

## Specification Alignment & Intentional Deviations

The company document (`docs/C2C_project_documentation.pdf`) remains the source of truth for behaviour. The following deviations are deliberate, documented, and preserved:

- **Interface:** FastAPI + Streamlit + SQLite/SQLAlchemy instead of the PDF's interactive terminal menu and flat CSV stores. The CSV schemas the PDF specifies are produced by the export endpoints (`recruiters.csv`, `email_sent_history.csv`) while the database is the system of record.
- **LinkedIn collection:** the PDF's Playwright `session.json` scraping is **not** implemented. `automation/browser_collector.py` refuses `linkedin.com`, and `automation/linkedin_collector.py` is an authorization-gated provider adapter. The secure session and BeautifulSoup parsing primitives are implemented generically and tested only against fictional localhost fixtures. Automating LinkedIn under an operator account needs explicit company authorization and carries LinkedIn ToS risk.
- **Word process cleanup:** the PDF suggests `taskkill /f /im winword.exe`; this implementation releases Word through COM (`Quit()`) under `services/lock_util.py` and never terminates unrelated host processes.
- **Follow-up eligibility:** "sent exactly X days ago" is implemented as "at least X days elapsed" so a missed scheduler window does not silently drop a follow-up.
- **Batch dispatch:** a batch prepares drafts (and can optionally customize resumes) but never dispatches real email; each real message is reviewed and approved individually. Simulated batch deliveries record `mock_sent` and never consume the real daily budget.
- **IMAP window safeguard:** the reply search anchors on the oldest unreplied send, as the PDF describes, but is clamped at 365 days so a long-dormant record cannot force an unbounded mailbox scan; the clamp is reported in the sync response.
- **AI value proposition:** the PDF asks for an OpenRouter-written sentence; this implementation prefers OpenRouter when configured, falls back through the other configured providers, and keeps a deterministic fact-only sentence as the guaranteed fallback.
- **Company PDF redistribution:** `docs/` is excluded by `.gitignore`, so the company PDF is not redistributed with this repository. Keep it out of Git unless the company grants redistribution permission.

## Working With the Company PDF Locally

1. Place `C2C_project_documentation.pdf` in `docs/` (ignored by Git).
2. Read the relevant section before changing behaviour; `PROJECT_PLAN.md` maps each phase to its pages.
3. Do not commit the PDF, `session.json`, `.env`, candidate resumes, or generated `scratch/` output.
