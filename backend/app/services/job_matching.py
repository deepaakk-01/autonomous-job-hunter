"""Conservative comparisons against the candidate's current confirmed facts."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from pydantic import BaseModel

from app.agents.role_context import EligibleFact
from app.services.candidate_intelligence import ExperienceSummary, summarize_experience
from app.services.job_requirement_analysis import (
    GroundedGroup, NON_QUALIFICATIONS, _priority, has_illustrative_examples, passage_category, source_passages,
)
from app.services.job_requirement_preview import extract_requirements
from app.services.resume_skills import named_skills

_EXPERIENCE = re.compile(
    r"(?:minimum(?: of)? |at least |maximum(?: of)? |no more than |up to )?"
    r"(?P<low>[0-9]{1,2})(?:(?:\s*[-–]\s*)(?P<high>[0-9]{1,2})|(?P<plus>\+))? "
    r"(?P<unit>years?|months?) of (?:total )?(?P<kind>professional|internship) experience"
    r"(?: (?:is )?(?:required|preferred))?[.!]?", re.I,
)
_MAXIMUM = re.compile(r"^(?:maximum|no more than|up to)\b", re.I)
_NUMBER_WORDS = {word: number for number, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
_NUMBER = r"\b(?:\d{1,2}|" + "|".join(_NUMBER_WORDS) + r")\b"
_DURATION = re.compile(
    rf"(?P<minimum>{_NUMBER})(?:\s*(?:[-–—]|to)\s*(?P<high>{_NUMBER}))?\+?\s*(?P<unit>years?|months?)\b", re.I,
)
_PROJECT_ALTERNATIVE = re.compile(
    r"\bor\s+(?P<project>(?:(?:strong|relevant|substantial)\s+)?(?:personal|academic|portfolio) projects?[^.;]*)", re.I,
)
_EXPERIENCE_CUE = re.compile(r"\b(?:experience|worked|in a similar role)\b", re.I)
_PROJECT_ACTIVITY = re.compile(r"\b(?:built|developed|implemented|deployed|trained|evaluated|designed|created|tested)\b", re.I)
_ML_PROJECT = re.compile(r"\b(?:machine learning|ML models?|ML skills|computer vision|deep learning)\b", re.I)


@dataclass(frozen=True)
class ExperienceRequirement:
    minimum_months: int
    advertised_upper_months: int | None
    priority: str
    evidence: str
    project_alternative: str | None = None
    specialist: bool = False
    internship: bool = False
    explicit_ceiling: bool = False


@dataclass(frozen=True)
class ExperienceFit:
    status: str
    requirements: tuple[ExperienceRequirement, ...]
    reason: str = ""
    evidence: str | None = None


def discovery_experience(description: str, context: CandidateMatchContext, *, early: bool,
                         documented_projects: tuple[str, ...] = ()) -> ExperienceFit:
    """Compare the candidate with contextual experience clauses without promoting projects to employment."""
    requirements = []
    for passage in source_passages(description)[0].values():
        if passage_category(passage) in NON_QUALIFICATIONS or has_illustrative_examples(passage.text):
            continue
        line = passage.text
        if not (_EXPERIENCE_CUE.search(line) or re.search(r"\b(?:minimum|at least|maximum|up to)\b", line, re.I)):
            continue
        alternative = _PROJECT_ALTERNATIVE.search(line)
        for index, match in enumerate(_DURATION.finditer(line)):
            if alternative and match.start() >= alternative.start():
                break
            factor = 12 if match["unit"].lower().startswith("year") else 1
            minimum, high = match["minimum"].lower(), (match["high"] or "").lower()
            lower = (int(minimum) if minimum.isdigit() else _NUMBER_WORDS[minimum]) * factor
            upper = (int(high) if high.isdigit() else _NUMBER_WORDS[high]) * factor if high else None
            if upper is not None and upper < lower:
                continue
            scope = line[match.end():].split(" or ", 1)[0]
            prefix = line[:match.start()].strip()
            ceiling = bool(_MAXIMUM.search(prefix))
            priority = _priority(passage)
            if priority == "ambiguous" and passage.section != "preferred" and re.search(
                r"\b(?:minimum(?: of)?|at least|maximum(?: of)?|no more than|up to)$", prefix, re.I
            ):
                priority = "mandatory"
            clause = line[match.end():].split(",", 1)[0]
            if re.search(r"\b(?:preferred|desirable|a plus|nice to have)\b", clause, re.I) and passage.section != "mandatory":
                priority = "preferred"
            requirements.append(ExperienceRequirement(
                0 if ceiling else lower, lower if ceiling else upper, priority,
                f"{passage.heading}\n{line}" if passage.heading else line,
                alternative["project"] if alternative and not index else None,
                specialist=bool(index or re.search(r"\b(?:experience (?:with|building|developing|using)|experience (?:in|of) [^.,]* with)\b", scope, re.I)),
                internship=bool(re.match(r"\s+of internship experience\b", scope, re.I)), explicit_ceiling=ceiling,
            ))
    required = [item for item in requirements if item.priority == "mandatory"]
    general = [item for item in required if not (item.specialist or item.internship or item.project_alternative or item.explicit_ceiling)]
    if len({item.minimum_months for item in general}) > 1:
        return ExperienceFit("uncertain", tuple(requirements), "The posting states conflicting mandatory experience minimums.",
                             "\n".join(dict.fromkeys(item.evidence for item in general)))
    documented = context.experience.professional_months
    exact = context.experience.explicitly_reported_total_months
    if exact is not None and documented is not None and exact < documented:
        return ExperienceFit("uncertain", tuple(requirements), "Confirmed experience dates and the reported total conflict.")
    professional = documented if exact is None else exact
    for item in sorted(required, key=lambda value: value.minimum_months, reverse=True):
        if early and item.minimum_months > 36 and not item.project_alternative and (
            professional is None or professional < item.minimum_months
        ):
            return ExperienceFit("unsuitable", tuple(requirements),
                                 "The mandatory experience minimum is beyond an early-career stretch.", item.evidence)
    for item in required:
        months = context.experience.internship_months if item.internship else professional
        if item.explicit_ceiling:
            if not item.internship and exact is not None and exact <= item.advertised_upper_months:
                continue
            return ExperienceFit("uncertain", tuple(requirements), "The stated maximum requires a confirmed experience total.", item.evidence)
        if months is not None and months >= item.minimum_months and not item.specialist:
            continue
        if item.project_alternative:
            expected_skills = named_skills(description) - {"Python", "SQL", "Git", "JavaScript"}
            projects = (*documented_projects, *(" ".join(_lines(value))
                         for fact, value in context.facts if fact.category == "project"))
            for project in projects:
                if _PROJECT_ACTIVITY.search(project) and (
                    (_ML_PROJECT.search(item.project_alternative) and _ML_PROJECT.search(project))
                    or (not _ML_PROJECT.search(item.project_alternative) and expected_skills & named_skills(project))
                ):
                    break
            else:
                return ExperienceFit("stretch", tuple(requirements),
                                     "The posting accepts relevant personal projects as an alternative. Confirm project evidence or the required work history.", item.evidence)
            continue
        status = "uncertain" if item.specialist or item.internship else "stretch"
        return ExperienceFit(status, tuple(requirements), "The required type or duration of experience needs confirmation.", item.evidence)
    ambiguous = [item for item in requirements if item.priority == "ambiguous"]
    if ambiguous:
        critical = max(ambiguous, key=lambda item: item.minimum_months)
        if early and critical.minimum_months > 36 and not critical.project_alternative:
            return ExperienceFit("unsuitable", tuple(requirements),
                                 "The posting advertises an experience level beyond an early-career stretch.", critical.evidence)
        return ExperienceFit("uncertain", tuple(requirements),
                             "The posting leaves some experience requirements unclear.", critical.evidence)
    return ExperienceFit("strong", tuple(requirements))
_SKILL_QUALIFIER = re.compile(r"\b(?:years?|months?|professional|commercial|production|"
                              r"expert|fluent|native|advanced|equivalent|"
                              r"without|except|must not|not required|no prior)\b", re.I)
_DEGREE_LEVEL = re.compile(r"\b(?:bachelor|master|doctoral|doctorate|ph\.?d|diploma|degree)\b", re.I)
_CREDENTIAL_VALIDITY = re.compile(r"\b(?:current|valid|active|unexpired)\b", re.I)
_LANGUAGE = re.compile(r"\b(?:language|fluency|fluent|bilingual|speaking|proficiency)\b", re.I)
_FLUENCY = re.compile(r"\b(?:fluency|fluent)\b", re.I)
_LANGUAGE_LEVEL = re.compile(r"\b(?:native|bilingual|professional|advanced|working|[abc][12])\b", re.I)
_CONDITIONAL = re.compile(r"\b(?:unless|except|subject to|provided that)\b", re.I)
_SKILL_WORD = re.compile(r"[a-z][a-z0-9+#./-]{0,30}(?: [a-z][a-z0-9+#./-]{0,25}){0,2}", re.I)
_INDEPENDENT_SKILLS = (
    re.compile(r"^strong (?P<terms>.+?)(?: development)? skills\b", re.I),
    re.compile(r"^(?:hands-on )?experience (?:with|in) (?P<terms>.+?)(?: (?:for|to) |[.!]?$)", re.I),
)


class CandidateEvidence(BaseModel):
    fact_id: UUID
    category: str
    text: str


class IndividualEvidence(BaseModel):
    item: str
    confirmed: CandidateEvidence | None


class RequirementComparison(BaseModel):
    requirement: GroundedGroup
    satisfied: bool | None
    explanation: str
    candidate_evidence: list[CandidateEvidence]
    individual_evidence: list[IndividualEvidence] = []


@dataclass(frozen=True)
class CandidateMatchContext:
    facts: tuple[tuple[EligibleFact, object], ...]
    experience: ExperienceSummary

    @classmethod
    def from_facts(cls, facts: tuple[EligibleFact, ...], *, as_of: date) -> "CandidateMatchContext":
        values = tuple((fact, json.loads(fact.value_json)) for fact in facts)
        experience = summarize_experience(
            ((str(fact.fact_id), value) for fact, value in values if fact.category == "employment_experience"),
            as_of=as_of,
        )
        return cls(values, experience)


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split()).strip(" .;:")


def _lines(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, dict):
        details = value.get("details", [])
        return tuple(line for line in (value.get("summary"), *(details if isinstance(details, list) else []))
                     if isinstance(line, str))
    return ()


def _citation(fact: EligibleFact, text: str) -> CandidateEvidence:
    return CandidateEvidence(fact_id=fact.fact_id, category=fact.category, text=text)


def _experience(evidence: str, group: GroundedGroup, context: CandidateMatchContext) -> tuple[bool | None, str, list[CandidateEvidence]]:
    unknown = (None, "The confirmed timeline cannot establish the required type or duration of experience.", [])
    if group.relation != "single":
        return unknown
    match = _EXPERIENCE.fullmatch(evidence)
    if match is None:
        return unknown
    factor = 12 if match["unit"].lower().startswith("year") else 1
    first = factor * int(match["low"])
    upper_only = bool(_MAXIMUM.match(evidence))
    if upper_only and (match["plus"] or match["high"]):
        return unknown
    minimum = None if upper_only else first
    maximum = factor * int(match["high"]) if match["high"] else first if upper_only else None
    if minimum is not None and maximum is not None and maximum < minimum:
        return unknown
    internship = match["kind"].lower() == "internship"
    facts = context.experience
    lower = facts.internship_months if internship else facts.professional_months
    exact = None if internship else facts.explicitly_reported_total_months
    lower_refs = {period.fact_id: period.source_range for period in facts.periods
                  if (period.kind == "internship") == internship and period.full_months and period.source_range}
    covered = [_citation(fact, lower_refs[str(fact.fact_id)]) for fact, _ in context.facts if str(fact.fact_id) in lower_refs]
    if exact is not None and lower is not None and exact < lower:
        return None, "Confirmed dates and the explicitly reported total conflict.", covered
    if exact is not None:
        exact_evidence = []
        for fact, value in context.facts:
            if fact.category != "employment_experience" or not isinstance(value, dict):
                continue
            for line in _lines(value):
                single = summarize_experience([(str(fact.fact_id), {"summary": line, "details": []})], as_of=facts.as_of)
                if single.explicitly_reported_total_months == exact:
                    exact_evidence.append(_citation(fact, line))
                    break
        if exact_evidence:
            satisfied = (minimum is None or exact >= minimum) and (maximum is None or exact <= maximum)
            return satisfied, f"The confirmed, explicitly reported total is {exact} months.", exact_evidence
    if lower is not None and maximum is not None and lower > maximum:
        return False, f"Confirmed dates cover at least {lower} months, beyond the stated maximum.", covered
    if lower is not None and minimum is not None and maximum is None and lower >= minimum:
        return True, f"Confirmed dates cover {lower} non-overlapping full months of the required experience type.", covered
    if lower is not None:
        return None, f"Confirmed dates establish {lower} full months of coverage. The complete total is unknown.", covered
    return unknown


def _term_evidence(group: GroundedGroup, context: CandidateMatchContext, evidence: str) -> list[CandidateEvidence | None]:
    categories = {
        "skill": {"technical_skill", "employment_experience", "project"},
        "education": {"education"}, "certification": {"certification"},
        "academic_or_project_experience": {"project"},
    }.get(group.kind, set())
    language = group.kind == "other" and _LANGUAGE.search(evidence)
    if language:
        categories = {"language"}
    hits = []
    for item in group.items:
        expected = {_normalize(item)}
        if language and _LANGUAGE_LEVEL.search(evidence) and not _LANGUAGE_LEVEL.search(item):
            hits.append(None)
            continue
        if language and _FLUENCY.search(evidence) and not _FLUENCY.search(item):
            expected = {f"fluent {_normalize(item)}", f"{_normalize(item)} (fluent)"}
        if group.kind == "education" and _DEGREE_LEVEL.search(evidence) and not _DEGREE_LEVEL.search(item):
            hits.append(None)
            continue
        hit = None
        for fact, value in context.facts:
            if fact.category not in categories:
                continue
            lines = _lines(value)
            if fact.category in {"education", "certification"}:
                if fact.category == "certification" and any(re.search(r"\b(?:expired|revoked|inactive)\b", line, re.I) for line in lines):
                    continue
                lines = lines[:1]
            for line in lines:
                normalized = _normalize(line)
                if group.kind == "skill" and fact.category != "technical_skill":
                    normalized = re.sub(r"^(?:used|worked with|responsibility:)\s+", "", normalized)
                if normalized in expected:
                    hit = _citation(fact, line)
                    break
            if hit:
                break
        hits.append(hit)
    return hits


def compare_requirement(group: GroundedGroup, context: CandidateMatchContext) -> RequirementComparison:
    individual = []

    def result(satisfied: bool | None, explanation: str, refs: list[CandidateEvidence] | None = None):
        return RequirementComparison(requirement=group, satisfied=satisfied, explanation=explanation,
                                     candidate_evidence=refs or [], individual_evidence=individual)

    evidence = " ".join(group.evidence.rsplit("\n", 1)[-1].split())
    if has_illustrative_examples(group.evidence):
        return result(None, "Illustrative examples do not establish required individual qualifications.")
    if group.kind == "authorization":
        return result(None, "Work authorization needs applicable, candidate-confirmed evidence under the approved policy.")
    if group.kind in {"geography", "work_arrangement", "travel_or_relocation"}:
        return result(None, "The candidate’s ability or willingness to meet this condition is unverified.")
    if _CONDITIONAL.search(evidence):
        return result(None, "The qualification depends on a condition that the confirmed facts do not establish.")
    if group.kind == "professional_experience" or _EXPERIENCE.fullmatch(evidence):
        return result(*_experience(evidence, group, context))
    if group.kind == "skill" and group.relation == "ambiguous":
        for pattern in _INDEPENDENT_SKILLS:
            match = pattern.match(evidence.lstrip("-• "))
            if match:
                terms = [term.strip() for term in re.split(r",\s*(?:and |or )?|\s+(?:and|or)\s+", match["terms"], flags=re.I)]
                if 1 <= len(terms) <= 8 and all(_SKILL_WORD.fullmatch(term) for term in terms):
                    hits = _term_evidence(group.model_copy(update={"items": terms}), context, evidence)
                    individual = [IndividualEvidence(item=item, confirmed=hit) for item, hit in zip(terms, hits, strict=True)]
                break
    if group.relation == "ambiguous":
        return result(None, "The source leaves the qualification relationship uncertain. Individual evidence is shown where identifiable.")
    if ((group.kind in {"skill", "academic_or_project_experience"} and _SKILL_QUALIFIER.search(evidence))
            or (group.kind == "certification" and _CREDENTIAL_VALIDITY.search(evidence))):
        return result(None, "The source requires a qualification or level beyond an exact-term comparison.")
    hits = _term_evidence(group, context, evidence)
    refs = list({ref.fact_id: ref for ref in hits if ref is not None}.values())
    satisfied = (any(hits) if group.relation == "any_of" else all(hits)) if hits else False
    if satisfied:
        return result(True, "The cited confirmed facts support the exact requirement terms.", refs)
    return result(None, "Confirmed facts do not establish this requirement or prove a gap.", refs)


def preliminary_requirements(description: str) -> tuple[GroundedGroup, ...]:
    """Only deterministic, independently quoted clauses from the current snapshot."""
    kinds = {"experience": "professional_experience", "travel": "travel_or_relocation"}
    return tuple(GroundedGroup(
        kind=kinds.get(rule.kind, rule.kind), priority="mandatory" if rule.mandatory else "preferred",
        relation="single", evidence_id=index, items=[rule.description], evidence=rule.evidence,
    ) for index, rule in enumerate(extract_requirements(description))
        if not has_illustrative_examples(rule.evidence) and not re.search(r"\b(?:or|either|one of|any of)\b", rule.evidence, re.I))
