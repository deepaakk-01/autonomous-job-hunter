from datetime import date
from decimal import Decimal
from uuid import UUID

import pytest

from app.services.job_matching import CandidateEvidence, RequirementComparison
from app.services.job_requirement_analysis import GroundedGroup
from app.services.job_scoring import RoleAlignment, logical_groups, score_requirements, suitability_band

DAY = date(2026, 7, 28)
FACT = CandidateEvidence(fact_id=UUID(int=1), category="technical_skill", text="Payroll")
ROLE = RoleAlignment(job_title="Payroll Analyst", role_title="Payroll Analyst", candidate_evidence=[FACT])
UNKNOWN_ROLE = RoleAlignment(job_title="Payroll Analyst")


def group(name, result, kind="skill", priority="mandatory", relation="single", terms=None):
    return RequirementComparison(requirement=GroundedGroup(
        kind=kind, priority=priority, relation=relation, evidence_id=0, items=terms or [name], evidence=name + " required."),
        satisfied=result, explanation="Synthetic test", candidate_evidence=[FACT] if result is not None else [])


def test_normalized_components_and_unknown_denominators():
    rows = [group("Payroll", True), group("Excel", True, priority="preferred"),
            group("Power BI", None, priority="preferred")]
    eligibility, result, blockers = score_requirements(rows, ROLE, DAY)
    assert eligibility == "eligible" and not blockers
    assert result.score == result.coverage == Decimal("87.50")
    assert result.coverage_band == "80_to_90"
    assert [c.weight for c in result.components] == [35, 15, 10]
    assert result.components[1].unknown == 1
    assert result.components[1].coverage_points == Decimal("12.50")


def test_mandatory_gap_can_coexist_with_high_suitability():
    rows = [group(f"Skill {n}", n != 0) for n in range(8)]
    eligibility, result, blockers = score_requirements(rows, ROLE, DAY)
    assert eligibility == "ineligible" and not blockers and result.band == "high"
    assert result.score == Decimal("90.28") and result.coverage_band == "100"


def test_empty_and_unresolved_mandatory_never_score():
    for rows in ([], [group("Certification", True, priority="preferred")],
                 [group("Payroll", True), group("Work permit", None, "authorization")]):
        eligibility, result, blockers = score_requirements(rows, ROLE, DAY)
        assert eligibility == "unknown" and result is None and blockers
    assert score_requirements([group("Payroll", False), group("Visa", None, "authorization")],
                              ROLE, DAY)[0:2] == ("ineligible", None)


@pytest.mark.parametrize(("known", "applicable", "expected_coverage", "expected_band"), [
    (499, 2500, None, None),  # 79.99%
    (1249, 6250, None, None),  # 79.996%, which would display as 80.00%
    (500, 2500, "80.00", "80_to_90"), (1500, 2500, "90.00", "90_to_100"), (2500, 2500, "100.00", "100"),
])
def test_exact_unrounded_gate_and_coverage_bands(known, applicable, expected_coverage, expected_band):
    # Preferred groups have 15/60 of weight; known 20% of them yields 80%.
    rows = [group("Payroll", True)] + [
        group(f"Preferred {i}", True if i < known else None, priority="preferred") for i in range(applicable)
    ]
    _, result, _ = score_requirements(rows, ROLE, DAY)
    actual = (str(result.coverage), result.coverage_band) if result else (None, None)
    assert actual == (expected_coverage, expected_band)


def test_logical_alternatives_count_once_and_conflicts_stay_unknown():
    a = group("SQL or Python", True, relation="any_of", terms=["SQL", "Python"])
    b = group("Python or SQL", True, relation="any_of", terms=["Python", "SQL"])
    assert logical_groups([a, b]) == [a]
    assert logical_groups([a, b.model_copy(update={"satisfied": False})])[0].satisfied is None
    _, result, _ = score_requirements([a], UNKNOWN_ROLE, DAY)
    assert result is None  # 35 / 45 is below 80%, so unknown role stays applicable.


@pytest.mark.parametrize(("score", "band"), [("54.99", "low"), ("55.00", "medium"), ("79.99", "medium"), ("80.00", "high")])
def test_display_score_bands(score, band):
    assert suitability_band(Decimal(score)) == band
