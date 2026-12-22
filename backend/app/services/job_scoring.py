"""Deterministic Phase 5B suitability and eligibility policy."""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext
from math import prod
import re
from typing import Literal
import unicodedata
from uuid import UUID

from pydantic import BaseModel

from app.services.job_matching import CandidateEvidence, RequirementComparison

POLICY_VERSION = "v1.0"
WEIGHTS = {
    "required_qualifications": 35,
    "professional_experience": 25,
    "education_credentials": 15,
    "preferred_qualifications": 15,
    "career_role_relevance": 10,
}
Eligibility = Literal["eligible", "ineligible", "unknown"]


class Component(BaseModel):
    component: str
    weight: int
    applicable: int
    satisfied: int
    unmet: int
    unknown: int
    score_points: Decimal | None = None
    coverage_points: Decimal | None = None


class RoleAlignment(BaseModel):
    job_title: str
    role_title: str | None = None
    candidate_evidence: list[CandidateEvidence] = []


class FactEvidenceRole(BaseModel):
    fact_id: UUID
    evidence_id: int | None
    kind: str
    role: Literal["supports_requirement", "documents_explicit_gap"]


class Suitability(BaseModel):
    policy_version: str = POLICY_VERSION
    evaluation_period: date
    score: Decimal
    coverage: Decimal
    coverage_band: Literal["100", "90_to_100", "80_to_90"]
    band: Literal["high", "medium", "low"]
    components: list[Component]
    role_alignment: RoleAlignment
    fact_evidence_roles: list[FactEvidenceRole] = []


def normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split()).strip(" .;:")


def logical_groups(comparisons: list[RequirementComparison]) -> list[RequirementComparison]:
    """Repeated equivalent groups count once. Conflicting findings preserve uncertainty."""
    groups = {}
    for item in comparisons:
        group = item.requirement
        # Qualified variants (two years vs five years, or basic vs proficient)
        # can share extracted terms. Retain their full clause in the identity.
        clause = normalized(group.evidence.rsplit("\n", 1)[-1])
        key = group.kind, group.relation, tuple(sorted(map(normalized, group.items)))
        for suffix in (" is required", " are required", " required", " is preferred", " are preferred", " preferred"):
            clause = clause.removesuffix(suffix)
        remainder = clause
        for term in sorted(map(normalized, group.items), key=len, reverse=True):
            remainder = re.sub(rf"(?<!\w){re.escape(term)}(?!\w)", " ", remainder, count=1)
        if not re.fullmatch(r"(?:[\s,]|\band\b|\bor\b)*", remainder):
            key += (clause,)
        previous = groups.get(key)
        if previous is None:
            groups[key] = item
        elif previous.requirement.priority != group.priority or previous.satisfied != item.satisfied:
            groups[key] = previous.model_copy(update={
                "requirement": previous.requirement.model_copy(update={"priority": "ambiguous"}),
                "satisfied": None, "candidate_evidence": [],
                "explanation": "Repeated listing passages give conflicting qualification evidence.",
            })
    return list(groups.values())


def _component(item: RequirementComparison) -> str:
    group = item.requirement
    if group.kind in {"education", "certification"}:
        return "education_credentials"
    if group.kind == "professional_experience" and not re.search(r"\binternship\b", group.evidence, re.I):
        return "professional_experience"
    if group.priority == "preferred":
        return "preferred_qualifications"
    return "required_qualifications"


def _rounded(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def suitability_band(score: Decimal) -> Literal["high", "medium", "low"]:
    return "high" if score >= 80 else "medium" if score >= 55 else "low"


def weighted_percentages(components: list[Component]) -> tuple[Decimal, Decimal]:
    with localcontext() as context:
        context.prec = 48
        total_weight = sum(item.weight for item in components)
        def weighted(*, known: bool) -> Decimal:
            return sum(Decimal(100 * item.weight * (item.satisfied + (item.unmet if known else 0)))
                       / Decimal(item.applicable * total_weight) for item in components)
        # Integer evidence counts guarantee exactly 100 at full coverage even
        # when one component's normalized fraction has a recurring decimal.
        coverage = Decimal(100) if all(not row.unknown for row in components) else weighted(known=True)
        score = Decimal(100) if all(row.satisfied == row.applicable for row in components) else weighted(known=False)
        return score, coverage


def score_requirements(comparisons: list[RequirementComparison], role: RoleAlignment, period: date
                       ) -> tuple[Eligibility, Suitability | None, list[str]]:
    mandatory = [row for row in comparisons if row.requirement.priority == "mandatory"]
    ambiguous = any(row.requirement.priority == "ambiguous" for row in comparisons)
    unresolved = any(row.satisfied is None or row.requirement.relation == "ambiguous" for row in mandatory)
    eligibility: Eligibility = "unknown"
    if any(row.satisfied is False and row.requirement.relation != "ambiguous" for row in mandatory):
        eligibility = "ineligible"
    elif mandatory and not unresolved and not ambiguous:
        eligibility = "eligible"

    buckets: dict[str, list[bool | None]] = {key: [] for key in WEIGHTS}
    for row in comparisons:
        buckets[_component(row)].append(
            None if row.requirement.priority == "ambiguous" or row.requirement.relation == "ambiguous" else row.satisfied
        )
    buckets["career_role_relevance"].append(True if role.role_title and role.candidate_evidence else None)
    components = [Component(component=key, weight=WEIGHTS[key], applicable=len(values),
                            satisfied=values.count(True), unmet=values.count(False), unknown=values.count(None))
                  for key, values in buckets.items() if values]
    score, coverage = weighted_percentages(components)
    blockers = []
    if not mandatory or not any(row.satisfied is not None for row in mandatory):
        blockers.append("insufficient_mandatory_evidence")
    if unresolved or ambiguous:
        blockers.append("unresolved_mandatory_conditions")
    # Compare exact rational sums by integer cross-multiplication at policy thresholds.
    denominator = prod(item.applicable for item in components)
    known = sum(item.weight * (item.satisfied + item.unmet) * (denominator // item.applicable) for item in components)
    capacity = denominator * sum(item.weight for item in components)
    if known * 100 < capacity * 80:
        blockers.append("coverage_below_80")
    if blockers:
        return eligibility, None, blockers

    band = "100" if known == capacity else "90_to_100" if known * 100 >= capacity * 90 else "80_to_90"
    displayed = _rounded(score)
    total_weight = sum(item.weight for item in components)
    for component in components:
        divisor = Decimal(component.applicable * total_weight)
        component.score_points = _rounded(Decimal(100 * component.weight * component.satisfied) / divisor)
        component.coverage_points = _rounded(Decimal(100 * component.weight * (component.satisfied + component.unmet)) / divisor)
    return eligibility, Suitability(evaluation_period=period, score=displayed, coverage=_rounded(coverage),
                                   coverage_band=band, band=suitability_band(displayed),
                                   components=components, role_alignment=role), []
