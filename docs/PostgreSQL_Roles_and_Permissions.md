# PostgreSQL Roles and Permissions

This document describes the local role split for the current identity and resume-upload implementation. It does not provide candidate-level row isolation. The API derives candidate identity from the authenticated account, while PostgreSQL permissions separate schema administration from application access.

## Roles

| Role | Responsibility | Ownership and privileges |
| --- | --- | --- |
| `ajh_bootstrap` | Initial PostgreSQL provisioning and controlled administration | Created by the PostgreSQL container bootstrap. It is privileged and must never be used by FastAPI. |
| `ajh_migrator` | Alembic migrations | Login role with no superuser, database creation, role creation, replication, bypass-RLS, inheritance, or role memberships. It can create in the application schema and owns objects created by its migrations. |
| `ajh_runtime` | FastAPI database access | Login role with no elevated cluster attributes, role memberships, schema ownership, application-object ownership, or DDL privileges. |

The development container uses `POSTGRES_USER` only for initial bootstrap. The init script creates the migration and runtime roles from `AJH_MIGRATION_PASSWORD` and `AJH_RUNTIME_PASSWORD`. Those variables are not application connection strings.

## Runtime grant matrix

| Scope | Runtime permission | Reason |
| --- | --- | --- |
| Database | `CONNECT` | Open application connections. `CREATE` and `TEMPORARY` are revoked. |
| Application schema | `USAGE` | Resolve application tables. No `CREATE`. |
| `user_account` | `SELECT`, `INSERT` | Login and registration. `SELECT` includes `password_hash`, which the authentication service needs to verify credentials. |
| `candidate_profile` | `SELECT`, `INSERT`, column `UPDATE(updated_at)` | Candidate resolution and registration. The upload service uses `SELECT ... FOR UPDATE` to serialize replacement, and PostgreSQL requires an `UPDATE` privilege for that lock. No other profile column is updateable by this role. |
| `candidate_document` | `SELECT`, `INSERT`, column `UPDATE(document_status, is_current_master)` | Upload, lifecycle state, and transactional master replacement. The immutable-document trigger protects the remaining fields and restricts a prior master to the current-to-not-current transition. |
| Other tables | None | Future tables receive no automatic runtime grants. Their migrations must add only permissions justified by implemented operations. |
| Delete, truncate, trigger, schema DDL, role/DB administration | None | Runtime cannot delete these records, truncate tables, manage triggers, change table ownership, create schema objects, or escalate through role membership. |

The migration revokes table privileges from `PUBLIC` on the three current application tables and removes `PUBLIC` execute access to the integrity trigger function. Runtime does not own the schema, tables, or trigger function. No `ALTER DEFAULT PRIVILEGES` grants are used.

## Environment configuration

Set the following in an uncommitted root `.env` file:

- `POSTGRES_USER` and `POSTGRES_PASSWORD` for bootstrap administration only.
- `AJH_MIGRATION_PASSWORD` and `AJH_RUNTIME_PASSWORD` for their respective login roles.
- `MIGRATION_DATABASE_URL` for Alembic. Alembic fails if it is missing and never falls back to `DATABASE_URL`.
- `DATABASE_URL` for FastAPI. It must identify `ajh_runtime`.

Generate distinct local passwords without saving them to the repository:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Use a secret manager for deployed environments. Do not pass bootstrap credentials to the API process.

## Fresh local database

1. Copy `.env.example` to `.env`, then replace all password placeholders with separate generated values.
2. Start the database with `docker compose up -d db`. The PostgreSQL initialization SQL creates the roles only when PostgreSQL initializes an empty data directory.
3. Apply migrations as `ajh_migrator` from the backend directory:

   ```powershell
   alembic upgrade head
   ```

4. Start FastAPI with `DATABASE_URL` set to the `ajh_runtime` connection string.

Do not remove or reinitialize a Docker volume to apply these scripts. Existing volumes require the explicit transition below.

## Existing development installation transition

No transition is run automatically. Keep the existing `.env`, credentials, PostgreSQL cluster, and database intact until this procedure is reviewed and deliberately performed.

1. Take and verify a database backup and a backup of the document storage directory. Schedule a maintenance window.
2. Connect using the existing administrator credential and inspect current database and schema ACLs, role memberships, object owners, and all `PUBLIC` grants. The existing `ajh_app` role was observed as a superuser and database owner. Do not use it as the runtime account.
3. Create new `ajh_migrator` and `ajh_runtime` roles with the attributes listed above and unique passwords. Do not alter or revoke privileges from the existing `ajh_app` role. Grant the new roles `CONNECT` to the application database.
4. Review the effect of removing `PUBLIC` `CONNECT`/`TEMPORARY` on the database and `CREATE` on the application schema. These changes can affect other local clients. Apply them only after confirming the database is dedicated or obtaining approval from its other users.
5. Grant `USAGE, CREATE` on the application schema to `ajh_migrator` and `USAGE` to `ajh_runtime`.
6. Existing tables, `alembic_version`, and the integrity trigger function may still be owned by `ajh_app`. The migration role must own existing objects it will alter. After reviewing the exact object list, explicitly transfer `user_account`, `candidate_profile`, `candidate_document`, `alembic_version`, and the trigger function to `ajh_migrator`. Do not transfer database or schema ownership unless separately approved. If ownership transfer is not approved, do not run migrations as `ajh_migrator` against those objects.
7. Configure `MIGRATION_DATABASE_URL` for `ajh_migrator`, run `alembic upgrade head`, then verify the grant matrix and trigger behavior using independent role connections.
8. Only after verification, change `DATABASE_URL` to `ajh_runtime` and restart the API. Keep bootstrap credentials outside the API environment.
9. Retain the previous credentials for a controlled rollback window. Do not drop old roles, change their passwords, or delete data as part of this transition.

Do not execute the fresh-install init SQL against an existing database without reviewing its `PUBLIC` ACL changes. This transition does not add row-level security and does not make a runtime database role an authorization boundary between candidates.

## PostgreSQL integration test setup

For a complete fresh-install verification from the repository root, run:

```powershell
.\backend\.venv\Scripts\python.exe infrastructure/postgres/verify_roles.py
```

The launcher uses Docker Compose with an empty temporary env file, generated
passwords, a free host port, a unique project name and its own disposable volume.
It does not read or modify the real `.env`. It checks independent password
connections, role attributes, Alembic upgrade/downgrade/re-upgrade, missing
migration configuration and the full backend suite. Cleanup removes only that
unique project's containers, network and volume. Run from a terminal with local
TCP and TestClient IPC permitted. No package installation is performed.

The child test process receives `TEST_DATABASE_ADMIN_URL`,
`TEST_DATABASE_MIGRATION_URL`, `TEST_DATABASE_RUNTIME_URL`,
`TEST_APPLICATION_DATABASE_URL`, `DATABASE_URL`, and `MIGRATION_DATABASE_URL`.
When passing a SQLAlchemy URL to a child process, use
`url.render_as_string(hide_password=False)` without logging it. `str(url)` masks
the password as `***` and is not a usable authenticated connection string.

Role tests require `TEST_DATABASE_ADMIN_URL` to a disposable PostgreSQL database whose name begins with `ajh_test_`. The test fixture creates `ajh_runtime` and `ajh_migrator` with random passwords only when neither role exists, creates isolated per-test schemas owned by the migration role, and drops only those test-created roles afterward. If either role already exists, supply both `TEST_DATABASE_RUNTIME_URL` and `TEST_DATABASE_MIGRATION_URL`; the fixture will not modify existing roles. Never point the admin test URL at a development or production database.

The role tests independently authenticate as migration and runtime roles. They verify ownership, effective grants, denied DDL/trigger/flag/delete/truncate operations, authentication, candidate resolution, uploads, and master replacement. They do not claim protection against PostgreSQL superusers or filesystem-level tampering.

## Remaining production prerequisite

The database trigger and role split do not make the local filesystem storage adapter immutable. Production still requires versioned controlled object storage and runtime write/delete restrictions, plus deployment-specific backup, secret-management, and role-validation procedures.

The internal document-reading service resolves a document only within the supplied candidate, reads its opaque storage key in bounded chunks, checks SHA-256 against the stored metadata, and exposes only a temporary spool containing the verified bytes. Consumers should parse that returned spool and must not reopen the original storage object after verification. This detects content changes before consumption but does not make local filesystem objects immutable or prevent an attacker with filesystem access from replacing both the bytes and database metadata.
