"""Application-level JSONB and persisted evidence contract checks."""
from uuid import uuid4

import pytest

from app.schemas.candidate_facts import CandidateFactExtractionResult, CandidateFactProposal, FactEvidence
from app.services.candidate_fact_persistence import CandidateFactPersistenceService


def _result(value, *, fact_type="technical_skill", document_format="pdf", page=1):
    document_id = uuid4()
    location = {"kind": "pdf_page" if document_format == "pdf" else "docx_paragraph"}
    if page is not None:
        location["page_number"] = page
    result = CandidateFactExtractionResult(
        document_id=document_id, source_file_hash="a" * 64, parser_id="parser/test",
        facts=(CandidateFactProposal(
            fact_type=fact_type, fact_value=value,
            evidence=(FactEvidence(
                segment_id="segment-000001", document_id=document_id,
                source_file_hash="a" * 64, quote="Source quote",
                source_location=location,
            ),),
        ),),
    )
    return result, document_id


def test_contract_accepts_individual_scalar_and_coherent_record():
    scalar, document_id = _result("Python")
    CandidateFactPersistenceService._validate_result(scalar, document_id, "a" * 64, "pdf")
    record, document_id = _result(
        {"summary": "Engineering degree", "details": ["2022"]}, fact_type="education",
    )
    CandidateFactPersistenceService._validate_result(record, document_id, "a" * 64, "pdf")


@pytest.mark.parametrize("value,fact_type", [
    ({"summary": "Python", "details": []}, "technical_skill"),
    ("Degree", "education"),
    ({"summary": "Degree", "details": "2022"}, "education"),
    ({"summary": "Degree", "details": [], "unapproved": True}, "education"),
])
def test_contract_rejects_invalid_fact_shapes(value, fact_type):
    result, document_id = _result(value, fact_type=fact_type)
    with pytest.raises(ValueError):
        CandidateFactPersistenceService._validate_result(result, document_id, "a" * 64, "pdf")


def test_docx_evidence_has_no_page_and_pdf_requires_one():
    docx, document_id = _result("Hindi", document_format="docx", page=None)
    CandidateFactPersistenceService._validate_result(docx, document_id, "a" * 64, "docx")
    with pytest.raises(ValueError):
        CandidateFactPersistenceService._validate_result(docx, document_id, "a" * 64, "pdf")
    invalid_docx, document_id = _result("Hindi", document_format="docx", page=1)
    with pytest.raises(ValueError):
        CandidateFactPersistenceService._validate_result(invalid_docx, document_id, "a" * 64, "docx")


def test_result_source_hash_must_match_verified_parser_output():
    result, document_id = _result("Python")
    with pytest.raises(ValueError):
        CandidateFactPersistenceService._validate_result(result, document_id, "b" * 64, "pdf")
