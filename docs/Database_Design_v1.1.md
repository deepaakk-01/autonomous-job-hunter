# Autonomous Job Hunter AI — Physical Database Design v1.1

**Status:** Design handoff; no database DDL, SQLAlchemy models, or migration revisions are created by this document.  
**Logical source of truth:** `Autonomous_Job_Hunter_ER_Diagram_v1.0.md`  
**Product baseline:** Approved PRD v1.2.0

## 1. Scope and traceability

This audited physical design maps the ERD entities, attributes, and relationships without changing the logical model. v1.0's table-by-table inventory is retained as the baseline; the controlling corrections and clarifications in sections 13–18 supersede conflicting v1.0 wording. No unresolved business vocabulary or numeric range is treated as approved. Items requiring approval are listed in section 13.

The design supports the PRD’s candidate-controlled workflow: only confirmed facts are usable; the master resume remains immutable; source listings retain provenance; each external submission and follow-up requires human approval; approval binds to a content snapshot; duplicate or uncertain submissions are blocked; audit and status evidence are retained; and budget is reserved before paid model work. No schema for the excluded Interview Preparation Agent or Offer Negotiation Agent is introduced.

## 2. PostgreSQL conventions

- Tables and columns use the ERD’s `snake_case` names. Each ERD entity maps to one table, including the two composite-key evidence/link entities.
- ERD `uuid` primary keys use `UUID NOT NULL DEFAULT gen_random_uuid()`. The composite primary keys on `role_suggestion_evidence` and `job_match_fact` have no generated ID. PostgreSQL 16 provides `gen_random_uuid()` without an application table or extension migration.
- ERD `timestamp` maps to `TIMESTAMPTZ`; write UTC instants and render in the user’s timezone. ERD `date` maps to `DATE`; `int` to `INTEGER`; `boolean` to `BOOLEAN`; `decimal` to a precision stated below; and `json` to `JSONB`.
- String lengths below are proposed storage limits, not extra logical attributes. Descriptions, excerpts, error text, prompts, storage keys, URLs, and JSON payloads use `TEXT` or `JSONB` where a short fixed bound would be brittle. Status and code fields use bounded `VARCHAR`.
- Hashes that the ERD describes as strings are stored as 64-character lowercase SHA-256 hex in `CHAR(64)` with a format check. This is an assumption to confirm if another algorithm is selected.
- UUID primary keys and unique constraints create B-tree indexes automatically. Each table’s index list below names additional indexes and relevant unique indexes. PostgreSQL does not automatically index foreign-key columns.
- Every FK in this design explicitly uses `ON DELETE RESTRICT`. PostgreSQL's default is `NO ACTION`; `RESTRICT` is a deliberate conservative choice, not the default. There are no cascade deletes. Erasure/anonymization requires an approved retention workflow.
- `created_at`/event timestamps default to `now()` where the row is created as an event. `updated_at` defaults to `now()` on insert; the service must update it on every change (or a later approved trigger may do so). Defaults do not replace status-transition validation.
- Use `VARCHAR` for status/code columns. A CHECK may be added only for a value set explicitly fixed by the ERD or PRD. Values proposed in v1.0 for unspecified fields are withdrawn and must not be migrated unless explicitly approved. Do not use PostgreSQL enums.
- JSONB is only for the ERD’s flexible values, snapshots, evidence details, and payloads. It does not replace foreign keys or the relational evidence/link tables.

## 3. Entity-by-entity physical design

Notation: `NN` means `NOT NULL`; `NULL` means nullable; `PK` primary key; `FK → table.column` foreign key; `UQ` unique. UUID defaults, timestamp conventions, and deletion behavior follow section 2. A column without a default shown has no proposed database default and must be supplied by its writer. For every FK, the referenced target is listed explicitly. A table section without a `Unique` clause has no additional unique constraint beyond its PK; a section without a `Checks` clause has no additional table-level check constraint proposed. Table-specific indexes below include the PK/UQ indexes when their names matter; ordinary indexes are B-tree unless stated otherwise.

### 3.1 Account, profile, and candidate evidence

#### `user_account`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `user_id` | UUID | NN, PK, `gen_random_uuid()` |
| `email` | VARCHAR(320) | NN, logical unique key; normalize to lowercase before write |
| `password_hash` | VARCHAR(255) | NN; store a password-hashing algorithm output only, never plaintext |
| `account_status` | VARCHAR(32) | NN; proposed constrained vocabulary pending decision |
| `created_at` | TIMESTAMPTZ | NN, `now()` |
| `updated_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** unique expression index on `lower(email)` (`uq_user_account_email_lower`) to make the ERD’s email UK case-insensitive. **Checks:** nonempty email; `account_status` proposed values `pending_verification`, `active`, `suspended`, `closed` (pending approval). **Indexes:** PK; unique lower-email index. The child FK can enforce that each profile has one account and the unique key prevents multiple profiles per account; it cannot by itself enforce that every account has a profile.

#### `candidate_profile`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `candidate_id` | UUID | NN, PK, `gen_random_uuid()` |
| `user_id` | UUID | NN, FK → `user_account.user_id`, UQ |
| `country_code` | CHAR(2) | NULL; uppercase ISO 3166-1 alpha-2 recommendation |
| `linkedin_url` | TEXT | NULL |
| `github_url` | TEXT | NULL |
| `profile_version` | INTEGER | NN, default `1` |
| `created_at` | TIMESTAMPTZ | NN, `now()` |
| `updated_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** `user_id` (one profile per account). **Checks:** `profile_version > 0`; country code is two uppercase letters when present. **Indexes:** PK; unique `user_id` (also FK lookup). URLs are extracted only when present in the resume; this schema does not authorize importing profile contents.

#### `candidate_document`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `document_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `parent_document_id` | UUID | NULL, self-FK → `candidate_document.document_id` |
| `document_type` | VARCHAR(32) | NN; ERD minimum: `master_resume`, `tailored_resume`, `cover_letter`, `other` |
| `storage_key` | TEXT | NN, UQ; opaque controlled-storage locator |
| `file_hash` | CHAR(64) | NN; lowercase SHA-256 assumption |
| `mime_type` | VARCHAR(127) | NULL |
| `document_status` | VARCHAR(32) | NN; proposed values `received`, `quarantined`, `available`, `failed`, `deleted`, pending decision |
| `is_current_master` | BOOLEAN | NN, default `false` |
| `is_immutable` | BOOLEAN | NN, default `false`; set explicitly for master resume |
| `created_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** `storage_key`; `(candidate_id, document_id)` alternate key for same-candidate self-reference. Partial unique index on `candidate_id WHERE is_current_master` enforces at most one current master. **Checks:** allowed document types above; `NOT is_current_master OR (is_immutable AND document_type = 'master_resume')`; valid hash format. **Indexes:** PK; unique storage key; `(candidate_id, created_at DESC)`; `(candidate_id, parent_document_id)`; partial current-master unique index. **FK:** `candidate_id → candidate_profile.candidate_id`; composite `(candidate_id, parent_document_id) → candidate_document(candidate_id, document_id)` when parent is non-null. Bytes remain in controlled storage, not PostgreSQL.

#### `resume_parse_run`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `parse_run_id` | UUID | NN, PK, `gen_random_uuid()` |
| `document_id` | UUID | NN, FK → `candidate_document.document_id` |
| `parser_version` | VARCHAR(128) | NN |
| `status` | VARCHAR(32) | NN; proposed vocabulary pending decision |
| `started_at` | TIMESTAMPTZ | NN, `now()` |
| `completed_at` | TIMESTAMPTZ | NULL |
| `error_code` | VARCHAR(128) | NULL |
| `error_message` | TEXT | NULL; redact sensitive content |

**Checks:** `completed_at IS NULL OR completed_at >= started_at`; status proposed as `queued`, `running`, `succeeded`, `failed`, `cancelled` (pending approval). **Indexes:** PK; `(document_id, started_at DESC)`; `(status, started_at)` for operations.

#### `candidate_fact`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `fact_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `parse_run_id` | UUID | NN, FK → `resume_parse_run.parse_run_id` |
| `supersedes_fact_id` | UUID | NULL, self-FK → `candidate_fact.fact_id` |
| `fact_type` | VARCHAR(64) | NN |
| `fact_value` | JSONB | NN |
| `verification_status` | VARCHAR(16) | NN; CHECK in `pending`, `confirmed`, `rejected` |
| `created_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** `(candidate_id, fact_id)` alternate key for same-candidate supersession. **Checks:** exact verification values above; JSON value must be a JSON value (not SQL NULL). **Indexes:** PK; `(candidate_id, verification_status, created_at DESC)`; `(parse_run_id)`; `(candidate_id, supersedes_fact_id)`. **FK:** composite `(candidate_id, supersedes_fact_id) → candidate_fact(candidate_id, fact_id)` prevents cross-candidate supersession. Facts are append-only; corrections create a new row and link the old one.

#### `fact_evidence`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `evidence_id` | UUID | NN, PK, `gen_random_uuid()` |
| `fact_id` | UUID | NN, FK → `candidate_fact.fact_id` |
| `document_id` | UUID | NN, FK → `candidate_document.document_id` |
| `evidence_type` | VARCHAR(32) | NN |
| `page_number` | INTEGER | NULL; one-based when present |
| `excerpt` | TEXT | NULL; sensitive resume text, access-controlled |
| `created_at` | TIMESTAMPTZ | NN, `now()` |

**Checks:** `page_number IS NULL OR page_number >= 1`. **Indexes:** PK; `(fact_id, created_at)`; `(document_id, fact_id)`. **FKs:** `fact_id → candidate_fact.fact_id`; `document_id → candidate_document.document_id`. Application validation must ensure the cited document belongs to the fact’s candidate/parse provenance; the ERD has no candidate key on this row to express that composite rule.

#### `candidate_fact_review`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `review_id` | UUID | NN, PK, `gen_random_uuid()` |
| `fact_id` | UUID | NN, FK → `candidate_fact.fact_id` |
| `reviewed_by_user_id` | UUID | NN, FK → `user_account.user_id` |
| `resulting_fact_id` | UUID | NULL, FK → `candidate_fact.fact_id`; used for correction result |
| `action` | VARCHAR(16) | NN; CHECK in `confirm`, `correct`, `reject` |
| `previous_value` | JSONB | NULL |
| `new_value` | JSONB | NULL |
| `review_note` | TEXT | NULL |
| `reviewed_at` | TIMESTAMPTZ | NN, `now()` |

**Checks:** exact actions above; for `correct`, `resulting_fact_id` is required; for other actions it is null; corrected `previous_value`/`new_value` are recommended to be present. **Indexes:** PK; `(fact_id, reviewed_at DESC)`; `(reviewed_by_user_id, reviewed_at DESC)`; `(resulting_fact_id)`.

#### `candidate_preference`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `preference_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `preference_type` | VARCHAR(64) | NN |
| `preference_value` | JSONB | NN |
| `is_active` | BOOLEAN | NN, default `true` |
| `created_at` | TIMESTAMPTZ | NN, `now()` |
| `updated_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** none in baseline; a partial unique `(candidate_id, preference_type) WHERE is_active` is only appropriate if the product confirms one active value per type. **Indexes:** PK; `(candidate_id, is_active, preference_type)`.

#### `candidate_work_authorization`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `authorization_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `country_code` | CHAR(2) | NN; uppercase ISO 3166-1 alpha-2 recommendation |
| `authorization_type` | VARCHAR(64) | NN |
| `verification_status` | VARCHAR(32) | NN; exact set pending decision |
| `verification_source` | VARCHAR(255) | NULL |
| `valid_from` | DATE | NULL |
| `valid_until` | DATE | NULL |
| `notes` | TEXT | NULL; potentially sensitive |
| `created_at` | TIMESTAMPTZ | NN, `now()` |
| `updated_at` | TIMESTAMPTZ | NN, `now()` |

**Checks:** country code format; `valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from`; verification status proposed as `candidate_declared`, `pending_verification`, `verified`, `rejected`, subject to decision. **Indexes:** PK; `(candidate_id, country_code)`; `(country_code, verification_status)`. Declared and verified authorization must remain distinguishable; a remote preference is never proof of work authorization.

#### `candidate_location_preference`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `location_preference_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `scope` | VARCHAR(32) | NN; ERD minimum values `specific_country`, `worldwide_remote` |
| `country_code` | CHAR(2) | NULL only for `worldwide_remote`; required for `specific_country` |
| `work_mode` | VARCHAR(16) | NN; CHECK in `onsite`, `hybrid`, `remote` |
| `relocation_allowed` | BOOLEAN | NN, no default; explicit candidate choice |
| `priority` | INTEGER | NN, default `0` (relative ordering recommendation) |
| `created_at` | TIMESTAMPTZ | NN, `now()` |
| `updated_at` | TIMESTAMPTZ | NN, `now()` |

**Checks:** `scope` in the ERD values; country presence/absence must match scope; work mode in the ERD values; `priority >= 0`; country code format. **Indexes:** PK; `(candidate_id, priority DESC)`; `(scope, country_code, work_mode)`.

#### `role_suggestion`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `role_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `based_on_profile_version` | INTEGER | NN |
| `role_title` | VARCHAR(255) | NN |
| `suggested_search_terms` | JSONB | NN; JSON array recommendation |
| `reasoning` | TEXT | NN |
| `confidence` | NUMERIC(5,4) | NN; proposed range 0–1 |
| `status` | VARCHAR(32) | NN; proposed vocabulary pending decision |
| `created_at` | TIMESTAMPTZ | NN, `now()` |
| `updated_at` | TIMESTAMPTZ | NN, `now()` |

**Checks:** `based_on_profile_version > 0` only if confirmed by the ERD's version semantics. No confidence range, search-terms JSON shape, or unapproved status vocabulary is constrained in this design. **Indexes:** PK; `(candidate_id, based_on_profile_version, status)`; `(candidate_id, created_at DESC)`.

#### `role_suggestion_evidence`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `role_id` | UUID | NN, PK part, FK → `role_suggestion.role_id` |
| `fact_id` | UUID | NN, PK part, FK → `candidate_fact.fact_id` |
| `evidence_reason` | TEXT | NN |

**Primary key:** `(role_id, fact_id)`. **Checks:** none. **Indexes:** composite PK; `(fact_id, role_id)` reverse lookup.

### 3.2 Sources, job discovery, and matching

#### `job_source`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `source_id` | UUID | NN, PK, `gen_random_uuid()` |
| `source_key` | VARCHAR(128) | NN, UQ |
| `source_name` | VARCHAR(255) | NN |
| `source_type` | VARCHAR(32) | NN; vocabulary pending decision |
| `access_method` | VARCHAR(32) | NN; vocabulary pending decision |
| `terms_url` | TEXT | NULL |
| `is_enabled` | BOOLEAN | NN, default `true` |
| `created_at` | TIMESTAMPTZ | NN, `now()` |
| `updated_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** `source_key`. **Checks:** nonempty key/name; exact `source_type` and `access_method` vocabularies pending. **Indexes:** PK; unique source key; `(is_enabled, source_type)`.

#### `candidate_source_setting`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `setting_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `source_id` | UUID | NN, FK → `job_source.source_id` |
| `is_enabled` | BOOLEAN | NN, default `false` (opt-in recommendation) |
| `permissions` | JSONB | NN, default `{}` |
| `updated_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** `(candidate_id, source_id)` (one current setting per source/candidate). **Checks:** permissions must be a JSON object. **Indexes:** PK; unique candidate/source; `(source_id, is_enabled)`.

#### `discovery_query`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `query_id` | UUID | NN, PK, `gen_random_uuid()` |
| `workflow_run_id` | UUID | NULL, FK → `workflow_run.workflow_run_id` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `source_id` | UUID | NN, FK → `job_source.source_id` |
| `role_id` | UUID | NULL, FK → `role_suggestion.role_id` |
| `search_query` | TEXT | NN |
| `status` | VARCHAR(32) | NN; proposed vocabulary pending decision |
| `result_count` | INTEGER | NN, default `0` |
| `executed_at` | TIMESTAMPTZ | NULL until execution |
| `error_code` | VARCHAR(128) | NULL |
| `error_message` | TEXT | NULL; redact sensitive content |

**Checks:** `result_count >= 0`; status proposal `queued`, `running`, `succeeded`, `failed`, `cancelled` (pending approval). **Indexes:** PK; `(candidate_id, executed_at DESC)`; `(source_id, status, executed_at DESC)`; `(workflow_run_id)`; `(role_id)`.

#### `job`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `job_id` | UUID | NN, PK, `gen_random_uuid()` |
| `canonical_key` | VARCHAR(255) | NN, UQ |
| `company_name` | VARCHAR(255) | NN |
| `job_title` | VARCHAR(255) | NN |
| `description` | TEXT | NN |
| `location_text` | TEXT | NULL |
| `country_code` | CHAR(2) | NULL |
| `work_mode` | VARCHAR(16) | NULL; `onsite`, `hybrid`, `remote` recommendation |
| `employment_type` | VARCHAR(32) | NULL; vocabulary pending |
| `seniority` | VARCHAR(32) | NULL; vocabulary pending |
| `listing_status` | VARCHAR(32) | NN; proposed vocabulary pending |
| `posted_at` | TIMESTAMPTZ | NULL |
| `deadline_at` | TIMESTAMPTZ | NULL |
| `created_at` | TIMESTAMPTZ | NN, `now()` |
| `updated_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** `canonical_key`. **Checks:** country/work-mode format; deadline not before posted date when both are present; listing status proposal `active`, `expired`, `closed`, `uncertain` (pending approval). **Indexes:** PK; unique canonical key; `(listing_status, deadline_at)`; `(country_code, work_mode, listing_status)`; `(company_name, job_title)` for candidate dedup/review searches. Canonicalization algorithm/version is not represented by an ERD attribute and remains an open decision.

#### `job_source_listing`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `listing_id` | UUID | NN, PK, `gen_random_uuid()` |
| `job_id` | UUID | NN, FK → `job.job_id` |
| `source_id` | UUID | NN, FK → `job_source.source_id` |
| `query_id` | UUID | NULL, FK → `discovery_query.query_id` |
| `external_job_id` | VARCHAR(255) | NULL |
| `source_url` | TEXT | NN |
| `source_description` | TEXT | NULL |
| `source_status` | VARCHAR(32) | NN; CHECK in `reliable`, `invalid`, `expired`, `fake`, `uncertain` |
| `listing_hash` | CHAR(64) | NULL; lowercase SHA-256 assumption |
| `first_seen_at` | TIMESTAMPTZ | NN, `now()` |
| `last_seen_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** partial `(source_id, external_job_id) WHERE external_job_id IS NOT NULL`; `(source_id, source_url)` after URL canonicalization at write time. **Checks:** exact source statuses; hash format; `last_seen_at >= first_seen_at`. **Indexes:** PK; unique keys above; `(job_id, source_id)`; `(source_id, source_status, last_seen_at DESC)`; `(query_id)`.

#### `job_listing_snapshot`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `listing_snapshot_id` | UUID | NN, PK, `gen_random_uuid()` |
| `listing_id` | UUID | NN, FK → `job_source_listing.listing_id` |
| `content_hash` | CHAR(64) | NN; lowercase SHA-256 assumption |
| `source_description` | TEXT | NULL |
| `observed_metadata` | JSONB | NN, default `{}` |
| `observed_at` | TIMESTAMPTZ | NN, `now()` |

**Checks:** hash format; observed metadata is an object. **Indexes:** PK; `(listing_id, observed_at DESC)`; `(content_hash)`.

#### `job_analysis`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `analysis_id` | UUID | NN, PK, `gen_random_uuid()` |
| `job_id` | UUID | NN, FK → `job.job_id` |
| `analysis_version` | INTEGER | NN |
| `requirements` | JSONB | NN |
| `eligibility` | JSONB | NN |
| `analysis_status` | VARCHAR(32) | NN; proposed vocabulary pending decision |
| `model_provider` | VARCHAR(128) | NULL until known |
| `model_name` | VARCHAR(128) | NULL until known |
| `analyzed_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** `(job_id, analysis_version)`. **Checks:** version > 0; status proposal `pending`, `succeeded`, `failed`, `stale` (pending approval). **Indexes:** PK; unique job/version; `(job_id, analyzed_at DESC)`; `(analysis_status, analyzed_at)`.

#### `job_match`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `match_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `job_id` | UUID | NN, FK → `job.job_id` |
| `analysis_id` | UUID | NN, FK → `job_analysis.analysis_id` |
| `profile_version` | INTEGER | NN |
| `candidate_fact_snapshot_hash` | CHAR(64) | NN; lowercase SHA-256 assumption |
| `match_score` | NUMERIC(5,2) | NN; proposed scale 0–100, pending decision |
| `eligibility_status` | VARCHAR(32) | NN; proposed vocabulary pending decision |
| `score_breakdown` | JSONB | NN |
| `matched_skills` | JSONB | NN |
| `missing_skills` | JSONB | NN |
| `match_reasons` | JSONB | NN |
| `evaluated_at` | TIMESTAMPTZ | NN, `now()` |

**Checks:** do not constrain a score range, JSON shape, or eligibility vocabulary until the score scale and values are approved. **Indexes:** PK; `(candidate_id, match_score DESC, evaluated_at DESC)`; `(candidate_id, job_id, evaluated_at DESC)`; `(analysis_id)`; hash index is not recommended without demonstrated query need.

#### `job_match_fact`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `match_id` | UUID | NN, PK part, FK → `job_match.match_id` |
| `fact_id` | UUID | NN, PK part, FK → `candidate_fact.fact_id` |
| `relation_type` | VARCHAR(32) | NN; vocabulary pending |
| `evidence_detail` | JSONB | NN, default `{}` |

**Primary key:** `(match_id, fact_id)`. **Checks:** evidence detail is an object. **Indexes:** composite PK; `(fact_id, match_id)` reverse lookup.

### 3.3 Application preparation, approval, and history

#### `application`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `application_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `job_id` | UUID | NN, FK → `job.job_id` |
| `preparation_status` | VARCHAR(32) | NN; ERD requires draft/preparing, ready for approval, approved, submitting, submission uncertain, manual handoff, completed; exact tokens pending |
| `application_status` | VARCHAR(32) | NULL until supported evidence establishes a lifecycle state; known set below |
| `duplicate_check_status` | VARCHAR(32) | NN; CHECK in `pending`, `clear`, `confirmed_duplicate`, `uncertain` |
| `application_method` | VARCHAR(32) | NULL until selected; vocabulary pending |
| `prepared_at` | TIMESTAMPTZ | NULL until prepared |
| `submitted_at` | TIMESTAMPTZ | NULL until submission is evidenced |
| `updated_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** `(candidate_id, job_id)` per explicit ERD invariant; this is stricter than “one active application” because it also prevents a later historical reapplication. **Checks:** duplicate status exact values; application lifecycle `Submitted`, `Application Received`, `Under Review`, `Rejected`, `Interview Invited`, `Offer Received`, `Offer Accepted`, `Offer Declined`, `Withdrawn`, `No Response / Unknown`; timestamp consistency `submitted_at IS NULL OR prepared_at IS NULL OR submitted_at >= prepared_at`. Preparation-status tokens require a final normalized vocabulary. **Indexes:** PK; unique candidate/job; `(candidate_id, updated_at DESC)`; `(application_status, updated_at DESC)`; `(preparation_status, duplicate_check_status)`; `(job_id, application_status)`.

#### `application_duplicate_check`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `duplicate_check_id` | UUID | NN, PK, `gen_random_uuid()` |
| `application_id` | UUID | NN, FK → `application.application_id` |
| `check_status` | VARCHAR(32) | NN; CHECK in `pending`, `clear`, `confirmed_duplicate`, `uncertain` |
| `check_method` | VARCHAR(32) | NN; vocabulary pending |
| `evidence_details` | JSONB | NN, default `{}` |
| `checked_at` | TIMESTAMPTZ | NN, `now()` |
| `resolved_at` | TIMESTAMPTZ | NULL |

**Checks:** exact check statuses; `resolved_at IS NULL OR resolved_at >= checked_at`; evidence object. **Indexes:** PK; `(application_id, checked_at DESC)`; `(check_status, checked_at DESC)`.

#### `application_document`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `application_document_id` | UUID | NN, PK, `gen_random_uuid()` |
| `application_id` | UUID | NN, FK → `application.application_id` |
| `document_id` | UUID | NN, FK → `candidate_document.document_id` |
| `purpose` | VARCHAR(32) | NN; vocabulary pending |
| `attached_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** recommended `(application_id, document_id, purpose)` to prevent duplicate attachment of the same artifact for the same purpose; confirm whether one document may serve multiple purposes. **Indexes:** PK; unique tuple if approved; `(application_id, attached_at)`; `(document_id)`.

#### `application_answer`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `answer_id` | UUID | NN, PK, `gen_random_uuid()` |
| `application_id` | UUID | NN, FK → `application.application_id` |
| `source_fact_id` | UUID | NULL, FK → `candidate_fact.fact_id` |
| `question_key` | VARCHAR(255) | NN |
| `answer_value` | JSONB | NULL until answered/clarified |
| `is_required` | BOOLEAN | NN |
| `clarification_status` | VARCHAR(32) | NN; vocabulary pending |
| `updated_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** recommended `(application_id, question_key)` if each portal question is canonicalized to a stable key; external forms may repeat question keys, so confirm. **Checks:** clarification status proposal `pending`, `resolved`, `skipped`, `blocked` (pending approval); an unanswered required/consequential question must block readiness at service level. **Indexes:** PK; `(application_id, clarification_status)`; `(source_fact_id)`.

#### `application_snapshot`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `snapshot_id` | UUID | NN, PK, `gen_random_uuid()` |
| `application_id` | UUID | NN, FK → `application.application_id` |
| `snapshot_version` | INTEGER | NN |
| `snapshot_hash` | CHAR(64) | NN; lowercase SHA-256 assumption |
| `snapshot_data` | JSONB | NN; immutable exact application preview |
| `created_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** `(application_id, snapshot_version)` and alternate `(application_id, snapshot_id)` for composite approval FK. **Checks:** version > 0; hash format; snapshot data is an object. **Indexes:** PK; unique app/version; `(application_id, created_at DESC)`; unique app/snapshot.

#### `approval_batch`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `batch_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `batch_status` | VARCHAR(32) | NN; vocabulary pending |
| `created_at` | TIMESTAMPTZ | NN, `now()` |
| `completed_at` | TIMESTAMPTZ | NULL |

**Checks:** `completed_at IS NULL OR completed_at >= created_at`; status proposal `pending`, `completed`, `cancelled` (pending approval). **Indexes:** PK; `(candidate_id, created_at DESC)`; `(batch_status, created_at)`.

#### `application_approval`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `approval_id` | UUID | NN, PK, `gen_random_uuid()` |
| `application_id` | UUID | NN, FK → `application.application_id` |
| `snapshot_id` | UUID | NN, composite FK to snapshot for same application |
| `batch_id` | UUID | NULL, FK → `approval_batch.batch_id` |
| `approved_by_user_id` | UUID | NN, FK → `user_account.user_id` |
| `decision` | VARCHAR(16) | NN; vocabulary pending |
| `decided_at` | TIMESTAMPTZ | NN, `now()` |
| `invalidated_at` | TIMESTAMPTZ | NULL |
| `invalidation_reason` | TEXT | NULL |

**Unique:** `(application_id, approval_id)` alternate key for composite submission FK. **Composite FK:** `(application_id, snapshot_id) → application_snapshot(application_id, snapshot_id)` guarantees the approval’s snapshot belongs to its application. **Checks:** invalidation timestamp/reason both null or both non-null; `invalidated_at >= decided_at`; decision proposal `approved`, `rejected` (pending approval). **Indexes:** PK; `(application_id, decided_at DESC)`; `(snapshot_id)`; `(batch_id)`; `(approved_by_user_id, decided_at DESC)`; partial index on valid approved decisions if a query pattern is approved.

#### `submission_attempt`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `attempt_id` | UUID | NN, PK, `gen_random_uuid()` |
| `application_id` | UUID | NN, FK → `application.application_id` |
| `approval_id` | UUID | NN, composite FK to approval for same application |
| `idempotency_key` | VARCHAR(255) | NN, UQ |
| `attempt_number` | INTEGER | NN |
| `attempt_status` | VARCHAR(24) | NN; CHECK in `success`, `failed`, `uncertain`, `manual_handoff` |
| `outcome_details` | JSONB | NULL; redact credentials and application payloads |
| `started_at` | TIMESTAMPTZ | NN, `now()` |
| `completed_at` | TIMESTAMPTZ | NULL |

**Unique:** global idempotency key; `(application_id, attempt_number)`; alternate `(application_id, attempt_id)` not needed. **Composite FK:** `(application_id, approval_id) → application_approval(application_id, approval_id)`. **Checks:** attempt number > 0; exact attempt statuses; completion not before start. **Indexes:** PK; unique idempotency key; unique app/attempt number; `(application_id, started_at DESC)`; `(attempt_status, started_at)`.

#### `application_status_event`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `event_id` | UUID | NN, PK, `gen_random_uuid()` |
| `application_id` | UUID | NN, FK → `application.application_id` |
| `old_status` | VARCHAR(32) | NULL for initial state |
| `new_status` | VARCHAR(32) | NN; approved lifecycle values |
| `event_source` | VARCHAR(32) | NN; vocabulary pending |
| `changed_at` | TIMESTAMPTZ | NN, `now()` |

**Checks:** `new_status` in the exact application lifecycle set listed for `application`; `old_status` null or in same set; old/new must differ when old is non-null. **Indexes:** PK; `(application_id, changed_at DESC)`; `(new_status, changed_at DESC)`.

#### `status_evidence`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `evidence_id` | UUID | NN, PK, `gen_random_uuid()` |
| `event_id` | UUID | NN, FK → `application_status_event.event_id` |
| `evidence_type` | VARCHAR(32) | NN; vocabulary pending |
| `source_url` | TEXT | NULL when evidence is not a web resource |
| `content_hash` | CHAR(64) | NULL; lowercase SHA-256 assumption |
| `evidence_excerpt` | TEXT | NULL; minimize retained personal data |
| `captured_at` | TIMESTAMPTZ | NN, `now()` |

**Checks:** hash format when present. **Indexes:** PK; `(event_id, captured_at)`; `(content_hash)`.

#### `follow_up_message`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `message_id` | UUID | NN, PK, `gen_random_uuid()` |
| `application_id` | UUID | NN, FK → `application.application_id` |
| `message_content` | TEXT | NN; sensitive candidate communication |
| `content_hash` | CHAR(64) | NN; lowercase SHA-256 assumption |
| `sending_status` | VARCHAR(24) | NN; vocabulary pending |
| `created_at` | TIMESTAMPTZ | NN, `now()` |
| `sent_at` | TIMESTAMPTZ | NULL until send is evidenced |

**Unique:** alternate `(message_id, content_hash)` for hash-bound approval FK. **Checks:** hash format; sent time only after created time; status proposal `draft`, `pending_approval`, `approved`, `sending`, `sent`, `failed`, `uncertain` (pending approval). **Indexes:** PK; unique message/hash; `(application_id, created_at DESC)`; `(sending_status, created_at)`.

#### `follow_up_approval`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `follow_up_approval_id` | UUID | NN, PK, `gen_random_uuid()` |
| `message_id` | UUID | NN, FK → `follow_up_message.message_id` |
| `approved_by_user_id` | UUID | NN, FK → `user_account.user_id` |
| `decision` | VARCHAR(16) | NN; vocabulary pending |
| `approved_content_hash` | CHAR(64) | NN; hash of exact approved content |
| `decided_at` | TIMESTAMPTZ | NN, `now()` |

**Composite FK:** `(message_id, approved_content_hash) → follow_up_message(message_id, content_hash)` binds approval to the message hash. **Checks:** hash format; decision proposal `approved`, `rejected` (pending approval). **Indexes:** PK; `(message_id, decided_at DESC)`; `(approved_by_user_id, decided_at DESC)`.

### 3.4 Workflows, budgets, notifications, and governance

#### `workflow_run`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `workflow_run_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `workflow_type` | VARCHAR(64) | NN; approved workflow catalog pending |
| `status` | VARCHAR(24) | NN; proposed vocabulary pending |
| `started_at` | TIMESTAMPTZ | NN, `now()` |
| `completed_at` | TIMESTAMPTZ | NULL |
| `error_code` | VARCHAR(128) | NULL |
| `error_message` | TEXT | NULL; redact sensitive payloads |

**Checks:** completion not before start; status proposal `queued`, `running`, `paused`, `completed`, `failed`, `cancelled` (pending approval). **Indexes:** PK; `(candidate_id, started_at DESC)`; `(status, started_at)`; `(workflow_type, status)`.

#### `agent_run`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `agent_run_id` | UUID | NN, PK, `gen_random_uuid()` |
| `workflow_run_id` | UUID | NN, FK → `workflow_run.workflow_run_id` |
| `agent_name` | VARCHAR(128) | NN; bounded agent catalog, no excluded V1 agents |
| `status` | VARCHAR(24) | NN; proposed vocabulary pending |
| `retry_count` | INTEGER | NN, default `0` |
| `started_at` | TIMESTAMPTZ | NN, `now()` |
| `completed_at` | TIMESTAMPTZ | NULL |
| `error_code` | VARCHAR(128) | NULL |

**Checks:** retry count >= 0; completion not before start; status proposal `queued`, `running`, `paused`, `completed`, `failed`, `cancelled` (pending approval). **Indexes:** PK; `(workflow_run_id, started_at)`; `(agent_name, status, started_at DESC)`.

#### `workflow_checkpoint`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `checkpoint_id` | UUID | NN, PK, `gen_random_uuid()` |
| `workflow_run_id` | UUID | NN, FK → `workflow_run.workflow_run_id` |
| `sequence_number` | INTEGER | NN |
| `checkpoint_data` | JSONB | NN |
| `created_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** `(workflow_run_id, sequence_number)`. **Checks:** sequence > 0; JSON object; minimize embedded resume/application content. **Indexes:** PK; unique workflow/sequence; `(workflow_run_id, created_at)`.

#### `agent_activity_event`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `activity_id` | UUID | NN, PK, `gen_random_uuid()` |
| `workflow_run_id` | UUID | NN, FK → `workflow_run.workflow_run_id` |
| `agent_run_id` | UUID | NULL, FK → `agent_run.agent_run_id` |
| `event_type` | VARCHAR(64) | NN; vocabulary pending |
| `message` | TEXT | NN; safe user-facing activity text |
| `details` | JSONB | NN, default `{}`; exclude secrets and raw documents |
| `created_at` | TIMESTAMPTZ | NN, `now()` |

**Checks:** details is an object. **Indexes:** PK; `(workflow_run_id, created_at)`; `(agent_run_id, created_at)`; `(event_type, created_at DESC)`.

#### `budget_setting`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `budget_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id`, UQ |
| `budget_cap` | NUMERIC(18,6) | NN |
| `currency` | CHAR(3) | NN; uppercase ISO 4217 recommendation |
| `reset_period` | VARCHAR(24) | NN; vocabulary pending |
| `period_start` | DATE | NN |
| `period_end` | DATE | NN |
| `updated_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** one budget setting per candidate. **Checks:** cap > 0; currency three uppercase letters; period end >= start; reset period vocabulary pending (`daily`, `weekly`, `monthly`, `custom` are suggestions only). **Indexes:** PK; unique candidate; `(period_start, period_end)`.

#### `budget_reservation`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `reservation_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `workflow_run_id` | UUID | NN, FK → `workflow_run.workflow_run_id` |
| `reserved_amount` | NUMERIC(18,6) | NN |
| `actual_amount` | NUMERIC(18,6) | NULL until settlement |
| `currency` | CHAR(3) | NN; uppercase ISO 4217 recommendation |
| `reservation_status` | VARCHAR(24) | NN; vocabulary pending |
| `created_at` | TIMESTAMPTZ | NN, `now()` |
| `settled_at` | TIMESTAMPTZ | NULL |

**Checks:** amounts >= 0; currency format; settled timestamp/status consistency; status proposal `reserved`, `settled`, `released`, `failed` (pending approval). **Indexes:** PK; `(candidate_id, reservation_status, created_at)`; `(workflow_run_id)`; partial candidate/status index for unsettled reservations. Reservation and cap accounting must be transactional/atomic; see section 12.

#### `model_usage_record`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `usage_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `workflow_run_id` | UUID | NN, FK → `workflow_run.workflow_run_id` |
| `agent_run_id` | UUID | NULL, FK → `agent_run.agent_run_id` |
| `provider` | VARCHAR(128) | NN |
| `model` | VARCHAR(128) | NN |
| `input_tokens` | INTEGER | NN, default `0` |
| `output_tokens` | INTEGER | NN, default `0` |
| `cost` | NUMERIC(18,8) | NN |
| `currency` | CHAR(3) | NN; uppercase ISO 4217 recommendation |
| `created_at` | TIMESTAMPTZ | NN, `now()` |

**Checks:** token counts >= 0; cost >= 0; currency format. **Indexes:** PK; `(candidate_id, created_at DESC)`; `(workflow_run_id, created_at)`; `(agent_run_id)`; `(provider, model, created_at)`.

#### `notification`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `notification_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `notification_type` | VARCHAR(64) | NN; vocabulary pending |
| `title` | VARCHAR(255) | NN |
| `message` | TEXT | NN; avoid unnecessary sensitive details |
| `is_read` | BOOLEAN | NN, default `false` |
| `created_at` | TIMESTAMPTZ | NN, `now()` |
| `read_at` | TIMESTAMPTZ | NULL |

**Checks:** `is_read = (read_at IS NOT NULL)` (confirm if unread state is ever represented differently). **Indexes:** PK; `(candidate_id, created_at DESC)`; partial `(candidate_id, created_at DESC) WHERE NOT is_read`.

#### `candidate_privacy_setting`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `privacy_setting_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id`, UQ |
| `retention_days` | INTEGER | NN; minimum/zero semantics pending |
| `allow_profile_processing` | BOOLEAN | NN; require explicit policy choice |
| `allow_document_storage` | BOOLEAN | NN; require explicit policy choice |
| `updated_at` | TIMESTAMPTZ | NN, `now()` |

**Unique:** one current setting per candidate. **Checks:** `retention_days >= 0`; meaning of zero pending. **Indexes:** PK; unique candidate.

#### `automation_permission`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `permission_id` | UUID | NN, PK, `gen_random_uuid()` |
| `candidate_id` | UUID | NN, FK → `candidate_profile.candidate_id` |
| `permission_type` | VARCHAR(64) | NN; controlled catalog pending |
| `permission_scope` | TEXT | NN; scope semantics pending |
| `is_granted` | BOOLEAN | NN |
| `permission_version` | INTEGER | NN |
| `granted_at` | TIMESTAMPTZ | NN, `now()` for a grant event |
| `revoked_at` | TIMESTAMPTZ | NULL |

**Unique:** `(candidate_id, permission_type, permission_scope, permission_version)` for history sequencing. **Checks:** version > 0; revoked time not before grant; grant/revoke representation requires final lifecycle semantics. **Indexes:** PK; unique permission version; `(candidate_id, permission_type, permission_scope, permission_version DESC)`; partial current-grant lookup by candidate/type where `is_granted` and `revoked_at IS NULL`.

#### `user_consent`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `consent_id` | UUID | NN, PK, `gen_random_uuid()` |
| `user_id` | UUID | NN, FK → `user_account.user_id` |
| `consent_type` | VARCHAR(64) | NN; controlled catalog pending |
| `policy_version` | VARCHAR(64) | NN |
| `accepted_at` | TIMESTAMPTZ | NN, `now()` |
| `revoked_at` | TIMESTAMPTZ | NULL |

**Checks:** revoked time >= accepted time. **Indexes:** PK; `(user_id, consent_type, accepted_at DESC)`; `(consent_type, policy_version)`.

#### `audit_log`

| Column | PostgreSQL type | Null / key / default |
|---|---|---|
| `audit_id` | UUID | NN, PK, `gen_random_uuid()` |
| `user_id` | UUID | NN, FK → `user_account.user_id` |
| `candidate_id` | UUID | NULL, FK → `candidate_profile.candidate_id` |
| `action_type` | VARCHAR(64) | NN; vocabulary pending |
| `entity_type` | VARCHAR(64) | NN; ERD entity identifier, not a relational FK |
| `entity_id` | UUID | NULL; polymorphic target, cannot be a normal FK |
| `action_details` | JSONB | NN, default `{}`; redact secrets and minimize personal data |
| `created_at` | TIMESTAMPTZ | NN, `now()` |

**Checks:** details is an object; entity type is nonempty. **Indexes:** PK; `(user_id, created_at DESC)`; `(candidate_id, created_at DESC)`; `(entity_type, entity_id, created_at DESC)`; `(action_type, created_at DESC)`. Audit rows are append-only; `entity_id` integrity is checked by the audit writer because the ERD intentionally models a polymorphic reference.

## 4. Unique keys, checks, and integrity rules

The table definitions specify per-table rules. The following cross-table invariants require particular attention in DDL and service transactions:

1. **One current master resume:** the partial unique index on `candidate_document(candidate_id) WHERE is_current_master` enforces at most one. The check requiring `is_immutable` when current requires the row to declare immutable; it does not itself prevent edits. Database-role and trigger controls in section 16 protect the content. Insertion/replacement is transactional: retain the prior row and bytes while switching current designation.
2. **Fact history:** facts and review rows are append-only. A corrected fact is a new `candidate_fact` row whose `supersedes_fact_id` points to the previous fact. Only `confirmed` facts may be consumed for matching/application generation. Rejected facts remain persisted and must not silently be reintroduced.
3. **Job-source identity and deduplication:** `job` is the canonical opportunity; each source-specific representation is a `job_source_listing`. Use partial unique source/external-ID and unique source/canonical-URL constraints, while `canonical_key` identifies a cross-source canonical job. URL normalization and canonical-key construction must be stable and versioned outside the schema; false merges/splits need review and resolution behavior.
4. **Snapshot-bound approvals:** make `application_snapshot` immutable. Composite FK `(application_id,snapshot_id)` on `application_approval` prevents approval of another application’s snapshot. A material change creates a new snapshot and invalidates approvals for prior snapshots. Invalidation and reason are paired.
5. **Approval-bound submission:** composite FK `(application_id,approval_id)` on `submission_attempt` ensures the approval belongs to that application. Before starting, the service verifies that approval decision is approved, not invalidated, bound to the latest eligible snapshot, duplicate status is `clear`, and no uncertain prior submission blocks retry.
6. **Strict duplicate prevention:** unique `(candidate_id,job_id)` on `application` implements the ERD’s no-duplicate rule. `uncertain` duplicate checks block submission. No database override path is defined.
7. **Submission idempotency:** unique `idempotency_key` plus unique `(application_id,attempt_number)` prevents duplicate attempt identity. The service must persist an attempt before external I/O and return/reconcile the persisted result on retries. An uncertain attempt is reconciled, never blindly repeated.
8. **Follow-up approval:** composite FK from `(message_id,approved_content_hash)` to the message’s `(message_id,content_hash)` binds the approval to exact content. Sending requires a matching approved hash. Content is immutable; an edit creates a new message row and requires a new approval. Delivery attempt and uncertain-outcome recording remain unresolved because the ERD contains no follow-up attempt entity.
9. **Atomic budget reservation:** lock the candidate’s `budget_setting` row (`SELECT ... FOR UPDATE`) in the same transaction that checks remaining headroom and inserts a reservation. Count unsettled reservations as committed spend. Settle once against actual usage; release only if work did not consume budget. A post-hoc sum of model usage alone can race and overspend.
10. **History and deletions:** all FKs explicitly use `ON DELETE RESTRICT`; this is not PostgreSQL's default (`NO ACTION`). Deletion/retention must be an explicit workflow; immutable audit and evidence cannot be erased as a side effect of deleting a parent. Actual erasure/anonymization policy needs legal and product approval.
11. **No invented vector shape:** the ERD does not define an embedding entity/attribute or model. No vector column, dimension, similarity operator class, or index is specified here. The approved pgvector extension is available for a later migration once the model/dimension and query behavior are selected.

## 5. Relationship and cardinality crosswalk

Each bullet below restates an ERD edge. `1—1`, `1—many`, and `0..1—many` describe the Mermaid cardinality from parent to child; optional child FKs are explicitly marked. These edges are implemented by the FK columns shown in section 3.

### Accounts and candidate profile

- `USER_ACCOUNT 1—1 CANDIDATE_PROFILE` (`candidate_profile.user_id` is required and unique).
- `USER_ACCOUNT 1—many CANDIDATE_FACT_REVIEW` (`reviewed_by_user_id`, required).
- `USER_ACCOUNT 1—many APPLICATION_APPROVAL` (`approved_by_user_id`, required).
- `USER_ACCOUNT 1—many FOLLOW_UP_APPROVAL` (`approved_by_user_id`, required).
- `USER_ACCOUNT 1—many USER_CONSENT` (`user_id`, required).
- `USER_ACCOUNT 1—many AUDIT_LOG` (`user_id`, required).

### Candidate profile, documents, facts, preferences, and inferred roles

- `CANDIDATE_PROFILE 1—many CANDIDATE_DOCUMENT` (`candidate_id`, required).
- `CANDIDATE_DOCUMENT 0..1—many CANDIDATE_DOCUMENT` (self-reference through optional `parent_document_id`; parent/child must belong to same candidate).
- `CANDIDATE_DOCUMENT 1—many RESUME_PARSE_RUN` (`document_id`, required).
- `RESUME_PARSE_RUN 1—many CANDIDATE_FACT` (`parse_run_id`, required).
- `CANDIDATE_PROFILE 1—many CANDIDATE_FACT` (`candidate_id`, required).
- `CANDIDATE_FACT 0..1—many CANDIDATE_FACT` (self-reference `supersedes_fact_id`, optional on a new/root fact).
- `CANDIDATE_FACT 1—many FACT_EVIDENCE` (`fact_id`, required).
- `CANDIDATE_DOCUMENT 1—many FACT_EVIDENCE` (`document_id`, required).
- `CANDIDATE_FACT 1—many CANDIDATE_FACT_REVIEW` (`fact_id`, required).
- `CANDIDATE_FACT 0..1—many CANDIDATE_FACT_REVIEW` (`resulting_fact_id`, optional; populated for correction result).
- `CANDIDATE_PROFILE 1—many CANDIDATE_PREFERENCE` (`candidate_id`, required).
- `CANDIDATE_PROFILE 1—many CANDIDATE_WORK_AUTHORIZATION` (`candidate_id`, required).
- `CANDIDATE_PROFILE 1—many CANDIDATE_LOCATION_PREFERENCE` (`candidate_id`, required).
- `CANDIDATE_PROFILE 1—many ROLE_SUGGESTION` (`candidate_id`, required).
- `ROLE_SUGGESTION 1—many ROLE_SUGGESTION_EVIDENCE` (`role_id`, required).
- `CANDIDATE_FACT 1—many ROLE_SUGGESTION_EVIDENCE` (`fact_id`, required).

### Source controls and job discovery/matching

- `CANDIDATE_PROFILE 1—many CANDIDATE_SOURCE_SETTING` (`candidate_id`, required).
- `JOB_SOURCE 1—many CANDIDATE_SOURCE_SETTING` (`source_id`, required).
- `CANDIDATE_PROFILE 1—many DISCOVERY_QUERY` (`candidate_id`, required).
- `JOB_SOURCE 1—many DISCOVERY_QUERY` (`source_id`, required).
- `ROLE_SUGGESTION 0..1—many DISCOVERY_QUERY` (optional `role_id`).
- `WORKFLOW_RUN 0..1—many DISCOVERY_QUERY` (optional `workflow_run_id`).
- `DISCOVERY_QUERY 0..1—many JOB_SOURCE_LISTING` (optional `query_id`; a listing may be imported without a recorded query).
- `JOB_SOURCE 1—many JOB_SOURCE_LISTING` (`source_id`, required).
- `JOB 1—many JOB_SOURCE_LISTING` (`job_id`, required).
- `JOB_SOURCE_LISTING 1—many JOB_LISTING_SNAPSHOT` (`listing_id`, required).
- `JOB 1—many JOB_ANALYSIS` (`job_id`, required; versioned analysis history).
- `CANDIDATE_PROFILE 1—many JOB_MATCH` (`candidate_id`, required).
- `JOB 1—many JOB_MATCH` (`job_id`, required).
- `JOB_ANALYSIS 1—many JOB_MATCH` (`analysis_id`, required).
- `JOB_MATCH 1—many JOB_MATCH_FACT` (`match_id`, required).
- `CANDIDATE_FACT 1—many JOB_MATCH_FACT` (`fact_id`, required).

### Applications, approvals, submissions, and status evidence

- `CANDIDATE_PROFILE 1—many APPLICATION` (`candidate_id`, required).
- `JOB 1—many APPLICATION` (`job_id`, required; combined candidate/job uniqueness prevents duplicate applications).
- `APPLICATION 1—many APPLICATION_DUPLICATE_CHECK` (`application_id`, required).
- `APPLICATION 1—many APPLICATION_DOCUMENT` (`application_id`, required).
- `CANDIDATE_DOCUMENT 1—many APPLICATION_DOCUMENT` (`document_id`, required).
- `APPLICATION 1—many APPLICATION_ANSWER` (`application_id`, required).
- `CANDIDATE_FACT 0..1—many APPLICATION_ANSWER` (optional `source_fact_id`).
- `APPLICATION 1—many APPLICATION_SNAPSHOT` (`application_id`, required).
- `CANDIDATE_PROFILE 1—many APPROVAL_BATCH` (`candidate_id`, required).
- `APPROVAL_BATCH 0..1—many APPLICATION_APPROVAL` (optional `batch_id`; individual approval has no batch).
- `APPLICATION 1—many APPLICATION_APPROVAL` (`application_id`, required).
- `APPLICATION_SNAPSHOT 1—many APPLICATION_APPROVAL` (`snapshot_id`, required; additionally constrained to the same application).
- `APPLICATION_APPROVAL 1—many SUBMISSION_ATTEMPT` (`approval_id`, required; composite FK binds same application).
- `APPLICATION 1—many SUBMISSION_ATTEMPT` (`application_id`, required).
- `APPLICATION 1—many APPLICATION_STATUS_EVENT` (`application_id`, required).
- `APPLICATION_STATUS_EVENT 1—many STATUS_EVIDENCE` (`event_id`, required).
- `APPLICATION 1—many FOLLOW_UP_MESSAGE` (`application_id`, required).
- `FOLLOW_UP_MESSAGE 1—many FOLLOW_UP_APPROVAL` (`message_id`, required; composite hash FK binds content).

### Workflows, budget, and user controls

- `CANDIDATE_PROFILE 1—many WORKFLOW_RUN` (`candidate_id`, required).
- `WORKFLOW_RUN 1—many AGENT_RUN` (`workflow_run_id`, required).
- `WORKFLOW_RUN 1—many WORKFLOW_CHECKPOINT` (`workflow_run_id`, required).
- `WORKFLOW_RUN 1—many AGENT_ACTIVITY_EVENT` (`workflow_run_id`, required).
- `AGENT_RUN 0..1—many AGENT_ACTIVITY_EVENT` (optional `agent_run_id`).
- `CANDIDATE_PROFILE 1—0..1 BUDGET_SETTING` (unique required `candidate_id`).
- `CANDIDATE_PROFILE 1—many BUDGET_RESERVATION` (`candidate_id`, required).
- `WORKFLOW_RUN 1—many BUDGET_RESERVATION` (`workflow_run_id`, required).
- `CANDIDATE_PROFILE 1—many MODEL_USAGE_RECORD` (`candidate_id`, required).
- `WORKFLOW_RUN 1—many MODEL_USAGE_RECORD` (`workflow_run_id`, required).
- `AGENT_RUN 0..1—many MODEL_USAGE_RECORD` (optional `agent_run_id`).
- `CANDIDATE_PROFILE 1—many NOTIFICATION` (`candidate_id`, required).
- `CANDIDATE_PROFILE 1—0..1 CANDIDATE_PRIVACY_SETTING` (unique required `candidate_id`).
- `CANDIDATE_PROFILE 1—many AUTOMATION_PERMISSION` (`candidate_id`, required; versioned history).
- `USER_ACCOUNT 1—many USER_CONSENT` (`user_id`, required; retained history).
- `CANDIDATE_PROFILE 0..1—many AUDIT_LOG` (optional `candidate_id`; account-level audit may not identify a candidate).

## 6. Index plan

The table-specific index lists are the initial index set. In addition:

- Add B-tree indexes on every FK not already covered by a PK/UQ index, especially the many-side FK paths used for joins and retention scans.
- Use partial indexes only for stable predicates stated above (`is_current_master`, unread notifications, open reservations, and valid current permission lookups). Verify query plans before adding further indexes.
- Do not index every JSONB field by default. Add a GIN index only after a concrete containment-query requirement and payload shape are known.
- Do not add vector indexes or choose an HNSW/IVFFlat operator class until embedding model, dimension, distance metric, expected row count, and recall/latency targets are approved.
- Keep time-ordered indexes on append-only event tables; consider partitioning only after measured volume and retention requirements justify it.

## 7. Deletion, immutability, and sensitive data

- Explicit FK action is `ON DELETE RESTRICT`; PostgreSQL's default is `NO ACTION`. There are no implicit cascades. This preserves source provenance, fact verification, approval decisions, submission attempts, status evidence, budget/usage history, consent, and audit records.
- Master-resume replacement adds a new document row and changes which row is current; it does not overwrite file bytes or delete the old record. Marking a row current requires it to be immutable. Tailored documents remain separate records linked to their source via `parent_document_id`.
- Store only storage locators and metadata in PostgreSQL. Encrypt controlled file storage and backups; restrict access to excerpts, application answers, approval snapshots, audit payloads, and workflow checkpoints. Never put credentials or raw account secrets in JSONB/log-like columns.
- Snapshot, consent, approval, evidence, audit, and event records should be append-only through service permissions. Updates to mutable state such as current preferences or settings must produce corresponding audit entries as required by the PRD.
- A privacy retention setting cannot by itself determine which evidence may legally be erased. Account/candidate deletion, storage-object deletion, anonymization, and legally required history retention need a separately approved retention workflow.

## 8. Status checks and migration-safe representation

Use bounded `VARCHAR` columns, not PostgreSQL enum types. Add a named `CHECK` only for exact values explicitly stated by the ERD or approved PRD. The value sets proposed in v1.0 and repeated in inherited table notes are withdrawn; they are not design constraints and must not be migrated. Once an unspecified vocabulary is approved, add its check constraint with a staged validation plan (`NOT VALID` then `VALIDATE CONSTRAINT`) if the database is populated.

For status history, treat `application_status_event` as the evidence-backed event stream and `application.application_status` as current projection. Update projection and append event/evidence in one transaction. A status must not be advanced on an unsupported inference.

## 9. Migration dependencies and recommended order

No migration is included in this design task. When implementation is approved, create revisions in this dependency order; use separate migrations for status constraints or partial indexes if deployment safety warrants it.

1. **Database prerequisites:** provision PostgreSQL and permissions. `gen_random_uuid()` is built in for PostgreSQL 16. Enable the approved `vector` extension only when a future migration introduces the selected vector column; its dimensions are not known now.
2. **Identity/profile roots:** `user_account` → `candidate_profile`.
3. **Documents and fact history:** `candidate_document` (including self-FK after base table), `resume_parse_run`, `candidate_fact` (self-FK), `fact_evidence`, `candidate_fact_review`, then `candidate_preference`, `candidate_work_authorization`, `candidate_location_preference`.
4. **Source/role catalogs:** `job_source`, `candidate_source_setting`, `role_suggestion`, then `role_suggestion_evidence`.
5. **Workflow root:** `workflow_run`; then `agent_run`, `workflow_checkpoint`, and `agent_activity_event`. This makes `discovery_query`’s optional workflow FK available.
6. **Discovery and canonical jobs:** `discovery_query`, `job`, `job_source_listing`, `job_listing_snapshot`, `job_analysis`, then `job_match` and `job_match_fact`.
7. **Application preparation:** `application`, `application_duplicate_check`, `application_document`, `application_answer`, `application_snapshot`.
8. **Approval and safe delivery:** `approval_batch`, `application_approval` (after snapshots; add composite same-application FK), `submission_attempt` (after approval; composite same-application FK), `application_status_event`, `status_evidence`, `follow_up_message`, `follow_up_approval` (after message hash key).
9. **Budget and usage:** `budget_setting`, `budget_reservation` (after workflow), `model_usage_record` (after workflow and agent runs).
10. **User controls and audit:** `notification`, `candidate_privacy_setting`, `automation_permission`, `user_consent`, `audit_log`.

Create tables before their indexes/constraints when a dependency spans revisions. Do not generate a migration that creates product tables until the design and unresolved constraints have been reviewed.

## 10. Concurrency and transaction requirements

- **Budget:** serialize each candidate's cap check/reserve by locking its `budget_setting` row. Include reserved-but-unsettled funds in available balance for the applicable configured period. Settle/release a reservation exactly once and reconcile against `model_usage_record`.
- **Submissions:** validate the current application snapshot, approval, duplicate state, and idempotency key in a transaction before external I/O. Persist a `submission_attempt` before making the request. Do not hold a database transaction open during browser/network activity; transition state with short transactions and recover from uncertain outcomes using the same idempotency identity.
- **Master replacement:** use a transaction that serializes on the candidate profile or a candidate-scoped advisory lock, ensuring the partial unique current-master invariant remains satisfied.
- **Snapshot/approval invalidation:** changing any material application content creates a new immutable snapshot and invalidates previous approvals atomically with the content change.

## 11. Test strategy for later implementation

- Unit tests should cover settings parsing, value/shape checks, canonical-key normalization, immutable snapshot hashing, and budget accounting logic.
- Database integration tests should use an isolated PostgreSQL instance matching production version and pgvector extension availability; SQLite is not an equivalent test for PostgreSQL partial indexes, composite FKs, checks, locking, or JSONB behavior.
- Migration tests should create an empty database, apply every revision, verify `Base.metadata` alignment, confirm that no unapproved tables/columns exist, and test upgrade/downgrade behavior where downgrade is safe.
- Concurrency tests should race duplicate application creation, same idempotency key submission creation, current-master replacement, and budget reservations.
- Tests must prove candidate fact history, approval/snapshot binding, uncertain-submission blocking, audit/evidence retention, and no overspend.

## 12. Assumptions recorded for this version

1. UUIDs use `gen_random_uuid()`; PostgreSQL 16 is the target Compose version.
2. Candidate/account email is unique case-insensitively; write values normalized lowercase and retain a unique lower-email index.
3. All ERD timestamps are UTC instants stored as `TIMESTAMPTZ`; application updates `updated_at`.
4. UUID FKs explicitly use `ON DELETE RESTRICT`; PostgreSQL's default is `NO ACTION`. Immutable/history tables are not cascade-deleted.
5. Hash string attributes are SHA-256 lowercase hex, 64 chars.
6. Candidate/job application uniqueness is global, exactly as the ERD’s explicit unique-pair instruction states; it can prevent later reapplication even after an old application becomes inactive.
7. Database rows hold references/metadata, not resume file bytes.
8. UUID `entity_id` in `audit_log` is intentionally polymorphic and therefore not a FK.
9. `DATABASE_URL` credentials and storage access credentials are supplied by runtime configuration/secret management; they are not schema defaults.
10. Proposed status vocabularies, JSON shapes, numeric ranges, and optionality choices in this document are not approved logical changes and must be resolved before DDL where indicated.

## 13. Open Questions / Design Concerns

The 20 questions carried from v1.0 are classified below. “Resolved technically” means the physical rule is stated without changing the ERD/PRD; it does not authorize a product-scope change. Unapproved status vocabularies, numeric ranges, and guessed JSON checks appearing in the inherited table-by-table text are expressly withdrawn by section 14 and are not migration requirements.

| # | v1.0 question | Classification and disposition | What remains / impact |
|---:|---|---|---|
| 1 | Nullability and total participation | Partially technical, partially approval-required. Keep nullable columns only where lifecycle permits; preserve ERD cardinality. A unique child FK enforces at most one profile per account, not total participation. | Account/profile creation timing and profile/master total participation need a product decision; deferred constraint triggers are possible only if account and profile are created in the same transaction. Onboarding requires sign-in before resume upload, so requiring a master resume at profile creation would conflict with that flow. Do not enforce a current master until an upload exists. |
| 2 | Unspecified value catalogs | Requires explicit product-owner approval for every product-facing vocabulary not fixed by PRD/ERD. | Leave plain VARCHAR without guessed CHECK constraints. Blocks final status CHECK migrations only. |
| 3 | Application status before submission | Resolved by PRD: NULL until a supported external state has evidence; preparation and duplicate-check states are separate. | No synthetic “draft” employer status. |
| 4 | Application uniqueness scope | Requires explicit approval to resolve ERD wording tension. Preserve the ERD’s explicit UNIQUE(candidate_id, job_id) as written. | This blocks second application rows even after historical rejection/withdrawal; do not weaken it to partial uniqueness absent approval. |
| 5 | Source/job canonicalization | Technical algorithm decision; defer until discovery implementation. | Specify normalization/version/merge policy before production deduplication. Do not add schema attributes. |
| 6 | Fact correction provenance | For parsed facts, resolved technically: correction is a new fact preserving the original required parse_run_id, linked by supersedes_fact_id and captured by candidate_fact_review before/after/resulting_fact_id. | If user-entered facts without any parse run must be supported, ERD change and approval are required; do not nullable-ize parse_run_id. |
| 7 | Cross-row ownership | Technical database design decision; see section 15. Use composite FKs where existing columns allow and triggers where they do not. | Trigger implementation/test remains for later; service checks supplement but do not substitute for DB constraints. |
| 8 | Approval actor ownership | Technical DB enforcement: a trigger validates that approver account owns the candidate profile associated with the application; authorization remains in service too. | No new column; trigger must be implemented and tested. |
| 9 | Approval/batch vocabularies and revision policy | Requires approval for unspecified values and batch semantics. Snapshot binding and invalidation are resolved from PRD. | Per-application approval is mandatory; batch is grouping only. Unknown revision/rejection lifecycle remains blocked. |
| 10 | Follow-up lifecycle | Content binding resolved: approval binds the exact message hash; edits require a new message row and approval. Sending result vocabulary/retry semantics require approval. | ERD has no follow-up attempt/idempotency entity; delivery outcome recording needs a product/model decision and must not be invented here. |
| 11 | Duplicate-check history | Resolved by ERD + PRD: retain each check, uncertain blocks submission, duplicate is not bypassed. | Check method and evidence value catalogs remain unspecified and must not be guessed into checks. |
| 12 | Work authorization evidence | Requires product decision on verification vocabulary, evidence and verifier meaning. | Do not claim “verified” absent approved verification policy; no evidence entity is present. |
| 13 | Budget semantics | Total cap per candidate is resolved by PRD/BUDGET_SETTING ownership; no per-provider/model cap. Atomic reservations are specified in section 16. | Currency conversion, period boundary/timezone/reset, abandoned-reservation expiry and refunds need approval before budget enforcement. |
| 14 | Match-score scale | Requires product-owner decision. | Remove v1.0’s assumed 0–100 range; store numeric score without range CHECK pending scale definition. |
| 15 | Retention/deletion | Requires legal/product decision. | Retention windows, erasure, anonymization, object deletion, and exceptions for audit/application evidence remain open; no destructive deletion workflow until decided. |
| 16 | JSONB schemas | Technical implementation decision, deferred to the consuming feature. | Version shapes at service boundary; no invented database keys/checks or GIN indexes now. |
| 17 | Vector design | Explicitly pending embedding-model selection. | No vector column, dimension, metric, or index until chosen. |
| 18 | PostgreSQL/pgvector operations | PostgreSQL + pgvector architecture is approved; PostgreSQL 16 is current local target. | Production major/extension lifecycle, privilege, backup/restore and managed-extension policy are deployment decisions; no logical schema change. |
| 19 | Authentication storage | Technical implementation decision for auth phase. | Use a vetted password hash; algorithm/cost and verification/reset lifecycle are not database product fields and must not be guessed now. |
| 20 | FK action/deletion behavior | Technical correction: every FK explicitly says ON DELETE RESTRICT; PostgreSQL default is NO ACTION. | Retention/anonymization policy remains open, but no cascade is added. |

Approval-required decisions affecting product semantics or a possible logical-model revision: #1 (onboarding timing/cardinality), #2, #4, #9, #10, #12, #13, #14, and #15. This count reflects the categories above; technical work may proceed on independent, non-destructive constraints. The question of manually created facts (#6) requires approval only if that capability is desired.

## 14. Corrections to inherited v1.0 physical recommendations

This section is controlling where table-level notes above conflict with it. It preserves all ERD attributes and types while withdrawing unsupported physical assumptions.

1. **Unapproved value sets:** v1.0 proposed values for account/document/parse/role/discovery/job/analysis/eligibility/preparation/clarification/batch/approval/follow-up/workflow/agent/budget/permission/source/audit fields. Those proposals are not requirements. Do not create their CHECK constraints until the owner approves each set. Keep only explicitly specified ERD/PRD values and structural checks.
2. **Unapproved ranges and shapes:** remove the proposed `confidence BETWEEN 0 AND 1`, `match_score BETWEEN 0 AND 100`, guessed precision/range bounds, and JSON array/object shape checks unless the source document explicitly sets them. Numeric precision, where needed to store values, remains a physical sizing recommendation and is not a business range.
3. **Application lifecycle:** `application_status` is nullable before evidence-backed external submission. Keep `preparation_status` and `duplicate_check_status` independent. The PRD’s external status set is exact: Submitted, Application Received, Under Review, Rejected, Interview Invited, Offer Received, Offer Accepted, Offer Declined, Withdrawn, and No Response / Unknown. Never set an external status just to represent a locally prepared application.
4. **Fact history:** `candidate_fact.parse_run_id` remains NOT NULL. A correction is a new fact row, preserves the source parse run, references the old fact through the same-candidate `supersedes_fact_id`, and records before/after and resulting fact in the review record. Candidate-authored facts without parse provenance are not supported by the current ERD.
5. **Cross-candidate ownership:** service-level checks alone are not database integrity. Composite FKs and trigger requirements are enumerated in section 15.
6. **Master resume:** a partial unique index gives at most one current master; a CHECK requires current master rows to be immutable and have `document_type='master_resume'`. It does not ensure at least one master. Immutability requires storage and database controls in section 16, not merely `is_immutable`.
7. **Duplicate application rule:** keep the explicit unique pair `(candidate_id, job_id)`. The broader wording “no multiple active applications” and the strict pair leave reapplication after a closed application unresolved. Preserve the strict explicit constraint pending owner decision.
8. **FK action:** `RESTRICT` is explicitly selected; it is not PostgreSQL’s default. Deletion rules are in section 2 and 16.

## 15. Cross-table ownership and FK audit

“Composite possible” refers to using only existing logical columns, with alternate UNIQUE targets added over those columns where needed. Every FK, including composite ones, uses `ON DELETE RESTRICT`. Triggers below are database triggers, not application-only checks; corresponding authorization and domain checks still belong in the service.

| Case | v1.0 enforcement / gap | Correct physical enforcement | Composite FK possible? |
|---|---|---|---|
| Account ↔ candidate profile | `candidate_profile.user_id` FK + UNIQUE ensures each profile has one account and at most one profile per account; no reverse existence enforcement. | Preserve 1:1 cardinality; deferred constraint trigger can enforce every account has a profile only if account/profile are committed together. Do not require a master resume during onboarding without resolving PRD timing. | Partially; reverse total participation requires trigger or lifecycle decision. |
| Document parent/child | Independent candidate FK plus self-FK permits cross-candidate parent. | Alternate UNIQUE `(candidate_id, document_id)` and composite self-FK `(candidate_id,parent_document_id)`. | Yes. |
| Superseding facts | Self-FK alone permits cross-candidate supersession. | Alternate UNIQUE `(candidate_id,fact_id)` and composite self-FK `(candidate_id,supersedes_fact_id)`. | Yes. |
| Fact ↔ parse run provenance | Separate FKs do not ensure parse document belongs to the same candidate; parse run has no candidate key. | Trigger resolves `candidate_fact → resume_parse_run → candidate_document` and verifies candidate ownership. Keep parse_run_id required. | No; required candidate key is absent on parse run/fact chain. |
| Fact evidence ↔ fact/document | Two FKs permit evidence document from another candidate. | Trigger verifies both documents resolve to same candidate and cited document has valid provenance for the referenced fact. | No; evidence row has no candidate key. |
| Fact review ↔ fact/reviewer/result | Separate FKs permit wrong candidate reviewer/result. | Trigger verifies reviewer user owns the fact candidate; result fact has same candidate; for correction it supersedes reviewed fact and preserves required parse provenance. Enforce append-only review. | No; review row lacks candidate_id. |
| Role evidence ↔ role/fact | Link PK/FKs alone allow cross-candidate fact. | Trigger resolves candidate ownership through role and fact, requires equality. | No; link has no candidate_id. |
| Discovery query ↔ candidate/role/workflow | Independent optional FKs allow role/workflow from another candidate. | Alternate UNIQUEs `(candidate_id,role_id)` on role and `(candidate_id,workflow_run_id)` on workflow; composite optional FKs from discovery query. | Yes. |
| Listing ↔ discovery query/source | Independent query and source FKs permit different source. | UNIQUE `(query_id,source_id)` on discovery query; composite FK from listing when query_id is not null. | Yes. |
| Job match ↔ job analysis | Independent job and analysis FKs allow analysis of another job. | UNIQUE `(job_id,analysis_id)` on job analysis and composite FK from match. | Yes. |
| Job match fact ↔ match/fact candidate | Independent FKs permit unrelated candidate fact. | Trigger checks fact.candidate_id equals match.candidate_id. | No; link lacks candidate_id. |
| Application document ↔ application/document | Independent FKs permit another candidate’s document. | Trigger checks candidate ownership of document and application. | No; link lacks candidate_id. |
| Application answer ↔ source fact | Independent FKs permit another candidate’s fact. | Trigger checks source fact belongs to application candidate; NULL source_fact remains optional. | No; answer lacks candidate_id. |
| Approval actor ↔ application owner | FK validates account existence only. | Trigger joins application→candidate_profile and requires approved_by_user_id=user_id; service also checks authenticated user authorization. | No; approval lacks candidate_id. |
| Approval batch ↔ application | Independent FKs permit cross-candidate batch. | Trigger checks batch candidate equals application candidate; batch groups approvals but does not replace each application’s approval. | No; approval lacks candidate_id. |
| Submission attempt ↔ approval/application | v1.0 has same-application alternate key and composite FK. | Retain UNIQUE `(application_id,approval_id)` on approval and composite FK from attempt. Add trigger/transaction check that approval is approved, not invalidated, and bound to current snapshot at send time. | Yes for parent consistency; currentness requires trigger/transaction. |
| Application status/event/evidence | Parent FKs preserve direct parent identity. | Keep direct FKs; status projection and event/evidence insertion occur atomically; trigger can prohibit event/evidence mutation. | Direct parent FK sufficient. |
| Agent run ↔ workflow | Direct workflow FK establishes parent. | Keep direct FK. For activity’s optional agent run, UNIQUE `(workflow_run_id,agent_run_id)` on agent_run plus composite optional FK ensures same workflow. | Yes for activity; direct FK for agent_run. |
| Budget reservation ↔ candidate/workflow | Independent FKs permit mismatched owners. | UNIQUE `(candidate_id,workflow_run_id)` on workflow_run and composite FK from reservation. | Yes. |
| Model usage ↔ candidate/workflow/agent | Independent FKs permit mismatched candidate or workflow. | Composite `(candidate_id,workflow_run_id)` FK to workflow; UNIQUE `(workflow_run_id,agent_run_id)` and composite optional FK for agent_run. | Yes. |
| Consent ↔ account/history | Account FK checks existence only. | Keep FK; append-only trigger/privileges enforce history. Revocation is a new lifecycle record/update only as approved; retain both acceptance and revocation timestamps. | Ownership direct; lifecycle needs trigger. |
| Automation permission ↔ candidate/version | Candidate FK alone allows conflicting version/history; boolean/timestamps can disagree. | UNIQUE `(candidate_id, permission_type, scope, permission_version)`; CHECK `NOT (is_granted AND revoked_at IS NOT NULL)`; trigger enforces monotone version/history and immutable prior records. Exact regrant semantics need approval. | Candidate ownership is direct; lifecycle consistency needs trigger. |
| Audit ↔ optional candidate/user | Independent references can pair user with another candidate. | Keep user FK and add composite FK `(candidate_id,user_id)` to alternate UNIQUE `(candidate_id,user_id)` on profile; with nullable candidate_id, PostgreSQL MATCH SIMPLE skips composite check for account-level rows. Keep entity_id polymorphic as ERD specifies, not an FK. | Yes for candidate-specific rows. |

## 16. Integrity, immutability, and concurrency requirements

### 16.1 Append-only and immutable records

`is_immutable` is metadata, not protection by itself. Runtime DB roles must not receive UPDATE/DELETE on immutable document metadata, facts, evidence, fact reviews, snapshots, approvals, submission attempts, status/evidence history, follow-up approval records, model usage, consent history, and audit history except narrowly approved lifecycle fields. Add `BEFORE UPDATE OR DELETE` triggers that reject mutation of protected content; where ERD lifecycle requires a mutable projection (for example `is_current_master`, current application status, or an explicit invalidation timestamp), allow only that specific transition and record it in audit history. Use immutable/versioned object storage and a new document row for replacements; never overwrite original bytes. A current master must be immutable; keep the prior document row and bytes when replacing it. Tailored documents remain separate child rows. A trigger/transaction should maintain current-master switch safely; partial UNIQUE handles “at most one,” not “at least one.”

### 16.2 Application snapshot, approval, and submission

Snapshot rows are immutable content records. Approval’s composite FK binds it to a snapshot of the same application; a trigger or serializable application transaction additionally checks that it is the current snapshot. Material edits lock the application row, insert a new snapshot, and invalidate prior approval rows in the same transaction. Submission must lock the same application row and check: current snapshot; an approved, non-invalidated approval for that snapshot; duplicate status clear; no unresolved/uncertain prior attempt; and an unused idempotency key. Enforce UNIQUE `idempotency_key` and UNIQUE `(application_id,attempt_number)` and the same-application approval composite FK. Commit the attempt before external browser/network I/O; do not keep a transaction open during I/O. A subsequent short transaction records observed outcome. An uncertain attempt blocks blind retries and is reconciled before a new attempt. The ERD's attempt status set remains authoritative; if a pre-I/O marker is needed, use an allowed conservative in-progress representation only with explicit semantics and do not invent a status value.

### 16.3 Follow-up approval

`follow_up_approval` remains hash-bound by composite FK to `(message_id,content_hash)`. Message content/hash are immutable after creation. Editing creates a new message row and requires fresh approval; the old approval cannot authorize new content. Approval validation checks the current content hash immediately before sending. The ERD has no distinct follow-up delivery-attempt/idempotency entity: failed/uncertain sending, retry safety, and where send outcome is recorded remain unresolved and cannot be supplied by invented status values or columns.

### 16.4 Budget reservations and usage reconciliation

Budget cap is the candidate’s aggregate cap across model providers/workflows; no per-provider/model cap. For each reservation, lock the candidate’s `budget_setting` row with `SELECT ... FOR UPDATE` (or a serializable equivalent), compute available amount from the configured cap minus settled actual spend and all open reservations in the applicable period, then insert reservation before paid work. This serializes concurrent workflows for that candidate. On completion settle actual cost once and release unused reserved amount once; reconcile the settled reservation against `model_usage_record` without counting the same spend twice. Currency of reservation/usage must match the applicable setting; conversion rules, period boundary/timezone/reset, refund/tax handling and recovery/expiry of abandoned reservations require approval. Do not silently expire a reservation while its work may still be in flight. Period should be derived consistently from the approved budget setting, not an invented per-provider cap.

### 16.5 Notifications, consent, privacy, audit

Keep the ERD's notification entity as the in-app notification record; PRD summary and critical alerts do not authorize new delivery channel or tracking tables. Consent acceptance/revocation history and permission changes are auditable; do not overwrite historical approvals/consent. Permission constraints may reject the contradictory granted-and-revoked state, but regrant/version behavior must follow an approved lifecycle. Restrict access to resume excerpts, answers, snapshots, workflow checkpoints and audit payloads; never store credentials, access tokens, or raw resume bytes in JSON/log fields. Retention and deletion must follow a future approved legal/product policy; `RESTRICT` prevents accidental parent deletion but does not itself implement erasure.

## 17. Migration order and migration-specific notes

Retain the dependency order in section 9. Before exposing tables to application writes, create base tables and then alternate UNIQUE targets, FKs, checks, and indexes in dependency order. Create same-table/self-reference keys after base table creation. Add cross-owner triggers only after all referenced relations and supporting keys exist. Deploy trigger definitions and privilege changes before granting runtime write access. Use staged `NOT VALID`/`VALIDATE CONSTRAINT` only for checks/FKs on populated databases and only after checking existing data. Keep guessed vocabulary constraints out of revisions. Enable pgvector only in a later, separately approved migration after the embedding model and dimension are selected. No schema code or migrations are part of this document.

## 18. ERD reconciliation and v1.0 audit result

### 18.1 Entity and attribute reconciliation

The table below compares each ERD entity and its attribute names with the corresponding v1.1 physical table. “Added” means logical attributes, not keys/indexes/checks. No missing, added, or renamed logical attributes were found. Attribute counts are copied only after field-by-field comparison with the ERD.

| Entity | ERD attrs | Design attrs | Missing | Added | Renamed | Result |
|---|---:|---:|---|---|---|---|
| USER_ACCOUNT | 6 | 6 | — | — | — | Match |
| CANDIDATE_PROFILE | 8 | 8 | — | — | — | Match |
| CANDIDATE_DOCUMENT | 11 | 11 | — | — | — | Match |
| RESUME_PARSE_RUN | 8 | 8 | — | — | — | Match |
| CANDIDATE_FACT | 8 | 8 | — | — | — | Match |
| FACT_EVIDENCE | 7 | 7 | — | — | — | Match |
| CANDIDATE_FACT_REVIEW | 9 | 9 | — | — | — | Match |
| CANDIDATE_PREFERENCE | 7 | 7 | — | — | — | Match |
| CANDIDATE_WORK_AUTHORIZATION | 11 | 11 | — | — | — | Match |
| CANDIDATE_LOCATION_PREFERENCE | 9 | 9 | — | — | — | Match |
| ROLE_SUGGESTION | 10 | 10 | — | — | — | Match |
| ROLE_SUGGESTION_EVIDENCE | 3 | 3 | — | — | — | Match |
| JOB_SOURCE | 9 | 9 | — | — | — | Match |
| CANDIDATE_SOURCE_SETTING | 6 | 6 | — | — | — | Match |
| DISCOVERY_QUERY | 11 | 11 | — | — | — | Match |
| JOB | 15 | 15 | — | — | — | Match |
| JOB_SOURCE_LISTING | 11 | 11 | — | — | — | Match |
| JOB_LISTING_SNAPSHOT | 6 | 6 | — | — | — | Match |
| JOB_ANALYSIS | 9 | 9 | — | — | — | Match |
| JOB_MATCH | 13 | 13 | — | — | — | Match |
| JOB_MATCH_FACT | 4 | 4 | — | — | — | Match |
| APPLICATION | 10 | 10 | — | — | — | Match |
| APPLICATION_DUPLICATE_CHECK | 7 | 7 | — | — | — | Match |
| APPLICATION_DOCUMENT | 5 | 5 | — | — | — | Match |
| APPLICATION_ANSWER | 8 | 8 | — | — | — | Match |
| APPLICATION_SNAPSHOT | 6 | 6 | — | — | — | Match |
| APPROVAL_BATCH | 5 | 5 | — | — | — | Match |
| APPLICATION_APPROVAL | 9 | 9 | — | — | — | Match |
| SUBMISSION_ATTEMPT | 9 | 9 | — | — | — | Match |
| APPLICATION_STATUS_EVENT | 6 | 6 | — | — | — | Match |
| STATUS_EVIDENCE | 7 | 7 | — | — | — | Match |
| FOLLOW_UP_MESSAGE | 7 | 7 | — | — | — | Match |
| FOLLOW_UP_APPROVAL | 6 | 6 | — | — | — | Match |
| WORKFLOW_RUN | 8 | 8 | — | — | — | Match |
| AGENT_RUN | 8 | 8 | — | — | — | Match |
| WORKFLOW_CHECKPOINT | 5 | 5 | — | — | — | Match |
| AGENT_ACTIVITY_EVENT | 7 | 7 | — | — | — | Match |
| BUDGET_SETTING | 8 | 8 | — | — | — | Match |
| BUDGET_RESERVATION | 9 | 9 | — | — | — | Match |
| MODEL_USAGE_RECORD | 11 | 11 | — | — | — | Match |
| NOTIFICATION | 8 | 8 | — | — | — | Match |
| CANDIDATE_PRIVACY_SETTING | 6 | 6 | — | — | — | Match |
| AUTOMATION_PERMISSION | 8 | 8 | — | — | — | Match |
| USER_CONSENT | 6 | 6 | — | — | — | Match |
| AUDIT_LOG | 8 | 8 | — | — | — | Match |
| **Total** | **358** | **358** | **0** | **0** | **0** | **Match** |

Known discrepancy candidates were checked against the ERD. They are not extra attributes: `is_current_master`, `document_status`, `error_code`, `error_message`, `resulting_fact_id`, preference activity/creation timestamps, work authorization verification/validity attributes, location `scope`, role profile-version/timestamps, source key, discovery error fields, job `location_text`, listing hash, and analysis provider/model fields all appear in the ERD. These remain as logical attributes; their meaning and physical type are not grounds to remove them. No candidate field was found missing or silently renamed.

### 18.2 Relationship reconciliation

The section 5 crosswalk was compared edge by edge with the ERD. It contains all 72 relationships: 22 account/profile/document/fact/preference/role edges; 16 source/discovery/job/listing/analysis/match edges; 18 application/approval/submission/status/follow-up edges; and 16 workflow/agent/budget/notification/privacy/consent/audit edges. Missing: 0. Extra: 0. Cardinality and optional FKs are preserved; owner-consistency enforcement gaps and their remedies are in section 15.

### 18.3 Audit findings and change log

- **Logical ERD discrepancy count:** 0. The suspected “extra” columns listed in the audit request were verified as ERD attributes. No ERD entity, attribute, or relationship was removed, added, or renamed.
- **Corrected technical error:** v1.0 incorrectly described PostgreSQL's default FK action as `RESTRICT`. PostgreSQL defaults to `NO ACTION`; v1.1 explicitly selects `RESTRICT` as a deliberate policy.
- **Corrected physical-design gaps:** explicitly distinguish one-current-master from at-least-one; prohibit treating a boolean as immutability enforcement; identify candidate/parent ownership constraints and database triggers; clarify provenance-preserving fact corrections; define snapshot/approval/submission transaction locking and idempotency; scope candidate budget aggregation and reservations; clarify NULL pre-submission status and immutable follow-up content.
- **Withdrawn proposals:** unspecified status vocabularies, 0–100 match scale, 0–1 confidence range, guessed JSON shapes, and other unapproved checks are not approved constraints and must not be migrated. See section 14.
- **Open approvals:** nine approval-required classifications are listed after question 20 in section 13, including a possible account/profile lifecycle cardinality interpretation. No approval was presumed.
- **Versioning:** v1.0 is retained unchanged. This v1.1 file is the corrected audit deliverable. No application code, SQL DDL, SQLAlchemy models, or migrations were created.
