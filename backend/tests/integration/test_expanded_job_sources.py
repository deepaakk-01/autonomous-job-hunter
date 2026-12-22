from datetime import UTC, datetime
from uuid import UUID

import pytest
from alembic import command
from sqlalchemy import create_engine, text

from app.integrations.job_boards import BOARDS, SourceReport, normalize
from app.services import discovery_persistence
from .test_identity_profile_migration import migrated_postgres_schema
from .test_job_discovery_persistence import account
from ..unit.test_expanded_job_sources import ASHBY_ROW, smart_row


def test_public_source_migration_dedup_shared_postings_and_ownership(migrated_postgres_schema, monkeypatch):
    owner, config = migrated_postgres_schema
    with owner.connect() as connection:
        assert set(connection.scalars(text("SELECT source_key FROM job_source"))) == {board.key for board in BOARDS}
    expanded = tuple(next(board for board in BOARDS if board.provider == provider)
                     for provider in ("ashby", "smartrecruiters"))
    ashby, smart = expanded
    items = {
        ashby.key: normalize(ashby, {
            **ASHBY_ROW, "jobUrl": ASHBY_ROW["jobUrl"].replace("/example/", f"/{ashby.site}/"),
            "applyUrl": ASHBY_ROW["applyUrl"].replace("/example/", f"/{ashby.site}/"),
        }, datetime.now(UTC)),
        smart.key: normalize(smart, {
            **smart_row(), "company": {"identifier": smart.site},
            "postingUrl": f"https://jobs.smartrecruiters.com/{smart.site}/AbC123-payroll",
            "applyUrl": f"https://jobs.smartrecruiters.com/{smart.site}/AbC123-payroll?oga=true",
        }, datetime.now(UTC)),
    }
    assert all(items.values())
    monkeypatch.setattr(discovery_persistence, "BOARDS", expanded)

    class Connector:
        def retrieve(self, board):
            item = items[board.key]
            return SourceReport(source_key=board.key, company_name=board.company, retrieved=2,
                                malformed=0, truncated=False, raw_postings=2), [item, item]

    runtime = create_engine(config.attributes["runtime_url"])
    try:
        first, second = account(owner), account(owner)
        result = discovery_persistence.run_discovery(runtime, *first, Connector())
        assert result["total"] == result["duplicate_count"] == 2
        assert all(item["apply_url"] for item in result["jobs"])
        assert discovery_persistence.read_discovery(runtime, *second, "job", key=UUID(result["jobs"][0]["job_id"])) is None
        shared = discovery_persistence.run_discovery(runtime, *second, Connector())
        assert {item["job_id"] for item in shared["jobs"]} == {item["job_id"] for item in result["jobs"]}
        assert discovery_persistence.read_discovery(runtime, *second, "run", key=UUID(result["run_id"])) is None
        with owner.connect() as connection:
            assert connection.scalar(text("SELECT count(*) FROM job")) == 2
            assert connection.scalar(text("SELECT count(*) FROM job_listing_snapshot")) == 2
            assert connection.scalar(text("SELECT count(*) FROM discovery_query_listing")) == 4
            assert connection.scalar(text("SELECT count(*) FROM budget_reservation")) == 0
            connection.rollback()
            config.attributes["connection"] = connection
            command.downgrade(config, "0010_job_discovery")
            assert connection.scalar(text("SELECT count(*) FROM job_listing_snapshot")) == 2
            assert connection.scalar(text("SELECT count(*) FROM job_source")) == 16
            connection.rollback()
            command.upgrade(config, "0011_public_job_sources")
    finally:
        runtime.dispose()
