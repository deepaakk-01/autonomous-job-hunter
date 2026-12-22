from datetime import UTC, datetime, timedelta

import pytest

from app.integrations.application_availability import application_stop
from app.integrations.hunt_search_providers import TAVILY, SearchTask, tavily_listing
from app.integrations.indexed_job_evidence import content_identity, enrich_indexed, experience_minimum
from app.services.stateful_discovery import cached_planning
from app.services.hunt_eligibility import assess_location
from app.services.job_matching import CandidateMatchContext, discovery_experience


NOW = datetime(2026, 12, 12, tzinfo=UTC)
TASK = SearchTask(TAVILY, "local", "AI Engineer", "Chandigarh", "IN")


def test_spotter_accepts_relevant_projects_without_counting_them_as_employment():
    context = CandidateMatchContext.from_facts((), as_of=NOW.date())
    text = ("Required qualifications\n1+ year of experience in machine learning, software engineering, data science, "
            "or a related technical role or strong personal projects demonstrating ML skills.")
    assert discovery_experience(text, context, early=True).status == "stretch"
    fit = discovery_experience(text, context, early=True, documented_projects=(
        "Built a machine learning model and evaluated it on held-out data.",
    ))
    assert fit.status == "strong" and context.experience.professional_months is None
    assert "strong personal projects" in fit.requirements[0].project_alternative
    assert discovery_experience(text, context, early=True, documented_projects=(
        "Built a payroll dashboard.",
    )).status == "stretch"


def test_synthlane_range_specialist_priority_and_invotech_minimum():
    context = CandidateMatchContext.from_facts((), as_of=NOW.date())
    quote = "3 to 5 years of software engineering experience, with at least 1 to 2 years building LLM or agent applications."
    fit = discovery_experience("Required qualifications\n" + quote, context, early=True)
    assert fit.status == "stretch"
    assert [(r.minimum_months, r.advertised_upper_months, r.specialist) for r in fit.requirements] == [
        (36, 60, False), (12, 24, True),
    ]
    assert all(quote in r.evidence for r in fit.requirements)
    assert discovery_experience("Minimum ten years of experience.", context, early=True).status == "unsuitable"
    preferred = discovery_experience("Preferred qualifications\nTen years of experience.", context, early=True)
    assert preferred.status == "strong" and preferred.requirements[0].priority == "preferred"
    conflict = discovery_experience(
        "Required qualifications\n3–5 years of experience.\nA minimum of five years of experience.",
        context, early=True,
    )
    assert conflict.status == "uncertain" and "conflicting" in conflict.reason
    assert discovery_experience("Responsibilities\nBuild a two-year experience strategy.", context, early=True).requirements == ()


def test_pinterest_country_restriction_overrides_worldwide_remote_metadata():
    result = assess_location(advertised="Worldwide remote", work_mode="remote",
                             description="US-based applicants only.", preferred="",
                             residence="Chandigarh, India", relocation="")
    assert result.incompatible and result.restriction_evidence == "US-based applicants only"


def indexed(title, text, url="https://employer.com/jobs/role-123"):
    return tavily_listing({"title": title, "content": text, "url": url}, TASK, NOW)


@pytest.mark.parametrize(("title", "body", "status"), [
    ("Generative AI Engineer at TAC Security in Chandigarh, India | Position Closed", "Job description: Develop APIs.", "closed"),
    ("Generative AI Engineer Jobs Worldwide | GoodProfile", "No Generative AI Engineer openingsare posted right now.", None),
    ("Remote Generative AI Engineer at Remolity | DevsUnite", "# Generative AI Engineer\n- Junior Software Engineer\n- Test Engineer III", None),
    ("AI Engineer at Studio in Chandigarh", "We are hiring an engineer. Application deadline: 2026-12-01.", "expired"),
])
def test_unavailable_individual_postings_keep_their_classification_and_category_pages_are_rejected(title, body, status):
    listing = indexed(title, body)
    if status is None:
        assert listing is None
    else:
        assert application_stop(listing, NOW) == status


def test_metadata_from_role_text_and_never_from_related_jobs():
    intern = indexed("AI Engineer Internship at Margadeshaka - LinkedIn",
        "Apply for AI Engineer Internship at Margadeshaka in Chandigarh, Chandigarh, India. Full-time Internship role.")
    assert (intern.company_name, intern.location_text, intern.source_employment_type) == (
        "Margadeshaka", "Chandigarh, Chandigarh, India", "Internship")
    apetan = indexed("Generative AI Engineer 100% Remote Job in Apetan Consulting at All India - Shine.com",
        "# Generative AI Engineer 100% Remote\nAll India\n##### Job Description\nWe are seeking an engineer.")
    assert (apetan.company_name, apetan.location_text, apetan.source_work_mode) == (
        "Apetan Consulting", "Remote within India", "remote")
    baires = indexed("[Hiring] Agentic Generative AI Engineer @BairesDev",
        "# [Hiring] Agentic Generative AI Engineer @BairesDev\nBairesDev is hiring a remote engineer. Location: Worldwide\n"
        "Role Description\nYou will build evaluation systems.\nEmployment Type full-time")
    assert (baires.company_name, baires.location_text, baires.source_work_mode, baires.source_employment_type) == (
        "BairesDev", "Worldwide", "remote", "full-time")
    assert enrich_indexed(baires, NOW).company_name == "BairesDev"


def test_bebo_style_duplicates_require_corroboration_and_preserve_distinct_requisitions():
    body = (
        "Job Description\n3–5 years of backend or full stack development experience working on Generative AI solutions.\n"
        "Proficiency in Python and working knowledge of TypeScript, Node, Go or Java.\n"
        "Hands-on experience developing REST APIs, GraphQL endpoints and services.\n"
        "Familiarity with integrating large language models and exposure to LangChain for orchestration.\n"
        "Basic understanding of vector databases and semantic search including Pinecone.\n"
        "Experience working in cloud environments and with Docker containerization tooling."
    )
    linked = indexed("bebo Technologies hiring Gen AI Engineer in Chandigarh, India | LinkedIn", body,
                     "https://in.linkedin.com/jobs/view/gen-ai-4242")
    foundit = indexed("Gen AI Engineer with 3 - 5 Year of Experience at bebo Technologies in Chandigarh,India",
                      body + "\nSeniority level\nMid-Senior level", "https://www.foundit.in/job/bebo-5656")
    assert content_identity(linked, foundit)
    assert experience_minimum(linked.description) == 3
    assert not content_identity(linked.model_copy(update={"description": body + "\nRequisition ID: 1414"}),
                                foundit.model_copy(update={"description": body + "\nRequisition ID: 5151"}))
    assert not content_identity(linked, foundit.model_copy(update={"description": "Job description: Maintain APIs."}))


def test_authorized_old_fallback_retries_preserving_real_error_in_cooldown():
    assert cached_planning({"local": {"planning_attempted": True, "planning_reason": "search_time_limit"}},
                           now=NOW, authorized=True) == (None, "planning_not_admitted", True)
    states = {"local": {"planning_retry_after": (NOW + timedelta(seconds=90)).isoformat(),
                        "planning_reason": "invalid_query_plan"}}
    assert cached_planning(states, now=NOW, authorized=True)[2]
    states["local"]["planning_reason"] = "output_limit"
    assert cached_planning(states, now=NOW, authorized=True) == (None, "output_limit", False)
    assert cached_planning(states, now=NOW + timedelta(seconds=91), authorized=True)[2]
