"""Persist bounded public discovery without holding transactions during HTTP."""

from contextlib import contextmanager
from datetime import UTC
from hashlib import sha256
import json
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import sessionmaker

from app.agents.discovery_terms import match_reason
from app.agents.job_discovery import Context, MAX_RESULTS, RolesRequired, StaleDiscovery, discover, plan_terms, select_boards
from app.integrations.job_boards import BOARDS, Board, JobConnector, Listing, PublicBoards, SourceReport, _listing_url, smart_posting_id
from app.integrations.hunt_sources import public_identity, source_name
from app.services.role_suggestions import current_roles

_KEY = "hashtextextended('ajh:job-discovery:' || CAST(:candidate AS text),0)"
_READ = text("SELECT discovery_read(:user,:candidate,:kind,:key,:offset,:limit)")
_BEGIN = text("SELECT discovery_begin(:user,:candidate,:version,CAST(:roles AS jsonb),:plan,CAST(:sources AS text[]))")
_FINISH = text("SELECT discovery_finish(:user,:candidate,:run,CAST(:reports AS jsonb),CAST(:jobs AS jsonb),:interrupt)")


class DiscoveryUnavailable(Exception):
    def __init__(self, code: str):
        self.code = code


def _json(value, *, sort_keys=False):
    return json.dumps(value, ensure_ascii=False, sort_keys=sort_keys, separators=(",", ":"), allow_nan=False)


def posting_identity(board: Board, external_id: str) -> tuple[str, str]:
    if board.provider == "greenhouse":
        if not external_id.isascii() or not external_id.isdecimal():
            raise ValueError("Invalid Greenhouse ID")
        value = int(external_id)
        if not 0 < value < 10**20:
            raise ValueError("Invalid Greenhouse ID")
        posting_id = str(value)
    elif board.provider == "smartrecruiters":
        posting_id = smart_posting_id(external_id)
        if posting_id is None:
            raise ValueError("Invalid SmartRecruiters posting ID")
    else:
        posting_id = str(UUID(external_id))
    identity = [board.provider, board.region, board.site.lower(), posting_id]
    return posting_id, "posting-v1:" + sha256(_json(identity).encode("utf-8")).hexdigest()


def _timestamp(value):
    return value.astimezone(UTC).isoformat() if value is not None else None


def _clean(value):
    return value.replace("\x00", "") if isinstance(value, str) else value


def observation_payload(board: Board, listing: Listing) -> dict:
    posting_id, canonical_key = posting_identity(board, listing.external_job_id)
    if not _listing_url(listing.source_url, board, posting_id):
        raise ValueError("Listing URL does not identify the source posting")
    return _observation(listing, board.key, posting_id, canonical_key,
                        _listing_url(listing.apply_url, board, posting_id, apply=True))


def hunt_observation(listing: Listing, board: Board | None) -> dict:
    if board is not None:
        return observation_payload(board, listing)
    key, posting_id = listing.source_key, listing.external_job_id
    source = source_name(key)
    if not source or public_identity(listing.source_url) != posting_id:
        raise ValueError("Invalid verified careers posting identity")
    canonical_key = "posting-v1:" + sha256(_json([*key.split(":"), posting_id]).encode("utf-8")).hexdigest()
    return _observation(listing, key, posting_id, canonical_key, listing.apply_url, source)


def _observation(listing: Listing, key: str, posting_id: str, canonical_key: str,
                 apply: str | None, source: str | None = None) -> dict:
    description = _clean(listing.description)
    metadata = {name: _clean(getattr(listing, name)) for name in (
        "company_name", "job_title", "location_text", "source_work_mode", "source_employment_type", "source_url",
    )}
    metadata.update(
        apply_url=apply,
        posted_at=_timestamp(listing.posted_at), source_updated_at=_timestamp(listing.source_updated_at),
    )
    if source:
        metadata.update(source_name=source, expires_at=_timestamp(listing.expires_at))
    content = {**metadata, "description": description}
    return dict(source_key=key, external_job_id=posting_id, canonical_key=canonical_key,
                retrieved_at=_timestamp(listing.retrieved_at), metadata=metadata, description=description,
                content_hash=sha256(_json(content, sort_keys=True).encode("utf-8")).hexdigest())


def source_outcome(report: SourceReport) -> dict:
    incomplete = report.truncated or report.error is not None
    if not incomplete:
        status = "completed"
    elif report.retrieved or (report.raw_postings and report.truncated):
        status = "partial"
    else:
        status = "failed"
    return dict(source_key=report.source_key, status=status, attempted=report.attempted,
                error_code=report.error or ("page_limit" if report.truncated else None))


@contextmanager
def _candidate_lock(engine: Engine, candidate: UUID):
    with engine.connect() as connection:
        params = {"candidate": candidate}
        acquired = connection.scalar(text(f"SELECT pg_try_advisory_lock({_KEY})"), params)
        try:
            connection.commit()
            if not acquired:
                raise DiscoveryUnavailable("job_discovery_busy")
            yield connection
        finally:
            if acquired:
                try:
                    connection.rollback()
                    unlocked = connection.scalar(text(f"SELECT pg_advisory_unlock({_KEY})"), params)
                    connection.commit()
                    if not unlocked:
                        connection.invalidate()
                except Exception:
                    connection.invalidate()
                    raise


def _context(connection: Connection, user: UUID, candidate: UUID) -> Context | None:
    with sessionmaker(bind=connection).begin() as session:
        roles = current_roles(session, user_id=user, candidate_id=candidate)
    return Context(roles[0].based_on_profile_version, roles) if roles else None


def read_discovery(bind: Engine | Connection, user: UUID, candidate: UUID, kind: str, *,
                   key: UUID | None = None, offset: int = 0, limit: int = 25):
    with bind.begin() as transaction:
        # Engine.begin yields a connection; Connection.begin yields a transaction.
        connection = bind if isinstance(bind, Connection) else transaction
        return connection.scalar(_READ, dict(user=user, candidate=candidate, kind=kind, key=key, offset=offset, limit=limit))


def run_discovery(engine: Engine, user: UUID, candidate: UUID, connector: JobConnector) -> dict:
    with _candidate_lock(engine, candidate) as connection:
        context = _context(connection, user, candidate)
        if context is None:
            raise RolesRequired
        identities = dict(user=user, candidate=candidate)
        run_count = read_discovery(connection, user, candidate, "history", limit=1)["total"]
        selection = select_boards(BOARDS, candidate.int + run_count)
        terms = plan_terms(context.roles)
        role_plan = [[str(role.role_id), role.role_title, role.suggested_search_terms]
                     for role in sorted(context.roles, key=lambda role: role.role_id)]
        with connection.begin():
            started = connection.scalar(_BEGIN, dict(
                **identities, version=context.profile_version, roles=_json(role_plan),
                plan=_json(terms), sources=[board.key for board in selection],
            ))
        if "error" in started:
            raise DiscoveryUnavailable(started["error"])
        boards = {board.key: board for board in selection if board.key in started["sources"]}
        run_id = UUID(started["run_id"])
        result = None
        finished = dict(**identities, run=run_id, reports="[]", jobs="[]", interrupt=None)
        try:
            # The first graph read uses the committed plan. The graph's final
            # read and the database publication check both verify freshness.
            contexts = iter((context,))
            def load():
                return next(contexts, None) or _context(connection, user, candidate)

            if isinstance(connector, PublicBoards):
                connector = connector.for_titles(lambda title: match_reason(title, "", terms) is not None)
            result = discover(load, tuple(boards.values()), connector, result_limit=None, sources_configured=len(BOARDS))
            finished.update(
                reports=_json([source_outcome(report) for report in result.sources]),
                jobs=_json([observation_payload(boards[item.source_key], item) for item in result.jobs]),
            )
            with connection.begin():
                status = connection.scalar(_FINISH, finished)
        except StaleDiscovery:
            with connection.begin():
                status = connection.scalar(_FINISH, {**finished, "interrupt": "role_context_changed"})
        except Exception:
            if not connection.invalidated:
                with connection.begin():
                    connection.scalar(_FINISH, {**finished, "interrupt": "execution_error"})
            raise
        saved = read_discovery(connection, user, candidate, "run", key=run_id, limit=MAX_RESULTS)
        if result is None or status == "interrupted":
            return {**saved, "metrics": None, "duplicate_count": 0, "result_limit_reached": False}
        reasons = {(item.source_key, item.source_url): item.match_reason for item in result.jobs}
        for item in saved["jobs"]:
            item["match_reason"] = reasons.get((item["source_key"], item["source_url"]))
        return {
            **saved, "diagnostics": result.sources, "duplicate_count": result.duplicate_count,
            "result_limit_reached": saved["total"] > len(saved["jobs"]),
            "metrics": result.metrics.model_copy(update={
                "results_returned": len(saved["jobs"]),
                "results_omitted_by_limit": saved["total"] - len(saved["jobs"]),
            }),
        }
