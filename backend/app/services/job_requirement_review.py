"""Candidate-scoped, transient recovery for an incomplete requirement analysis."""

from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from app.agents.job_validation import AnalysisResult, SavedListing, ValidationStale
from app.agents.role_context import CandidateSnapshot
from app.services.job_matching import CandidateMatchContext, RequirementComparison, compare_requirement
from app.services.job_requirement_analysis import (
    NON_QUALIFICATIONS, GroundedGroup, Kind, ModelGroup, PassageCategory, _ground, _normalize, _priority,
    deterministic_requirements, passage_category, review_kinds, source_passages,
)

_PREVIEW_LIMIT = 128
_PREVIEW_SECONDS = 30 * 60
_PreviewKey = tuple[UUID, UUID, UUID, UUID, str]


@dataclass(frozen=True)
class PartialAnalysis:
    status: str
    groups: tuple[GroundedGroup, ...]
    codes: tuple[str, ...]


_PREVIEWS: OrderedDict[_PreviewKey, tuple[float, PartialAnalysis]] = OrderedDict()
_PREVIEW_LOCK = Lock()


def remember_partial(user: UUID, candidate: UUID, job: SavedListing, digest: str, analysis: AnalysisResult) -> None:
    if not job.is_current or not job.listing_snapshot_id or analysis.status not in {"incomplete", "failed"}:
        return
    groups = tuple(GroundedGroup.model_validate(group.model_dump(exclude={"satisfied", "explanation"}))
                   for group in analysis.groups)
    key = (user, candidate, job.job_id, job.listing_snapshot_id, digest)
    with _PREVIEW_LOCK:
        now = monotonic()
        prior = _PREVIEWS.get(key)
        if not groups and prior and prior[0] > now:
            groups = prior[1].groups
        _PREVIEWS[key] = (now + _PREVIEW_SECONDS, PartialAnalysis(
            analysis.status, groups, tuple(dict.fromkeys((*analysis.issues, *analysis.blockers, *analysis.diagnostics))),
        ))
        _PREVIEWS.move_to_end(key)
        while len(_PREVIEWS) > _PREVIEW_LIMIT:
            _PREVIEWS.popitem(last=False)


def partial_analysis(user: UUID, candidate: UUID, job: SavedListing, digest: str) -> PartialAnalysis | None:
    if not job.is_current or not job.listing_snapshot_id:
        return None
    key = (user, candidate, job.job_id, job.listing_snapshot_id, digest)
    with _PREVIEW_LOCK:
        entry = _PREVIEWS.get(key)
        if entry and entry[0] > monotonic():
            return entry[1]
        _PREVIEWS.pop(key, None)
    return None


def preview_groups(job: SavedListing, partial: PartialAnalysis | None) -> tuple[GroundedGroup, ...]:
    automatic = partial.groups if partial else ()
    automatic_ids = {group.evidence_id for group in automatic}
    local = (group for group in deterministic_requirements(job.description) if group.evidence_id not in automatic_ids)
    return tuple(sorted((*automatic, *local), key=lambda group: group.evidence_id))


class ReviewGroup(ModelGroup):
    priority: Literal["mandatory", "preferred", "ambiguous"]
    items: list[Annotated[str, Field(min_length=1, max_length=700)]] = Field(min_length=1, max_length=8)


class PassageDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    evidence_id: int = Field(ge=0, le=119)
    action: Literal["keep", "correct", "unresolved"]
    groups: list[ReviewGroup] = Field(default_factory=list, max_length=8)


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    listing_snapshot_id: UUID
    configuration_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    reviewed_full_listing: StrictBool = False
    decisions: list[PassageDecision] = Field(default_factory=list, max_length=120)

    @field_validator("decisions")
    @classmethod
    def unique_passages(cls, decisions: list[PassageDecision]) -> list[PassageDecision]:
        if len(decisions) != len({decision.evidence_id for decision in decisions}):
            raise ValueError("Review each passage once")
        return decisions


class DraftSave(ReviewRequest):
    review_id: UUID | None = None
    edit_version: Annotated[int, Field(strict=True, ge=1)] | None = None

    @model_validator(mode="after")
    def edit_basis(self):
        if (self.review_id is None) != (self.edit_version is None):
            raise ValueError("Use both review_id and edit_version to edit a draft")
        return self


class FinalizeReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    review_id: UUID
    edit_version: int = Field(strict=True, ge=1)
    listing_snapshot_id: UUID
    configuration_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirm: StrictBool


class ReviewSummary(BaseModel):
    review_id: UUID
    review_version: int
    edit_version: int
    review_status: Literal["draft", "validated"]
    listing_snapshot_id: UUID
    configuration_hash: str
    reviewed_at: datetime
    stale: bool


class ReviewPassage(BaseModel):
    evidence_id: int
    heading: str | None
    text: str
    category: PassageCategory
    source_priority: Literal["mandatory", "preferred", "ambiguous"]
    allowed_kinds: tuple[Kind, ...]
    groups: list[GroundedGroup]
    provenance: Literal["automatic_partial", "deterministic", "human_review_draft", "human_reviewed"] | None
    reviewed: bool
    unresolved: bool
    findings: list[str]


class ReviewPreview(BaseModel):
    job_id: UUID
    title: str
    description: str
    listing_snapshot_id: UUID
    configuration_hash: str
    automatic_status: str
    automatic_findings: tuple[str, ...]
    passages: list[ReviewPassage]
    comparisons: list[RequirementComparison]
    reviewed_passages: int
    relevant_passages: int
    source_inventory_complete: bool
    review_checks_passed: bool
    reviewed_full_listing: bool
    persisted: ReviewSummary | None = None
    decisions: list[PassageDecision] = Field(default_factory=list)


def review_preview(job: SavedListing, digest: str, facts: CandidateSnapshot, partial: PartialAnalysis | None,
                   submission: ReviewRequest | None = None) -> ReviewPreview:
    if submission and (submission.listing_snapshot_id != job.listing_snapshot_id or submission.configuration_hash != digest):
        raise ValidationStale
    passages, inventory_complete = source_passages(job.description)
    decisions = {decision.evidence_id: decision for decision in submission.decisions} if submission else {}
    if decisions.keys() - passages.keys():
        raise ValidationStale
    groups_by_passage: dict[int, list[GroundedGroup]] = {}
    for group in preview_groups(job, partial):
        groups_by_passage.setdefault(group.evidence_id, []).append(group)
    model_passages = {group.evidence_id for group in partial.groups} if partial else set()
    rows = []
    for index, passage in passages.items():
        category = passage_category(passage)
        priority = _priority(passage)
        original = groups_by_passage.get(index, [])
        allowed = review_kinds(passage, tuple(original))
        groups = original
        reviewed = False
        findings = []
        provenance = ("automatic_partial" if index in model_passages else "deterministic") if groups else None
        decision = decisions.get(index)
        if decision is not None:
            if decision.action == "correct":
                corrections = []
                for proposal in decision.groups:
                    if proposal.evidence_id != index or proposal.kind not in allowed:
                        findings.append("review_category_not_supported")
                    elif proposal.priority != priority:
                        findings.append("review_priority_not_supported")
                    elif ((proposal.relation == "ambiguous" or proposal.kind == "other")
                          and [_normalize(item) for item in proposal.items] != [_normalize(passage.text)]):
                        findings.append("review_preserve_complete_passage")
                    elif proposal.kind == "other" and len(allowed) > 1 and proposal.relation != "ambiguous":
                        findings.append("review_category_not_supported")
                    else:
                        grounded = _ground(ModelGroup.model_validate(proposal.model_dump(exclude={"priority"})), passage)
                        if isinstance(grounded, str):
                            findings.append(grounded)
                        else:
                            corrections.append(grounded)
                if not decision.groups or len({group.kind for group in decision.groups}) != len(decision.groups):
                    findings.append("invalid_group")
                if not findings:
                    groups, provenance, reviewed = corrections, "human_review_draft", True
            elif decision.groups:
                findings.append("invalid_group")
            elif decision.action == "keep":
                reviewed = bool(groups) or category in NON_QUALIFICATIONS
                if not reviewed:
                    findings.append("uncovered_requirements")
            else:
                reviewed = True
                if category not in NON_QUALIFICATIONS:
                    if groups:
                        groups = [group.model_copy(update={"relation": "ambiguous", "items": [passage.text]}) for group in groups]
                    else:
                        kind = allowed[0] if allowed else "other"
                        evidence = f"{passage.heading}\n{passage.text}" if passage.heading else passage.text
                        groups = [GroundedGroup(evidence_id=index, kind=kind, priority=priority,
                                                relation="ambiguous", items=[passage.text], evidence=evidence)]
                    provenance = "human_review_draft"
        unresolved = category not in NON_QUALIFICATIONS and (
            not groups or any(group.priority == "ambiguous" or group.relation == "ambiguous" for group in groups) or bool(findings)
        )
        rows.append(ReviewPassage(evidence_id=index, heading=passage.heading, text=passage.text, category=category,
                                  source_priority=priority, allowed_kinds=allowed, groups=groups, provenance=provenance,
                                  reviewed=reviewed, unresolved=unresolved, findings=list(dict.fromkeys(findings))))
    relevant = [row for row in rows if row.category not in NON_QUALIFICATIONS]
    reviewed_full_listing = bool(submission and submission.reviewed_full_listing)
    context = CandidateMatchContext.from_facts(facts.facts, as_of=datetime.now(UTC).date())
    return ReviewPreview(job_id=job.job_id, title=job.job_title, description=job.description,
                         listing_snapshot_id=job.listing_snapshot_id, configuration_hash=digest,
                         automatic_status=partial.status if partial else "not_retained", automatic_findings=partial.codes if partial else (),
                         passages=rows, comparisons=[compare_requirement(group, context) for row in rows for group in row.groups],
                         reviewed_passages=sum(row.reviewed for row in relevant), relevant_passages=len(relevant),
                         source_inventory_complete=inventory_complete, reviewed_full_listing=reviewed_full_listing,
                         review_checks_passed=bool(relevant and reviewed_full_listing and inventory_complete
                                                   and all(row.reviewed for row in relevant)
                                                   and not any(row.findings for row in rows)),
                         decisions=list(decisions.values()))
