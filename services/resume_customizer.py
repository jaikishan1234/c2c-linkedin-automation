"""AI resume customization with style-preserving DOCX rewrites and PDF conversion.

Pipeline (company spec section 5.3):

1. Validate the candidate resume path (reusing ``validate_resume_paths``).
2. Convert PDF -> DOCX with ``pdf2docx`` when the source resume is a PDF.
3. Extract the professional summary, project/experience paragraphs and skills.
4. Ask the configured LLM chain for structured JSON.
5. Validate the JSON and reject any content that could fabricate facts.
6. Overwrite text run-by-run so fonts, colors and paragraph styles survive.
7. Optionally compile DOCX -> PDF through Microsoft Word COM (``docx2pdf``),
   serialized by ``services.lock_util``.

Originals in ``clients/`` are only ever read; tailored copies are written to the
protected ``scratch/`` output directory.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable, Sequence
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from docx import Document
from docx.document import Document as DocxDocument
from docx.text.paragraph import Paragraph
from pydantic import BaseModel, Field, ValidationError

from database.service import DEFAULT_CLIENTS_DIR, CandidateValidationError, validate_resume_paths
from services.customizers import get_customizer
from services.extraction import JD_KEYWORDS
from services.llm_client import (
    LLMResult,
    LLMSettings,
    generate_structured_json,
)
from services.lock_util import serialized_word_com

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "scratch"
WORD_COM_LOCK_PATH = DEFAULT_OUTPUT_DIR / ".word_com.lock"
MAX_JOB_DESCRIPTION_CHARS = 4000
SUPPORTED_INPUT_EXTENSIONS = {".docx", ".pdf"}

SUMMARY_HEADINGS = frozenset(
    {
        "PROFESSIONAL SUMMARY",
        "SUMMARY",
        "PROFILE",
        "PROFESSIONAL PROFILE",
        "CAREER SUMMARY",
        "OBJECTIVE",
        "CAREER OBJECTIVE",
        "ABOUT",
        "ABOUT ME",
    }
)
SKILLS_HEADINGS = frozenset(
    {
        "TECHNICAL SKILLS",
        "SKILLS",
        "CORE COMPETENCIES",
        "CORE SKILLS",
        "TECHNOLOGIES",
        "TECHNICAL EXPERTISE",
        "TECHNICAL PROFICIENCIES",
    }
)
EXPERIENCE_HEADINGS = frozenset(
    {
        "PROJECT EXPERIENCE",
        "PROJECTS",
        "EXPERIENCE",
        "PROFESSIONAL EXPERIENCE",
        "WORK EXPERIENCE",
        "WORK HISTORY",
        "PROJECTS & EXPERIENCE",
    }
)
OTHER_HEADINGS = frozenset(
    {
        "EDUCATION",
        "CERTIFICATIONS",
        "CERTIFICATES",
        "LICENSES",
        "AWARDS",
        "PUBLICATIONS",
        "LANGUAGES",
        "INTERESTS",
        "REFERENCES",
        "ACHIEVEMENTS",
        "TRAINING",
        "VOLUNTEER EXPERIENCE",
        "ADDITIONAL INFORMATION",
        "CONTACT",
        "CONTACT INFORMATION",
        "PERSONAL INFORMATION",
    }
)
ALL_HEADINGS = SUMMARY_HEADINGS | SKILLS_HEADINGS | EXPERIENCE_HEADINGS | OTHER_HEADINGS

_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_ACRONYM_RE = re.compile(r"\b[A-Z]{2,10}\b")
_EMPLOYER_RE = re.compile(r"\bat[ \t]+((?:[A-Z][A-Za-z0-9&'-]*[ \t]+){0,3}[A-Z][A-Za-z0-9&'-]*)")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#.\-]*")
_SKILL_SPLIT_RE = re.compile(r"[,;|•·]|\s+-\s+|\n")


class ResumeCustomizationError(Exception):
    """Base class for resume customization failures."""


class ResumeValidationError(ResumeCustomizationError):
    """Raised when input documents or generated content fail validation."""


class ResumeConversionError(ResumeCustomizationError):
    """Raised when DOCX/PDF conversion is unavailable or fails."""


class ResumeContent(BaseModel):
    """Extracted resume sections and the paragraph indexes they came from."""

    docx_path: str
    source_extension: str = ".docx"
    summary: str | None = None
    summary_indices: list[int] = Field(default_factory=list)
    paragraphs: list[str] = Field(default_factory=list)
    paragraph_indices: list[int] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    skills_indices: list[int] = Field(default_factory=list)
    skills_cell: list[int] | None = None


class ResumeRewrite(BaseModel):
    """Structured JSON returned by the LLM for a single resume."""

    rewritten_summary: str = ""
    rewritten_paragraphs: list[str] = Field(default_factory=list)
    rewritten_skills: list[str] = Field(default_factory=list)


class ResumeCustomizationResult(BaseModel):
    """Outcome of a successful customization, including the review diff."""

    candidate_id: int | None = None
    candidate_name: str = ""
    original_resume: str
    output_docx: str
    output_pdf: str | None = None
    provider: str
    model: str
    job_category: str | None = None
    jd_keywords: list[str] = Field(default_factory=list)
    source_summary: str | None = None
    source_paragraphs: list[str] = Field(default_factory=list)
    source_skills: list[str] = Field(default_factory=list)
    rewritten_summary: str = ""
    rewritten_paragraphs: list[str] = Field(default_factory=list)
    rewritten_skills: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def default_output_dir() -> Path:
    """Return the protected output directory (``RESUME_OUTPUT_DIR`` override)."""
    raw = os.getenv("RESUME_OUTPUT_DIR", "").strip()
    if not raw:
        return DEFAULT_OUTPUT_DIR
    candidate = Path(raw)
    return candidate if candidate.is_absolute() else (PROJECT_ROOT / candidate).resolve()


def _resolve_under_root(candidate_path: Path, root: Path) -> Path:
    if candidate_path.is_absolute():
        return candidate_path.resolve()
    if candidate_path.parts and candidate_path.parts[0].lower() == root.name.lower():
        return (root.parent / candidate_path).resolve()
    return (root / candidate_path).resolve()


def _normalize_heading(text: str) -> str:
    cleaned = " ".join(text.strip().rstrip(":").split())
    return cleaned.upper()


def _heading_key(text: str) -> str | None:
    normalized = _normalize_heading(text)
    return normalized if normalized in ALL_HEADINGS else None


def _is_section_divider(paragraph: Paragraph) -> bool:
    if _heading_key(paragraph.text):
        return True
    style_name = getattr(getattr(paragraph, "style", None), "name", "") or ""
    return style_name.lower().startswith("heading")


def _find_heading(paragraphs: Sequence[Paragraph], headings: frozenset[str]) -> int | None:
    for index, paragraph in enumerate(paragraphs):
        key = _heading_key(paragraph.text)
        if key and key in headings:
            return index
    return None


def _collect_region(paragraphs: Sequence[Paragraph], start_index: int | None) -> list[int]:
    if start_index is None:
        return []
    indices: list[int] = []
    for index in range(start_index + 1, len(paragraphs)):
        paragraph = paragraphs[index]
        if _is_section_divider(paragraph):
            break
        if paragraph.text.strip():
            indices.append(index)
    return indices


def _split_skills(raw_text: str) -> list[str]:
    skills: list[str] = []
    for part in _SKILL_SPLIT_RE.split(raw_text):
        cleaned = " ".join(part.split()).strip(" .")
        if cleaned and cleaned not in skills:
            skills.append(cleaned)
    return skills


def _find_skills_table_cell(document: DocxDocument) -> tuple[list[int] | None, str]:
    for table_index, table in enumerate(document.tables):
        for row_index, row in enumerate(table.rows):
            cells = row.cells
            if len(cells) < 2:
                continue
            if _normalize_heading(cells[0].text) in SKILLS_HEADINGS:
                return [table_index, row_index, 1], cells[1].text
    return None, ""


def _document_text(document: DocxDocument) -> str:
    parts = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells)
    return "\n".join(parts)


def extract_resume_content(docx_path: Path, *, source_extension: str = ".docx") -> ResumeContent:
    """Extract summary, experience paragraphs and skills from a DOCX resume."""
    try:
        document = Document(str(docx_path))
    except Exception as exc:  # python-docx raises PackageNotFoundError and friends
        raise ResumeValidationError(f"Could not open DOCX resume '{docx_path.name}': {exc}") from exc

    paragraphs = list(document.paragraphs)
    summary_index = _find_heading(paragraphs, SUMMARY_HEADINGS)
    skills_index = _find_heading(paragraphs, SKILLS_HEADINGS)
    experience_index = _find_heading(paragraphs, EXPERIENCE_HEADINGS)

    summary_indices = _collect_region(paragraphs, summary_index)
    paragraph_indices = _collect_region(paragraphs, experience_index)

    skills: list[str] = []
    skills_indices: list[int] = []
    skills_cell: list[int] | None = None
    if skills_index is not None:
        skills_indices = _collect_region(paragraphs, skills_index)
        skills = _split_skills(" ".join(paragraphs[i].text for i in skills_indices))
    if not skills:
        skills_cell, table_text = _find_skills_table_cell(document)
        if table_text:
            skills = _split_skills(table_text)

    content = ResumeContent(
        docx_path=str(docx_path),
        source_extension=source_extension,
        summary=" ".join(paragraphs[i].text.strip() for i in summary_indices) or None,
        summary_indices=summary_indices,
        paragraphs=[paragraphs[i].text.strip() for i in paragraph_indices],
        paragraph_indices=paragraph_indices,
        skills=skills,
        skills_indices=skills_indices,
        skills_cell=skills_cell,
    )
    if not content.summary and not content.paragraphs and not content.skills:
        raise ResumeValidationError(
            "Could not locate a summary, project/experience section, or skills section in "
            f"'{docx_path.name}'. Add a customizer hook for this resume template."
        )
    return content


def build_customization_prompt(
    content: ResumeContent,
    *,
    candidate_name: str,
    primary_role: str | None = None,
    job_category: str | None = None,
    location: str | None = None,
    jd_keywords: Sequence[str] = (),
    job_description: str | None = None,
) -> str:
    """Build the anti-fabrication prompt requesting the structured JSON rewrite."""
    numbered_paragraphs = "\n".join(
        f"{index + 1}. {text}" for index, text in enumerate(content.paragraphs)
    ) or "(no project/experience paragraphs found)"
    keyword_text = ", ".join(jd_keywords) or "(none supplied)"
    description = (job_description or "").strip()[:MAX_JOB_DESCRIPTION_CHARS] or "(not provided)"

    return f"""You are tailoring an existing resume for one job description.

HARD FACTS RULES (violations make the whole response unusable):
- Never invent or change employers, job titles, employment dates, degrees, certifications,
  metrics, percentages, locations, or contact details.
- Never add technologies, tools, or skills that are not already in the candidate's resume.
- You may re-order, re-word, and re-emphasize existing facts to match the job description,
  but you may not add any new fact.
- Keep exactly {len(content.paragraphs)} experience paragraphs, in the same order, so each
  rewritten paragraph replaces the original paragraph with the same number.
- Only mention a job-description technology if the candidate's resume already mentions it.

CANDIDATE: {candidate_name}
PRIMARY ROLE: {primary_role or '(unspecified)'}
TARGET JOB CATEGORY: {job_category or '(unspecified)'}
TARGET LOCATION: {location or '(unspecified)'}
JOB-DESCRIPTION KEYWORDS: {keyword_text}

JOB DESCRIPTION (truncated):
{description}

CURRENT SUMMARY:
{content.summary or '(none)'}

CURRENT EXPERIENCE PARAGRAPHS:
{numbered_paragraphs}

CURRENT SKILLS:
{', '.join(content.skills) or '(none)'}

Respond with a single JSON object only, no prose and no markdown, using exactly these keys:
{{
  "rewritten_summary": "rewritten professional summary using only existing facts",
  "rewritten_paragraphs": ["rewritten version of paragraph 1", "rewritten version of paragraph 2"],
  "rewritten_skills": ["existing skill", "existing skill"]
}}
"rewritten_paragraphs" must contain exactly {len(content.paragraphs)} items."""


def _parse_rewrite(payload: dict[str, Any]) -> ResumeRewrite:
    try:
        rewrite = ResumeRewrite.model_validate(payload)
    except ValidationError as exc:
        raise ResumeValidationError(
            f"LLM response did not match the expected JSON schema: {exc}"
        ) from exc

    cleaned = ResumeRewrite(
        rewritten_summary=" ".join(rewrite.rewritten_summary.split()),
        rewritten_paragraphs=[" ".join(item.split()) for item in rewrite.rewritten_paragraphs],
        rewritten_skills=[" ".join(item.split()) for item in rewrite.rewritten_skills],
    )
    if not cleaned.rewritten_summary and not cleaned.rewritten_paragraphs and not cleaned.rewritten_skills:
        raise ResumeValidationError("LLM response contained no usable rewrite content.")
    return cleaned


def _content_source_text(content: ResumeContent) -> str:
    return "\n".join(
        part
        for part in [content.summary or "", *content.paragraphs, *content.skills]
        if part.strip()
    )


def _vocabulary(text: str) -> set[str]:
    words = {word.lower() for word in _WORD_RE.findall(text)}
    return {word.strip(".-'") for word in words if word.strip(".-'")}


def _fabrication_violations(
    generated_text: str,
    *,
    source_text: str,
    jd_keywords: Sequence[str],
) -> list[str]:
    violations: list[str] = []
    source_lower = source_text.lower()
    vocabulary = _vocabulary(source_text)

    source_years = set(_YEAR_RE.findall(source_text))
    for year in sorted(set(_YEAR_RE.findall(generated_text)) - source_years):
        violations.append(f"introduced employment/education year {year}")

    for acronym in sorted(set(_ACRONYM_RE.findall(generated_text))):
        if acronym.lower() not in vocabulary:
            violations.append(f"introduced technology/acronym '{acronym}'")

    for match in _EMPLOYER_RE.finditer(generated_text):
        phrase = match.group(1).strip()
        tokens = [token for token in _WORD_RE.findall(phrase) if len(token) > 1]
        missing = [token for token in tokens if token.lower() not in vocabulary]
        if missing:
            violations.append(f"introduced employer-like name '{phrase}'")

    for keyword in jd_keywords:
        cleaned = keyword.strip()
        if len(cleaned) < 3:
            continue
        if cleaned.lower() in generated_text.lower() and cleaned.lower() not in source_lower:
            violations.append(
                f"added job-description skill '{cleaned}' that is not present in the resume"
            )

    for keyword in JD_KEYWORDS:
        cleaned = keyword.strip()
        if len(cleaned) < 3:
            continue
        if cleaned.lower() in generated_text.lower() and cleaned.lower() not in source_lower:
            violations.append(
                f"added technology '{cleaned}' that is not present in the resume"
            )

    return violations


def validate_rewrite(
    rewrite: ResumeRewrite,
    content: ResumeContent,
    jd_keywords: Sequence[str] = (),
) -> list[str]:
    """Validate the structured rewrite, refusing to touch the document on failure."""
    warnings: list[str] = []

    if content.summary and not rewrite.rewritten_summary:
        raise ResumeValidationError("LLM response omitted rewritten_summary for a resume with a summary.")
    if len(rewrite.rewritten_paragraphs) != len(content.paragraphs):
        raise ResumeValidationError(
            f"LLM returned {len(rewrite.rewritten_paragraphs)} experience paragraphs but the "
            f"resume has {len(content.paragraphs)}; refusing to modify the document."
        )
    if content.skills and not rewrite.rewritten_skills:
        raise ResumeValidationError("LLM response omitted rewritten_skills for a resume with a skills section.")

    generated_text = "\n".join(
        [rewrite.rewritten_summary, *rewrite.rewritten_paragraphs, *rewrite.rewritten_skills]
    )
    violations = _fabrication_violations(
        generated_text,
        source_text=_content_source_text(content),
        jd_keywords=jd_keywords,
    )

    source_lower = _content_source_text(content).lower()
    for skill in rewrite.rewritten_skills:
        if skill.lower() not in source_lower:
            violations.append(f"added skill '{skill}' that is not present in the resume")

    if violations:
        raise ResumeValidationError(
            "Generated resume content may fabricate candidate facts: " + "; ".join(violations)
        )

    if content.skills and len(rewrite.rewritten_skills) < len(content.skills):
        warnings.append(
            f"Skills list shrank from {len(content.skills)} to {len(rewrite.rewritten_skills)} entries."
        )
    return warnings


def _replace_paragraph_text(paragraph: Paragraph, new_text: str) -> None:
    """Replace paragraph text while keeping paragraph and first-run formatting."""
    runs = paragraph.runs
    if not runs:
        paragraph.add_run(new_text)
        return
    runs[0].text = new_text
    for run in runs[1:]:
        run.text = ""


def _replace_cell_text(cell: object, new_text: str) -> None:
    paragraphs = getattr(cell, "paragraphs", None) or []
    if not paragraphs:
        return
    _replace_paragraph_text(paragraphs[0], new_text)
    for paragraph in paragraphs[1:]:
        _replace_paragraph_text(paragraph, "")


def apply_rewrite(
    document: DocxDocument,
    content: ResumeContent,
    rewrite: ResumeRewrite,
) -> list[str]:
    """Apply the validated rewrite in place, preserving styles wherever practical."""
    warnings: list[str] = []
    paragraphs = list(document.paragraphs)

    if content.summary_indices and rewrite.rewritten_summary:
        _replace_paragraph_text(paragraphs[content.summary_indices[0]], rewrite.rewritten_summary)
        for index in content.summary_indices[1:]:
            _replace_paragraph_text(paragraphs[index], "")
        if len(content.summary_indices) > 1:
            warnings.append(
                "Summary spanned multiple paragraphs; extra paragraphs were cleared to keep layout."
            )

    for position, index in enumerate(content.paragraph_indices):
        if position >= len(rewrite.rewritten_paragraphs):
            break
        _replace_paragraph_text(paragraphs[index], rewrite.rewritten_paragraphs[position])

    if rewrite.rewritten_skills:
        skills_text = ", ".join(rewrite.rewritten_skills)
        if content.skills_indices:
            _replace_paragraph_text(paragraphs[content.skills_indices[0]], skills_text)
            for index in content.skills_indices[1:]:
                _replace_paragraph_text(paragraphs[index], "")
        elif content.skills_cell is not None:
            table_index, row_index, cell_index = content.skills_cell
            try:
                cell = document.tables[table_index].rows[row_index].cells[cell_index]
            except IndexError:  # pragma: no cover - defensive
                warnings.append("Skills table cell could not be located; skills were left unchanged.")
            else:
                _replace_cell_text(cell, skills_text)
        else:
            warnings.append("No skills section was found; rewritten skills were not written.")

    return warnings


def pdf_has_extractable_text(pdf_path: Path, *, min_chars: int = 20) -> bool | None:
    """Return True/False when ``pypdf`` can inspect the PDF, or None if unavailable.

    Scanned image resumes produce empty DOCX conversions, so they are rejected
    before any LLM call instead of producing an empty tailored resume.
    """
    if find_spec("pypdf") is None:
        return None
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(pdf_path))
        extracted = "".join((page.extract_text() or "") for page in reader.pages)
    except Exception:  # pragma: no cover - malformed or encrypted PDFs
        return None
    return len(extracted.strip()) >= min_chars


def pdf_docx_conversion_available() -> bool:
    """Return True when the optional ``pdf2docx`` package is importable."""
    return find_spec("pdf2docx") is not None


def is_word_com_available() -> bool:
    """Return True when Word COM PDF compilation is possible on this machine."""
    if os.name != "nt":
        return False
    return find_spec("docx2pdf") is not None and find_spec("win32com") is not None


def convert_pdf_to_docx(pdf_path: Path, docx_path: Path) -> Path:
    """Convert a PDF resume into a DOCX file with ``pdf2docx``."""
    if not pdf_docx_conversion_available():
        raise ResumeConversionError(
            "PDF resumes require the 'pdf2docx' package (add pdf2docx to requirements.txt "
            "and install it in the project virtual environment)."
        )
    docx_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from pdf2docx import Converter

        converter = Converter(str(pdf_path))
        try:
            converter.convert(str(docx_path))
        finally:
            converter.close()
    except ResumeConversionError:
        raise
    except Exception as exc:
        raise ResumeConversionError(f"PDF to DOCX conversion failed: {exc}") from exc

    if not docx_path.is_file():
        raise ResumeConversionError("PDF to DOCX conversion produced no output file.")
    return docx_path


def convert_docx_to_pdf(
    docx_path: Path,
    pdf_path: Path,
    *,
    lock_path: Path | None = None,
) -> Path:
    """Compile a DOCX into a PDF through Microsoft Word COM, serialized by a lock.

    Word is closed by ``docx2pdf``/``win32com`` itself; this project never kills
    unrelated WINWORD processes.
    """
    if not is_word_com_available():
        raise ResumeConversionError(
            "DOCX to PDF compilation requires Windows, Microsoft Word, and the 'docx2pdf' "
            "and 'pywin32' packages."
        )
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from docx2pdf import convert

        with serialized_word_com(lock_path or WORD_COM_LOCK_PATH):
            convert(str(docx_path), str(pdf_path))
    except ResumeConversionError:
        raise
    except Exception as exc:
        raise ResumeConversionError(f"DOCX to PDF compilation failed: {exc}") from exc

    if not pdf_path.is_file():
        raise ResumeConversionError("DOCX to PDF compilation produced no output file.")
    return pdf_path


def _unique_output_path(output_dir: Path, candidate_slug: str, suffix: str) -> Path:
    stamp = int(time.time())
    base = f"{candidate_slug or 'candidate'}_Resume_{stamp}"
    candidate = output_dir / f"{base}{suffix}"
    counter = 1
    while candidate.exists():
        candidate = output_dir / f"{base}_{counter}{suffix}"
        counter += 1
    return candidate


def customize_resume(
    *,
    candidate: Any,
    resume_path: str | None = None,
    job_category: str | None = None,
    location: str | None = None,
    jd_keywords: Sequence[str] | None = None,
    job_description: str | None = None,
    clients_dir: Path | None = None,
    output_dir: Path | None = None,
    compile_pdf: bool = False,
    llm_settings: LLMSettings | None = None,
    llm_generate: Callable[..., LLMResult] | None = None,
) -> ResumeCustomizationResult:
    """Tailor a candidate resume against a job description and save a new copy."""
    resume_candidates = list(getattr(candidate, "resume_candidates", None) or [])
    selected = (resume_path or (resume_candidates[0] if resume_candidates else "") or "").strip()
    if not selected:
        raise ResumeValidationError(
            "No resume is configured for this candidate. Add a DOCX or PDF resume path first."
        )

    clients_root = (clients_dir or DEFAULT_CLIENTS_DIR).resolve()
    try:
        validated = validate_resume_paths([selected], clients_dir=clients_root)
    except CandidateValidationError as exc:
        raise ResumeValidationError(str(exc)) from exc
    source_path = _resolve_under_root(Path(validated[0]), clients_root)
    if source_path.suffix.lower() not in SUPPORTED_INPUT_EXTENSIONS:
        raise ResumeValidationError(
            f"Unsupported resume format '{source_path.suffix}'. Only .docx and .pdf are supported."
        )

    out_dir = (output_dir or default_output_dir()).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="resume_work_", dir=out_dir))

    try:
        docx_source = source_path
        if source_path.suffix.lower() == ".pdf":
            if pdf_has_extractable_text(source_path) is False:
                raise ResumeValidationError(
                    "The PDF resume contains no extractable text (it may be a scanned image). "
                    "Provide a DOCX resume or run OCR first."
                )
            docx_source = convert_pdf_to_docx(source_path, work_dir / f"{source_path.stem}.docx")

        content = extract_resume_content(docx_source, source_extension=source_path.suffix.lower())

        keywords = [item.strip() for item in (jd_keywords or []) if item.strip()]
        prompt = build_customization_prompt(
            content,
            candidate_name=getattr(candidate, "name", "") or "",
            primary_role=getattr(candidate, "primary_role", None),
            job_category=job_category,
            location=location,
            jd_keywords=keywords,
            job_description=job_description,
        )

        generator = llm_generate or generate_structured_json
        llm_result = generator(prompt, settings=llm_settings)
        rewrite = _parse_rewrite(llm_result.payload)
        warnings = validate_rewrite(rewrite, content, keywords)

        document = Document(str(docx_source))
        hook = get_customizer(getattr(candidate, "customizer_key", None))
        if hook is not None:
            warnings.extend(hook(document, content, rewrite) or [])
        else:
            warnings.extend(apply_rewrite(document, content, rewrite))

        slug = (getattr(candidate, "slug", "") or "candidate").strip().lower()
        output_docx = _unique_output_path(out_dir, slug, ".docx")
        if output_docx.resolve() == source_path.resolve():  # pragma: no cover - defensive
            raise ResumeCustomizationError("Refusing to overwrite the original resume file.")
        document.save(str(output_docx))

        output_pdf: Path | None = None
        if compile_pdf:
            output_pdf = convert_docx_to_pdf(output_docx, output_docx.with_suffix(".pdf"))

        logger.info(
            "Resume customized | candidate=%s | provider=%s | output=%s",
            getattr(candidate, "slug", "candidate"),
            llm_result.provider,
            output_docx.name,
        )
        return ResumeCustomizationResult(
            candidate_id=getattr(candidate, "id", None),
            candidate_name=getattr(candidate, "name", "") or "",
            original_resume=str(source_path),
            output_docx=str(output_docx),
            output_pdf=str(output_pdf) if output_pdf else None,
            provider=llm_result.provider,
            model=llm_result.model,
            job_category=job_category,
            jd_keywords=keywords,
            source_summary=content.summary,
            source_paragraphs=content.paragraphs,
            source_skills=content.skills,
            rewritten_summary=rewrite.rewritten_summary,
            rewritten_paragraphs=rewrite.rewritten_paragraphs,
            rewritten_skills=rewrite.rewritten_skills,
            warnings=warnings,
        )
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
