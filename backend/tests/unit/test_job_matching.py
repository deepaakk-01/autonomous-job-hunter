import json
from dataclasses import replace
from datetime import UTC, date, datetime
from uuid import UUID

import pytest

from app.agents.job_matching import MatchInputs, MatchListing, match_jobs
from app.agents.job_validation import SavedListing, ValidationStale
from app.agents.role_context import CandidateSnapshot, EligibleFact
from app.services.job_matching import CandidateMatchContext, compare_requirement, preliminary_requirements
from app.services.job_requirement_analysis import GroundedGroup


def fact(number, category, value):
    return EligibleFact(UUID(int=number), category, json.dumps(value))


def record(summary, *details):
    return {"summary": summary, "details": list(details)}


def compare(context, kind, evidence, *terms, relation="single", priority="mandatory"):
    group = GroundedGroup(kind=kind, priority=priority, relation=relation, evidence_id=0,
                          items=list(terms or (evidence,)), evidence=evidence)
    return compare_requirement(group, context)


def context(*facts):
    return CandidateMatchContext.from_facts(facts, as_of=date(2025, 8, 15))


def test_fresher_projects_supply_skills_but_not_employment_or_internship():
    project = fact(1, "project", record("Student AI Project", "Used Python", "Jan 2022 - Dec 2024"))
    candidate = context(project)
    skill = compare(candidate, "skill", "Python is required.", "Python")
    assert skill.satisfied is True and [item.fact_id for item in skill.candidate_evidence] == [project.fact_id]
    assert compare(candidate, "academic_or_project_experience", "Student AI Project preferred.",
                   "Student AI Project", priority="preferred").satisfied is True
    assert compare(candidate, "professional_experience", "1 year of professional experience is required.").satisfied is None
    assert compare(candidate, "professional_experience", "6 months of internship experience is required.").satisfied is None
    assert compare(candidate, "skill", "Professional use of Python is required.", "Python").satisfied is None


def test_set_of_dated_roles_is_a_lower_bound_without_domain_inference():
    developer = fact(1, "employment_experience", record("Engineer", "Jan 2022 - Dec 2023"))
    freelance = fact(2, "employment_experience", record("Freelance Engineer", "Jul 2023 - Dec 2023"))
    intern = fact(3, "employment_experience", record("Engineering Intern", "Jan 2021 - Jun 2021"))
    candidate = context(developer, freelance, intern)
    result = compare(candidate, "professional_experience", "2 years of professional experience required.")
    assert result.satisfied is True and "24 non-overlapping full months" in result.explanation
    assert {item.fact_id for item in result.candidate_evidence} == {developer.fact_id, freelance.fact_id}
    assert compare(candidate, "professional_experience", "6 months of internship experience required.").satisfied is True
    assert compare(candidate, "professional_experience", "5 years of professional experience required.").satisfied is None
    assert compare(candidate, "professional_experience", "5 years of professional experience in ML required.").satisfied is None
    assert compare(candidate, "professional_experience", "Maximum 1 year of professional experience.").satisfied is False


def test_exact_and_conflicting_totals_and_separate_non_technical_evidence():
    coordinator = fact(1, "employment_experience", record("Order Coordinator", "Jan 2020 - Dec 2024", "Responsibility: Order processing"))
    total = fact(2, "employment_experience", record("Total professional experience: 5 years"))
    diploma = fact(3, "education", record("Diploma in Supply Chain", "Attended a degree orientation"))
    license_fact = fact(4, "certification", record("Forklift certification", "Expired in January 2025"))
    english = fact(5, "language", "Fluent English")
    candidate = context(coordinator, total, diploma, license_fact, english)
    result = compare(candidate, "professional_experience", "6 years of professional experience required.")
    assert result.satisfied is False and result.candidate_evidence[0].fact_id == total.fact_id
    assert compare(candidate, "skill", "Order processing required.", "Order processing").satisfied is True
    assert compare(candidate, "education", "Diploma in Supply Chain required.", "Diploma in Supply Chain").satisfied is True
    assert compare(candidate, "certification", "Valid forklift certification required.", "Forklift certification").satisfied is None
    assert compare(candidate, "other", "Fluency in English required.", "English").satisfied is True
    assert compare(candidate, "other", "Native English required.", "English").satisfied is None
    assert compare(candidate, "authorization", "Must be authorized to work in Canada.", "Canada").satisfied is None
    assert compare(candidate, "geography", "Remote in Canada only.", "Canada").satisfied is None
    conflicting = context(coordinator, fact(6, "employment_experience", record("No professional employment")))
    assert compare(conflicting, "professional_experience", "6 years of professional experience required.").satisfied is None


def test_groups_preserve_unknowns_and_do_not_promote_examples():
    candidate = context(fact(1, "technical_skill", "Python"))
    assert compare(candidate, "skill", "Python or SQL required.", "Python", "SQL", relation="any_of").satisfied is True
    assert compare(candidate, "skill", "Python and SQL required.", "Python", "SQL", relation="all_of").satisfied is None
    assert compare(candidate, "skill", "Python and SQL required.", "Python", "SQL", relation="ambiguous").satisfied is None
    assert compare(candidate, "skill", "Experience with tools such as Python and SQL is required.",
                   "Python", "SQL", relation="all_of").satisfied is None
    groups = preliminary_requirements("Python required.\nJava or Ruby required.\nPostgreSQL preferred.")
    assert [(item.items, item.priority) for item in groups] == [(["Python"], "mandatory"), (["PostgreSQL"], "preferred")]


def test_unclear_obligation_does_not_hide_independently_identifiable_evidence():
    candidate = context(fact(1, "technical_skill", "Python"),
                        fact(2, "employment_experience", record("Total professional experience: 2 years")))
    assert compare(candidate, "skill", "Python", "Python", priority="ambiguous").satisfied is True
    assert compare(candidate, "skill", "Rust", "Rust", priority="ambiguous").satisfied is None
    assert compare(candidate, "professional_experience", "1 year of professional experience.",
                   priority="ambiguous").satisfied is True


def listing(number, **updates):
    saved = SavedListing(job_id=UUID(int=number), job_title="Synthetic job", company_name="Example Inc.",
                         source_key="greenhouse:global:example", source_url="https://boards.greenhouse.io/example/jobs/1",
                         apply_url=None, description="Python required.", location_text=None, source_work_mode=None,
                         source_employment_type=None, posted_at=None, source_updated_at=None, retrieved_at=datetime.now(UTC),
                         listing_status="uncertain", source_status="uncertain", is_current=True, listing_snapshot_id=UUID(int=10))
    return saved.model_copy(update=updates)


def test_match_workflow_separates_availability_analysis_and_coverage():
    profile = CandidateSnapshot(UUID(int=1), UUID(int=2), 1, (
        fact(1, "employment_experience", record("Total professional experience: 2 years")), fact(2, "technical_skill", "Python"),
    ))
    groups = (
        GroundedGroup(kind="professional_experience", priority="mandatory", relation="single", evidence_id=0,
                      items=["5 years"], evidence="5 years of professional experience required."),
        GroundedGroup(kind="authorization", priority="mandatory", relation="single", evidence_id=1,
                      items=["Canada"], evidence="Must be authorized to work in Canada."),
        GroundedGroup(kind="skill", priority="preferred", relation="single", evidence_id=2,
                      items=["Python"], evidence="Python preferred."),
    )
    inputs = MatchInputs(profile, (
        MatchListing(listing(20), "current", UUID(int=30), groups),
        MatchListing(listing(21), "stale", groups=groups),
        MatchListing(listing(22, source_status="expired"), "current", UUID(int=30), groups),
        MatchListing(listing(23, is_current=False), "missing"),
    ))
    current, stale, expired, historical = match_jobs(lambda: inputs)
    assert [item.job_id.int for item in (current, stale, expired, historical)] == [20, 21, 22, 23]
    assert current.availability == "uncertain" and current.mandatory_evidence == "observed_gap"
    assert current.mandatory_coverage.model_dump() == {"satisfied": 0, "unmet": 1, "unknown": 1}
    assert current.preferred_coverage.satisfied == 1
    assert stale.comparison_state == "preliminary" and stale.mandatory_evidence == "needs_evidence"
    assert [item.requirement.items for item in stale.comparisons] == [["Python"]]
    assert expired.comparison_state == "unavailable" and not expired.comparisons
    assert historical.comparison_state == "historical" and not historical.comparisons
    assert current.eligibility_status == "ineligible" and current.suitability is None and current.cohort_rank is None


@pytest.mark.parametrize("changed", ["profile", "listing", "analysis"])
def test_recheck_refuses_an_assessment_after_material_change(changed):
    profile = CandidateSnapshot(UUID(int=1), UUID(int=2), 1, ())
    job = MatchListing(listing(3), "missing")
    original = MatchInputs(profile, (job,))
    if changed == "profile":
        latest = replace(original, profile=replace(profile, profile_version=2))
    elif changed == "listing":
        latest = replace(original, jobs=(replace(job, listing=job.listing.model_copy(update={"listing_snapshot_id": UUID(int=4)})),))
    else:
        latest = replace(original, jobs=(replace(job, analysis_state="current", analysis_id=UUID(int=4)),))
    loads = iter([original, latest])
    with pytest.raises(ValidationStale):
        match_jobs(lambda: next(loads))
