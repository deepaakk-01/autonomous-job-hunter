from base64 import b64decode
from contextlib import contextmanager
from io import BytesIO
from uuid import uuid4

from docx import Document
from pypdf import PdfReader
import pytest

from app.services.ai_tailoring import choose_evidence, grounded_sentence
from app.services.application_documents import ApplicationDocumentError, build_package
from app.services.application_tailoring import concepts, candidate_concepts
from app.services.candidate_resume import SourceLink, candidate_resume, qualifications
from app.services.hunt_eligibility import location_gaps
from app.services.external_execution import Blocker, ExecutionDenied

EARLY_RESUME = """Avery Example
avery@example.com / +91 98765 43210
Location: Bengaluru, India
Projects
Document Retrieval Assistant
Technologies: Python, LangGraph, FAISS
• Built a document retrieval assistant with a FAISS index and semantic search.
• Integrated LangGraph routing and tool calling for document questions.
• Tested retrieval behavior on a set of sample documents.
Inventory API
Technologies: Python, FastAPI, PostgreSQL
• Built a REST API for inventory updates and stock checks.
• Wrote pytest integration tests for REST API validation and database updates.
• Implemented SQL queries for searching inventory records.
Technical Skills
Languages: Python, SQL
Frameworks: LangGraph, FastAPI, pytest
Databases and search: PostgreSQL, FAISS
Education
BSc in Computer Science, Example Institute
"""
LINKS = (
    SourceLink("https://www.linkedin.com/in/avery-example", "LinkedIn"),
    SourceLink("https://github.com/avery-example", "GitHub"),
    SourceLink("https://github.com/avery-example/document-retrieval-assistant", "Document Retrieval Assistant"),
    SourceLink("https://github.com/avery-example/inventory-api", "Inventory API"),
    SourceLink("https://portfolio.example.com", "Portfolio"),
)
EXPERIENCED_RESUME = """Jordan Example
jordan@example.com
Location: London, United Kingdom
Professional Experience
Backend Developer at Example Services
March 2019 to October 2024
• Developed Python and Django services for reconciliation workflows.
• Implemented REST APIs with PostgreSQL for transaction records.
• Wrote pytest tests to validate changes to payment workflows.
Internships
Software Intern at Example Lab
• Built an internal Python prototype.
Technical Skills
Languages: Python, SQL
Frameworks: Django, pytest
Education
BSc in Software Engineering, Example University
"""


def posting(title, description):
    return {
        "metadata": {"job_title": title, "company_name": "Example Systems", "location_text": None,
                     "source_url": "https://example.com/jobs/1", "apply_url": None},
        "source_key": "example", "external_job_id": "1", "content_hash": "a" * 64,
        "retrieved_at": "2026-12-09T10:00:00Z", "description": description,
    }


def output(package, field):
    return BytesIO(b64decode(package["files"][field]))


def test_job_specific_one_page_layout_and_equivalent_clickable_links():
    candidate = candidate_resume(EARLY_RESUME, LINKS)
    assert candidate.name == "Avery Example"
    assert not candidate.experience
    descriptions = {
        "Generative AI Engineer": "Develop RAG retrieval and tool calling with LangGraph and FAISS.",
        "Python Developer": "Build REST APIs with FastAPI and PostgreSQL.\nWrite pytest integration tests.",
    }
    packages = {}
    for title, description in descriptions.items():
        packages[title] = package = build_package(uuid4(), EARLY_RESUME, posting(title, description), gaps=[],
            relevant=candidate_concepts(candidate) & concepts(description), candidate=candidate)
        for kind in ("resume", "cover_letter"):
            reader = PdfReader(output(package, kind + "_pdf"))
            assert len(reader.pages) == 1
            page = reader.pages[0]
            assert page.extract_text().startswith(candidate.name)
            word = Document(output(package, kind + "_docx"))
            assert word.paragraphs[0].runs[0].font.bold
            assert word.paragraphs[0].runs[0].font.size.pt == 25
            text = "\n".join(item.text for item in word.paragraphs)
            assert " ".join(text.split()) == " ".join(page.extract_text().replace("•", "").split())
            urls = {item.get_object()["/A"]["/URI"] for item in page["/Annots"]}
            assert urls == {relation.target_ref for relation in word.part.rels.values()
                            if relation.reltype.endswith("/hyperlink")}
            assert {"mailto:avery@example.com", *candidate.profiles.values()} <= urls
            if kind == "resume":
                assert "\nExperience\n" not in text
                assert "Profile Summary" in text and "Target role:" not in text
                assert any(url.endswith("/inventory-api") or url.endswith("/document-retrieval-assistant") for url in urls)
                assert word.element.xpath(".//w:pBdr/w:bottom")
                assert any(paragraph.style.name == "List Bullet" for paragraph in word.paragraphs)
                for item in candidate.projects:
                    if item.title in text:
                        project_paragraph = next(p for p in word.paragraphs if p.text.startswith(item.title))
                        assert project_paragraph.hyperlinks[0].url == item.repo
            else:
                assert f"{title} position at Example Systems" in text
    assert "Projects\nDocument Retrieval Assistant" in packages["Generative AI Engineer"]["resume_text"]
    assert "Projects\nInventory API" in packages["Python Developer"]["resume_text"]
    assert packages["Generative AI Engineer"]["cover_letter_text"] != packages["Python Developer"]["cover_letter_text"]


def test_experienced_candidate_and_material_remote_gaps():
    candidate = candidate_resume(EXPERIENCED_RESUME)
    package = build_package(uuid4(), EXPERIENCED_RESUME, posting("Python Developer", "Build REST APIs with Django."),
                            gaps=[], relevant={"Python", "Django", "APIs"}, candidate=candidate)
    text = package["resume_text"]
    assert text.index("Experience") < text.index("Software Intern")
    assert "March 2019 to October 2024" in text
    assert "invented" not in text
    assert not concepts("Built an application with development experience and context")
    arguments = dict(advertised="Remote", work_mode="remote", preferred="Bengaluru", residence="Bengaluru, India", relocation="")
    assert not location_gaps(description="Remote worldwide.", **arguments)
    assert location_gaps(description="Remote worldwide. Must have work authorization in Canada.", **arguments)
    assert location_gaps(description="Remote within the US only.", **arguments)
    assert not location_gaps(description="Remote within India.", **arguments)
    assert not location_gaps(advertised="Bengaluru, India", work_mode="on-site", description="", preferred="",
                             residence="Mysuru, India", relocation="")
    assert location_gaps(advertised="London, UK", work_mode="on-site", description="", preferred="London",
                         residence="Mysuru, India", relocation="yes")
    assert location_gaps(advertised="Mumbai, India", work_mode="on-site", description="", preferred="Bengaluru",
                         residence="Bengaluru, India", relocation="yes")


def test_wraps_technology_stack_and_keeps_both_degree_records():
    candidate = candidate_resume("""Avery Example
Projects
Vision Application
Python | TensorFlow | Keras |
Pillow
• Fine-tuned a model for leaf image classification.
Technical Skills
TypeScript
Education
Master of Computer Applications
Example University
2026–Present
Bachelor of Computer Applications
College of Computing,
Example University
2026 | Aggregate: 72.6%
""")
    assert "Pillow" in candidate.projects[0].stack
    assert all(value != "Pillow" for _, value in candidate.projects[0].details)
    assert len(qualifications(candidate.education)) == 2
    package = build_package(uuid4(), "Master profile", posting("Machine Learning Engineer", "Build TensorFlow image classification."),
                            gaps=[], relevant={"Machine learning"}, candidate=candidate)
    assert "Bachelor of Computer Applications" in package["resume_text"]
    assert "Master of Computer Applications" in package["resume_text"]
    assert "JavaScript" not in package["resume_text"]
    assert "• Pillow." not in package["resume_text"]


def test_model_prose_is_checked_against_cited_evidence():
    evidence = "Implemented inventory updates and stock checks through a Python REST API."
    assert grounded_sentence("Implemented stock checks and inventory updates with a REST API in Python.", evidence)
    assert not grounded_sentence("Deployed a Python REST API to production for inventory updates.", evidence)
    assert not grounded_sentence("Built an inventory API using JavaScript.", evidence)
    assert not grounded_sentence("Implemented inventory updates and stock checks, improving results by 60%.", evidence)


def test_model_can_select_only_supplied_evidence():
    candidate = candidate_resume(EARLY_RESUME)
    class Admission:
        @contextmanager
        def admit(self, _scope, *, authorized):
            assert authorized is True
            yield self

        def invoke_structured(self, **kwargs):
            assert "avery@example.com" not in kwargs["user_prompt"]
            return self.response

        def authorize(self):
            pass

    from types import SimpleNamespace
    job = SimpleNamespace(job_title="Python Developer", company_name="Example Systems", description="Build REST APIs with Python.")
    admission = Admission()
    evidence_line = candidate.projects[1].details[0][0]
    admission.response = dict(project_lines=[candidate.projects[1].line], experience_lines=[],
                              emphasis=["Python"], responsibility_lines=[0], fit="supported",
                              bullet_wording=[{"line": evidence_line, "option": 1}],
                              rewritten_bullets=[{"line": evidence_line,
                                                  "text": "Developed a REST API for stock checks and inventory updates."}])
    choices = choose_evidence(admission, None, candidate, job, {"Python"})
    assert choices.project_lines == (candidate.projects[1].line,)
    assert choices.bullet_wording == ((evidence_line, 1),)
    package = build_package(uuid4(), EARLY_RESUME, posting(job.job_title, job.description),
                            relevant={"Python"}, candidate=candidate, choices=choices, gaps=[])
    assert package["tailoring_mode"] == "ai_tailored"
    assert "Developed a REST API for stock checks and inventory updates." in package["resume_text"]
    admission.response["project_lines"] = [999]
    assert choose_evidence(admission, None, candidate, job, {"Python"}) is None

    class Denied:
        def admit(self, *_args, **_kwargs):
            raise ExecutionDenied(Blocker.UNAUTHORIZED)

    assert choose_evidence(Denied(), None, candidate, job, {"Python"}) is None


def test_document_generation_refuses_to_silently_trim_an_oversized_source():
    with pytest.raises(ApplicationDocumentError):
        build_package(uuid4(), "Complete source details. " * 2000, {}, relevant=set(), gaps=[])
