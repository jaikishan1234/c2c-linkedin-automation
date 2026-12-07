"""Focused tests for Phase 8 AI resume customization.

All resumes are fictional, all LLM calls are mocked, and document conversions
are stubbed so no candidate data leaves the machine and no paid request is made.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from docx import Document
from docx.shared import Pt
from sqlalchemy.orm import Session

from database.service import create_candidate
from main import app
from routes.candidates import get_clients_dir
from routes.resumes import get_resume_output_dir
from services import customizers, llm_client, resume_customizer
from services.email_service import EmailSettings, EmailValidationError, send_email
from services.llm_client import (
    LLMConfigurationError,
    LLMResult,
    LLMSettings,
    LLMUnavailableError,
    generate_structured_json,
)
from services.resume_customizer import (
    ResumeConversionError,
    ResumeRewrite,
    ResumeValidationError,
    apply_rewrite,
    convert_docx_to_pdf,
    customize_resume,
    extract_resume_content,
    validate_rewrite,
)
from tests.conftest import ASGITestClient

SUMMARY_TEXT = "Java developer with 7 years building Spring Boot services at Northstar Systems."
PARAGRAPH_TEXTS = [
    "Led a payments platform migration to Java 17 at Northstar Systems (2021).",
    "Built REST APIs with Spring Boot and PostgreSQL for claims processing.",
]
SKILLS_TEXT = "Java, Spring Boot, PostgreSQL, Docker"

REWRITE_PAYLOAD = {
    "rewritten_summary": "Java developer with 7 years delivering Spring Boot services at Northstar Systems.",
    "rewritten_paragraphs": [
        "Led a payments platform migration to Java 17 at Northstar Systems (2021).",
        "Built REST APIs with Spring Boot and PostgreSQL for claims processing.",
    ],
    "rewritten_skills": ["Java", "Spring Boot", "PostgreSQL", "Docker"],
}


def _build_resume(path: Path) -> None:
    """Write a small fictional resume with headings, styles and a skills section."""
    document = Document()
    document.add_heading("Alex Rivera", level=1)
    document.add_paragraph("PROFESSIONAL SUMMARY")

    summary_paragraph = document.add_paragraph(SUMMARY_TEXT)
    summary_run = summary_paragraph.runs[0]
    summary_run.font.name = "Calibri"
    summary_run.font.size = Pt(11)
    summary_run.bold = True

    document.add_paragraph("PROJECT EXPERIENCE")
    for text in PARAGRAPH_TEXTS:
        document.add_paragraph(text)

    document.add_paragraph("TECHNICAL SKILLS")
    document.add_paragraph(SKILLS_TEXT)

    document.add_paragraph("EDUCATION")
    document.add_paragraph("BS Computer Science, State University (2015)")
    path.parent.mkdir(parents=True, exist_ok=True)
    document.save(str(path))


def _candidate(resume_name: str, *, customizer_key: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=1,
        slug="alex_rivera",
        name="Alex Rivera",
        primary_role="Java Developer",
        resume_candidates=[resume_name],
        customizer_key=customizer_key,
    )


def _fake_llm(payload: dict | None = None, *, provider: str = "gemini") -> LLMResult:
    active_payload = REWRITE_PAYLOAD if payload is None else payload
    return LLMResult(
        provider=provider,
        model="test-model",
        payload=active_payload,
        raw_text=json.dumps(active_payload),
    )


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    @property
    def text(self) -> str:
        return json.dumps(self._payload)

    def json(self) -> dict:
        return self._payload


def test_extract_resume_content_finds_summary_experience_and_skills(tmp_path: Path) -> None:
    resume = tmp_path / "alex_rivera_resume.docx"
    _build_resume(resume)

    content = extract_resume_content(resume)

    assert content.summary == SUMMARY_TEXT
    assert content.paragraphs == PARAGRAPH_TEXTS
    assert content.skills == ["Java", "Spring Boot", "PostgreSQL", "Docker"]
    assert len(content.skills_indices) == 1
    assert len(content.summary_indices) == 1
    assert len(content.paragraph_indices) == 2


def test_apply_rewrite_preserves_paragraph_and_run_formatting(tmp_path: Path) -> None:
    resume = tmp_path / "styled_resume.docx"
    _build_resume(resume)
    content = extract_resume_content(resume)

    document = Document(str(resume))
    original_paragraph = document.paragraphs[content.summary_indices[0]]
    original_style = original_paragraph.style.name
    original_font = original_paragraph.runs[0].font.name
    original_size = original_paragraph.runs[0].font.size
    original_bold = original_paragraph.runs[0].bold

    rewrite = ResumeRewrite(**REWRITE_PAYLOAD)
    apply_rewrite(document, content, rewrite)

    updated = document.paragraphs[content.summary_indices[0]]
    assert updated.text == rewrite.rewritten_summary
    assert updated.style.name == original_style
    assert updated.runs[0].font.name == original_font
    assert updated.runs[0].font.size == original_size
    assert updated.runs[0].bold == original_bold
    assert document.paragraphs[content.paragraph_indices[0]].text == (
        rewrite.rewritten_paragraphs[0]
    )
    # Section headings are preserved; only the content paragraphs are rewritten.
    assert document.paragraphs[content.summary_indices[0] - 1].text == "PROFESSIONAL SUMMARY"
    assert document.paragraphs[content.skills_indices[0]].text == ", ".join(
        rewrite.rewritten_skills
    )
    assert "TECHNICAL SKILLS" in [p.text for p in document.paragraphs]


def test_llm_client_falls_back_from_gemini_to_openrouter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fake_post(url: str, **_kwargs: object) -> _FakeResponse:
        calls.append(url)
        if "generativelanguage" in url:
            return _FakeResponse(500, {"error": "retired model"})
        return _FakeResponse(
            200,
            {"choices": [{"message": {"content": json.dumps(REWRITE_PAYLOAD)}}]},
        )

    monkeypatch.setattr(llm_client.requests, "post", fake_post)

    settings = LLMSettings(
        provider_order=["gemini", "openrouter"],
        gemini_api_key="fictional-key",
        gemini_model="retired-model-id",
        openrouter_api_key="fictional-key",
        openrouter_model="fallback-model-id",
    )

    result = generate_structured_json("prompt", settings=settings)

    assert result.provider == "openrouter"
    assert result.model == "fallback-model-id"
    assert result.payload == REWRITE_PAYLOAD
    assert len(calls) == 2
    assert result.attempts and result.attempts[0].startswith("gemini:")


def test_llm_client_requires_configuration_and_reports_all_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(LLMConfigurationError, match="No LLM provider is configured"):
        generate_structured_json("prompt", settings=LLMSettings(provider_order=["gemini"]))

    def fake_post(*_args: object, **_kwargs: object) -> _FakeResponse:
        return _FakeResponse(503, {"error": "upstream unavailable"})

    monkeypatch.setattr(llm_client.requests, "post", fake_post)

    settings = LLMSettings(
        provider_order=["gemini", "groq"],
        gemini_api_key="fictional-key",
        gemini_model="model-a",
        groq_api_key="fictional-key",
        groq_model="model-b",
    )
    with pytest.raises(LLMUnavailableError) as exc_info:
        generate_structured_json("prompt", settings=settings)
    assert len(exc_info.value.attempts) == 2
    assert "gemini" in str(exc_info.value)


def test_rewrite_validation_rejects_fabricated_content(tmp_path: Path) -> None:
    resume = tmp_path / "factual_resume.docx"
    _build_resume(resume)
    content = extract_resume_content(resume)

    valid = ResumeRewrite(**REWRITE_PAYLOAD)
    assert validate_rewrite(valid, content, ["Java", "Spring Boot"]) == []

    fabricated_year = ResumeRewrite(
        rewritten_summary="Java developer since 2019 delivering Spring Boot services.",
        rewritten_paragraphs=list(PARAGRAPH_TEXTS),
        rewritten_skills=list(REWRITE_PAYLOAD["rewritten_skills"]),
    )
    with pytest.raises(ResumeValidationError, match="2019"):
        validate_rewrite(fabricated_year, content, [])

    fabricated_employer = ResumeRewrite(
        rewritten_summary=REWRITE_PAYLOAD["rewritten_summary"],
        rewritten_paragraphs=[
            "Led a payments platform migration to Java 17 at Globex Corporation (2021).",
            PARAGRAPH_TEXTS[1],
        ],
        rewritten_skills=list(REWRITE_PAYLOAD["rewritten_skills"]),
    )
    with pytest.raises(ResumeValidationError, match="Globex Corporation"):
        validate_rewrite(fabricated_employer, content, [])

    fabricated_skill = ResumeRewrite(
        rewritten_summary=REWRITE_PAYLOAD["rewritten_summary"],
        rewritten_paragraphs=list(PARAGRAPH_TEXTS),
        rewritten_skills=["Java", "Kubernetes"],
    )
    with pytest.raises(ResumeValidationError, match="Kubernetes"):
        validate_rewrite(fabricated_skill, content, ["Kubernetes"])

    missing_paragraphs = ResumeRewrite(
        rewritten_summary="Summary only.",
        rewritten_paragraphs=[],
        rewritten_skills=["Java"],
    )
    with pytest.raises(ResumeValidationError, match="experience paragraphs"):
        validate_rewrite(missing_paragraphs, content, [])


def test_customize_resume_writes_new_docx_and_keeps_original(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients_dir = tmp_path / "clients"
    clients_dir.mkdir()
    output_dir = tmp_path / "scratch"
    resume = clients_dir / "alex_rivera_resume.docx"
    _build_resume(resume)
    original_bytes = resume.read_bytes()

    def fake_generate(_prompt: str, *, settings: LLMSettings | None = None) -> LLMResult:
        assert settings is None
        return _fake_llm()

    result = customize_resume(
        candidate=_candidate("alex_rivera_resume.docx"),
        job_category="Java Developer C2C",
        jd_keywords=["Java", "Spring Boot"],
        job_description="Java and Spring Boot C2C role.",
        clients_dir=clients_dir,
        output_dir=output_dir,
        llm_generate=fake_generate,
    )

    output_docx = Path(result.output_docx)
    assert output_docx.is_file()
    assert output_docx.parent == output_dir.resolve()
    assert Path(result.original_resume) == resume.resolve()
    assert resume.read_bytes() == original_bytes
    assert result.provider == "gemini"

    generated_text = "\n".join(p.text for p in Document(str(output_docx)).paragraphs)
    assert REWRITE_PAYLOAD["rewritten_summary"] in generated_text
    assert list(output_dir.glob("resume_work_*")) == []


def test_customize_resume_uses_mocked_pdf_conversions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients_dir = tmp_path / "clients"
    clients_dir.mkdir()
    output_dir = tmp_path / "scratch"
    pdf_resume = clients_dir / "alex_rivera_resume.pdf"
    pdf_resume.write_bytes(b"%PDF-1.4 fictional resume")

    calls: dict[str, tuple[Path, Path]] = {}

    def fake_pdf_to_docx(pdf_path: Path, docx_path: Path) -> Path:
        calls["pdf_to_docx"] = (pdf_path, docx_path)
        _build_resume(docx_path)
        return docx_path

    def fake_docx_to_pdf(docx_path: Path, pdf_path: Path, **_kwargs: object) -> Path:
        calls["docx_to_pdf"] = (docx_path, pdf_path)
        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        pdf_path.write_bytes(b"%PDF-1.4 compiled")
        return pdf_path

    monkeypatch.setattr(resume_customizer, "convert_pdf_to_docx", fake_pdf_to_docx)
    monkeypatch.setattr(resume_customizer, "convert_docx_to_pdf", fake_docx_to_pdf)

    result = customize_resume(
        candidate=_candidate("alex_rivera_resume.pdf"),
        clients_dir=clients_dir,
        output_dir=output_dir,
        compile_pdf=True,
        llm_generate=lambda _prompt, settings=None: _fake_llm(provider="groq"),
    )

    assert calls["pdf_to_docx"][0] == pdf_resume.resolve()
    assert Path(result.output_docx).suffix == ".docx"
    assert Path(result.output_docx).is_file()
    assert result.output_pdf is not None
    assert Path(result.output_pdf).is_file()
    assert calls["docx_to_pdf"][0] == Path(result.output_docx)
    assert list(output_dir.glob("resume_work_*")) == []


def test_docx_to_pdf_requires_word_com_capability(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(resume_customizer, "is_word_com_available", lambda: False)

    with pytest.raises(ResumeConversionError, match="Microsoft Word"):
        convert_docx_to_pdf(tmp_path / "in.docx", tmp_path / "out.pdf")


def test_pdf_resume_without_extractable_text_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients_dir = tmp_path / "clients"
    clients_dir.mkdir()
    scanned = clients_dir / "scanned_resume.pdf"
    scanned.write_bytes(b"%PDF-1.4 scanned image resume")

    converted: list[Path] = []

    def fake_pdf_to_docx(pdf_path: Path, docx_path: Path) -> Path:
        converted.append(pdf_path)
        return docx_path

    monkeypatch.setattr(resume_customizer, "convert_pdf_to_docx", fake_pdf_to_docx)
    monkeypatch.setattr(resume_customizer, "pdf_has_extractable_text", lambda _path: False)

    with pytest.raises(ResumeValidationError, match="extractable text"):
        customize_resume(
            candidate=_candidate("scanned_resume.pdf"),
            clients_dir=clients_dir,
            output_dir=tmp_path / "scratch",
            llm_generate=lambda _prompt, settings=None: _fake_llm(),
        )
    assert converted == []


def test_registered_customizer_hook_receives_validated_rewrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients_dir = tmp_path / "clients"
    clients_dir.mkdir()
    _build_resume(clients_dir / "alex_resume.docx")

    captured: dict[str, object] = {}

    def hook(document: object, content: object, rewrite: ResumeRewrite) -> list[str]:
        captured["rewrite"] = rewrite
        captured["content"] = content
        return ["custom hook applied"]

    customizers.register_customizer("fictional_template", hook)
    try:
        result = customize_resume(
            candidate=_candidate("alex_resume.docx", customizer_key="fictional_template"),
            clients_dir=clients_dir,
            output_dir=tmp_path / "scratch",
            llm_generate=lambda _prompt, settings=None: _fake_llm(),
        )
    finally:
        customizers.unregister_customizer("fictional_template")

    assert customizers.get_customizer("fictional_template") is None
    captured_rewrite = captured["rewrite"]
    assert isinstance(captured_rewrite, ResumeRewrite)
    assert captured_rewrite.rewritten_summary == REWRITE_PAYLOAD["rewritten_summary"]
    assert "custom hook applied" in result.warnings
    # The hook replaced the standard rewrite, so the original text is unchanged.
    text = "\n".join(p.text for p in Document(result.output_docx).paragraphs)
    assert SUMMARY_TEXT in text


def test_customize_resume_api_returns_review_payload_and_404(
    api_client: ASGITestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients_dir = tmp_path / "clients"
    clients_dir.mkdir()
    output_dir = tmp_path / "scratch"
    output_dir.mkdir()
    _build_resume(clients_dir / "alex_resume.docx")

    app.dependency_overrides[get_clients_dir] = lambda: clients_dir
    app.dependency_overrides[get_resume_output_dir] = lambda: output_dir
    try:
        create_resp = api_client.post(
            "/api/candidates",
            json_body={
                "slug": "alex_rivera",
                "name": "Alex Rivera",
                "email": "alex.rivera@fictional.example",
                "primary_role": "Java Developer",
                "resume_candidates": ["alex_resume.docx"],
            },
        )
        assert create_resp.status_code == 201
        candidate_id = create_resp.json()["id"]

        monkeypatch.setattr(
            resume_customizer,
            "generate_structured_json",
            lambda _prompt, settings=None: _fake_llm(provider="openrouter"),
        )

        customize_resp = api_client.post(
            "/api/resumes/customize",
            json_body={
                "candidate_id": candidate_id,
                "job_category": "Java Developer C2C",
                "jd_keywords": ["Java", "Spring Boot"],
            },
        )
        assert customize_resp.status_code == 200
        data = customize_resp.json()
        assert data["provider"] == "openrouter"
        assert Path(data["output_docx"]).is_file()
        assert data["source_summary"] == SUMMARY_TEXT
        assert data["rewritten_summary"] == REWRITE_PAYLOAD["rewritten_summary"]
        assert data["rewritten_paragraphs"] == REWRITE_PAYLOAD["rewritten_paragraphs"]

        missing_candidate = api_client.post(
            "/api/resumes/customize",
            json_body={"candidate_id": 99999},
        )
        assert missing_candidate.status_code == 404
    finally:
        app.dependency_overrides.pop(get_clients_dir, None)
        app.dependency_overrides.pop(get_resume_output_dir, None)


def test_customized_pdf_can_be_attached_from_resume_output_dir(tmp_path: Path) -> None:
    output_dir = tmp_path / "scratch"
    output_dir.mkdir()
    pdf_path = output_dir / "alex_rivera_Resume_1700000000.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 tailored resume")
    settings = EmailSettings(mock_mode=True, smtp_enabled=False)

    result = send_email(
        recipient="recruiter@acme-staffing.com",
        subject="Java C2C",
        body="Hello",
        confirmed=True,
        settings=settings,
        attachment_path=str(pdf_path),
        attachment_candidate_name="Alex Rivera",
        resume_output_dir=output_dir,
    )
    assert result.status == "mock_sent"
    assert result.attachment_filename is not None
    assert result.attachment_filename.startswith("Alex_Rivera_Resume_")

    outside_pdf = tmp_path / "outside.pdf"
    outside_pdf.write_bytes(b"%PDF-1.4 outside")
    with pytest.raises(EmailValidationError):
        send_email(
            recipient="recruiter@acme-staffing.com",
            subject="Java C2C",
            body="Hello",
            confirmed=True,
            settings=settings,
            attachment_path=str(outside_pdf),
            resume_output_dir=output_dir,
        )


def test_create_candidate_with_resume_used_by_customizer(temp_db_session: Session, tmp_path: Path) -> None:
    clients_dir = tmp_path / "clients"
    clients_dir.mkdir()
    _build_resume(clients_dir / "alex_resume.docx")

    candidate = create_candidate(
        temp_db_session,
        {
            "slug": "alex_rivera",
            "name": "Alex Rivera",
            "email": "alex.rivera@fictional.example",
            "primary_role": "Java Developer",
            "resume_candidates": ["alex_resume.docx"],
        },
        clients_dir=clients_dir,
    )

    result = customize_resume(
        candidate=candidate,
        clients_dir=clients_dir,
        output_dir=tmp_path / "scratch",
        llm_generate=lambda _prompt, settings=None: _fake_llm(),
    )

    assert result.candidate_id == candidate.id
    assert result.candidate_name == "Alex Rivera"
    assert Path(result.output_docx).is_file()
