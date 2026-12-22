"""Build immutable, source-grounded application previews and download files."""

from base64 import b64encode
from hashlib import sha256
import json
import re
from uuid import UUID

from app.services.application_layout import ApplicationDocumentError as ApplicationDocumentError, render_pair
from app.services.application_tailoring import TailoringChoices, tailored_rows
from app.services.candidate_resume import CandidateResume, candidate_resume

TEMPLATE_VERSION = "engineering-a4-v3"

FILES = {
    "resume.pdf": ("application/pdf", "resume_pdf"),
    "resume.docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "resume_docx"),
    "cover-letter.pdf": ("application/pdf", "cover_letter_pdf"),
    "cover-letter.docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "cover_letter_docx"),
}


def terms(text: str) -> set[str]:
    return set(re.findall(r"[a-z][a-z0-9+#]{1,30}", text.casefold()))


def source_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip() and "@" not in line]


def profile_highlights(text: str) -> dict[str, list[str]]:
    candidate = candidate_resume(text)
    return {key: lines[:2] for key, lines in (
        ("Skills", [line for _, line in candidate.skills if len(line) <= 180]),
        ("Work experience", [value for entry in candidate.experience
                             for value in (entry.title, *(detail for _, detail in entry.details)) if len(value) <= 180]),
        ("Projects", [entry.title for entry in candidate.projects]),
    ) if lines}


def build_package(master_id: UUID, resume: str, posting: dict, *, relevant: set[str], gaps: list[str],
                  candidate: CandidateResume | None = None, choices: TailoringChoices | None = None) -> dict:
    if not resume.strip() or len(resume) > 36_000 or len(resume.splitlines()) > 280:
        raise ApplicationDocumentError("generation_limit", "The extracted resume exceeds the document generation limit.")
    candidate = candidate if candidate is not None else candidate_resume(resume)
    if not candidate.name:
        raise ApplicationDocumentError("candidate_name", "A candidate name could not be read from the resume header.")
    metadata = posting["metadata"]
    title, employer = metadata["job_title"], metadata["company_name"]
    for compact in range(3):
        resume_rows, matching_letter = tailored_rows(candidate, title=title, company=employer,
                                                 relevance=relevant, compact=compact, choices=choices,
                                                 description=posting.get("description", ""))
        if compact == 0:
            full_letter = matching_letter
        try:
            resume_pdf, resume_docx = render_pair(resume_rows)
        except ApplicationDocumentError as error:
            if error.code != "one_page_limit" or compact == 2:
                raise
        else:
            break
    try:
        letter_rows = full_letter
        letter_pdf, letter_docx = render_pair(letter_rows)
    except ApplicationDocumentError as error:
        if error.code != "one_page_limit":
            raise
        _, letter_rows = tailored_rows(candidate, title=title, company=employer, relevance=relevant,
                                       compact=2, choices=choices, description=posting.get("description", ""))
        letter_pdf, letter_docx = render_pair(letter_rows)

    def preview(rows):
        return [{"kind": line.kind, "spans": [{"text": part.text, "url": part.url, "bold": part.bold} for part in line.spans]}
                for line in rows]

    rendered = {line.text.removeprefix("• ") for line in (*resume_rows, *letter_rows)}
    authored = bool(choices and rendered.intersection(
        (choices.summary, *choices.letter_paragraphs, *(value for _, value in choices.bullets))))
    project_start = next((index for index, line in enumerate(resume_rows)
                          if line.kind == "section" and line.text == "Projects"), None)
    project = resume_rows[project_start + 1].spans[0].text if project_start is not None else ""
    explanation = (f"The draft highlights work on {project} because it overlaps with work described in the listing."
                   if project else "The draft emphasizes experience that overlaps with the role’s stated responsibilities.")
    package = {
        "master_id": str(master_id), "source_hash": posting["content_hash"], "company": employer, "title": title,
        "location": metadata["location_text"], "destination": metadata["apply_url"] or metadata["source_url"],
        "listing_url": metadata["source_url"], "source_key": posting["source_key"],
        "external_job_id": posting["external_job_id"], "checked_at": posting["retrieved_at"],
        "source_name": metadata.get("source_name"), "expires_at": metadata.get("expires_at"),
        "relevance": sorted(relevant)[:8], "gaps": gaps,
        "relevance_explanation": explanation,
        "tailoring_mode": "ai_tailored" if authored else "ai_assisted" if choices else "deterministic",
        "template_version": TEMPLATE_VERSION,
        "profile_links": candidate.profiles,
        "project_links": {item.title: item.repo for item in candidate.projects if item.repo},
        "resume_text": "\n".join(line.text for line in resume_rows),
        "cover_letter_text": "\n\n".join(line.text for line in letter_rows),
        "resume_preview": preview(resume_rows), "cover_letter_preview": preview(letter_rows),
    }
    stable = {key: value for key, value in package.items() if key != "checked_at"}
    package["basis"] = sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()
    package["files"] = {key: b64encode(binary).decode("ascii") for key, binary in (
        ("resume_pdf", resume_pdf), ("resume_docx", resume_docx),
        ("cover_letter_pdf", letter_pdf), ("cover_letter_docx", letter_docx),
    )}
    return package
