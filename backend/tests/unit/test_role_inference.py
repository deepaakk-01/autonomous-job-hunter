import json
from dataclasses import replace
from uuid import UUID

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.agents.role_context import CandidateSnapshot, PostgresRoleContext
from app.agents.role_inference import Outcome, RoleInferenceService, synthetic_snapshot
from app.core.config import Settings
from app.llm.interface import ProviderAuthenticationError, TransientModelError, UnsupportedStructuredOutputError
from app.services.candidate_fact_review import CandidateFactReviewService, FactRecord


class Model:
    def __init__(self, *responses, external=False):
        self.responses = iter(responses)
        self.requires_external_processing = external
        self.calls = []

    def invoke_structured(self, **kwargs):
        self.calls.append(kwargs)
        result = next(self.responses)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def config():
    return Settings(_env_file=None, llm_max_retries=1, llm_retry_backoff_seconds=0,
                    llm_external_processing_enabled=False)


def proposed(title="Backend Developer", refs=("F1",)):
    return {
        "role_title": title,
        "search_terms": ["Python API developer", "backend services engineer"],
        "reasoning": "Python experience supports exploring API implementation roles.",
        "confidence": 0.71,
        "evidence": [{"fact_ref": ref, "explanation": "This is relevant technical experience."} for ref in refs],
    }


def infer(config, model, snapshot=None, **options):
    snapshot = snapshot or synthetic_snapshot()
    service = RoleInferenceService(model, lambda _: snapshot, config=config, **options)
    return service.infer_candidate(snapshot.candidate_id)


def test_graph_maps_refs_and_minimizes_prompt(config):
    snapshot = synthetic_snapshot()
    model = Model({"roles": [proposed(refs=("F1", "F3")), proposed("Database Developer", ("F2",))]})
    result = infer(config, model, snapshot)

    assert result.outcome == Outcome.COMPLETED
    assert result.attempts == len(model.calls) == 1
    assert result.master_id == snapshot.master_id
    assert result.based_on_profile_version == snapshot.profile_version
    assert result.snapshot_fingerprint == snapshot.fingerprint
    assert [role.role_title for role in result.roles] == ["Backend Developer", "Database Developer"]
    assert [item.fact_id for item in result.roles[0].evidence] == [snapshot.facts[0].fact_id, snapshot.facts[2].fact_id]
    prompt = model.calls[0]["user_prompt"]
    assert str(snapshot.candidate_id) not in prompt
    assert str(snapshot.master_id) not in prompt
    assert all(str(fact.fact_id) not in prompt for fact in snapshot.facts)
    assert model.calls[0]["max_output_tokens"] == config.llm_max_output_tokens
    facts = json.loads(prompt)["confirmed_facts"]
    assert facts[2]["value"]["summary"] == "Built a FastAPI inventory API"


def test_fresher_projects_can_support_entry_roles_without_inventing_employment(config):
    snapshot = replace(synthetic_snapshot(), facts=(synthetic_snapshot().facts[2],))
    junior = {**proposed("Junior Machine Learning Engineer"), "search_terms": ["Junior ML Engineer", "Senior ML Engineer"]}
    model = Model({"roles": [proposed("Senior Machine Learning Engineer"), junior]})
    result = infer(config, model, snapshot)
    assert [item.role_title for item in result.roles] == ["Junior Machine Learning Engineer"]
    assert result.roles[0].suggested_search_terms == ("Junior ML Engineer",)
    assert json.loads(model.calls[0]["user_prompt"])["confirmed_employment_context"]["dated_professional_full_months"] is None


def test_confirmed_nontechnical_employment_supports_established_business_role(config):
    snapshot = synthetic_snapshot()
    employment = replace(snapshot.facts[0], category="employment_experience", value_json=json.dumps({
        "summary": "Senior Order Management Specialist", "details": ["Jan 2020 to Dec 2023", "Coordinated sales orders"],
    }))
    model = Model({"roles": [{**proposed("Senior Order Management Specialist"),
                             "search_terms": ["Senior Order Management Specialist", "Sales Operations Specialist"]}]})
    result = infer(config, model, replace(snapshot, facts=(employment,)))
    assert [item.role_title for item in result.roles] == ["Senior Order Management Specialist"]
    context = json.loads(model.calls[0]["user_prompt"])["confirmed_employment_context"]
    assert context["dated_professional_full_months"] == 48
    assert context["employment_kinds"] == {"F1": "employment"}


def test_provider_schema_converts_to_strict_openai_nested_values():
    from langchain_core.utils.function_calling import convert_to_openai_tool

    from app.agents.role_inference import ProposedRoles

    tool = convert_to_openai_tool(ProposedRoles, strict=True)["function"]
    schema = tool["parameters"]
    role = schema["properties"]["roles"]["items"]
    assert tool["strict"] is True
    assert role["additionalProperties"] is False
    assert role["properties"]["search_terms"]["items"]["type"] == "string"
    evidence = role["properties"]["evidence"]["items"]
    assert evidence["additionalProperties"] is False
    assert set(evidence["required"]) == {"fact_ref", "explanation"}


def test_graph_does_not_inherit_outer_tracing_callbacks(config):
    from langchain_core.callbacks import BaseCallbackHandler
    from langchain_core.runnables import RunnableLambda

    events = []

    class Recorder(BaseCallbackHandler):
        def on_chain_start(self, serialized, inputs, **kwargs):
            events.append(kwargs.get("name"))

    model = Model({"roles": [proposed()]})
    outer = RunnableLambda(lambda _: infer(config, model), name="outer")
    assert outer.invoke(None, config={"callbacks": [Recorder()]}).outcome == Outcome.COMPLETED
    assert events == ["outer"]


def test_snapshot_excludes_unconfirmed_and_old_records_but_keeps_correction(config):
    candidate, master, run = map(lambda n: UUID(int=n), (1, 2, 3))

    def fact(number, value, status, *, document=master, supersedes=None, category="technical_skill"):
        return FactRecord(UUID(int=number), category, value, status, supersedes, run, document, ())

    records = [
        fact(9, "Python", "confirmed", supersedes=UUID(int=8)),
        fact(10, "pending-text", "pending"),
        fact(11, "rejected-text", "rejected"),
        fact(12, "historical-text", "confirmed", document=UUID(int=4)),
        fact(13, "https://example.invalid/profile", "confirmed", category="professional_link"),
    ]
    snapshot = CandidateSnapshot.from_current_facts(candidate, master, 1, records)
    reverse = CandidateSnapshot.from_current_facts(candidate, master, 1, reversed(records))
    assert snapshot.fingerprint == reverse.fingerprint
    assert [item.fact_id for item in snapshot.facts] == [UUID(int=9), UUID(int=13)]
    model = Model({"roles": [proposed()]})
    assert infer(config, model, snapshot).outcome == Outcome.COMPLETED
    assert json.loads(model.calls[0]["user_prompt"])["confirmed_facts"] == [
        {"fact_ref": "F1", "category": "technical_skill", "value": "Python"}
    ]


@pytest.mark.parametrize(
    "output",
    [
        {"roles": [proposed(refs=("F99",))]},
        {"roles": [proposed(refs=(str(UUID(int=10)),))]},
        {"roles": [proposed(refs=("F1", "F1"))]},
        {"roles": [proposed("Backend Developer"), proposed("BackEnd engineer")]},
        {"roles": [{**proposed(), "search_terms": "Python"}]},
        {"roles": [{**proposed(), "search_terms": [" ", "Python"]}]},
        {"roles": [{**proposed(), "role_title": "  "}]},
        {"roles": [{**proposed(), "confidence": 1.01}]},
        {"roles": [{**proposed(), "confidence": -0.01}]},
        {"roles": [{**proposed(), "confidence": float("nan")}]},
        {"roles": [{**proposed(), "confidence": True}]},
        {"roles": [{key: value for key, value in proposed().items() if key != "confidence"}]},
        {"roles": [{**proposed(), "candidate_id": str(UUID(int=999))}]},
    ],
)
def test_invalid_output_is_rejected_atomically_with_bounded_retries(config, output):
    model = Model(output, output)
    result = infer(config, model)
    assert result.outcome == Outcome.INVALID_OUTPUT
    assert result.attempts == len(model.calls) == 2
    assert result.roles == ()
    assert "previous response failed validation" in model.calls[1]["system_prompt"]


def test_retry_can_recover_from_transient_error_and_invalid_output(config):
    config.llm_max_retries = 2
    model = Model(TransientModelError(), UnsupportedStructuredOutputError(), {"roles": [proposed()]})
    result = infer(config, model)
    assert result.outcome == Outcome.COMPLETED
    assert result.attempts == len(model.calls) == 3


def test_provider_auth_failure_is_terminal_and_does_not_echo_error(config):
    model = Model(ProviderAuthenticationError("private error details"))
    result = infer(config, model)
    assert result.outcome == Outcome.PROVIDER_AUTH
    assert result.attempts == len(model.calls) == 1
    assert "private error details" not in repr(result)


def test_insufficient_facts_or_abstention(config):
    model = Model()
    empty = replace(synthetic_snapshot(), facts=())
    result = infer(config, model, empty)
    assert result.outcome == Outcome.INSUFFICIENT_FACTS
    assert model.calls == []
    model = Model({"roles": []})
    assert infer(config, model).outcome == Outcome.NO_SUGGESTIONS
    assert len(model.calls) == 1


def test_limits_enforce_input_and_output_budgets(config):
    model = Model({"roles": [proposed()]}, {"roles": [proposed()]})
    assert infer(config, model, max_terms_per_role=1).outcome == Outcome.INVALID_OUTPUT
    config.llm_max_input_chars = 10
    assert infer(config, Model()).outcome == Outcome.INPUT_LIMIT


def test_external_authorization_and_governance_gate(config):
    model = Model({"roles": [proposed()]}, external=True)
    candidate = synthetic_snapshot().candidate_id

    def never_load(_):
        pytest.fail("Unauthorized external calls must not load candidate data")

    service = RoleInferenceService(model, never_load, config=config)
    assert service.infer_synthetic(authorize_external_processing=True).outcome == Outcome.UNAUTHORIZED
    config.llm_external_processing_enabled = True
    assert service.infer_synthetic().outcome == Outcome.UNAUTHORIZED
    assert service.infer_candidate(candidate, authorize_external_processing=True).outcome == Outcome.GOVERNANCE_REQUIRED
    assert model.calls == []
    assert service.infer_synthetic(authorize_external_processing=True).outcome == Outcome.COMPLETED
    assert len(model.calls) == 1


def test_synthetic_external_request_is_limited_to_one_attempt(config):
    config.llm_external_processing_enabled = True
    model = Model(TransientModelError(), {"roles": [proposed()]}, external=True)
    result = RoleInferenceService(model, lambda _: None, config=config).infer_synthetic(
        authorize_external_processing=True,
    )
    assert result.outcome == Outcome.PROVIDER_UNAVAILABLE
    assert len(model.calls) == 1


@pytest.mark.parametrize("change", ["master", "version", "facts"])
def test_snapshot_drift_invalidates_entire_result(config, change):
    initial = synthetic_snapshot()
    changed = {
        "master": replace(initial, master_id=UUID(int=999)),
        "version": replace(initial, profile_version=2),
        "facts": replace(initial, facts=initial.facts[:-1]),
    }[change]
    snapshots = iter((initial, changed))
    service = RoleInferenceService(Model({"roles": [proposed()]}), lambda _: next(snapshots), config=config)
    result = service.infer_candidate(initial.candidate_id)
    assert result.outcome == Outcome.STALE_CONTEXT
    assert result.roles == ()


def test_wrong_candidate_and_storage_failure_are_safe(config):
    snapshot = synthetic_snapshot()
    model = Model()
    service = RoleInferenceService(model, lambda _: snapshot, config=config)
    assert service.infer_candidate(UUID(int=999)).outcome == Outcome.CONTEXT_UNAVAILABLE

    def fail(_):
        raise SQLAlchemyError("private database details")

    result = RoleInferenceService(model, fail, config=config).infer_candidate(snapshot.candidate_id)
    assert result.outcome == Outcome.CONTEXT_UNAVAILABLE
    assert "private database details" not in repr(result)
    assert model.calls == []


def test_postgres_loader_uses_read_only_snapshot_and_confirmed_service(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace

    candidate, master = UUID(int=1), UUID(int=2)
    statements = []

    class Session:
        def begin(self):
            return sessions()

        def execute(self, statement):
            statements.append(statement)
            return SimpleNamespace(one_or_none=lambda: SimpleNamespace(document_id=master, profile_version=1))

    @contextmanager
    def sessions():
        yield session

    session = Session()

    def confirmed_facts(actual_session, *, candidate_id, confirmed_only):
        assert actual_session is session
        assert candidate_id == candidate
        assert confirmed_only is True
        assert len(statements) == 2
        return ()

    monkeypatch.setattr(CandidateFactReviewService, "current_facts", confirmed_facts)
    result = PostgresRoleContext(sessions)(candidate)
    assert result == CandidateSnapshot(candidate, master, 1, ())
    assert str(statements[0]).endswith("REPEATABLE READ, READ ONLY")
    assert candidate in statements[1].compile().params.values()
