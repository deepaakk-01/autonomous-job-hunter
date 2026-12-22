"""Ground a bounded LLM search plan in a minimized candidate profile."""

import json
import logging
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.llm.interface import ModelCallError, UnsupportedStructuredOutputError, provider_failure_code
from sqlalchemy.exc import SQLAlchemyError
from app.agents.role_context import EligibleFact
from app.agents.discovery_terms import tokens
from app.services.candidate_intelligence import ExperienceSummary, summarize_experience
from app.services.candidate_resume import CandidateResume
from app.services.external_execution import ExecutionDenied, ExecutionScope, ExternalExecutionAdmission
from app.services.resume_skills import named_skills

PLAN_VERSION = 2
PLANNER_FORMAT = 3
_LOGGER = logging.getLogger(__name__)
_PROMPT = (
    "Suggest up to eight job roles ordered by priority. Use primary, alternative, skill, and adjacent "
    "categories. Return short occupational titles without names, employers, locations or contact details. "
    "Use the zero-based indices of the listed skills that support each title, or an empty list for an "
    "existing role. Use a grounded career level, or unspecified. Projects are not paid work and absent "
    "work history does not prove zero experience. Prefer distinct terms an employer would advertise for "
    "the same work and related work supported by the listed skills. Where career evidence supports it, "
    "include the common plain occupation title used in job ads and appropriate trainee or junior terms. "
    "Prefer aliases within the same profession over occupations that only share generic software or skills. "
    "Do not write search queries or claim eligibility."
)
_SAFE_LABEL = re.compile(r"[\w +#./'-]{2,80}\Z", re.UNICODE)


_CAREER_START = re.compile(r"\b(?:fresher|entry.level|new graduate|recent graduate|internship seeker)\b", re.I)
_CAREER_TITLE = re.compile(r"\b(?:junior|intern(?:ship)?|graduate trainee|entry.level|fresher)\b", re.I)


def early_career_evidence(profile: CandidateResume, experience: ExperienceSummary, *, titles=(),
                          employment: str = "") -> bool:
    """Do not turn missing employment records into a zero-experience claim."""
    if employment == "internship":
        return True
    if (profile.experience or experience.professional_months or experience.explicitly_reported_total_months
            or experience.undated_professional_records):
        return False
    return (bool(profile.internships or experience.internship_months)
            or any(_CAREER_TITLE.search(title) for title in titles)
            or any(_CAREER_START.search(value) for _, value in (*profile.goals, *profile.background)))


def search_label(value: str) -> str:
    value = re.sub(r"\(\s*(?:entry[- ]level|fresher|junior|internship)\s*\)", " ", value, flags=re.I)
    label = " ".join(value.replace("(", " ").replace(")", " ").split())
    if (not _SAFE_LABEL.fullmatch(label) or "www." in label.casefold() or "/" in label[:1]
            or re.search(r"(?:\d[ .()-]*){6,}|\.(?:com|org|net|io|in)\b", label, re.I)):
        return ""
    return label


class PlannedRole(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role_title: str = Field(min_length=2, max_length=80)
    category: Literal["primary", "alternative", "skill", "adjacent"]
    priority: int = Field(ge=1, le=20, strict=True)
    evidence: list[str] = Field(max_length=6)
    track: Literal["local", "remote", "both"]
    level: Literal["", "intern", "entry-level", "mid-level", "senior"]
    search_query: str = Field(default="", max_length=80)

    @property
    def suggested_search_terms(self) -> tuple[str, ...]:
        return ()


class QueryPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    roles: list[PlannedRole] = Field(min_length=1, max_length=16)


class RoleProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str
    category: Literal["primary", "alternative", "skill", "adjacent"]
    level: Literal["unspecified", "intern", "entry-level", "mid-level", "senior"]
    skill_ids: list[int]


class RoleProposals(BaseModel):
    model_config = ConfigDict(extra="forbid")
    roles: list[RoleProposal]


# A shared generic responsibility or title suffix is not domain evidence.
_FOCUS_GENERIC = frozenset((
    "assistant associate technician clerk intern internship trainee graduate support staff general specialist "
    "analyst coordinator officer operations inventory data administrative administration customer service "
    "entry level junior senior manager director lead supervisor professional consultant duties executive "
    "fresher i ii iii iv"
).split())


def focused_role_matches(preferred: str, proposed: str) -> bool:
    target, option = set(tokens(preferred)), set(tokens(proposed))
    if target == option or not target:
        return True
    anchors = target - _FOCUS_GENERIC
    if not anchors:
        return True
    other = option - _FOCUS_GENERIC
    return any(a == b or (min(len(a), len(b)) >= 6 and a[:6] == b[:6])
               for a in anchors for b in other)


def _ground_proposals(result: RoleProposals, evidence: dict, private: str) -> QueryPlan | None:
    known = evidence["skills"]
    existing = {title.casefold() for title in evidence["roles"]}
    anchor_roles = [role for role in evidence["roles"] if set(tokens(role)) - _FOCUS_GENERIC]
    seen, roles = set(), []
    for item in result.roles[:8]:
        title = search_label(item.title)
        key = title.casefold()
        skills = list(dict.fromkeys(known[index] for index in item.skill_ids[:6] if 0 <= index < len(known)))
        senior = item.level == "senior" or re.search(r"\b(?:senior|sr|staff|principal|director)\b", key)
        grounded_alias = any(focused_role_matches(role, title) for role in anchor_roles)
        if (not title or key in seen or (private and private in key)
                or (anchor_roles and key not in existing and not grounded_alias)
                or (not skills and key not in existing and not grounded_alias)
                or senior and not evidence["professional_history_present"]):
            continue
        seen.add(key)
        level = "" if item.level == "unspecified" else item.level
        roles.append(PlannedRole(role_title=title, category=item.category, priority=len(roles)+1,
                                 evidence=skills, track="both", level=level))
    return QueryPlan(roles=roles) if roles else None


def plan_evidence(profile: CandidateResume, roles: tuple[str, ...], confirmed: tuple[EligibleFact, ...] = ()) -> dict:
    entries = [*profile.experience, *profile.internships, *profile.projects]
    structured = " ".join([*(value for _, value in profile.skills),
                           *(entry.stack for entry in entries),
                           *(value for entry in entries for _, value in entry.details)])
    name = profile.name.casefold().strip()
    occupations = [label for role in roles if (label := search_label(role)) and (not name or name not in label.casefold())]
    known = [json.loads(item.value_json) for item in confirmed if item.category == "technical_skill"]
    skills = sorted(named_skills(structured + " " + " ".join(item for item in known if isinstance(item, str))))[:24]
    experience = summarize_experience((str(item.fact_id), json.loads(item.value_json)) for item in confirmed
                                      if item.category == "employment_experience")
    return {"roles": occupations[:8], "skills": skills,
            "confirmed_professional_months": experience.professional_months,
            "confirmed_internship_months": experience.internship_months,
            "professional_history_present": bool(profile.experience or experience.professional_months),
            "internship_history_present": bool(profile.internships), "projects_present": bool(profile.projects),
            "education_present": bool(profile.education)}


def build_query_plan(admission: ExternalExecutionAdmission, scope: ExecutionScope, profile: CandidateResume,
                     roles: tuple[str, ...], *, authorized: bool,
                     confirmed: tuple[EligibleFact, ...] = ()) -> tuple[QueryPlan | None, str | None]:
    evidence = plan_evidence(profile, roles, confirmed)
    if not authorized or not (evidence["roles"] or evidence["skills"]):
        return None, "authorization_required" if not authorized else "insufficient_profile_evidence"
    try:
        with admission.admit(scope, authorized=authorized) as model:
            for attempt in range(2):
                prompt = _PROMPT
                if attempt:
                    prompt += " Return only four supported roles and keep every field brief."
                try:
                    result = RoleProposals.model_validate(model.invoke_structured(
                        system_prompt=prompt, user_prompt=json.dumps(evidence), output_schema=RoleProposals,
                        max_output_tokens=1800,
                    ))
                    if plan := _ground_proposals(result, evidence, profile.name.casefold().strip()):
                        model.authorize()
                        return plan, None
                    reason = "planning_no_supported_roles"
                except UnsupportedStructuredOutputError as error:
                    reason = provider_failure_code(error)
                except ValidationError:
                    reason = "planning_schema_validation"
                _LOGGER.info("Job query planning rejected format=%d attempt=%d code=%s",
                             PLANNER_FORMAT, attempt + 1, reason)
                if not model.can_correct_output:
                    break
            return None, reason
    except ExecutionDenied as exc:
        return None, str(exc.blockers[0]) if exc.blockers else "planning_not_admitted"
    except ModelCallError as error:
        reason = provider_failure_code(error)
        _LOGGER.info("Job query planning provider stopped code=%s", reason)
        return None, reason
    except SQLAlchemyError:
        return None, "budget_admission_unavailable"
