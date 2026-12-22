from uuid import UUID

import pytest

from app.agents.job_validation import AnalysisResult, ValidationStale
from app.agents.role_context import CandidateSnapshot, EligibleFact
from app.services import job_requirement_review as review
from app.services.job_requirement_analysis import ComparedGroup, deterministic_requirements, passage_category, source_passages
from .test_job_matching import listing


DIGEST = "a" * 64
PROFILE = CandidateSnapshot(UUID(int=1), UUID(int=2), 1, (EligibleFact(UUID(int=3), "technical_skill", '"Python"'),))
COFACE_DEGREE = ("Bachelor’s or master’s degree in computer science ,academic background in Data Science: supervised "
                 "and unsupervised machine learning, natural language processing")


def test_coface_snapshot_preserves_nested_degree_and_separates_working_conditions():
    source = (f"Qualifications:\n{COFACE_DEGREE}\nStrong Python development skills.\n"
              "Additional Information:\nFlexible working model after the 1st month\nHealth care")
    passages, complete = source_passages(source)
    assert complete
    assert [(i, passage_category(p)) for i, p in passages.items()] == [
        (1, "qualifications"), (2, "qualifications"), (4, "employment_conditions"), (5, "benefits"),
    ]
    group, skill = deterministic_requirements(source)
    assert (group.evidence_id, group.kind, group.relation, group.priority) == (1, "education", "ambiguous", "ambiguous")
    assert group.items == [COFACE_DEGREE] and group.evidence == f"Qualifications:\n{COFACE_DEGREE}"
    assert (skill.evidence_id, skill.kind, skill.priority, skill.relation) == (2, "skill", "ambiguous", "ambiguous")


def test_coface_background_is_retained_and_individual_skills_can_be_evidenced():
    source = ("Qualifications:\nMust have a background in Computer Science\nStrong Python development skills.\n"
              "Experience with Docker and Kubernetes for containerization and orchestration.")
    job = listing(12, description=source)
    profile = CandidateSnapshot(PROFILE.candidate_id, PROFILE.master_id, 1, (
        *PROFILE.facts, EligibleFact(UUID(int=4), "technical_skill", '"Docker"'),
    ))
    preview = review.review_preview(job, DIGEST, profile, None)
    background, python, compound = preview.comparisons
    assert background.requirement.priority == "mandatory" and background.satisfied is None
    assert "Computer Science" in background.requirement.evidence
    assert python.requirement.priority == "ambiguous" and python.satisfied is None
    assert python.individual_evidence[0].item == "Python" and python.individual_evidence[0].confirmed is not None
    assert compound.satisfied is None
    assert [(item.item, item.confirmed is not None) for item in compound.individual_evidence] == [
        ("Docker", True), ("Kubernetes", False),
    ]


@pytest.mark.parametrize(("source", "expected"), [
    ("Responsibilities:\nProcess invoices.\nYou must hold a valid nursing license.", ("responsibilities", "qualifications")),
    ("About us:\nWe serve community clinics.\nBenefits:\nPaid vacation.", ("employer_information", "benefits")),
    ("Preferred qualifications:\nForklift experience.\nBeware of scams or requests for payment.",
     ("preferred_qualifications", "recruitment_warnings")),
])
def test_inventory_keeps_duties_and_context_without_hiding_explicit_applicant_conditions(source, expected):
    assert tuple(map(passage_category, source_passages(source)[0].values())) == expected


def _request(job, *decisions, reviewed=True, **changes):
    return review.ReviewRequest(listing_snapshot_id=job.listing_snapshot_id, configuration_hash=DIGEST,
                                reviewed_full_listing=reviewed, decisions=list(decisions), **changes)


def _correction(index, kind, priority, relation, *terms):
    group = review.ReviewGroup(evidence_id=index, kind=kind, priority=priority, relation=relation, items=list(terms))
    return review.PassageDecision(evidence_id=index, action="correct", groups=[group])


def test_review_checks_source_coverage_before_draft_can_pass_structure():
    job = listing(12, description="Required qualifications\nPython or Java\nPreferred qualifications\nRust preferred.")
    skill = _correction(1, "skill", "mandatory", "any_of", "Python", "Java")
    # A qualified manual classification is available for the technical terms already supported by the source.
    partial = review.PartialAnalysis("incomplete", (
        review.GroundedGroup(evidence_id=1, kind="skill", priority="mandatory", relation="any_of", items=["Python", "Java"],
                             evidence="Required qualifications\nPython or Java"),
    ), ("uncovered_requirements",))
    incomplete = review.review_preview(job, DIGEST, PROFILE, partial, _request(job, skill))
    assert incomplete.reviewed_passages == 1 and not incomplete.review_checks_passed
    keep = review.PassageDecision(evidence_id=3, action="keep")
    draft = review.review_preview(job, DIGEST, PROFILE, partial, _request(job, skill, keep))
    assert draft.review_checks_passed and draft.reviewed_passages == draft.relevant_passages == 2
    assert draft.passages[0].provenance == "human_review_draft"
    assert draft.comparisons[0].satisfied is True and not hasattr(draft, "suitability")
    assert not review.review_preview(job, DIGEST, PROFILE, partial, _request(job, skill, keep, reviewed=False)).review_checks_passed


def test_manual_grounding_rejects_invented_terms_and_downgraded_obligation():
    job = listing(12, description="Must have a current nursing license.\nPython is required.\nBenefits:\nHealth care.")
    draft = review.review_preview(job, DIGEST, PROFILE, None, _request(
        job, _correction(0, "certification", "mandatory", "single", "Invented license"),
        _correction(1, "skill", "preferred", "single", "Python"),
        _correction(3, "skill", "mandatory", "single", "Health care"),
    ))
    assert [row.findings for row in draft.passages] == [
        ["unsupported_terms"], ["review_priority_not_supported"], ["review_category_not_supported"],
    ]
    assert not draft.review_checks_passed and all(row.provenance != "human_review_draft" for row in draft.passages)
    with pytest.raises(ValidationStale):
        review.review_preview(job, "b" * 64, PROFILE, None, _request(job))


def test_transient_grounded_results_bind_owner_snapshot_config_and_expiry(monkeypatch):
    monkeypatch.setattr(review, "_PREVIEWS", review.OrderedDict())
    now = 20.0
    monkeypatch.setattr(review, "monotonic", lambda: now)
    user, candidate = UUID(int=8), UUID(int=9)
    job = listing(12, description="Python is required.")
    group = ComparedGroup(kind="skill", priority="mandatory", relation="single", evidence_id=0,
                          items=["Python"], evidence=job.description, satisfied=None, explanation="Fixture")
    review.remember_partial(user, candidate, job, DIGEST, AnalysisResult(status="incomplete", groups=[group]))
    review.remember_partial(user, candidate, job, DIGEST, AnalysisResult(status="failed"))
    assert review.partial_analysis(user, candidate, job, DIGEST).groups[0].items == ["Python"]
    assert review.partial_analysis(user, UUID(int=30), job, DIGEST) is None
    assert review.partial_analysis(user, candidate, job, "b" * 64) is None
    assert review.partial_analysis(user, candidate, job.model_copy(update={"listing_snapshot_id": UUID(int=31)}), DIGEST) is None
    now += review._PREVIEW_SECONDS
    assert review.partial_analysis(user, candidate, job, DIGEST) is None
