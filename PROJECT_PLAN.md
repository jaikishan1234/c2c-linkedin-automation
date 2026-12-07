# C2C LinkedIn Job Lead Automation — Project Plan

**Primary Source of Truth:** `docs/C2C_project_documentation.pdf` (Sections 1–8, Pages 1–11)  
**Target Stack (Preserved):** Python 3.13, FastAPI, Streamlit, SQLite, SQLAlchemy, Playwright  
**Review Scope:** Read-only architectural alignment. No application code was modified, and no tests, browser launches, or external integrations were executed.

---

## Source-of-Truth & Engineering Governance

1. **Primary Source of Truth:** All functional requirements, data schemas, filtering rules, and workflows are governed by `docs/C2C_project_documentation.pdf`.
2. **Company Requirements vs. Engineering Decisions:**
   - **Company Requirements (PDF):** Defined by the PDF specification (Playwright Chromium scraping via `session.json`, C2C exclusion rules, US/24h filtering, multi-candidate profiles, AI resume tailoring, MS Word COM PDF compilation, Gmail SMTP/IMAP, threaded follow-ups, HTML analytics, batch mode).
   - **Engineering Decisions (Preserved Stack & Guardrails):**
     - Preserve **FastAPI + Streamlit + SQLite/SQLAlchemy** instead of rewriting into the PDF's CLI menu (`main.py`) and flat CSVs (`recruiters.csv`, `email_sent_history.csv`), as they provide equivalent or stronger functionality.
     - Keep `EMAIL_MOCK_MODE=true` and `SMTP_ENABLED=false` by default; require explicit user confirmation before real email dispatch.
     - Keep `W2` exclusion configurable per candidate/pipeline request rather than a hardcoded blanket exclusion unless explicitly specified in a candidate's `exclusion_keywords`.
     - Do not expose `.env`, `session.json`, API keys, Gmail App Passwords, or candidate PII in Git or logs.
3. **Known Contradictions (Explicitly Tracked, Not Silently Resolved):**
   - **LinkedIn Collection:** PDF Section 5.1 specifies Playwright Chromium scraping of `linkedin.com` using `session.json`, whereas existing `automation/browser_collector.py` blocks `linkedin.com` and `automation/linkedin_collector.py` assumes an API/provider adapter. Official LinkedIn API is **not** a company requirement; live Playwright LinkedIn collection remains gated on explicit company authorization and LinkedIn ToS/account prerequisites.
   - **Inclusion vs. Exclusion Keywords:** Existing `services/filtering.py` (`DEFAULT_C2C_KEYWORDS`) includes `"Bench"`, `"Sales"`, `"W2"`, `"Full-Time"`, and `"Hotlist"`, whereas PDF Sections 1, 5.1, and 8.1 explicitly exclude `"hotlist"`, `"fulltime"`, `"available consultants"`, `"Bench"`, `"on my bench"`, `"candidate available"`, and `"marketing my consultant"`.
   - **Word COM Cleanup:** PDF Section 5.3 specifies `taskkill /f /im winword.exe`, which terminates all Word processes on the host; our engineering decision is to prefer graceful COM `Quit()` under `lock_util.py` and flag any forced process termination as a destructive host risk.

---

## Phase 1: Existing Foundation — Completed (Initial Assignment Baseline)

- **Current Implementation Status:** `COMPLETE` (initial assignment code exists on disk; test execution was not run during this read-only review).
- **PDF Reference:** Section 1 (Executive Summary, p. 1), Section 2 (System Architecture & Flow, p. 2), Section 3 (Component Layout, p. 3) — adapted from CLI + CSV to FastAPI + Streamlit + SQLite.
- **Company Requirements vs. Engineering Decisions:**
  - *Company:* Modular pipeline separating collection, filtering, storage, outreach, and UI/orchestration.
  - *Engineering Decision:* Retain FastAPI (`main.py`, `routes/`), Streamlit (`app.py`, `frontend/`), SQLite + SQLAlchemy (`database/`), and `PostCollector` abstractions (`automation/collector.py`).
- **Objectives:** Preserve working decoupled services, API endpoints (`/health`, `/api/leads`, `/api/pipeline/run`, `/api/outreach/preview`, `/api/outreach/send`), and mock-default email safety.
- **Files to Create or Modify:** None.
- **Dependencies:** Existing `requirements.txt` (`fastapi`, `uvicorn`, `streamlit`, `playwright`, `pandas`, `SQLAlchemy`, `pydantic`, `pydantic-settings`, `python-dotenv`, `requests`, `email-validator`, `Jinja2`, `pytest`).
- **Implementation Tasks:**
  - Keep `SamplePostCollector` (`data/sample_posts.json`) operational for offline development and regression testing.
  - Maintain backward compatibility for existing API schemas and Streamlit views.
- **Acceptance Criteria:** Existing endpoints, Streamlit dashboard, and `pytest` suite remain intact.
- **Testing Requirements:** Execute existing `pytest` suite prior to modifying code in subsequent phases.
- **External Blockers:** None.

---

## Phase 2: LinkedIn Ingestion and Authentication

- **Current Implementation Status:** `PARTIALLY IMPLEMENTED — LOCALLY VERIFIED; LIVE LINKEDIN FLOW BLOCKED`. Implemented locally: site-agnostic secure Playwright storage-state management (`automation/browser_session.py`), optional session loading in `automation/browser_collector.py`, BeautifulSoup HTML-to-`RawJobPost` parsing (`automation/html_post_parser.py`), candidate-specific `target_roles` propagation through `get_collector()`/`run_lead_pipeline()`/`run_batch()`, Streamlit batch source selection with `sample` as the default, and fictional localhost authentication/collection integration tests. **Not implemented:** LinkedIn-specific headful login automation, live LinkedIn scraping, the Three-Dots Clipboard Interceptor, and any CAPTCHA/2FA/access-control handling. `automation/browser_collector.py` still blocks `linkedin.com`; `automation/linkedin_collector.py` remains the authorization-gated provider adapter.
- **PDF Reference:** Section 3 (`linkedin_login.py`, `linkedin_scraper.py`, `session.json`, p. 3), Section 5.1 (The LinkedIn Scraper Engine, p. 5), Section 6.1 (Playwright/BeautifulSoup dependencies, p. 8), Section 6.2 (`LINKEDIN_EMAIL`, `LINKEDIN_PASSWORD`, p. 9), Section 7.1 (First-Time Authentication Setup, p. 9), Section 7.2 (batch session initialization, pp. 9–10), Section 8.1 (candidate roles/exclusions, pp. 10–11).
- **Company Requirements vs. Engineering Decisions:**
  - *Company:* Use Playwright Chromium with a headful first-time login (`linkedin_login.py`) where the operator completes credentials/CAPTCHAs/2FA and saves cookies/local storage to `session.json` upon reaching the LinkedIn home feed; run subsequent searches headlessly using `session.json`, scrolling 6 times, clicking `"See more"`, and using the Three-Dots Clipboard Interceptor (`button[aria-label*='control menu for post']` -> `"Copy link"` -> `navigator.clipboard.readText()`) to capture clean post URLs. Official LinkedIn API integration is **not** required by the PDF.
  - *Engineering Decision:* Do not implement LinkedIn-specific automated login or scraping until the company establishes platform permission. Implement the reusable, locally testable prerequisites instead: secure session storage/validation/expiry handling, BeautifulSoup parsing, role propagation, and localhost fixture coverage. Keep `BrowserPostCollector` isolated for generic permitted URLs and keep `LinkedInPostCollector` as the authorization-gated provider adapter.
- **Objectives:** Provide secure, reusable browser-session and HTML-parsing primitives that integrate with the existing pipeline without contacting LinkedIn, and preserve the authorization gate for future live collection.
- **Files Created or Modified:**
  - Create `automation/browser_session.py` (atomic storage-state save, validation, expiry detection, non-sensitive status, actionable errors).
  - Create `automation/html_post_parser.py` (BeautifulSoup parsing of HTML into `RawJobPost` with configurable selectors).
  - Modify `automation/browser_collector.py` (optional `BROWSER_SESSION_FILE` / `BROWSER_REQUIRED_SESSION_COOKIES` support; LinkedIn remains blocked).
  - Modify `automation/collector.py`, `services/pipeline.py`, `services/batch_runner.py`, and `automation/linkedin_collector.py` for `target_roles` propagation while retaining the provider adapter.
  - Modify `frontend/components.py` and `app.py` for batch/source messaging.
  - Update `.gitignore` (session files) and `.env.example` (generic browser-session settings; no LinkedIn secrets added).
  - Create `tests/test_browser_session.py`, `tests/test_html_post_parser.py`, `tests/test_browser_collection_integration.py`, `tests/test_role_propagation.py`, and `tests/fixtures/local_auth/`.
- **Dependencies:** `playwright>=1.40.0` and `beautifulsoup4>=4.12.0` (installed); Chromium already installed at `D:\Playwright-Browsers`.
- **Remaining Implementation Tasks (blocked on platform permission):**
  1. Implement an authorized headful session setup that lets the operator complete credentials/2FA/CAPTCHA manually and saves `session.json`; no automated challenge handling.
  2. Implement a headless LinkedIn scraper using `session.json` to query `"<Role> + C2C -hotlist -fulltime -\"available consultants\" -Bench"` with `geoUrn=103644278`, past 24h, sorted by date.
  3. Implement 6-scroll pagination, `"See more"` expansion, and the Three-Dots Clipboard Interceptor with query-parameter stripping.
  4. Map scraped cards to `RawJobPost` and validate live selectors/rate limits against an authorized account.
- **Acceptance Criteria (local portion):** Session files are saved atomically, validated before use, expired sessions fail with actionable errors, cookie values never appear in status/logs, BeautifulSoup fixtures produce valid `RawJobPost` records, and candidate roles reach the collector factory. Live LinkedIn acceptance remains blocked.
- **Testing Requirements:** Local tests use fictional login/feed/jobs fixtures served only on `127.0.0.1`; they verify session capture, cookie-protected collection, expiry rejection, HTML parsing, downstream filtering/extraction, and role propagation. No LinkedIn or other external network calls are made.
- **Unresolved Access & Authorization Prerequisites (Blockers):**
  - Explicit company authorization to automate LinkedIn via Playwright under the operator's account (LinkedIn ToS/anti-automation risk).
  - Valid LinkedIn account credentials (`LINKEDIN_EMAIL`, `LINKEDIN_PASSWORD`) and manual operator completion of initial 2FA/CAPTCHA for `session.json`.

---

## Phase 3: Strict C2C Filtering

- **Current Implementation Status:** `IMPLEMENTED (TESTS PASSING)`. `services/filtering.py` separates C2C inclusion keywords from `DEFAULT_EXCLUDE_KEYWORDS` (`hotlist`, `on my bench`, `candidate available`, `marketing my consultant`, `available consultants`, `bench`, `fulltime`/`full-time`), keeps `W2` as a per-candidate/request exclusion (`exclude_w2`), adds the domain-mismatch check, inspects post content when `post.location` is empty, adds `Noida`/additional non-US indicators, and parses relative LinkedIn age strings. `app.py` sidebar defaults and `routes/schemas.py`/`routes/pipeline.py` were updated accordingly; `tests/test_filtering.py` covers the strict rules.
- **PDF Reference:** Section 1 (Goal 2: Strict Filtering, p. 1), Section 5.1 (Step 2 & Step 5: `matches_strict_filter` & `is_usa_job`, p. 5), Section 8.1 (`exclusion_keywords`, p. 10).
- **Company Requirements vs. Engineering Decisions:**
  - *Company:* Exclude bench-marketing spam (`"hotlist"`, `"on my bench"`, `"candidate available"`, `"marketing my consultant"`, `"available consultants"`, `"Bench"`, `"fulltime"`), reject `NON_USA_INDICATORS` (e.g., Pune, Noida, India, Canada), require US indicators (major US cities, state abbreviations like `Dallas, TX`, or explicit US terms), filter to past 24 hours, and exclude domain-mismatched job titles (e.g., DevOps, QA, Salesforce for a developer profile).
  - *Engineering Decision:* Keep `W2` exclusion configurable per candidate/pipeline request (do **not** hardcode a blanket `W2` exclusion without explicit candidate requirements). Preserve `filter_posts()` function signature compatibility.
- **Objectives:** Align `services/filtering.py` and Streamlit defaults with the PDF's strict C2C, US-location, 24-hour, and domain-mismatch rules.
- **Files to Create or Modify:**
  - Modify `services/filtering.py`.
  - Modify `app.py` (update sidebar default include/exclude keyword inputs).
  - Modify `routes/schemas.py` and `routes/pipeline.py` (accept optional `target_roles` / `domain_exclusions`).
- **Dependencies:** None.
- **Implementation Tasks:**
  1. Separate C2C inclusion keywords from `DEFAULT_EXCLUDE_KEYWORDS` (`"hotlist"`, `"on my bench"`, `"candidate available"`, `"marketing my consultant"`, `"available consultants"`, `"bench"`, `"fulltime"`, `"full-time"`).
  2. Keep `W2` in per-candidate/request `exclusion_keywords` rather than a hardcoded global exclusion.
  3. Implement domain-mismatch check (`matches_strict_filter` equivalent) inspecting job title/leading lines against target role domains.
  4. Update `is_us_location()` to add `"noida"` and additional `NON_USA_INDICATORS`, support major US cities and comma-less state abbreviations, and inspect `post.content` when `post.location` is `None`.
  5. Extend `parse_post_datetime()` to handle relative LinkedIn age strings (e.g., `"3h"`, `"1d"`) alongside ISO-8601.
- **Acceptance Criteria:** Bench-marketing posts, hotlists, non-US posts, >24h posts, and mismatched-domain posts are filtered out deterministically.
- **Testing Requirements:** Expand `tests/test_filtering.py` for bench exclusions, domain mismatch, configurable `W2` handling, content-fallback US location, and relative timestamps.
- **External Blockers:** None.

---

## Phase 4: Recruiter Extraction Improvements

- **Current Implementation Status:** `IMPLEMENTED (TESTS PASSING)` (`services/extraction.py`, `automation/collector.py`, `routes/schemas.py`, `routes/outreach.py`, and `tests/test_extraction.py` cover `mailto:` priority with text fallback, `/in/` recruiter name parsing, `post_url` normalization, and top-3 `JD_KEYWORDS` extraction; verified with the project venv).
- **PDF Reference:** Section 4.1 (`recruiter_name` from `/in/`, `recruiter_email`, `post_url`, p. 4), Section 5.1 (Step 4: Email Extraction, p. 5), Section 5.2 (Dynamic Hooking `JD_KEYWORDS`, p. 6).
- **Company Requirements vs. Engineering Decisions:**
  - *Company:* Check `mailto:` links first, then apply `[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}`; extract `recruiter_name` from `/in/` profile links; clean query params from `post_url`; scan `job_description` against 60+ `JD_KEYWORDS` to select top 3 matches.
  - *Engineering Decision:* Keep extraction decoupled in `services/extraction.py` and never invent missing fields.
- **Objectives:** Improve contact extraction fidelity and provide top-3 `JD_KEYWORDS` for email personalization.
- **Files to Create or Modify:**
  - Modify `services/extraction.py`.
  - Modify `routes/schemas.py` (optional `jd_keywords` field in preview/lead responses).
- **Dependencies:** `beautifulsoup4>=4.12.0` (PDF Section 6.1, p. 8 — add to `requirements.txt` if HTML/mailto parsing is performed outside Playwright).
- **Implementation Tasks:**
  1. Prioritize `mailto:` links before regex in `extract_email()`.
  2. Strip query parameters from `post_url` in `extract_post_url()`.
  3. Add `/in/<slug>` fallback parsing for `recruiter_name` when explicit name is absent.
  4. Implement `JD_KEYWORDS` (60+ tech terms) scanner returning top 3 matched keywords per job description.
- **Acceptance Criteria:** Normalized `post_url`s, accurate email/`mailto:` extraction, and deterministic top-3 `JD_KEYWORDS` output.
- **Testing Requirements:** Expand `tests/test_extraction.py` covering `mailto:` priority, query-param stripping, `/in/` name parsing, and `JD_KEYWORDS` matching.
- **External Blockers:** None.

---

## Phase 5: Candidate Management

- **Current Implementation Status:** `IMPLEMENTED (TESTS PASSING)` (`Candidate` ORM model, CRUD + DOCX/PDF resume validation in `database/service.py`, `/api/candidates` endpoints, candidate-configured `/api/pipeline/run`, Streamlit candidate management & selector, `clients/.gitkeep` + `.gitignore` protection, and `tests/test_candidates.py`; verified with the project venv).
- **PDF Reference:** Section 3 (`client_config.py`, `clients/`, p. 3), Section 8.1 (Adding a New Client Candidate: `CANDIDATE_ROLES` and `CLIENTS`, pp. 10–11).
- **Company Requirements vs. Engineering Decisions:**
  - *Company:* Support multiple client candidates with `primary_role`, `search_roles`, `exclusion_keywords`, `name`, `email`, `phone`, `linkedin`, `location`, `relocation`, `work_auth`, `availability`, `experience`, and `resume_candidates` under `clients/`.
  - *Engineering Decision:* Store candidate profiles in SQLite (`Candidate` table) managed via FastAPI + Streamlit rather than editing Python dicts in `client_config.py` (with optional import/sync from `client_config.py` if needed).
- **Objectives:** Provide multi-candidate profile CRUD, role/exclusion configuration, and resume template association.
- **Files to Create or Modify:**
  - Modify `database/models.py` and `database/service.py`.
  - Create `routes/candidates.py`; register in `main.py` and `routes/schemas.py`.
  - Modify `frontend/api_client.py` and `frontend/components.py`.
  - Create `clients/.gitkeep` and update `.gitignore` to exclude `clients/*.docx` and `clients/*.pdf`.
- **Dependencies:** SQLAlchemy, Pydantic (installed).
- **Implementation Tasks:**
  1. Add `Candidate` ORM model matching all PDF Section 8.1 fields (`slug`, `name`, `email`, `phone`, `linkedin`, `location`, `relocation`, `work_auth`, `availability`, `experience`, `primary_role`, `search_roles`, `exclusion_keywords`, `resume_candidates`, `customizer_key`).
  2. Implement `/api/candidates` CRUD endpoints with resume path validation.
  3. Add Streamlit candidate management & active-candidate selector in sidebar.
- **Acceptance Criteria:** Multiple candidates can be configured, validated, and selected for filtering/outreach without committing candidate PII or resumes.
- **Testing Requirements:** Unit and API tests for candidate CRUD and missing-resume validation.
- **External Blockers:** None (test with fictional/placeholder candidate profiles).

---

## Phase 6: Database and Outreach History

- **Current Implementation Status:** `IMPLEMENTED (TESTS PASSING)` (`OutreachHistory` model, `Lead` extensions for `role`/`email_sent_status`/`jd_keywords`, idempotent SQLite migrations in `database/migrations.py`, candidate-specific normalized email deduplication, mock-safe `POST /api/outreach/send` logging, `GET /api/outreach/history` endpoints, and `tests/test_outreach_history.py`; verified with the project venv).
- **PDF Reference:** Section 4.1 (`recruiters.csv` schema, pp. 3–4), Section 4.2 (`email_sent_history.csv` schema, pp. 4–5).
- **Company Requirements vs. Engineering Decisions:**
  - *Company:* Track `email_sent_status` (`pending`, `sent`, `failed`, `mismatched_role`), `role`, `candidate`, `subject`, `message_id`, `followup_count`, `last_followup_at`, `replied`, and deduplicate outreach by recruiter email per candidate.
  - *Engineering Decision:* Implement these schemas as SQLite tables (`OutreachHistory` + `Lead` extensions) rather than flat CSVs, with an idempotent startup migration helper so existing `c2c_leads.db` data is preserved.
- **Objectives:** Persist full outreach lifecycle state, enable per-candidate deduplication, and safely migrate existing SQLite databases.
- **Files to Create or Modify:**
  - Modify `database/models.py` (add `OutreachHistory`; add nullable `role` and `email_sent_status` to `Lead`).
  - Create `database/migrations.py` and call from `database/connection.py:init_db()`.
  - Modify `database/service.py`, `routes/outreach.py`, `routes/schemas.py`.
- **Safe SQLite Migration Strategy:**
  - `init_db()` calls `Base.metadata.create_all()` for new tables (`candidates`, `outreach_history`), then inspects `PRAGMA table_info(leads)` and runs idempotent `ALTER TABLE leads ADD COLUMN ...` statements for missing columns inside a transaction—preserving all existing rows.
- **Dependencies:** SQLAlchemy, SQLite (installed).
- **Implementation Tasks:**
  1. Add `OutreachHistory` model (`lead_id`, `candidate_id`, `recruiter_name`, `recruiter_email`, `role`, `post_url`, `email_sent_status`, `timestamp`, `subject`, `message_id`, `followup_count`, `last_followup_at`, `replied`).
  2. Implement per-candidate + `recruiter_email` deduplication query before dispatch.
  3. Record outreach events (`mock_sent`, `sent`, `failed`) with `message_id`.
- **Acceptance Criteria:** Legacy `c2c_leads.db` migrates without data loss; duplicate outreach per `(candidate, recruiter_email)` is blocked; `message_id` and statuses persist.
- **Testing Requirements:** Migration tests on a pre-existing `leads`-only DB, per-candidate dedup tests, and outreach history CRUD tests.
- **External Blockers:** None.

---

## Phase 7: Gmail Integration (SMTP, Templates, Attachments & Approval)

- **Current Implementation Status:** `IMPLEMENTED (TESTS PASSING — 73 TESTS)` (`services/email_service.py` updated for Gmail `587` STARTTLS / `465` SSL pre-send fallback, `GMAIL_EMAIL`/`GMAIL_APP_PASSWORD`/`ADMIN_BCC_EMAIL` env support, validated PDF attachments with sanitized filenames, CC/BCC, `Message-ID` generation, and uncertain-delivery handling; `services/email_templates.py`, `routes/outreach.py`, `database/service.py`, `database/connection.py`, `database/migrations.py`, `app.py`, `frontend/`, `.env.example`, and `tests/test_email.py` updated with atomic reservation and JD/candidate template integration; `tests/test_outreach_history.py` covers integrity-error classification for outreach history. Verified with the project venv: 22 focused Phase 7 tests and 73 tests in the full suite passing). **Spec alignment follow-up:** real deliveries are now spaced by a process-wide 3-second throttle (`EMAIL_THROTTLE_SECONDS`, concurrency-safe), configured candidate/team-lead CC (`CC_CANDIDATE`, `TEAM_LEAD_CC_EMAIL`) is shown in the preview and merged on send, admin BCC behaviour is unchanged, and the daily real-delivery limit is claimed atomically for follow-ups as well as initial outreach.
- **PDF Reference:** Section 2 (Sequence Diagram, p. 2), Section 5.2 (`gmail_sender.py`, p. 6), Section 6.2 (`GMAIL_EMAIL`, `GMAIL_APP_PASSWORD`, p. 9).
- **Company Requirements vs. Engineering Decisions:**
  - *Company:* Connect to `smtp.gmail.com:587` (`STARTTLS`) with fallback to `smtp.gmail.com:465` (`SSL`), authenticate via `.env` Gmail App Password, build dynamic JD keyword hooks, attach customized PDF with timestamped ASCII-sanitized filename (`CandidateName_Resume_<ts>.pdf`), CC candidate/lead & BCC admin, enforce 3-second delay between sends, and capture `Message-ID`.
  - *Engineering Decision:* Keep `EMAIL_MOCK_MODE=true` and `SMTP_ENABLED=false` as defaults; preserve explicit `confirmed=True` approval in UI/API.
- **Objectives:** Complete Gmail SMTP dispatch, dynamic hooking, and MIME attachment handling safely.
- **Files to Create or Modify:**
  - Modify `services/email_service.py` and `services/email_templates.py`.
  - Modify `routes/outreach.py`, `routes/schemas.py`, `frontend/api_client.py`, `frontend/components.py`.
  - Modify `.env.example` (`GMAIL_EMAIL`, `GMAIL_APP_PASSWORD`, `ADMIN_BCC_EMAIL`).
- **Dependencies:** Python stdlib `smtplib`, `email.message.EmailMessage`, `email.utils.make_msgid`, `time`.
- **Implementation Tasks:**
  1. Add `smtp.gmail.com:587` STARTTLS -> `465` `SMTP_SSL` fallback.
  2. Generate/capture `Message-ID` and return it in `EmailSendResult`.
  3. Add MIME PDF attachment support with ASCII filename sanitization and timestamp suffix.
  4. Add optional `cc`/`bcc` headers and configurable 3-second inter-send delay.
  5. Update `email_templates.py` to render top-3 `JD_KEYWORDS` hooks and candidate profile details.
- **Acceptance Criteria:** Mock mode remains default; real SMTP path supports 587/465 fallback, sanitized PDF attachments, CC/BCC, and `Message-ID` persistence.
- **Testing Requirements:** Expand `tests/test_email.py` with mocked `SMTP`/`SMTP_SSL` verifying fallback, attachment sanitization, `Message-ID`, CC/BCC, and confirmation/placeholder guards.
- **External Blockers:** Gmail account with 2-Step Verification and App Password (`GMAIL_EMAIL`, `GMAIL_APP_PASSWORD`) for live SMTP verification.

---

## Phase 8: AI Resume Customization and DOCX/PDF Processing

- **Current Implementation Status:** `IMPLEMENTED (TESTS PASSING — 86 TESTS)`. Created `services/llm_client.py` (Gemini -> OpenRouter -> Groq structured-JSON chain; providers are used only when both their API key and model are configured, so no documentation model ID is assumed to still exist), `services/resume_customizer.py` (resume path validation, PDF->DOCX via `pdf2docx`, summary/experience/skills extraction, anti-fabrication validation of `rewritten_summary`/`rewritten_paragraphs`/`rewritten_skills`, run-level style-preserving DOCX rewrite, DOCX->PDF via `docx2pdf`), `services/lock_util.py` (cross-process file lock + Word COM serialization, no `taskkill`), `services/customizers/__init__.py` (per-candidate customizer hook dispatch), `routes/resumes.py` (`POST /api/resumes/customize`), plus Streamlit review UI, `requirements.txt`, `.env.example`, `.gitignore`, and `scratch/` output protection. `tests/test_resume_customizer.py` covers extraction, style preservation, provider fallback, fabricated-year/employer/skill rejection, mocked PDF conversions, API responses, and attaching a customized PDF; live LLM calls and real Word conversion remain unverified.
- **PDF Reference:** Section 3 (`resume_customizer.py`, `safi_customizer.py`, `lock_util.py`, `scratch/`, p. 3), Section 5.3 (Document Processing & AI Resume Customizer, pp. 6–7), Section 6.1–6.2 (Dependencies & AI Keys, pp. 8–9), Section 8.2 (Customizing Resume Parsing, p. 11).
- **Company Requirements vs. Engineering Decisions:**
  - *Company:* Convert PDF->DOCX (`pdf2docx`) if needed; extract summary, project experience, and skills; call Gemini (primary), OpenRouter/Groq (fallbacks) for structured JSON (`rewritten_summary`, `rewritten_paragraphs`, `rewritten_skills`) weaving JD technologies 2–3x per project while maintaining historical context; rewrite DOCX runs node-by-node preserving styles; compile DOCX->PDF via `docx2pdf` (Windows MS Word COM) protected by `lock_util.py`.
  - *Engineering Decision:* Strictly enforce **no fabrication** of candidate employers, titles, dates, or unverified experience in prompts. Replace destructive global `taskkill /f /im winword.exe` with graceful COM `Quit()` and gate Word COM behind a capability flag so the app degrades cleanly when MS Word is absent.
- **Objectives:** Implement style-preserving AI resume customization and safe Windows PDF compilation.
- **Files to Create or Modify:**
  - Create `services/llm_client.py`, `services/resume_customizer.py`, `services/lock_util.py`, `services/customizers/__init__.py`.
  - Create `scratch/.gitkeep` and ignore `scratch/*` in `.gitignore`.
  - Update `requirements.txt` (`python-docx>=1.0.0`, `pdf2docx>=0.5.6`, `docx2pdf>=0.1.8`, `pypdf>=3.17.0`).
- **Dependencies:** `python-docx`, `pdf2docx`, `docx2pdf`, `pypdf`, `requests`; **Windows OS + licensed Microsoft Word** (PDF Section 6.1, p. 8).
- **Implementation Tasks:**
  1. **Verify LLM Model Availability First:** Query/verify live availability and JSON support for configured `GEMINI_MODEL`, `OPENROUTER_MODEL`, and `GROQ_MODEL` (PDF p. 9) before locking defaults.
  2. Implement `llm_client.py` with Gemini -> OpenRouter -> Groq fallback chain and anti-fabrication prompt constraints.
  3. Implement DOCX/PDF extraction, run-level XML text replacement preserving fonts/colors/styles, and `lock_util.py`-synchronized `docx2pdf` conversion to `scratch/`.
  4. Support per-candidate customizer hook dispatch (PDF Section 8.2, p. 11).
- **Acceptance Criteria:** Tailored resumes preserve DOCX styling and factual history, fallbacks work on provider failure, and `scratch/` temp files are cleaned up.
- **Testing Requirements:** Unit tests with mocked LLM JSON responses verifying run-style preservation, fallback order, and graceful error when MS Word COM is unavailable.
- **External Blockers:** Valid `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `GROQ_API_KEY` (and model verification); licensed Microsoft Word on Windows for `docx2pdf`.

---

## Phase 9: Threaded Follow-Ups and IMAP Reply Synchronization

- **Current Implementation Status:** `IMPLEMENTED (TESTS PASSING; 108 AT PHASE CLOSE, 141 IN THE CURRENT SUITE)`. **Correctness hardening:** follow-ups now take an atomic per-record reservation (`outreach_history.followup_status` / `followup_reserved_at`, added by an idempotent migration) *before* SMTP, using the Phase 7 reserve-then-finalize pattern; the state machine is `None -> sending -> sent | failed | uncertain | mock_sent`, so concurrent requests cannot double-send, `sent` alone increments `followup_count`/`last_followup_at`, `mock_sent` is recorded separately and never consumes real eligibility, definite pre-send failures (`failed`) are retriable, and `uncertain` delivery blocks automatic retries. A stale `sending` reservation older than `FOLLOWUP_RESERVATION_TIMEOUT_MINUTES` (default 15) is transitioned to `uncertain` rather than retried, because the process may have crashed after SMTP accepted the message; the record stays blocked until its delivery status is reconciled explicitly (no reconciliation UI yet, out of scope for Phase 9). Reply matching now prioritises exact threading identifiers, and the sender+`Re:`-subject fallback requires a message date at or after dispatch and is skipped (reported via `ambiguous_messages`) when it would attribute one message to multiple records. **Spec alignment:** the PDF's “sent exactly X days ago” is implemented as “at least X days elapsed” so a missed scheduler window does not drop a follow-up; the follow-up value proposition is now generated by the configured LLM chain (OpenRouter preferred when configured) behind `FOLLOWUP_AI_VALUE_PROP`, with a deterministic fact-only fallback whenever no provider is configured or the response fails the anti-fabrication check (no invented numbers, at most two sentences). The preview auto-selects a validated PDF resume attachment (newest AI-customized PDF for the candidate, else the first configured PDF resume) for operator review. Reply sync now anchors the `SINCE` search on the oldest unreplied successful send (`REPLY_LOOKBACK_DAYS` is only the no-pending fallback, clamped at a 365-day safeguard), matching PDF Section 5.5. Real follow-ups claim the same atomic daily delivery budget and share the real-send throttle. Created `services/followup_service.py` (eligibility from `OutreachHistory` — `sent` only, no reply, `followup_count == 0`, recorded `Message-ID`, configurable `FOLLOWUP_DELAY_DAYS` default 7; threaded preview with `Re:` subject and `In-Reply-To`/`References`; approval-gated dispatch through the existing `send_email`; atomic conditional UPDATE of `followup_count`/`last_followup_at` only after a successful send) and `services/imap_reply_detector.py` (SSL `imap.gmail.com:993`, read-only `INBOX`, bounded `REPLY_LOOKBACK_DAYS`, `BODY.PEEK` header batches, `SINCE` search, threading/sender matching, idempotent `replied` updates, guaranteed logout and graceful connection/auth/timeout/malformed-message handling). Added the four `/api/outreach` endpoints, the Streamlit Follow-Up Center, `email_service` threading-header support, and `.env.example`/README updates; `tests/test_followups.py` covers eligibility boundaries, threading headers, counter updates, failure handling, reply matching, sync idempotency, lookback bounding, and the API. Live IMAP/SMTP and LLM-generated follow-up copy remain unverified.
- **PDF Reference:** Section 2 (IMAP flow, p. 2), Section 5.4 (`followup_sender.py`, p. 7), Section 5.5 (`imap_reply_detector.py`, pp. 7–8).
- **Company Requirements vs. Engineering Decisions:**
  - *Company:* Connect to `imap.gmail.com:993` SSL (`INBOX` read-only), search `SINCE DD-Mon-YYYY` from oldest unreplied email (default 30 days), fetch headers in batches of 100 (`email.message_from_bytes`), mark `replied = 1`; send follow-ups for `sent`, `followup_count == 0`, `replied == 0`, `>= 7` days old with `In-Reply-To`, `References`, `"Re: "` subject, OpenRouter 1–2 sentence value prop, and re-attached resume.
  - *Engineering Decision:* Expose via FastAPI endpoints and Streamlit UI buttons while keeping mock-mode/confirmation safeguards on follow-up sends.
- **Objectives:** Automate reply tracking and threaded follow-up generation.
- **Files to Create or Modify:**
  - Create `services/imap_reply_detector.py` and `services/followup_service.py`.
  - Modify `routes/outreach.py`, `routes/schemas.py`, `frontend/api_client.py`, `frontend/components.py`.
- **Dependencies:** Python stdlib `imaplib`, `email`; OpenRouter/LLM client (Phase 8); Gmail SMTP & `OutreachHistory` (Phases 6–7).
- **Implementation Tasks:**
  1. Implement read-only IMAP SSL sync with 100-header batching and `OutreachHistory.replied` updates.
  2. Implement follow-up eligibility query, `In-Reply-To`/`References` header construction, OpenRouter value-prop generation (with template fallback), and `followup_count`/`last_followup_at` updates.
  3. Add `POST /api/outreach/sync-replies` and `POST /api/outreach/followups` routes + Streamlit controls.
- **Acceptance Criteria:** IMAP sync never modifies mailbox messages; follow-ups thread cleanly and update DB counters.
- **Testing Requirements:** Mocked `imaplib.IMAP4_SSL` and `smtplib` tests covering `SINCE` date windowing, header parsing, threading headers, and eligibility rules.
- **External Blockers:** Gmail App Password + network access to `imap.gmail.com:993` and `smtp.gmail.com` for live testing.

---

## Phase 10: Analytics, Multi-Candidate Batch Processing, and Final Verification

- **Current Implementation Status:** `IMPLEMENTED (TESTS PASSING — 141 TESTS; MOCK/DRY-RUN VERIFIED)`. **Analytics:** `services/analytics.py` aggregates collected leads, leads with email, unique recruiters, successful real sends, failed sends, uncertain deliveries, follow-ups, replies and reply rates per candidate and overall, keeping simulated (`mock_sent`) deliveries in a separate breakdown (every division is zero-safe); `GET /api/analytics` exposes the metrics, `GET /api/analytics/report.html` renders a standalone dark-themed Jinja2 report with `autoescape=True`, and `GET /api/analytics/export/leads.csv` / `export/outreach.csv` export the company-specified `recruiters.csv` and `email_sent_history.csv` schemas with formula-injection guards (`=`, `+`, `-`, `@`, tab, CR prefixed with `'`). The Streamlit dashboard gained an analytics section (scope selector, KPI rows, per-candidate table, on-demand export download). **Batch processing:** `services/batch_runner.py` + `POST /api/pipeline/batch` process any number of selected active candidates with each candidate's own `search_roles`/`exclusion_keywords`, validate configured resume paths before work, reuse the pipeline filtering/dedup and `record_outreach` protections, isolate per-candidate failures into a per-candidate summary, and support a dry-run default (leads persisted, drafts prepared) plus a mock-only simulated mode that records `mock_sent` with configurable throttling. A batch never dispatches real SMTP email (real mode reports `blocked_real_mode`), so individual real deliveries stay in the explicitly approved `/api/outreach/send` flow; simulated deliveries never consume the real daily budget. **Delivery safeguards:** `services/delivery_limits.py` adds a `daily_delivery_counters` table claimed by a single conditional UPDATE before SMTP (concurrency test proves the limit cannot be exceeded), `DAILY_DELIVERY_LIMIT` (default 50) returns HTTP 429 when exhausted, definite pre-send failures release their slot while uncertain deliveries keep it, and `BATCH_THROTTLE_SECONDS`/`BATCH_PER_CANDIDATE_LIMIT` configure batch throttling and per-candidate caps. **Batch AI customization:** `customize_resumes` (off by default) lets a batch tailor each candidate's resume for its prepared drafts through the existing `customize_resume` service, recording the output path per candidate and isolating LLM/Word failures to that candidate's warnings. **Verification:** `tests/test_analytics.py` (metrics, zero-safe rates, candidate scope, HTML escaping, CSV schema/formula guards, API endpoints), `tests/test_batch.py` (dry run, candidate-specific roles/exclusions, configuration-error isolation, confirmation gate, simulated sends + throttling + dedup, real-mode block, batch API, concurrent daily-limit claims, slot release/uncertain retention, legacy-database migration, optional/isolated AI customization), and a Phase 10 end-to-end sample-data test in `tests/test_integration.py`; full suite verified with the project venv (141 passing). No LinkedIn code was modified and no real SMTP/IMAP/LLM service was contacted. Remaining external blockers are unchanged: approved LinkedIn provider credentials, Gmail App Password, LLM API keys, and Microsoft Word for live verification.
- **PDF Reference:** Section 1 (Goal 7: Analytics Reporting, p. 1), Section 3 (`analytics.py`, `analytics_report.html`, p. 3), Section 7.2 (Option 8: Automated Batch Processing, pp. 9–10).
- **Company Requirements vs. Engineering Decisions:**
  - *Company:* Generate outreach statistics and export dark-themed `analytics_report.html`; run multi-candidate batch mode iterating over all configured candidates, validating resumes, scraping/filtering per candidate, deduplicating contacted recruiters, customizing resumes, dispatching emails up to a global daily limit, and logging events.
  - *Engineering Decision:* Expose batch execution via `POST /api/pipeline/batch` and Streamlit controls with explicit `dry_run` / `confirmed` / `daily_limit` safeguards instead of an interactive terminal menu.
- **Objectives:** Complete outreach analytics, HTML export, safe batch orchestration, and full-system verification.
- **Files to Create or Modify:**
  - Create `services/analytics.py` and `routes/analytics.py` (register in `main.py`).
  - Create `services/batch_runner.py` and add `POST /api/pipeline/batch` in `routes/pipeline.py`.
  - Modify `frontend/api_client.py` and `frontend/components.py`.
- **Dependencies:** `Jinja2>=3.1.6` (installed), Phases 2–9.
- **Implementation Tasks:**
  1. Aggregate `Lead` + `OutreachHistory` funnel metrics and render dark-themed `analytics_report.html` via `Jinja2`.
  2. Implement `batch_runner.py` iterating over active `Candidate` records with daily limit enforcement, per-candidate dedup, and mock/live mode toggle.
  3. Add Streamlit analytics section, HTML report download, and batch run controls.
  4. Run full `pytest` suite and end-to-end mock verification; perform controlled live verification only where authorized credentials are available.
- **Acceptance Criteria:** Analytics match DB records, HTML exports cleanly, batch mode enforces daily caps and dedup, and all tests pass without credential/PII exposure.
- **Testing Requirements:** Integration tests for `/api/analytics`, HTML export, and `/api/pipeline/batch` (mock mode, daily cap, multi-candidate dedup).
- **External Blockers:** Company authorization/credentials for live LinkedIn, Gmail App Password, LLM API keys, and MS Word (for full live batch verification; mock-mode verification has no external blockers).

---

## First Actionable Implementation Phase

**Phase 3 (Strict C2C Filtering)** followed by **Phase 4 (Recruiter Extraction Improvements)**:
- Both are directly governed by `docs/C2C_project_documentation.pdf` (Sections 1, 4.1, 5.1, 5.2, 8.1) and require **zero external credentials, API keys, or company authorizations**.
- They resolve the primary functional contradiction in the existing codebase (`DEFAULT_C2C_KEYWORDS` currently including `"Bench"`, `"Sales"`, `"W2"`, `"Full-Time"`, and `"Hotlist"` instead of excluding bench-marketing/hotlist noise) while preserving FastAPI, Streamlit, SQLite, and `pytest`.
