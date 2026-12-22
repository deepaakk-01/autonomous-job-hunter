"""The default candidate journey, from a verified resume to unsubmitted drafts."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import zip_longest
import logging
import re
from typing import TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph

from app.agents.discovery_terms import match_reason
from app.agents.job_discovery import Context, DiscoveryResult, plan_terms
from app.agents.role_context import CandidateSnapshot
from app.integrations.job_boards import BOARDS, Listing
from app.integrations.job_verification import SourceCheck
from app.services.application_documents import ApplicationDocumentError, build_package, source_lines, terms
from app.services.application_tailoring import TailoringChoices, candidate_concepts, concepts
from app.services.candidate_resume import CandidateResume, candidate_resume, qualifications
from app.services.hunt_eligibility import assess_location, country_for, metro_matches, preference_matches, work_mode_for
from app.services.discovery_persistence import hunt_observation
from app.services.resume_skills import named_skills
from app.services.job_matching import CandidateMatchContext, compare_requirement, discovery_experience
from app.services.job_requirement_analysis import deterministic_requirements
from app.services.job_requirement_preview import risk_warnings

_ROLE_NAMES = (
    "machine learning engineer", "data scientist", "data analyst", "business analyst", "data engineer",
    "software engineer", "software developer", "frontend developer", "backend developer", "product manager",
    "project manager", "graphic designer", "ux designer", "customer support specialist",
    "customer success manager", "sales representative", "marketing specialist", "content writer",
    "accountant", "payroll analyst", "financial analyst", "operations coordinator", "recruiter",
    "human resources specialist", "administrative assistant", "medical assistant", "teacher",
    "generative ai engineer", "python developer", "ai engineer",
)
_BOARDS = {board.key: board for board in BOARDS}
_LOGGER = logging.getLogger("autonomous_job_hunter")
_SENIOR = re.compile(r"\b(?:senior|sr|staff|principal|director|lead|head of|executive)\b", re.I)
_ENTRY = re.compile(r"\b(?:junior|entry.level|fresher|graduate|intern(?:ship)?|trainee|associate)\b", re.I)
_INFRA = re.compile(r"\b(?:sre|site reliability|infrastructure|devops|platform operations|security engineer)\b", re.I)
_ENGINEERING = re.compile(r"\b(?:engineer|developer|engineering)\b", re.I)
_ROLE_ALIASES = {
    "generative ai engineer": ("AI Engineer", "LLM Engineer", "Applied AI Engineer", "AI ML Engineer",
                               "Generative AI Developer", "Agentic AI Developer"),
    "python developer": ("Python Engineer", "Backend Engineer", "Backend Developer", "Python Backend",
                         "Python AI ML Engineer", "Software Engineer Python"),
}
_ROLE_SIGNALS = {
    "generative ai engineer": {"LLMs", "Retrieval", "Agent orchestration"},
    "python developer": {"Python", "Django"},
}


@dataclass(frozen=True)
class SearchRole:
    role_title: str
    suggested_search_terms: tuple[str, ...] = ()

    def __post_init__(self):
        aliases = _ROLE_ALIASES.get(self.role_title.casefold(), ())
        object.__setattr__(self, "suggested_search_terms",
                           tuple(dict.fromkeys((*self.suggested_search_terms, *aliases))))


def source_role_hints(resume: str) -> tuple[SearchRole, ...]:
    source = " ".join(resume.casefold().split())
    exact = [role for role in _ROLE_NAMES if re.search(rf"\b{role}\b", source)]
    if exact:
        return tuple(SearchRole(role) for role in exact[:4])
    evidence = terms(" ".join(source_lines(resume)))
    patterns = (
        ({"sql", "excel"}, "data analyst"),
        ({"payroll", "reconciliation"}, "payroll analyst"),
        ({"python", "django"}, "backend developer"),
        ({"javascript", "react"}, "frontend developer"),
        ({"invoices", "bookkeeping"}, "accountant"),
        ({"langgraph", "rag"}, "generative ai engineer"),
        ({"python", "fastapi"}, "python developer"),
    )
    return tuple(SearchRole(role) for required, role in patterns if required <= evidence)[:3]


@dataclass(frozen=True)
class HuntPreferences:
    location: str = ""
    work_mode: str = ""
    employment_type: str = ""
    relocation: str = ""


class HuntResult(TypedDict, total=False):
    discovery: DiscoveryResult
    finalists: list[tuple[Listing, dict, set[str], list[str]]]
    eligibility_review: list[dict]
    checked: int
    verified: int
    known_disqualifications: int
    available: list[UUID]
    failures: int
    failure_reasons: dict[str, int]
    coverage: dict[str, int]
    shortlist: list[dict]
    selection_reasons: dict[str, str]


def run_hunt(
    snapshot: CandidateSnapshot,
    resume: str,
    context: Context,
    preferences: HuntPreferences,
    *,
    discover_jobs: Callable[[Context], DiscoveryResult],
    verify: Callable[[Listing], SourceCheck],
    persist: Callable[[dict, dict], UUID | None],
    profile: CandidateResume | None = None,
    tailor: Callable[[Listing, set[str]], TailoringChoices | None] | None = None,
    specific: Listing | None = None,
    max_packages: int = 3,
    max_validation: int = 12,
) -> HuntResult:
    profile = profile if profile is not None else candidate_resume(resume)
    source_terms = candidate_concepts(profile)
    search_terms = plan_terms(context.roles)
    senior_wording = any(_SENIOR.search(item.title) for item in profile.experience)
    # Confirmed evidence is separate, used for comparisons, not inferred from resume wording.
    candidate = CandidateMatchContext.from_facts(snapshot.facts, as_of=datetime.now(UTC).date())
    projects = profile.documented_projects()

    def discover(_state: HuntResult) -> HuntResult:
        return {} if specific else {"discovery": discover_jobs(context)}

    early = not profile.experience and not candidate.experience.professional_months
    home = country_for(profile.location)
    core_skills = named_skills(resume)

    def qualifications_match(quote: str) -> bool:
        # Treat exact degree alternatives as source-backed only when the
        # posting says that pursuing a degree is acceptable.
        alternatives = re.findall(r"\b(?:BCA|MCA|BSc|MSc|BTech|MTech|MBA)\b", quote, re.I)
        expanded = {
            "bca": "bachelor of computer applications", "mca": "master of computer applications",
            "bsc": "bachelor of science", "msc": "master of science",
            "btech": "bachelor of technology", "mtech": "master of technology",
        }
        if re.search(r"\b(?:only|except|and|minimum grade|cgpa|percentage)\b|%", quote, re.I):
            return False
        for degree in qualifications(profile.education):
            ongoing = any(re.search(r"\b(?:present|ongoing|expected|pursuing)\b", item, re.I) for item in degree.metadata)
            if ongoing and not re.search(r"\b(?:pursuing|student|enrolled|currently studying)\b", quote, re.I):
                continue
            title = degree.title.casefold()
            if any(re.search(rf"\b{re.escape(item.casefold())}\b", title)
                   or item.casefold() in expanded and expanded[item.casefold()] in title
                   for item in alternatives):
                return True
            if title in quote.casefold():
                return True
            if ("related discipline" in quote.casefold()
                    and re.search(r"\b(?:computer science|information technology)\b", quote, re.I)
                    and re.search(r"\b(?:computer applications|computer science|information technology)\b", title)):
                return True
        return False

    def overlap(job: Listing) -> set[str]:
        content = re.sub(r"(?ims)^company description\s*\n.*?(?=^required|^responsibilities|^about the role|\Z)",
                         "", job.description)
        evidence = source_terms & concepts(content)
        specific_skills = core_skills & named_skills(content)
        if not evidence or not match_reason(job.job_title, job.description, search_terms):
            return set()
        if _INFRA.search(job.job_title) and not any(
            _INFRA.search(role.role_title) for role in context.roles
        ) and not any(_INFRA.search(item.title) for item in profile.experience):
            return set()
        for role in context.roles:
            signals = _ROLE_SIGNALS.get(role.role_title.casefold())
            if signals is None or evidence & signals:
                # A language mention alone is insufficient evidence of fit
                # for a developer or engineer.
                if _ENGINEERING.search(job.job_title) and evidence <= {"Python", "Java", "SQL", "JavaScript", "TypeScript"}:
                    continue
                return evidence | specific_skills
        return set()

    def screen(job: Listing, relevant: set[str], *, requirements: bool = True):
        location = job.location_text or ""
        mode = work_mode_for(location, job.source_work_mode)
        geography = assess_location(advertised=job.location_text, work_mode=job.source_work_mode,
                                    description=job.description, preferred=preferences.location,
                                    residence=profile.location, relocation=preferences.relocation,
                                    preferred_mode=preferences.work_mode)
        material = geography.gaps
        if geography.incompatible:
            return material, [], False, True
        # A few single-offset countries have an unambiguous year-round civil
        # offset. Everywhere else, leave candidate time-zone eligibility open.
        known_offset = {"india": 5.5, "singapore": 8.0, "japan": 9.0}.get(home)
        if job.source_timezones and known_offset not in job.source_timezones:
            material.append("The remote posting specifies a time-zone requirement.")
        senior = bool(_SENIOR.search(" ".join((job.job_title, *job.source_seniority))))
        entry = bool(_ENTRY.search(" ".join((job.job_title, *job.source_seniority, job.source_employment_type or ""))))
        mid = any(level.casefold() == "mid-level" for level in job.source_seniority)
        if (senior and not senior_wording) or (mid and early and not entry):
            material.append("The listing calls for a career level the available employment evidence does not establish.")
        if preferences.employment_type and job.source_employment_type:
            normalized = re.sub(r"[\W_]+", "", job.source_employment_type.casefold())
            requested = re.sub(r"[\W_]+", "", preferences.employment_type.casefold())
            aliases = {"internship": {"intern", "internship"}, "contract": {"contract", "contractor"}}
            if not any(kind in normalized for kind in aliases.get(requested, {requested})):
                material.append("The advertised employment type differs from your preference.")
        gaps = ["Review any qualifications the employer still needs to confirm."]
        if requirements:
            experience = discovery_experience(job.description, candidate, early=early, documented_projects=projects)
            if experience.status != "strong":
                material.append(experience.evidence or experience.reason)
            for group in deterministic_requirements(job.description):
                if group.priority != "mandatory":
                    continue
                if group.kind == "professional_experience" and any(
                    group.evidence.splitlines()[-1] == rule.evidence.splitlines()[-1]
                    for rule in experience.requirements
                ):
                    continue
                item = compare_requirement(group, candidate)
                if item.satisfied is False:
                    return material, gaps, True, False
                if item.satisfied is not None:
                    continue
                if group.kind == "education" and qualifications_match(group.evidence):
                    continue
                if group.kind in {"geography", "authorization", "professional_experience", "education",
                                  "travel_or_relocation", "certification", "seniority"} or (
                    group.kind == "skill" and group.relation != "any_of"
                    and named_skills(group.evidence) - core_skills
                ):
                    material.append(group.evidence)
                elif group.kind == "skill" and group.relation == "any_of" and not named_skills(group.evidence) & core_skills:
                    material.append(group.evidence)
                else:
                    gaps.append(group.evidence)
        local = metro_matches(profile.location, location)
        category = ("accessible_remote" if mode == "remote" else "local" if local
                    else "domestic" if home and home == country_for(location) else "other")
        rank = (bool(preferences.location and preference_matches(preferences.location, location)),
                int(category == "local"), int(category == "domestic"), entry if early else not entry,
                len(relevant), int(not senior))
        return list(dict.fromkeys(material)), list(dict.fromkeys(gaps)), False, False, category, rank

    def shortlist(state: HuntResult) -> HuntResult:
        finalists = []
        reasons = {}
        needs_review = []
        checked = verified = disqualified = 0
        coverage = dict(local=0, domestic=0, accessible_remote=0, other=0, promising=0, eligibility_pending=0,
                        geographic_mismatch=0)
        ranked = []
        discovered = [specific] if specific else state["discovery"].jobs
        for job in discovered:
            relevant = overlap(job)
            if specific:
                ranked.append(((), job))
                continue
            if not relevant or risk_warnings(job.description):
                reasons[job.source_url] = "The posting lacks sufficient candidate alignment or raises a listing safety concern."
                continue
            screened = screen(job, relevant)
            material, _, excluded, geographic_mismatch = screened[:4]
            if geographic_mismatch:
                coverage["geographic_mismatch"] += 1
                reasons[job.source_url] = "The advertised location or work arrangement is incompatible."
                continue
            if excluded:
                disqualified += 1
                reasons[job.source_url] = "A mandatory qualification contradicts confirmed candidate evidence."
                continue
            if material:
                reasons[job.source_url] = f"Eligibility needs review. {material[0]}"
                coverage["eligibility_pending"] += 1
                if len(needs_review) < 12:
                    needs_review.append({"title": job.job_title, "company": job.company_name, "gaps": material[:4]})
                continue
            category, rank = screened[4:]
            coverage[category] += 1
            coverage["promising"] += 1
            ranked.append((rank, job))
        ranked.sort(key=lambda item: item[0], reverse=True)
        employers = {}
        for _, job in ranked:
            key = re.sub(r"\W+", "", job.company_name.casefold())
            employers.setdefault(key, []).append(job)
        # Give the highest-ranked posting from each employer a verification
        # chance before spending attempts on a second posting from any employer.
        for found in [job for group in zip_longest(*employers.values()) for job in group if job is not None][:max_validation]:
            if len(finalists) >= max(6, max_packages + 2):
                break
            checked += 1
            check = verify(found)
            job = check.listing
            if (check.availability != "verified_open" or job is None or check.identity_issue
                    or check.destination_issue or risk_warnings(job.description)):
                reasons[found.source_url] = "The application channel or current listing could not be confirmed safely."
                continue
            verified += 1
            relevant = overlap(job)
            if not relevant:
                reasons[found.source_url] = "The verified posting lacks sufficient alignment with candidate evidence."
                continue
            screened = screen(job, relevant)
            material, gaps, excluded, geographic_mismatch = screened[:4]
            if geographic_mismatch:
                coverage["geographic_mismatch"] += 1
                reasons[found.source_url] = "The verified location or work arrangement is incompatible."
                continue
            if excluded:
                disqualified += 1
                reasons[found.source_url] = "A mandatory qualification contradicts confirmed candidate evidence."
                continue
            if material:
                reasons[found.source_url] = f"Eligibility needs review. {material[0]}"
                coverage["eligibility_pending"] += 1
                if len(needs_review) < 12:
                    needs_review.append({"title": job.job_title, "company": job.company_name, "gaps": material[:4]})
                continue
            try:
                observation = hunt_observation(job, _BOARDS.get(job.source_key))
            except ValueError:
                reasons[found.source_url] = "The source does not support application package preparation."
                continue
            finalists.append((job, observation, relevant, gaps[:7]))
        return {"finalists": finalists, "checked": checked, "verified": verified,
                "known_disqualifications": disqualified, "eligibility_review": needs_review, "coverage": coverage,
                "selection_reasons": reasons,
                "shortlist": [{"title": job.job_title, "company": job.company_name, "location": job.location_text,
                               "mode": work_mode_for(job.location_text or "", job.source_work_mode),
                               "url": job.source_url, "source": posting["metadata"].get("source_name"),
                               "alignment": sorted(relevant)[:5], "gaps": gaps[1:]}
                              for job, posting, relevant, gaps in finalists]}

    def prepare(state: HuntResult) -> HuntResult:
        available = []
        needs_review = list(state["eligibility_review"])
        reasons = dict(state["selection_reasons"])
        failed_rendering = failed_persistence = failed_layout = 0
        for job, posting, relevant, gaps in state["finalists"]:
            if len(available) >= max_packages:
                break
            try:
                choices = tailor(job, relevant) if tailor else None
                if choices and choices.fit != "supported":
                    needs_review.append({"title": job.job_title, "company": job.company_name,
                                         "gaps": ["AI-assisted review did not establish a strong match for the main responsibilities."]})
                    reasons[job.source_url] = "The review could not establish a strong match for the main responsibilities."
                    continue
                package = build_package(snapshot.master_id, resume, posting, relevant=relevant, gaps=gaps,
                                        candidate=profile, choices=choices)
            except ApplicationDocumentError as error:
                _LOGGER.warning("Application document rendering failed (%s)", error.code)
                if error.code == "one_page_limit":
                    failed_layout += 1
                    reasons[job.source_url] = "The grounded resume could not fit within the package page limit."
                else:
                    failed_rendering += 1
                    reasons[job.source_url] = "The application documents could not be rendered."
                continue
            package["profile_version"] = snapshot.profile_version
            application_id = persist(posting, package)
            if application_id is None:
                failed_persistence += 1
                reasons[job.source_url] = "The application package could not be saved safely."
            elif application_id not in available:
                available.append(application_id)
        failure_reasons = {reason: count for reason, count in (
            ("document_rendering", failed_rendering), ("one_page_limit", failed_layout),
            ("persistence", failed_persistence),
        ) if count}
        return {"available": available, "failures": failed_rendering + failed_layout + failed_persistence,
                "failure_reasons": failure_reasons, "eligibility_review": needs_review, "selection_reasons": reasons}

    graph = StateGraph(HuntResult)
    graph.add_node("discover", discover)
    graph.add_node("shortlist", shortlist)
    graph.add_node("prepare", prepare)
    graph.add_edge(START, "discover")
    graph.add_edge("discover", "shortlist")
    graph.add_edge("shortlist", "prepare")
    graph.add_edge("prepare", END)
    return graph.compile().invoke({})
