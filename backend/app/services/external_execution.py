"""Shared guard for candidate AI dispatch with a verified route and durable ledger."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, Decimal
from enum import StrEnum
from math import ceil
from threading import Lock
from time import monotonic
from typing import Protocol
from uuid import UUID

from app.core.config import Settings, settings
from app.llm.interface import (
    ProviderCooldownActive, ProviderRateLimitError, SchemaT, StructuredExtractionModel, UnsupportedStructuredOutputError,
)

_JOB_ANALYSIS_FALLBACK_COOLDOWN = 30
_JOB_ANALYSIS_COOLDOWNS: dict[tuple[str, str, str | None], float] = {}
_COOLDOWN_LOCK = Lock()


class Blocker(StrEnum):
    UNAUTHORIZED = "external_processing_not_authorized"
    CONSENT_UNAVAILABLE = "recorded_consent_unavailable"
    BUDGET_UNAVAILABLE = "budget_admission_unavailable"
    COST_UNVERIFIABLE = "unverifiable_provider_cost"
    CONSENT_REQUIRED = "recorded_consent_required"
    PRIVACY_RESTRICTED = "profile_processing_restricted"
    BUDGET_REQUIRED = "budget_configuration_required"
    BUDGET_EXHAUSTED = "budget_exhausted"
    ATTEMPT_LIMIT = "external_attempt_limit"
    EXECUTION_STALE = "ai_execution_stale"
    ACTIVE_INFERENCE = "active_inference"
    ROLES_AVAILABLE = "roles_already_available"
    TIME_LIMIT = "search_time_limit"


class ExecutionDenied(RuntimeError):
    def __init__(self, *blockers: Blocker) -> None:
        self.blockers = blockers
        super().__init__(", ".join(blockers))


@dataclass(frozen=True)
class ExecutionScope:
    user_id: UUID
    candidate_id: UUID
    document_id: UUID | None
    operation: str
    job_id: UUID | None = None
    listing_snapshot_id: UUID | None = None


@dataclass(frozen=True)
class ExecutionLimits:
    attempts: int
    input_chars: int
    output_tokens: int


@dataclass(frozen=True)
class UsageReceipt:
    """Attribution and billed cost from a trusted route, when verifiable."""

    provider: str | None = None
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost: Decimal | None = None
    ceiling_breached: bool = False


@dataclass(frozen=True)
class BoundRoute:
    """A route-specific model and its budget admission basis."""

    currency: str
    maximum_per_attempt: Decimal
    model: StructuredExtractionModel
    receipt: Callable[[], UsageReceipt]
    billing_basis: str = "verified_ceiling"


class Reservation(Protocol):
    def authorize(self) -> None:
        """Recheck active consent, privacy and reservation against the scope."""

    def start_attempt(self) -> None:
        """Recheck admission and durably mark a possibly charged dispatch."""

    def finish_attempt(self, receipt: UsageReceipt) -> None:
        """Record reliable usage, retaining an uncertain charge if cost is absent."""

    def close(self) -> None:
        """Settle proven costs once or retain outstanding exposure for reconciliation."""


class ExecutionLedger(Protocol):
    def reserve(self, scope: ExecutionScope, *, currency: str, maximum_cost: Decimal) -> Reservation:
        """Atomically validate ownership, recorded consent, privacy and budget headroom."""


class AdmittedStructuredModel:
    requires_external_processing = True

    def __init__(self, route: BoundRoute, reservation: Reservation, limits: ExecutionLimits,
                 check_time: Callable[[], None] | None = None, *,
                 check_cooldown: Callable[[], None] | None = None,
                 record_rate_limit: Callable[[ProviderRateLimitError], None] | None = None) -> None:
        self._route = route
        self._reservation = reservation
        self._limits = limits
        self._attempts = 0
        self._closed = False
        self.last_receipt = UsageReceipt()
        self.last_rate_limit: ProviderRateLimitError | None = None
        self.missing_billing_receipt = False
        self._check_time = check_time
        self._check_cooldown = check_cooldown
        self._record_rate_limit = record_rate_limit

    @property
    def reservation_id(self) -> UUID | None:
        return getattr(self._reservation, "reservation_id", None)

    @property
    def can_correct_output(self) -> bool:
        return not self._closed and not self.missing_billing_receipt and self._attempts < self._limits.attempts

    def authorize(self, transaction: object | None = None) -> None:
        if self._closed:
            raise ExecutionDenied(Blocker.BUDGET_UNAVAILABLE)
        check_in_transaction = getattr(self._reservation, "authorize_in", None)
        if transaction is not None and check_in_transaction is not None:
            check_in_transaction(transaction)
        else:
            self._reservation.authorize()

    def invoke_structured(
        self, *, system_prompt: str, user_prompt: str,
        output_schema: type[SchemaT], max_output_tokens: int,
    ) -> SchemaT | dict[str, object]:
        self.authorize()
        if (
            self._attempts >= self._limits.attempts
            or len(system_prompt) + len(user_prompt) > self._limits.input_chars
            or not 0 < max_output_tokens <= self._limits.output_tokens
        ):
            raise ExecutionDenied(Blocker.ATTEMPT_LIMIT)
        if self._check_time is not None:
            self._check_time()
        if self._check_cooldown is not None:
            self._check_cooldown()
        self._reservation.start_attempt()
        self._attempts += 1
        receipt = UsageReceipt()
        try:
            parsing_error = None
            try:
                result = self._route.model.invoke_structured(
                    system_prompt=system_prompt, user_prompt=user_prompt,
                    output_schema=output_schema, max_output_tokens=max_output_tokens,
                )
            except UnsupportedStructuredOutputError as error:
                if not getattr(self._route.model, "received_verified_transport_metadata", False):
                    raise
                # The route still verifies the wire identity and determines
                # whether billing metadata is trustworthy after a parse failure.
                parsing_error = error
            receipt = self._route.receipt()
            if receipt.ceiling_breached or (receipt.cost is not None and (
                not receipt.cost.is_finite() or receipt.cost < 0
                or receipt.cost > self._route.maximum_per_attempt
            )):
                receipt = replace(receipt, ceiling_breached=True)
                raise ExecutionDenied(Blocker.COST_UNVERIFIABLE)
            if parsing_error is not None:
                raise parsing_error
        except ProviderRateLimitError as error:
            self.last_rate_limit = error
            if self._record_rate_limit is not None:
                self._record_rate_limit(error)
            raise
        finally:
            self.last_receipt = receipt
            charge = receipt.cost
            self.missing_billing_receipt |= not (
                charge is not None and charge.is_finite() and 0 <= charge < 10_000_000_000 and round(charge, 8) == charge
                and all(isinstance(value, str) and 1 <= len(value) <= 128 for value in (receipt.provider, receipt.model))
                and all(type(value) is int and value >= 0 for value in (receipt.input_tokens, receipt.output_tokens))
            )
            self._reservation.finish_attempt(receipt)
        self.authorize()
        return result

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._reservation.close()


class ExternalExecutionAdmission:
    def __init__(
        self, *, config: Settings = settings, ledger: ExecutionLedger | None = None,
        resolve_route: Callable[[ExecutionScope, ExecutionLimits], BoundRoute | None] | None = None,
        deadline: float | None = None,
    ) -> None:
        self._config = config
        self._ledger = ledger
        self._resolve_route = resolve_route
        self._deadline = deadline

    def bounded(self, deadline: float) -> ExternalExecutionAdmission:
        deadline = min(deadline, self._deadline) if self._deadline is not None else deadline
        return ExternalExecutionAdmission(config=self._config, ledger=self._ledger, resolve_route=self._resolve_route,
                                          deadline=deadline)

    def check_time(self) -> None:
        if self._deadline is not None and monotonic() + self._config.llm_request_timeout_seconds >= self._deadline:
            raise ExecutionDenied(Blocker.TIME_LIMIT)

    def _cooldown_key(self) -> tuple[str, str, str | None]:
        return self._config.llm_provider, str(self._config.llm_provider_base_url), self._config.llm_model_id

    def check_analysis_cooldown(self) -> None:
        key = self._cooldown_key()
        with _COOLDOWN_LOCK:
            remaining = _JOB_ANALYSIS_COOLDOWNS.get(key, 0) - monotonic()
            if remaining > 0:
                raise ProviderCooldownActive(ceil(remaining))
            _JOB_ANALYSIS_COOLDOWNS.pop(key, None)

    def _record_analysis_rate_limit(self, error: ProviderRateLimitError) -> None:
        wait = error.retry_after_seconds if error.retry_after_seconds is not None else _JOB_ANALYSIS_FALLBACK_COOLDOWN
        with _COOLDOWN_LOCK:
            now = monotonic()
            for key, until in list(_JOB_ANALYSIS_COOLDOWNS.items()):
                if until <= now:
                    del _JOB_ANALYSIS_COOLDOWNS[key]
            key = self._cooldown_key()
            _JOB_ANALYSIS_COOLDOWNS[key] = max(_JOB_ANALYSIS_COOLDOWNS.get(key, now), now + wait)

    def limits(self) -> ExecutionLimits:
        return ExecutionLimits(1 + self._config.llm_max_retries, self._config.llm_max_input_chars,
                               self._config.llm_max_output_tokens)

    def verified_quote(self, scope: ExecutionScope) -> tuple[BoundRoute, Decimal]:
        limits = self.limits()
        route = self._resolve_route(scope, limits) if self._resolve_route is not None else None
        if (
            route is None or route.currency != "USD" or not route.maximum_per_attempt.is_finite()
            or route.maximum_per_attempt < 0
            or route.maximum_per_attempt * limits.attempts >= Decimal("1000000000000")
        ):
            raise ExecutionDenied(Blocker.COST_UNVERIFIABLE)
        cost = (route.maximum_per_attempt * limits.attempts).quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
        if cost >= Decimal("1000000000000"):
            raise ExecutionDenied(Blocker.COST_UNVERIFIABLE)
        return route, cost

    @contextmanager
    def admit(self, scope: ExecutionScope, *, authorized: bool) -> Iterator[AdmittedStructuredModel]:
        if authorized is not True or not self._config.llm_external_processing_enabled:
            raise ExecutionDenied(Blocker.UNAUTHORIZED)
        self.check_time()
        shared_cooldown = scope.operation in {"job_requirement_analysis", "application_tailoring"}
        if shared_cooldown:
            self.check_analysis_cooldown()
        limits = self.limits()
        if self._ledger is None:
            blockers = [Blocker.CONSENT_UNAVAILABLE, Blocker.BUDGET_UNAVAILABLE]
            try:
                self.verified_quote(scope)
            except ExecutionDenied:
                blockers.append(Blocker.COST_UNVERIFIABLE)
            raise ExecutionDenied(*blockers)
        route, maximum_cost = self.verified_quote(scope)
        reservation = self._ledger.reserve(scope, currency=route.currency, maximum_cost=maximum_cost)
        model = AdmittedStructuredModel(
            route, reservation, limits, self.check_time,
            check_cooldown=self.check_analysis_cooldown if shared_cooldown else None,
            record_rate_limit=self._record_analysis_rate_limit if shared_cooldown else None,
        )
        try:
            model.authorize()
            yield model
        finally:
            model.close()
