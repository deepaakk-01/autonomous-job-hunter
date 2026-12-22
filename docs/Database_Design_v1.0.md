# Autonomous Job Hunter AI — Physical Database Design v1.0

**Status:** Design handoff; no database DDL, SQLAlchemy models, or migration revisions are created by this document.  
**Logical source of truth:** `Autonomous_Job_Hunter_ER_Diagram_v1.0.md`  
**Product baseline:** Approved PRD v1.2.0

## 1. Scope and traceability

This physical design maps all 45 ERD entities and all ERD attributes to PostgreSQL tables and columns. It adds no entities, attributes, or relationships. Physical choices such as widths, nullability where the ERD is silent, indexes, deletion behavior, and proposed checks are implementation recommendations, not changes to the logical model. Items requiring product or technical approval are collected in [Open Questions / Design Concerns](#13-open-questions--design-concerns).

The design supports the PRD’s candidate-controlled workflow: only confirmed facts are usable; the master resume remains immutable; source listings retain provenance; each external submission and follow-up requires human approval; approval binds to a content snapshot; duplicate or uncertain submissions are blocked; audit and status evidence are retained; and budget is reserved before paid model work. No schema for the excluded Interview Preparation Agent or Offer Negotiation Agent is introduced.

## 2. PostgreSQL conventions

- Tables and columns use the ERD’s `snake_case` names. Each ERD entity maps to one table, including the two composite-key evidence/link entities.
- ERD `uuid` primary keys use `UUID NOT NULL DEFAULT gen_random_uuid()`. The composite primary keys on `role_suggestion_evidence` and `job_match_fact` have no generated ID. PostgreSQL 16 provides `gen_random_uuid()` without an application table or extension migration.
- ERD `timestamp` maps to `TIMESTAMPTZ`; write UTC instants and render in the user’s timezone. ERD `date` maps to `DATE`; `int` to `INTEGER`; `boolean` to `BOOLEAN`; `decimal` to a precision stated below; and `json` to `JSONB`.
- String lengths below are proposed storage limits, not extra logical attributes. Descriptions, excerpts, error text, prompts, storage keys, URLs, and JSON payloads use `TEXT` or `JSONB` where a short fixed bound would be brittle. Status and code fields use bounded `VARCHAR`.
- Hashes that the ERD describes as strings are stored as 64-character lowercase SHA-256 hex in `CHAR(64)` with a format check. This is an assumption to confirm if another algorithm is selected.
- UUID primary keys and unique constraints create B-tree indexes automatically. Each table’s index list below names additional indexes and relevant unique indexes. PostgreSQL does not automatically index foreign-key columns.
- Unless a row below says otherwise, foreign keys use `ON DELETE RESTRICT` (PostgreSQL’s default `NO ACTION` behavior). Historical evidence, approvals, submissions, usage, consent, and audit rows must not disappear by accidental cascading. Profile/account erasure must be an explicit retention workflow after applicable legal and product retention rules are resolved.
- `created_at`/event timestamps default to `now()` where the row is created as an event. `updated_at` defaults to `now()` on insert; the service must update it on every change (or a later approved trigger may do so). Defaults do not replace status-transition validation.
- For status columns with a value set explicitly supplied by the ERD, use `VARCHAR` plus a named `CHECK`. Where this document offers a vocabulary for an unspecified field, it is marked as a proposal pending approval; remaining vocabularies must be decided before DDL. Do not migrate guessed values as approved requirements. No PostgreSQL enum types are proposed, so later vocabulary changes remain migration-safe.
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

**Checks:** profile version > 0; `confidence BETWEEN 0 AND 1`; `suggested_search_terms` is an array; status proposal `suggested`, `accepted`, `dismissed`, `superseded` (pending approval). **Indexes:** PK; `(candidate_id, based_on_profile_version, status)`; `(candidate_id, created_at DESC)`.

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

**Checks:** profile version > 0; match score in the approved scale; JSON list/object shapes per API contract; eligibility proposed `eligible`, `ineligible`, `uncertain` (pending approval). **Indexes:** PK; `(candidate_id, match_score DESC, evaluated_at DESC)`; `(candidate_id, job_id, evaluated_at DESC)`; `(analysis_id)`; hash index is not recommended without demonstrated query need.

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

1. **One current master resume:** the partial unique index on `candidate_document(candidate_id) WHERE is_current_master` enforces at most one. The check requiring `is_immutable` when current ensures the master cannot be marked mutable. Insertion/replacement is transactional: mark the prior master non-current only as part of accepting the replacement, while retaining its history.
2. **Fact history:** facts and review rows are append-only. A corrected fact is a new `candidate_fact` row whose `supersedes_fact_id` points to the previous fact. Only `confirmed` facts may be consumed for matching/application generation. Rejected facts remain persisted and must not silently be reintroduced.
3. **Job-source identity and deduplication:** `job` is the canonical opportunity; each source-specific representation is a `job_source_listing`. Use partial unique source/external-ID and unique source/canonical-URL constraints, while `canonical_key` identifies a cross-source canonical job. URL normalization and canonical-key construction must be stable and versioned outside the schema; false merges/splits need review and resolution behavior.
4. **Snapshot-bound approvals:** make `application_snapshot` immutable. Composite FK `(application_id,snapshot_id)` on `application_approval` prevents approval of another application’s snapshot. A material change creates a new snapshot and invalidates approvals for prior snapshots. Invalidation and reason are paired.
5. **Approval-bound submission:** composite FK `(application_id,approval_id)` on `submission_attempt` ensures the approval belongs to that application. Before starting, the service verifies that approval decision is approved, not invalidated, bound to the latest eligible snapshot, duplicate status is `clear`, and no uncertain prior submission blocks retry.
6. **Strict duplicate prevention:** unique `(candidate_id,job_id)` on `application` implements the ERD’s no-duplicate rule. `uncertain` duplicate checks block submission. No database override path is defined.
7. **Submission idempotency:** unique `idempotency_key` plus unique `(application_id,attempt_number)` prevents duplicate attempt identity. The service must persist an attempt before external I/O and return/reconcile the persisted result on retries. An uncertain attempt is reconciled, never blindly repeated.
8. **Follow-up approval:** composite FK from `(message_id,approved_content_hash)` to the message’s `(message_id,content_hash)` binds the approval to exact content. Sending requires a matching approved hash. Message-content changes must invalidate approval; whether to update the same message row or create a new message row is an open question.
9. **Atomic budget reservation:** lock the candidate’s `budget_setting` row (`SELECT ... FOR UPDATE`) in the same transaction that checks remaining headroom and inserts a reservation. Count unsettled reservations as committed spend. Settle once against actual usage; release only if work did not consume budget. A post-hoc sum of model usage alone can race and overspend.
10. **History and deletions:** all FKs default to RESTRICT, not cascade. Deletion/retention must be an explicit workflow; immutable audit and evidence cannot be erased as a side effect of deleting a parent. Actual erasure/anonymization policy needs legal and product approval.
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

- Default FK action is `RESTRICT`; there are no implicit cascades. This preserves source provenance, fact verification, approval decisions, submission attempts, status evidence, budget/usage history, consent, and audit records.
- Master-resume replacement adds a new document row and changes which row is current; it does not overwrite file bytes or delete the old record. Marking a row current requires it to be immutable. Tailored documents remain separate records linked to their source via `parent_document_id`.
- Store only storage locators and metadata in PostgreSQL. Encrypt controlled file storage and backups; restrict access to excerpts, application answers, approval snapshots, audit payloads, and workflow checkpoints. Never put credentials or raw account secrets in JSONB/log-like columns.
- Snapshot, consent, approval, evidence, audit, and event records should be append-only through service permissions. Updates to mutable state such as current preferences or settings must produce corresponding audit entries as required by the PRD.
- A privacy retention setting cannot by itself determine which evidence may legally be erased. Account/candidate deletion, storage-object deletion, anonymization, and legally required history retention need a separately approved retention workflow.

## 8. Status checks and migration-safe representation

Use bounded `VARCHAR` columns with named `CHECK` constraints rather than PostgreSQL enum types. Exact ERD-defined values must be enforced as specified. For other statuses the ERD omits the set; proposed sets in section 3 are design proposals only and need confirmation before the associated checks are migrated. The initial migrations must not silently lock guessed values into production. When a vocabulary is approved, add a check constraint with a staged validation plan (`NOT VALID` then `VALIDATE CONSTRAINT` where existing rows may exist).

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

- **Budget:** serialize cap check/reserve for each candidate and accounting period by locking the one `budget_setting` row. Include reserved-but-unsettled funds in available balance. Settle/release a reservation exactly once and reconcile against `model_usage_record`.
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
4. UUID FKs default to `RESTRICT`, and immutable/history tables are not cascade-deleted.
5. Hash string attributes are SHA-256 lowercase hex, 64 chars.
6. Candidate/job application uniqueness is global, exactly as the ERD’s explicit unique-pair instruction states; it can prevent later reapplication even after an old application becomes inactive.
7. Database rows hold references/metadata, not resume file bytes.
8. UUID `entity_id` in `audit_log` is intentionally polymorphic and therefore not a FK.
9. `DATABASE_URL` credentials and storage access credentials are supplied by runtime configuration/secret management; they are not schema defaults.
10. Proposed status vocabularies, JSON shapes, numeric ranges, and optionality choices in this document are not approved logical changes and must be resolved before DDL where indicated.

## 13. Open Questions / Design Concerns

1. **Unspecified nullability and total participation:** Mermaid attributes do not mark most columns nullable. This design makes core identity, relationship, status, and event values `NOT NULL`, and marks optional timestamps, URLs, evidence, and not-yet-known values nullable where lifecycle semantics imply that. A normal FK/unique pair cannot enforce the ERD’s `USER_ACCOUNT 1—1 CANDIDATE_PROFILE` participation in both directions (every account must have a profile), nor can a partial unique index ensure a profile always has a current master before upload; decide whether these are onboarding-state invariants or require deferred constraint triggers. Confirm nullability before migration.
2. **Status/value catalogs:** exact values are missing for account, document, parse, role suggestion, discovery, job, analysis, eligibility, preparation, answer clarification, batch, approval, follow-up, workflow, agent, budget, permission, source, and audit fields. Proposed sets are flagged above; confirm them before adding CHECK constraints.
3. **`application_status` on an unsubmitted application:** the ERD lists externally tracked statuses but an application row exists before submission. Confirm whether this column is nullable until evidence-backed submission, or whether a separate initial lifecycle value is approved. This design leaves it null until a supported state exists.
4. **Application uniqueness scope:** the ERD says no multiple active applications but prescribes unique `(candidate_id, job_id)`. This enforces no second row ever, including after withdrawal/rejection. Confirm whether this stricter rule is intended; this document follows the explicit unique-pair instruction.
5. **Source/job canonicalization:** specify canonical URL normalization, source external-ID case rules, canonical key algorithm/version, merge/split behavior, and how uncertain listings are represented without losing provenance.
6. **Review/result fact provenance:** `candidate_fact.parse_run_id` is mandatory, but user corrections create a new fact and may not originate in a parse run. The ERD has no alternate provenance field. Confirm whether a correction references the original parse run or whether the logical ERD should later be revised.
7. **Cross-row candidate consistency:** `fact_evidence`, `candidate_fact_review`, `application_answer`, role evidence, match evidence, and audit relationships do not all carry enough parent IDs to enforce “same candidate” using ordinary FKs. The service must validate these; decide whether approved composite keys/triggers are needed.
8. **Approval actor ownership:** `approved_by_user_id` is an FK to an account but there is no candidate/user composite key on the approval row. Confirm authorization checks that ensure the approver owns the candidate/application. Database FKs alone cannot express it without adding an ERD attribute or trigger.
9. **Approvals and changes:** confirm decision vocabularies, whether rejected decisions can be revised, how a bulk batch reaches completion, and whether a new approval row or a new snapshot is used after invalidation.
10. **Follow-up content lifecycle:** the hash FK assumes message content is immutable after creation and edited text becomes a new message. Confirm whether this matches product behavior. Define exact sending statuses and retry/uncertain rules.
11. **Duplicate-check history:** confirm which duplicate-check methods/evidence are supported and whether an application can have multiple historical checks after a clear or uncertain result. This design retains each check and keeps current status on `application`.
12. **Work authorization:** the ERD has `verification_source` but no evidence table, verifier identity, or explicit declared-versus-verified boolean. Confirm verification status vocabulary and what evidence can be retained.
13. **Budget/cost semantics:** select currency policy, monetary precision, budget reset periods/timezone, whether cap is per candidate/provider or total, treatment of taxes/fees/refunds, and reservation expiry/recovery. `NUMERIC` precision and proposed reset values need confirmation.
14. **Match-score scale:** PRD calls match score a relevance indicator but does not define 0–1 versus 0–100. This design proposes 0–100; confirm before its range check.
15. **Retention and deletion:** reconcile `retention_days`, account erasure, sensitive resume/evidence removal, consent revocation, and mandatory audit/application-history retention. Define anonymization and object-storage deletion rules before production.
16. **JSONB schemas:** define versioned shapes for `fact_value`, preference/permissions, requirements/eligibility, match breakdowns, answers, snapshots, workflow data, and audit details; JSONB must not become an unbounded substitute for relational structure.
17. **Vector design:** no embedding table/column, model/provider, dimension, distance metric, vector type, index, or re-embedding policy is specified. Keep all pgvector column/index choices pending; do not guess a dimension.
18. **PostgreSQL/pgvector deployment:** confirm supported PostgreSQL major and extension version, production migration privileges, backup/restore expectations, and whether extension installation is managed by infrastructure or Alembic.
19. **Authentication fields:** `password_hash` storage format/algorithm/cost and email verification/reset lifecycle are outside the ERD’s physical detail; choose a vetted password-hash format and never store credentials in logs or JSON payloads.
20. **Deletion policy and FK actions:** `RESTRICT` is the conservative default. Confirm where controlled cascades or anonymization are legally required; do not add cascade deletion without an explicit retention decision.

## 14. ERD completeness cross-check

- **Entity count:** 45 ERD entities are represented above, once each.
- **Attribute count:** every listed ERD attribute appears in its corresponding table section; the only added database constructs are PK/FK/unique/check/index/default definitions and composite integrity keys over existing columns.
- **Relationship count:** every ERD edge is enumerated in section 5. Optional `workflow_run_id`, `role_id`, `query_id`, `parent_document_id`, `supersedes_fact_id`, `resulting_fact_id`, `source_fact_id`, `batch_id`, `agent_run_id`, and `candidate_id` on audit are retained as optional relationships.
- **No extra logical objects:** no entity, attribute, relationship, agent feature, or application lifecycle state outside the ERD/PRD is represented as a table or column. A future vector column remains explicitly pending; no pgvector dimension is chosen.
- **No DDL implementation:** this file is design documentation only. No SQLAlchemy model or migration revision has been created.
