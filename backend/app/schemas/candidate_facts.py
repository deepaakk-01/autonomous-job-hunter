"""In-memory candidate fact extraction contracts."""
from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

FactCategory = Literal[
    "education",
    "technical_skill",
    "employment_experience",
    "project",
    "certification",
    "language",
    "professional_link",
]


class ModelEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    segment_id: str
    quote: str


class RecordValue(BaseModel):
    """A coherent, source-supported record; these are provider-only fields."""

    model_config = ConfigDict(extra="forbid")

    summary: str
    details: list[str]


class ScalarModelFact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fact_type: Literal["technical_skill", "language", "professional_link"]
    fact_value: str
    evidence: list[ModelEvidence]


class RecordModelFact(BaseModel):
    """Provider output for education, employment, project, certification."""

    model_config = ConfigDict(extra="forbid")

    fact_type: Literal["education", "employment_experience", "project", "certification"]
    fact_value: RecordValue
    evidence: list[ModelEvidence]


class ModelExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    facts: list[ScalarModelFact | RecordModelFact]


class FactEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    segment_id: str
    document_id: UUID
    source_file_hash: str
    quote: str
    source_location: dict[str, JsonValue]


class CandidateFactProposal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    fact_type: FactCategory
    fact_value: JsonValue
    verification_status: Literal["pending"] = "pending"
    evidence: Annotated[tuple[FactEvidence, ...], Field(min_length=1)]


class CandidateFactExtractionResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: UUID
    source_file_hash: str
    parser_id: str
    facts: tuple[CandidateFactProposal, ...]
    warnings: tuple[str, ...] = ()

