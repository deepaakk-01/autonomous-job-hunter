import pytest

from app.api.v1.endpoints.onboarding import router
from app.services.candidate_fact_review import InvalidCorrectionValueError, validate_correction_value


def test_review_routes_cover_processing_review_and_confirmed_reads():
    methods_by_path = {route.path: route.methods for route in router.routes}
    assert methods_by_path == {
        "/onboarding/process": {"POST"},
        "/onboarding/process/retry-empty": {"POST"},
        "/onboarding/processing": {"GET"},
        "/onboarding/facts": {"GET"},
        "/onboarding/facts/{fact_id}/review": {"POST"},
        "/onboarding/progress": {"GET"},
        "/onboarding/confirmed-facts": {"GET"},
        "/onboarding/intelligence": {"GET"},
    }


@pytest.mark.parametrize("category,value", [
    ("technical_skill", "Python"),
    ("language", "Hindi"),
    ("professional_link", "https://example.test"),
    ("education", {"summary": "Degree", "details": ["2020"]}),
    ("project", {"summary": "Project", "details": []}),
])
def test_corrected_value_contract_accepts_supported_shapes(category, value):
    validate_correction_value(category, value)


@pytest.mark.parametrize("category,value", [
    ("technical_skill", {"summary": "Python", "details": []}),
    ("technical_skill", " "),
    ("education", "Degree"),
    ("education", {"summary": "Degree", "details": "2020"}),
    ("education", {"summary": "Degree", "details": [], "unapproved": True}),
])
def test_corrected_value_contract_rejects_wrong_shapes(category, value):
    with pytest.raises(InvalidCorrectionValueError):
        validate_correction_value(category, value)
