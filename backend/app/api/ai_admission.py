"""One deployment binding for all candidate-data model calls."""
from collections.abc import Callable

from fastapi import Depends
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.db.session import get_db
from app.llm.local_freellmapi import bind_local_route
from app.llm.verified_routes import bind_verified_route
from app.services.external_execution import BoundRoute, ExecutionLimits, ExecutionScope, ExternalExecutionAdmission
from app.services.postgres_execution import PostgresExecutionLedger

RouteResolver = Callable[[ExecutionScope, ExecutionLimits], BoundRoute | None]


def verified_route_resolver() -> RouteResolver | None:
    """Use strict attestation unless the reviewed local policy is explicitly configured."""
    return lambda _scope, limits: bind_verified_route(settings, limits) or bind_local_route(settings, limits)


def candidate_admission(
    session: Session = Depends(get_db),
    resolver: RouteResolver | None = Depends(verified_route_resolver),
) -> ExternalExecutionAdmission:
    return ExternalExecutionAdmission(
        config=settings, ledger=PostgresExecutionLedger(sessionmaker(bind=session.get_bind())),
        resolve_route=resolver,
    )
