from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import BaseModel

from app.core.config import Settings
from app.llm.interface import ProviderCooldownActive, ProviderRateLimitError, TransientModelError, UnsupportedStructuredOutputError
from app.services import external_execution
from app.services.external_execution import (
    Blocker, BoundRoute, ExecutionDenied, ExecutionScope, ExternalExecutionAdmission, UsageReceipt,
)


class Output(BaseModel):
    value: str


class Ledger:
    def __init__(self):
        self.blocker = None
        self.reserved = []
        self.started = 0
        self.receipts = []
        self.closed = 0

    def reserve(self, scope, *, currency, maximum_cost):
        self.authorize()
        self.reserved.append((scope, currency, maximum_cost))
        return self

    def authorize(self):
        if self.blocker is not None:
            raise ExecutionDenied(self.blocker)

    def start_attempt(self):
        self.authorize()
        self.started += 1

    def finish_attempt(self, receipt):
        self.receipts.append(receipt)

    def close(self):
        self.closed += 1


class Provider:
    requires_external_processing = True

    def __init__(self, on_dispatch=lambda: None):
        self.calls = 0
        self.on_dispatch = on_dispatch

    def invoke_structured(self, **_kwargs):
        self.calls += 1
        self.on_dispatch()
        return Output(value="synthetic")


@pytest.fixture
def setup():
    config = Settings(_env_file=None, llm_external_processing_enabled=True, llm_max_retries=1)
    return config, ExecutionScope(uuid4(), uuid4(), uuid4(), "resume_recovery")


def _call(model):
    return model.invoke_structured(system_prompt="system", user_prompt="synthetic", output_schema=Output, max_output_tokens=20)


@pytest.mark.parametrize("wire_metadata", [True, False])
def test_structured_output_failure_retains_only_verified_transport_receipt(setup, wire_metadata):
    config, scope = setup
    ledger = Ledger()

    def invalid_output():
        raise UnsupportedStructuredOutputError("fixture parsing failure")

    provider = Provider(invalid_output)
    provider.received_verified_transport_metadata = wire_metadata
    receipt = UsageReceipt("test", "pinned", 40, 10, None)
    admission = ExternalExecutionAdmission(config=config, ledger=ledger,
        resolve_route=lambda *_: BoundRoute("USD", Decimal("0.01"), provider, lambda: receipt))
    with pytest.raises(UnsupportedStructuredOutputError), admission.admit(scope, authorized=True) as model:
        _call(model)
    assert ledger.receipts == [receipt if wire_metadata else UsageReceipt()]
    assert ledger.receipts[0].cost is None


def test_deadline_is_rechecked_before_each_provider_attempt(setup, monkeypatch):
    config, scope = setup
    clock = iter((0, 100))
    monkeypatch.setattr("app.services.external_execution.monotonic", lambda: next(clock))
    ledger, provider = Ledger(), Provider()
    admission = ExternalExecutionAdmission(config=config, ledger=ledger,
        resolve_route=lambda *_: BoundRoute("USD", Decimal("0"), provider, UsageReceipt)).bounded(120)
    with admission.admit(scope, authorized=True) as model, pytest.raises(ExecutionDenied) as error:
        _call(model)
    assert error.value.blockers == (Blocker.TIME_LIMIT,)
    assert provider.calls == ledger.started == 0 and ledger.closed == 1


@pytest.mark.parametrize(("header_seconds", "wait"), [(95, 95), (None, 30)])
def test_rate_limit_defers_new_job_operation_without_reserving_or_retrying(setup, monkeypatch, header_seconds, wait):
    config, base = setup
    config.llm_max_retries = 0
    scope = ExecutionScope(base.user_id, base.candidate_id, None, "job_requirement_analysis", uuid4(), uuid4())
    monkeypatch.setattr(external_execution, "_JOB_ANALYSIS_COOLDOWNS", {})
    now = 10.0
    monkeypatch.setattr(external_execution, "monotonic", lambda: now)

    def rate_limited():
        raise ProviderRateLimitError("test 429", retry_after_seconds=header_seconds)

    ledger, provider = Ledger(), Provider(rate_limited)

    def admission():
        return ExternalExecutionAdmission(config=config, ledger=ledger,
            resolve_route=lambda *_: BoundRoute("USD", Decimal("0.01"), provider, UsageReceipt))

    with admission().admit(scope, authorized=True) as model, pytest.raises(ProviderRateLimitError):
        _call(model)
    assert model.missing_billing_receipt and ledger.receipts == [UsageReceipt()]
    with pytest.raises(ProviderCooldownActive) as deferred, admission().admit(scope, authorized=True):
        pytest.fail("Cooling route must not yield")
    assert deferred.value.retry_after_seconds == wait
    assert len(ledger.reserved) == ledger.started == ledger.closed == provider.calls == 1
    with pytest.raises(ExecutionDenied) as unauthorized, admission().admit(scope, authorized=False):
        pytest.fail("Unauthorized request must not yield")
    assert unauthorized.value.blockers == (Blocker.UNAUTHORIZED,)
    now += wait
    provider.on_dispatch = lambda: None
    with admission().admit(scope, authorized=True) as model:
        assert _call(model).value == "synthetic"
    assert len(ledger.reserved) == ledger.started == ledger.closed == provider.calls == 2


def test_default_reports_missing_governance_and_unverifiable_cost(setup):
    config, scope = setup
    for authorization in (False, True):
        with pytest.raises(ExecutionDenied) as error, ExternalExecutionAdmission(config=config).admit(scope, authorized=authorization):
            pytest.fail("Unconfigured admission must not yield")
        expected = ((Blocker.CONSENT_UNAVAILABLE, Blocker.BUDGET_UNAVAILABLE, Blocker.COST_UNVERIFIABLE)
                    if authorization else (Blocker.UNAUTHORIZED,))
        assert error.value.blockers == expected


@pytest.mark.parametrize("blocker", [Blocker.CONSENT_REQUIRED, Blocker.PRIVACY_RESTRICTED,
                                     Blocker.BUDGET_REQUIRED, Blocker.BUDGET_EXHAUSTED])
def test_rejected_admission_cannot_invoke_provider(setup, blocker):
    config, scope = setup
    ledger, provider = Ledger(), Provider()
    ledger.blocker = blocker
    admission = ExternalExecutionAdmission(config=config, ledger=ledger,
        resolve_route=lambda *_: BoundRoute("USD", Decimal("0"), provider, UsageReceipt))
    with pytest.raises(ExecutionDenied) as error, admission.admit(scope, authorized=True):
        pytest.fail("Denied admission must not yield")
    assert error.value.blockers == (blocker,)
    assert provider.calls == 0 and not ledger.reserved


def test_conservative_reservation_covers_all_attempts_and_reports_usage(setup):
    config, scope = setup
    ledger, provider = Ledger(), Provider()
    usage = UsageReceipt("synthetic-provider", "synthetic-model", 20, 5, Decimal("0.0000001"))
    admission = ExternalExecutionAdmission(config=config, ledger=ledger,
        resolve_route=lambda *_: BoundRoute("USD", Decimal("0.0000006"), provider, lambda: usage))
    with admission.admit(scope, authorized=True) as model:
        assert ledger.reserved == [(scope, "USD", Decimal("0.000002"))]
        assert _call(model).value == "synthetic"
        assert _call(model).value == "synthetic"
        with pytest.raises(ExecutionDenied) as error:
            _call(model)
        assert error.value.blockers == (Blocker.ATTEMPT_LIMIT,)
    assert ledger.started == provider.calls == 2
    assert ledger.receipts == [usage, usage] and ledger.closed == 1


@pytest.mark.parametrize("when", ["before_dispatch", "after_dispatch", "provider_error"])
def test_revocation_and_uncertain_provider_failures(setup, when):
    config, scope = setup
    ledger = Ledger()

    def on_dispatch():
        if when == "after_dispatch":
            ledger.blocker = Blocker.CONSENT_REQUIRED
        if when == "provider_error":
            raise TransientModelError("synthetic failure")

    provider = Provider(on_dispatch)
    admission = ExternalExecutionAdmission(config=config, ledger=ledger,
        resolve_route=lambda *_: BoundRoute("USD", Decimal("0.01"), provider, UsageReceipt))
    with admission.admit(scope, authorized=True) as model:
        if when == "before_dispatch":
            ledger.blocker = Blocker.CONSENT_REQUIRED
        with pytest.raises(TransientModelError if when == "provider_error" else ExecutionDenied):
            _call(model)
    assert ledger.closed == 1
    if when == "before_dispatch":
        assert provider.calls == 0 and not ledger.receipts
    else:
        assert provider.calls == 1 and ledger.receipts == [UsageReceipt()]


def test_unverifiable_route_never_reserves_or_dispatches(setup):
    config, scope = setup
    ledger = Ledger()
    admission = ExternalExecutionAdmission(config=config, ledger=ledger, resolve_route=lambda *_: None)
    with pytest.raises(ExecutionDenied) as error, admission.admit(scope, authorized=True):
        pytest.fail("Unverified route must not yield")
    assert error.value.blockers == (Blocker.COST_UNVERIFIABLE,)
    assert not ledger.reserved
