import json

import pytest
from pypdf import PdfReader
from io import BytesIO

from app.cli.nontechnical_pdf_smoke_test import diagnose, synthetic_pdf
from app.core.config import Settings


class FakeModel:
    requires_external_processing = False

    def __init__(self, facts):
        self.facts = facts
        self.prompt = ""

    def invoke_structured(self, **kwargs):
        self.prompt = kwargs["system_prompt"]
        return {"facts": self.facts}


def record(category, value, quote):
    return {"fact_type": category, "fact_value": value,
            "evidence": [{"segment_id": "segment-000001", "quote": quote}]}


def test_non_technical_pdf_and_evidence_backed_extraction():
    assert len(PdfReader(BytesIO(synthetic_pdf())).pages) == 1
    model = FakeModel([
        record("employment_experience", {"summary": "Sales Order Coordinator", "details": ["Seven years at Example Pharma Ltd."]},
               "Seven years of experience at Example Pharma Ltd."),
        record("education", {"summary": "Bachelor of Arts", "details": []}, "Bachelor of Arts - Example University"),
        record("education", {"summary": "Diploma in Computer Applications", "details": []}, "Diploma in Computer Applications"),
        record("language", "English", "Languages: English and Hindi"),
        record("language", "Hindi", "Languages: English and Hindi"),
    ])
    report = diagnose(model, Settings(_env_file=None), authorized=False)
    assert report["stage"] == "completed"
    assert report["parser"].startswith("pypdf/")
    assert report["characters"] > 300 and report["segments"] == 1
    assert report["proposed_facts"] == report["validated_facts"] == 5
    assert "career objective or desired" in model.prompt
    assert "not prior employment" in model.prompt
    assert "general professional skills" in model.prompt.lower()
    assert "Morgan" not in json.dumps(report)


@pytest.mark.parametrize(("facts", "stage"), [
    ([], "empty_result"),
    ([{"unexpected": "private input"}], "MalformedModelOutputError"),
    ([record("language", "English", "invented quotation")], "InvalidEvidenceError"),
])
def test_empty_and_invalid_outputs_report_safe_stages(facts, stage):
    report = diagnose(FakeModel(facts), Settings(_env_file=None), authorized=False)
    assert report["stage"] == stage
    assert report["provider_outcome"] == "returned"
    assert report["validated_facts"] == 0
    assert "private input" not in json.dumps(report)
