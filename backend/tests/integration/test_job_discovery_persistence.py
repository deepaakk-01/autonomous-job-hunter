from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import UUID, uuid4

from alembic import command
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.api.v1.endpoints import jobs as jobs_api
from app.integrations.job_boards import BOARDS, Listing, SourceReport
from app.models import CandidateProfile, RoleSuggestion
from app.services.discovery_persistence import DiscoveryUnavailable, read_discovery, run_discovery
from app.services import discovery_persistence
from .test_candidate_fact_review import _auth_client
from .test_identity_profile_migration import _new_candidate, _new_document, migrated_postgres_schema
from .test_runtime_permissions import runtime_api

BOARD = BOARDS[0]


@pytest.fixture(autouse=True)
def use_original_registry_for_phase_3b_scenarios(monkeypatch):
    monkeypatch.setattr(discovery_persistence, "BOARDS", BOARDS[:14])


def posting(posting_id=123, *, description="Review regional payroll.", when=None):
    return Listing(source_key=BOARD.key, external_job_id=str(posting_id), company_name=BOARD.company,
                   job_title="Payroll Analyst", description=description,
                   source_url=f"https://careers.datadoghq.com/detail/{posting_id}/",
                   retrieved_at=when or datetime.now(UTC))


class Connector:
    def __init__(self, items=(), *, fail=False, all_fail=False, hook=None):
        self.items, self.fail, self.all_fail, self.hook = items, fail, all_fail, hook

    def retrieve(self, board):
        if board == BOARD and self.hook is not None:
            self.hook()
        items = list(self.items) if board == BOARD else []
        error = "timeout" if self.all_fail or (self.fail and board == BOARDS[1]) else None
        return SourceReport(source_key=board.key, company_name=board.company, retrieved=len(items),
                            raw_postings=len(items), malformed=0, truncated=False, error=error), items


def seed_roles(engine, candidate, *, create_master=True):
    if create_master:
        with Session(engine) as session, session.begin():
            session.add(_new_document(candidate, document_type="master_resume", is_current_master=True, is_immutable=True))
    # The deferred master trigger increments the profile version at commit.
    with Session(engine) as session, session.begin():
        profile = session.get(CandidateProfile, candidate)
        session.add(RoleSuggestion(candidate_id=candidate, based_on_profile_version=profile.profile_version,
                                   role_title="Payroll Analyst", suggested_search_terms=["Payroll Specialist"],
                                   reasoning="Synthetic test role", confidence=0.9, status="suggested"))


def account(engine):
    with Session(engine) as session, session.begin():
        profile = _new_candidate(f"discovery-{uuid4()}@example.test")
        profile.user_account.account_status = "active"
        session.add(profile)
        session.flush()
        user, candidate = profile.user_id, profile.candidate_id
    seed_roles(engine, candidate)
    return user, candidate


@pytest.fixture
def discovery_db(migrated_postgres_schema):
    owner, config = migrated_postgres_schema
    engine = create_engine(config.attributes["runtime_url"])
    try:
        yield owner, engine, config
    finally:
        engine.dispose()


def count(engine, table):
    with engine.connect() as connection:
        return connection.scalar(text(f"SELECT count(*) FROM {table}"))


def test_revision_seed_permissions_and_roundtrip(discovery_db):
    owner, runtime, settings = discovery_db
    with owner.connect() as connection:
        keys = set(connection.scalars(text("SELECT source_key FROM job_source")))
    assert keys == {board.key for board in BOARDS}
    for sql in ("SELECT * FROM job", "UPDATE workflow_run SET status='failed'", "DELETE FROM job_listing_snapshot"):
        with pytest.raises(DBAPIError), runtime.begin() as connection:
            connection.execute(text(sql))
    identity = account(owner)
    run_discovery(runtime, *identity, Connector())
    with owner.begin() as connection:
        connection.execute(text("INSERT INTO workflow_run(candidate_id,workflow_type,status) "
                                "VALUES(:candidate,'role_inference','started')"), {"candidate": identity[1]})
    with owner.connect() as connection:
        settings.attributes["connection"] = connection
        command.downgrade(settings, "0009_ai_execution")
        assert "job" not in inspect(connection).get_table_names()
        assert "discovery_context" not in {c["name"] for c in inspect(connection).get_columns("workflow_run")}
        assert list(connection.scalars(text("SELECT workflow_type FROM workflow_run"))) == ["role_inference"]
        connection.rollback()
        command.upgrade(settings, "0010_job_discovery")
    assert count(owner, "job_source") == 14


def test_repeat_snapshot_changes_and_late_observations(discovery_db):
    owner, runtime, _ = discovery_db
    identity = account(owner)
    now = datetime.now(UTC)
    original = posting(when=now)
    first = run_discovery(runtime, *identity, Connector([original, original]))
    repeat = run_discovery(runtime, *identity, Connector([posting(when=now + timedelta(seconds=2))]))
    late = run_discovery(runtime, *identity, Connector([posting(description="Changed payroll.", when=now + timedelta(seconds=1))]))
    assert read_discovery(runtime, *identity, "current")["jobs"][0]["description"] == original.description
    changed = run_discovery(runtime, *identity, Connector([posting(description="Changed payroll.", when=now + timedelta(seconds=3))]))
    assert first["jobs"][0]["job_id"] == repeat["jobs"][0]["job_id"] == changed["jobs"][0]["job_id"]
    assert late["jobs"][0]["description"] == "Changed payroll."
    assert changed["jobs"][0]["retrieved_at"] != late["jobs"][0]["retrieved_at"]
    assert read_discovery(runtime, *identity, "current")["jobs"][0]["description"] == "Changed payroll."
    assert count(owner, "job") == count(owner, "job_source_listing") == 1
    assert count(owner, "job_listing_snapshot") == 3
    assert count(owner, "discovery_query_listing") == 4
    assert count(owner, "agent_run") == count(owner, "budget_reservation") == count(owner, "model_usage_record") == 0


def test_candidate_lock_shared_listing_and_abandonment(discovery_db):
    owner, runtime, _ = discovery_db
    first, second = account(owner), account(owner)
    entered, release = Event(), Event()

    def wait_for_release():
        entered.set()
        assert release.wait(10)

    with ThreadPoolExecutor(max_workers=2) as executor:
        pending = executor.submit(run_discovery, runtime, *first, Connector([posting()], hook=wait_for_release))
        assert entered.wait(8)
        try:
            with pytest.raises(DiscoveryUnavailable, match="job_discovery_busy"):
                run_discovery(runtime, *first, Connector())
            history = read_discovery(runtime, *first, "history")
            assert [row["status"] for row in history["runs"]] == ["started"]
            shared = executor.submit(run_discovery, runtime, *second, Connector([posting()]))
            # The other candidate cannot read the active run.
            assert read_discovery(runtime, *second, "run", key=UUID(history["runs"][0]["run_id"])) is None
        finally:
            release.set()
        result, other = pending.result(timeout=15), shared.result(timeout=15)
    assert result["jobs"][0]["job_id"] == other["jobs"][0]["job_id"]
    assert count(owner, "job_source_listing") == 1
    assert count(owner, "discovery_query_listing") == 2
    with owner.begin() as connection:
        abandoned = connection.scalar(text(
            "INSERT INTO workflow_run(candidate_id,workflow_type,status,discovery_context) "
            "VALUES(:candidate,'job_discovery','started',discovery_current_context(:candidate)) RETURNING workflow_run_id"
        ), {"candidate": first[1]})
    run_discovery(runtime, *first, Connector())
    history = read_discovery(runtime, *first, "run", key=abandoned)
    assert history["status"] == "interrupted" and history["error_code"] == "abandoned_run"


@pytest.mark.parametrize("profile_changed", [False, True])
def test_partial_failed_zero_and_stale_runs(discovery_db, profile_changed):
    owner, runtime, _ = discovery_db
    identity = account(owner)
    partial = run_discovery(runtime, *identity, Connector([posting()], fail=True))
    assert partial["status"] == "partial" and partial["total"] == 1
    assert run_discovery(runtime, *identity, Connector(all_fail=True))["status"] == "failed"
    zero = run_discovery(runtime, *identity, Connector())
    assert zero["status"] == "completed" and zero["total"] == 0
    assert read_discovery(runtime, *identity, "current")["total"] == 1

    def change():
        with owner.begin() as connection:
            sql = ("UPDATE candidate_profile SET profile_version=profile_version+1 WHERE candidate_id=:candidate"
                   if profile_changed else "UPDATE role_suggestion SET suggested_search_terms='[\"Payroll Manager\"]'::jsonb WHERE candidate_id=:candidate")
            connection.execute(text(sql), {"candidate": identity[1]})
    stale = run_discovery(runtime, *identity, Connector([posting(456)], hook=change))
    assert stale["status"] == "interrupted" and stale["total"] == 0
    assert count(owner, "job") == 1
    assert read_discovery(runtime, *identity, "current")["total"] == 0
    old = read_discovery(runtime, *identity, "run", key=UUID(partial["run_id"]))
    assert not old["is_current"] and old["total"] == 1
    with pytest.raises(DBAPIError), owner.begin() as connection:
        connection.execute(text("UPDATE workflow_run SET status='failed' WHERE workflow_run_id=:key"),
                           {"key": UUID(partial["run_id"])})


def test_http_saved_jobs_survive_sign_in_and_return_all_matches(runtime_api, migrated_postgres_schema, monkeypatch):
    client, _, _, _ = runtime_api
    owner, _ = migrated_postgres_schema
    email = f"discovery-api-{uuid4()}@example.com"
    registration, headers = _auth_client(client, email)
    _, other = _auth_client(client, f"other-{uuid4()}@example.com")
    seed_roles(owner, UUID(registration["candidate_profile"]["candidate_id"]))
    monkeypatch.setattr(jobs_api, "PublicBoards", lambda *_a, **_kw: Connector([posting(n) for n in range(1, 66)]))
    url = "/api/v1/jobs"
    response = client.post(f"{url}/discover", headers=headers)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["total"] == 65 and len(data["jobs"]) == 60
    assert data["result_limit_reached"] is True
    assert data["jobs"][0]["match_reason"]
    login = client.post("/api/v1/auth/login", json={"email": email, "password": "synthetic test password"})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    page = client.get(f"{url}?offset=60&limit=10", headers=headers).json()
    assert page["total"] == 65 and len(page["jobs"]) == 5
    run_id, job_id = data["run_id"], data["jobs"][0]["job_id"]
    assert client.get(f"{url}/discovery-runs", headers=headers).json()["total"] == 1
    assert client.get(f"{url}/{job_id}", headers=headers).status_code == 200
    assert client.get(f"{url}/{job_id}", headers=other).status_code == 404
    assert client.get(f"{url}/discovery-runs/{run_id}", headers=other).status_code == 404
    assert client.get(url, headers=other).json()["total"] == 0
