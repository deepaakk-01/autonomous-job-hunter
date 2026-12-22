"""Conservative local requirement extraction and evidence comparison."""

import json
import re
from typing import Literal

from pydantic import BaseModel

from app.agents.role_context import EligibleFact
from app.integrations.job_boards import DESCRIPTION_LIMIT_MARKER

Kind = Literal["skill", "experience", "education", "certification", "geography", "authorization", "travel"]


class Requirement(BaseModel):
    kind: Kind
    description: str
    evidence: str
    mandatory: bool
    minimum_years: int | None = None
    maximum_years: int | None = None


class Assessment(BaseModel):
    requirement: Requirement
    satisfied: bool | None
    explanation: str


class RiskWarning(BaseModel):
    message: str
    evidence: str


_MANDATORY = re.compile(r"\b(?:required|mandatory|must(?:\s+have)?|at least|minimum|maximum|no more than)\b", re.I)
_PREFERRED = re.compile(r"\b(?:prefer(?:red|able)?|nice to have|a plus|desirable)\b", re.I)
_EXPERIENCE = re.compile(r"\b(?:(?P<range_start>[0-9]{1,2})\s*[-–]\s*)?(?P<years>[0-9]{1,2})\+?\s+years?\s+(?:of\s+)?(?:total\s+)?(?:(?:professional|relevant|industry|work)\s+)?experience\b", re.I)
_SKILL = re.compile(r"\b(?:experience|proficiency|fluency|knowledge)\s+(?:with|in|of)\s+(?P<skill>[^,;.\n]{1,90})", re.I)
_SKILL_SUFFIX = re.compile(r"^(?P<skill>[\w+#./ -]{1,45}?)\s+(?:is\s+)?(?:required|preferred)\s*[.!]?$", re.I)
_NO_SPONSORSHIP = r"no (?:visa )?sponsorship|sponsorship is not available"
_AUTH = re.compile(rf"\b(?:authori[sz](?:ed|ation) to work|work authori[sz]ation|work permit|visa sponsorship|{_NO_SPONSORSHIP})\b", re.I)
_GEO = re.compile(r"\b(?:must (?:be based|reside|live|be located) in|(?:remote|hybrid) (?:within|only in)|(?:US|USA|UK|India|Canada) only)\b", re.I)
_EDUCATION = re.compile(r"\b(?:bachelor|master|doctoral|doctorate|ph\.?d|degree|diploma)\b", re.I)
_CERT = re.compile(r"\b(?:certified|certification|certificate|licen[cs]e)\b", re.I)
_TRAVEL = re.compile(r"\b(?:travel|relocat(?:e|ion))\b", re.I)
_TOTAL = re.compile(r"^([0-9]{1,2}) years? of total professional experience[.!]?$", re.I)
_RESTRICTION_CONTINUATION = re.compile(
    r"(?:[;\n\r]+)[ \t]*(?:[-•][ \t]*)?(?=(?:excluding|except(?: for)?|outside|limited to|"
    r"with the exception of|but not|only if)\b)", re.I,
)


def join_restriction_continuations(text: str) -> str:
    return _RESTRICTION_CONTINUATION.sub(" ", text)


def _clauses(text: str):
    # A detached exclusion can change the meaning of the preceding clause.
    joined = join_restriction_continuations(text)
    bounded = joined if len(joined) <= 16_000 else joined[:16_000].rpartition("\n")[0]
    return (part.strip() for part in re.split(r"[\n;]+|(?<=[.!?])\s+", bounded)
            if part.strip())


def extract_requirements(description: str) -> list[Requirement]:
    if description.rstrip().endswith(DESCRIPTION_LIMIT_MARKER):
        description = description.rstrip().removesuffix(DESCRIPTION_LIMIT_MARKER).rstrip()
        if not description.endswith((".", "!", "?")):
            description = description.rpartition("\n")[0]
    requirements = []
    for clause in _clauses(description):
        # Long, flattened sections and mixed mandatory/preferred clauses cannot
        # be attributed reliably by this preview.
        if len(clause) > 320 or re.search(r"\b(?:not required|not mandatory|need not|no experience)\b", clause, re.I):
            continue
        mandatory = _MANDATORY.search(clause)
        preferred = _PREFERRED.search(clause)
        if mandatory and preferred:
            continue
        evidence = {"description": clause, "evidence": clause, "mandatory": not bool(preferred)}
        years = _EXPERIENCE.search(clause)
        if years and (mandatory or preferred):
            value = int(years["years"])
            upper_only = bool(re.search(r"\b(?:maximum|no more than|up to)\b", clause, re.I))
            minimum = int(years["range_start"]) if years["range_start"] else None if upper_only else value
            maximum = value if upper_only or years["range_start"] else None
            if minimum is None or maximum is None or minimum <= maximum:
                requirements.append(Requirement(kind="experience", minimum_years=minimum, maximum_years=maximum, **evidence))
        elif mandatory or preferred or _GEO.search(clause) or re.search(rf"\b(?:{_NO_SPONSORSHIP})\b", clause, re.I):
            for kind, pattern in (("authorization", _AUTH), ("geography", _GEO),
                                  ("education", _EDUCATION), ("certification", _CERT), ("travel", _TRAVEL)):
                if pattern.search(clause):
                    requirements.append(Requirement(kind=kind, **evidence))
                    break
            else:
                match = _SKILL.search(clause) or _SKILL_SUFFIX.fullmatch(clause)
                if match:
                    skill = re.sub(r"\s+(?:is\s+)?(?:required|preferred)$", "", match["skill"], flags=re.I).strip()
                    if skill and not re.search(r"\b(?:and|or|no|not)\b", skill, re.I):
                        requirements.append(Requirement(kind="skill", **{**evidence, "description": skill}))
        if len(requirements) >= 16:
            break
    return requirements


def assess(requirement: Requirement, facts: tuple[EligibleFact, ...]) -> Assessment:
    def outcome(satisfied: bool | None, explanation: str) -> Assessment:
        return Assessment(requirement=requirement, satisfied=satisfied, explanation=explanation)

    if requirement.kind == "skill":
        target = " ".join(requirement.description.casefold().split())
        for fact in facts:
            if fact.category == "technical_skill":
                value = json.loads(fact.value_json)
                if isinstance(value, str) and " ".join(value.casefold().split()) == target:
                    return outcome(True, "An exact confirmed technical skill supports this requirement.")
        return outcome(None, "Confirm a matching technical skill if you have it. A missing fact does not establish a skill gap.")
    if requirement.kind == "experience":
        totals = set()
        for fact in facts:
            if fact.category != "employment_experience":
                continue
            value = json.loads(fact.value_json)
            value = value.get("summary") if isinstance(value, dict) else value
            match = _TOTAL.fullmatch(value.strip()) if isinstance(value, str) else None
            if match:
                totals.add(int(match[1]))
        # Never use project dates, sum overlapping jobs or apply an
        # unqualified career total to a role-specific experience threshold.
        if len(totals) == 1 and re.fullmatch(
            r"\s*(?:minimum(?: of)? |at least |maximum(?: of)? |no more than )?\d{1,2}"
            r"(?:\s*[-–]\s*\d{1,2}|\+)? years? of (?:total )?professional experience"
            r"(?: (?:is )?(?:required|preferred))?[.!]?\s*", requirement.evidence, re.I,
        ):
            years = next(iter(totals))
            fits = ((requirement.minimum_years is None or years >= requirement.minimum_years)
                    and (requirement.maximum_years is None or years <= requirement.maximum_years))
            return outcome(fits, "The confirmed professional experience total is within the stated bounds."
                           if fits else "The confirmed professional experience total is outside the stated bounds.")
        return outcome(None, "Review confirmed employment history for the required type and duration of experience.")
    guidance = {
        "authorization": "Confirm authorization for the employer’s jurisdiction through an approved process.",
        "geography": "Check the employer’s permitted work locations. A remote label is not evidence of worldwide eligibility.",
        "education": "Check the exact credential, level, and any employer-recognized equivalency.",
        "certification": "Check the exact certification and its validity with the employer.",
        "travel": "Confirm availability for the employer’s travel or relocation conditions.",
    }
    return outcome(None, guidance[requirement.kind])


_RISK = (
    (re.compile(r"\b(?:pay|submit|send|provide)\s+(?:us\s+)?(?:an?\s+|your\s+|the\s+)?(?:application|recruitment|processing) fee\b", re.I),
     "The listing appears to request a recruitment-related fee."),
    (re.compile(r"\b(?:send|pay|transfer)\b.{0,45}\b(?:gift cards?|cryptocurrency|bitcoin|wire transfer)\b", re.I),
     "The listing appears to request an unusual payment method."),
    (re.compile(r"\b(?:submit|send|email|provide|share)\s+(?:us\s+)?(?:your\s+|a\s+)?(?:bank account (?:number|details)|social security number|passwords?|otp)\b", re.I),
     "The listing appears to request sensitive information. Verify why it is needed and who receives it."),
)


def risk_warnings(description: str) -> list[RiskWarning]:
    findings = []
    for clause in _clauses(description):
        if re.search(r"\b(?:never|do not|don.t|will not|won.t|no fee|not required)\b", clause, re.I) or re.match(
            r"(?:please\s+)?report\b", clause, re.I,
        ):
            continue
        for pattern, message in _RISK:
            match = pattern.search(clause)
            if match and not any(finding.message == message for finding in findings):
                findings.append(RiskWarning(message=message, evidence=match[0]))
    return findings
