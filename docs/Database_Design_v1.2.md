# Autonomous Job Hunter AI — Physical Database Design v1.2

**Status:** Audited design; not migration-ready until blocking decisions in section 15 are resolved. No database DDL, SQLAlchemy models, or migration revisions are created by this document.
**Logical source of truth:** `Autonomous_Job_Hunter_ER_Diagram_v1.0.md`
**Product baseline:** Approved PRD v1.2.0

## 1. Scope and traceability

This version audits the complete v1.1 design against the approved ERD and PRD. The table inventory is preserved, but v1.1's inconsistent `Checks`, closed-value lists, defaults, and assumptions are superseded by the classification matrix and approval register in sections 13–20. No requirement is inferred from v1.1 alone. This document preserves the ERD's 45 entities, 358 attributes, and 72 relationships; see the independent reconciliation in section 20.

The design supports the PRD’s candidate-controlled workflow: only confirmed facts are usable; the master resume remains immutable; source listings retain provenance; each external submission and follow-up requires human approval; approval binds to a content snapshot; duplicate or uncertain submissions are blocked; audit and status evidence are retained; and budget is reserved before paid model work. No schema for the excluded Interview Preparation Agent or Offer Negotiation Agent is introduced.

## 2. PostgreSQL conventions

- Tables and columns use the ERD’s `snake_case` names. Each ERD entity maps to one table, including the two composite-key evidence/link entities.
- ERD `uuid` primary keys map to PostgreSQL `UUID`. `DEFAULT gen_random_uuid()` is a physical recommendation (classification C in section 13), not an ERD requirement. The composite primary keys on `role_suggestion_evidence` and `job_match_fact` have no generated ID. PostgreSQL 16 provides `gen_random_uuid()` without an application table or extension migration.
- ERD `timestamp` maps to `TIMESTAMPTZ`; write UTC instants and render in the user’s timezone. ERD `date` maps to `DATE`; `int` to `INTEGER`; `boolean` to `BOOLEAN`; `decimal` to a precision stated below; and `json` to `JSONB`.
- String lengths below are proposed storage limits, not extra logical attributes. Descriptions, excerpts, error text, prompts, storage keys, URLs, and JSON payloads use `TEXT` or `JSONB` where a short fixed bound would be brittle. Status and code fields use bounded `VARCHAR`.
- Hashes described as strings map to a character type. SHA-256, 64 lowercase hexadecimal characters, and a corresponding pattern check are recommendations only (classification C); the algorithm is not selected by the ERD/PRD.
- UUID primary keys and unique constraints create B-tree indexes automatically. Each table’s index list below names additional indexes and relevant unique indexes. PostgreSQL does not automatically index foreign-key columns.
- Every FK is recommended to use explicit `ON DELETE RESTRICT`; PostgreSQL's default is `NO ACTION`. This is a conservative physical choice, not an approved retention rule. There are no cascades in this design. Erasure/anonymization needs an approved retention workflow.
- `now()` timestamp defaults and update mechanisms are physical recommendations; see section 13. Timestamp columns represent instants (`TIMESTAMPTZ`); persist/compare instants consistently and render in the user’s timezone.
- Use `VARCHAR` for status/code columns. Apply a closed CHECK only where the source set is explicitly exhaustive. Required values described as “at least” or “includes” are not closed lists. All other v1.1 proposals are withdrawn and identified as `NOT APPROVED — DO NOT MIGRATE` in sections 13–14.
- JSONB is only for the ERD’s flexible values, snapshots, evidence details, and payloads. It does not replace foreign keys or the relational evidence/link tables.
- SQLAlchemy 2.x mapping should use typed declarative mappings and PostgreSQL dialect types where needed; Alembic metadata must reference the centralized Base. Partial indexes use the PostgreSQL dialect predicate. This is implementation guidance, not a change to the logical schema.

## 3. Entity-by-entity physical design

Notation: `NN` means recommended `NOT NULL`; `NULL` means recommended nullable; `PK` primary key; `FK → table.column` foreign key; `UQ` unique. Nullability, defaults, and physical type sizes are recommendations unless explicitly designated A or B in section 13. For every FK, the referenced target is listed. Unique/index clauses are proposals until classified in section 14. Table-specific check text inherited from v1.1 is not itself migration authorization: only checks enumerated as active in section 13 may be implemented. Ordinary indexes are B-tree unless stated otherwise.

### 3.1 Account, profile, and candidate evidence

#### `user_account`

| Column           | PostgreSQL type | Null / key / default                                                |
| ---------------- | --------------- | ------------------------------------------------------------------- |
| `user_id`        | UUID            | NN, PK, `gen_random_uuid()`                                         |
| `email`          | VARCHAR(320)    | NN, logical unique key; normalize to lowercase before write         |
| `password_hash`  | VARCHAR(255)    | NN; store a password-hashing algorithm output only, never plaintext |
| `account_status` | VARCHAR(32)     | NN; D: vocabulary unresolved; no closed-value CHECK                 |
| `created_at`     | TIMESTAMPTZ     | NN, `now()`                                                         |
| `updated_at`     | TIMESTAMPTZ     | NN, `now()`                                                         |

**Unique:** ERD requires unique email; case-insensitive `lower(email)` uniqueness is C (pending technical choice), not an approved equivalence rule. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; the selected unique-email implementation. The profile FK and UNIQUE enforce at most one profile per account; they cannot enforce the account's reverse participation.

#### `candidate_profile`

| Column            | PostgreSQL type | Null / key / default                                                                       |
| ----------------- | --------------- | ------------------------------------------------------------------------------------------ |
| `candidate_id`    | UUID            | NN, PK, `gen_random_uuid()`                                                                |
| `user_id`         | UUID            | NN, FK → `user_account.user_id`, UQ                                                        |
| `country_code`    | CHAR(2)         | NULL; C ISO 3166-1 alpha-2 format recommendation — **NOT APPROVED — DO NOT MIGRATE** check |
| `linkedin_url`    | TEXT            | NULL                                                                                       |
| `github_url`      | TEXT            | NULL                                                                                       |
| `profile_version` | INTEGER         | NN, default `1`                                                                            |
| `created_at`      | TIMESTAMPTZ     | NN, `now()`                                                                                |
| `updated_at`      | TIMESTAMPTZ     | NN, `now()`                                                                                |

**Unique:** `user_id` (ERD 1:1 cardinality). **Checks:** see section 13. Country-code format is C; no import of LinkedIn/GitHub profile contents is authorized. URLs are extracted only when present in the resume.

#### `candidate_document`

| Column               | PostgreSQL type | Null / key / default                                               |
| -------------------- | --------------- | ------------------------------------------------------------------ |
| `document_id`        | UUID            | NN, PK, `gen_random_uuid()`                                        |
| `candidate_id`       | UUID            | NN, FK → `candidate_profile.candidate_id`                          |
| `parent_document_id` | UUID            | NULL, self-FK → `candidate_document.document_id`                   |
| `document_type`      | VARCHAR(32)     | NN; A: ERD says these values are a minimum, not an exhaustive list |
| `storage_key`        | TEXT            | NN, UQ; opaque controlled-storage locator                          |
| `file_hash`          | TEXT            | NN; C: SHA-256/64 lowercase hex is an unapproved recommendation    |
| `mime_type`          | VARCHAR(127)    | NULL                                                               |
| `document_status`    | VARCHAR(32)     | NN; D: vocabulary unresolved; no closed-value CHECK                |
| `is_current_master`  | BOOLEAN         | NN, default `false`                                                |
| `is_immutable`       | BOOLEAN         | NN, default `false`; set explicitly for master resume              |
| `created_at`         | TIMESTAMPTZ     | NN, `now()`                                                        |

**Unique:** `storage_key`; `(candidate_id, document_id)` alternate key; partial UNIQUE `(candidate_id) WHERE is_current_master` (A: enforces at most one, not at least one). **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; unique storage key; `(candidate_id, created_at DESC)`; `(candidate_id, parent_document_id)`; partial current-master unique index. **FK:** `candidate_id → candidate_profile.candidate_id`; composite `(candidate_id, parent_document_id) → candidate_document(candidate_id, document_id)` when parent is non-null. Bytes remain in controlled storage, not PostgreSQL.

#### `resume_parse_run`

| Column           | PostgreSQL type | Null / key / default                                |
| ---------------- | --------------- | --------------------------------------------------- |
| `parse_run_id`   | UUID            | NN, PK, `gen_random_uuid()`                         |
| `document_id`    | UUID            | NN, FK → `candidate_document.document_id`           |
| `parser_version` | VARCHAR(128)    | NN                                                  |
| `status`         | VARCHAR(32)     | NN; D: vocabulary unresolved; no closed-value CHECK |
| `started_at`     | TIMESTAMPTZ     | NN, `now()`                                         |
| `completed_at`   | TIMESTAMPTZ     | NULL                                                |
| `error_code`     | VARCHAR(128)    | NULL                                                |
| `error_message`  | TEXT            | NULL; redact sensitive content                      |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(document_id, started_at DESC)`; `(status, started_at)` for operations.

#### `candidate_fact`

| Column                | PostgreSQL type | Null / key / default                                            |
| --------------------- | --------------- | --------------------------------------------------------------- |
| `fact_id`             | UUID            | NN, PK, `gen_random_uuid()`                                     |
| `candidate_id`        | UUID            | NN, FK → `candidate_profile.candidate_id`                       |
| `parse_run_id`        | UUID            | NN, FK → `resume_parse_run.parse_run_id`                        |
| `supersedes_fact_id`  | UUID            | NULL, self-FK → `candidate_fact.fact_id`                        |
| `fact_type`           | VARCHAR(64)     | NN                                                              |
| `fact_value`          | JSONB           | NN                                                              |
| `verification_status` | VARCHAR(16)     | NN; A: exhaustive ERD values `pending`, `confirmed`, `rejected` |
| `created_at`          | TIMESTAMPTZ     | NN, `now()`                                                     |

**Unique:** `(candidate_id, fact_id)` alternate key for same-candidate supersession. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(candidate_id, verification_status, created_at DESC)`; `(parse_run_id)`; `(candidate_id, supersedes_fact_id)`. **FK:** composite `(candidate_id, supersedes_fact_id) → candidate_fact(candidate_id, fact_id)` prevents cross-candidate supersession. Facts are append-only; corrections create a new row and link the old one.

#### `fact_evidence`

| Column          | PostgreSQL type | Null / key / default                           |
| --------------- | --------------- | ---------------------------------------------- |
| `evidence_id`   | UUID            | NN, PK, `gen_random_uuid()`                    |
| `fact_id`       | UUID            | NN, FK → `candidate_fact.fact_id`              |
| `document_id`   | UUID            | NN, FK → `candidate_document.document_id`      |
| `evidence_type` | VARCHAR(32)     | NN                                             |
| `page_number`   | INTEGER         | NULL; one-based when present                   |
| `excerpt`       | TEXT            | NULL; sensitive resume text, access-controlled |
| `created_at`    | TIMESTAMPTZ     | NN, `now()`                                    |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(fact_id, created_at)`; `(document_id, fact_id)`. **FKs:** `fact_id → candidate_fact.fact_id`; `document_id → candidate_document.document_id`. Application validation must ensure the cited document belongs to the fact’s candidate/parse provenance; the ERD has no candidate key on this row to express that composite rule.

#### `candidate_fact_review`

| Column                | PostgreSQL type | Null / key / default                                            |
| --------------------- | --------------- | --------------------------------------------------------------- |
| `review_id`           | UUID            | NN, PK, `gen_random_uuid()`                                     |
| `fact_id`             | UUID            | NN, FK → `candidate_fact.fact_id`                               |
| `reviewed_by_user_id` | UUID            | NN, FK → `user_account.user_id`                                 |
| `resulting_fact_id`   | UUID            | NULL, FK → `candidate_fact.fact_id`; used for correction result |
| `action`              | VARCHAR(16)     | NN; A: exhaustive ERD values `confirm`, `correct`, `reject`     |
| `previous_value`      | JSONB           | NULL                                                            |
| `new_value`           | JSONB           | NULL                                                            |
| `review_note`         | TEXT            | NULL                                                            |
| `reviewed_at`         | TIMESTAMPTZ     | NN, `now()`                                                     |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(fact_id, reviewed_at DESC)`; `(reviewed_by_user_id, reviewed_at DESC)`; `(resulting_fact_id)`.

#### `candidate_preference`

| Column             | PostgreSQL type | Null / key / default                      |
| ------------------ | --------------- | ----------------------------------------- |
| `preference_id`    | UUID            | NN, PK, `gen_random_uuid()`               |
| `candidate_id`     | UUID            | NN, FK → `candidate_profile.candidate_id` |
| `preference_type`  | VARCHAR(64)     | NN                                        |
| `preference_value` | JSONB           | NN                                        |
| `is_active`        | BOOLEAN         | NN, default `true`                        |
| `created_at`       | TIMESTAMPTZ     | NN, `now()`                               |
| `updated_at`       | TIMESTAMPTZ     | NN, `now()`                               |

**Unique:** none in baseline; a partial unique `(candidate_id, preference_type) WHERE is_active` is only appropriate if the product confirms one active value per type. **Indexes:** PK; `(candidate_id, is_active, preference_type)`.

#### `candidate_work_authorization`

| Column                | PostgreSQL type | Null / key / default                                                                                            |
| --------------------- | --------------- | --------------------------------------------------------------------------------------------------------------- |
| `authorization_id`    | UUID            | NN, PK, `gen_random_uuid()`                                                                                     |
| `candidate_id`        | UUID            | NN, FK → `candidate_profile.candidate_id`                                                                       |
| `country_code`        | CHAR(2)         | NN; C ISO 3166-1 alpha-2 format recommendation — **NOT APPROVED — DO NOT MIGRATE** check                        |
| `authorization_type`  | VARCHAR(64)     | NN                                                                                                              |
| `verification_status` | VARCHAR(32)     | NN; D: retain declared/verified distinction; exact stored catalog unresolved; **NOT APPROVED — DO NOT MIGRATE** |
| `verification_source` | VARCHAR(255)    | NULL                                                                                                            |
| `valid_from`          | DATE            | NULL                                                                                                            |
| `valid_until`         | DATE            | NULL                                                                                                            |
| `notes`               | TEXT            | NULL; potentially sensitive                                                                                     |
| `created_at`          | TIMESTAMPTZ     | NN, `now()`                                                                                                     |
| `updated_at`          | TIMESTAMPTZ     | NN, `now()`                                                                                                     |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(candidate_id, country_code)`; `(country_code, verification_status)`. Declared and verified authorization must remain distinguishable; a remote preference is never proof of work authorization.

#### `candidate_location_preference`

| Column                   | PostgreSQL type | Null / key / default                                                                                         |
| ------------------------ | --------------- | ------------------------------------------------------------------------------------------------------------ |
| `location_preference_id` | UUID            | NN, PK, `gen_random_uuid()`                                                                                  |
| `candidate_id`           | UUID            | NN, FK → `candidate_profile.candidate_id`                                                                    |
| `scope`                  | VARCHAR(32)     | NN; A: ERD minimum values `specific_country`, `worldwide_remote` (non-exhaustive)                            |
| `country_code`           | CHAR(2)         | A: NULL for `worldwide_remote`; required for `specific_country`                                              |
| `work_mode`              | VARCHAR(16)     | NN; A: ERD values include `onsite`, `hybrid`, `remote`                                                       |
| `relocation_allowed`     | BOOLEAN         | NN, no default; explicit candidate choice                                                                    |
| `priority`               | INTEGER         | NN, default `0` (C ordering recommendation); nonnegative CHECK withdrawn — **NOT APPROVED — DO NOT MIGRATE** |
| `created_at`             | TIMESTAMPTZ     | NN, `now()`                                                                                                  |
| `updated_at`             | TIMESTAMPTZ     | NN, `now()`                                                                                                  |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(candidate_id, priority DESC)`; `(scope, country_code, work_mode)`.

#### `role_suggestion`

| Column                     | PostgreSQL type | Null / key / default                                                                      |
| -------------------------- | --------------- | ----------------------------------------------------------------------------------------- |
| `role_id`                  | UUID            | NN, PK, `gen_random_uuid()`                                                               |
| `candidate_id`             | UUID            | NN, FK → `candidate_profile.candidate_id`                                                 |
| `based_on_profile_version` | INTEGER         | NN                                                                                        |
| `role_title`               | VARCHAR(255)    | NN                                                                                        |
| `suggested_search_terms`   | JSONB           | NN; E JSON array shape recommendation withdrawn — **NOT APPROVED — DO NOT MIGRATE** check |
| `reasoning`                | TEXT            | NN                                                                                        |
| `confidence`               | NUMERIC(5,4)    | NN; C precision recommendation; E range 0–1 withdrawn — **NOT APPROVED — DO NOT MIGRATE** |
| `status`                   | VARCHAR(32)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE**                              |
| `created_at`               | TIMESTAMPTZ     | NN, `now()`                                                                               |
| `updated_at`               | TIMESTAMPTZ     | NN, `now()`                                                                               |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(candidate_id, based_on_profile_version, status)`; `(candidate_id, created_at DESC)`.

#### `role_suggestion_evidence`

| Column            | PostgreSQL type | Null / key / default                        |
| ----------------- | --------------- | ------------------------------------------- |
| `role_id`         | UUID            | NN, PK part, FK → `role_suggestion.role_id` |
| `fact_id`         | UUID            | NN, PK part, FK → `candidate_fact.fact_id`  |
| `evidence_reason` | TEXT            | NN                                          |

**Primary key:** `(role_id, fact_id)`. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** composite PK; `(fact_id, role_id)` reverse lookup.

### 3.2 Sources, job discovery, and matching

#### `job_source`

| Column          | PostgreSQL type | Null / key / default                                         |
| --------------- | --------------- | ------------------------------------------------------------ |
| `source_id`     | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `source_key`    | VARCHAR(128)    | NN, UQ                                                       |
| `source_name`   | VARCHAR(255)    | NN                                                           |
| `source_type`   | VARCHAR(32)     | NN; D: value catalog unresolved                              |
| `access_method` | VARCHAR(32)     | NN; D: value catalog unresolved                              |
| `terms_url`     | TEXT            | NULL                                                         |
| `is_enabled`    | BOOLEAN         | NN, default `true` (C; not an ERD-approved business default) |
| `created_at`    | TIMESTAMPTZ     | NN, `now()`                                                  |
| `updated_at`    | TIMESTAMPTZ     | NN, `now()`                                                  |

**Unique:** `source_key`. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; unique source key; `(is_enabled, source_type)`.

#### `candidate_source_setting`

| Column         | PostgreSQL type | Null / key / default                        |
| -------------- | --------------- | ------------------------------------------- |
| `setting_id`   | UUID            | NN, PK, `gen_random_uuid()`                 |
| `candidate_id` | UUID            | NN, FK → `candidate_profile.candidate_id`   |
| `source_id`    | UUID            | NN, FK → `job_source.source_id`             |
| `is_enabled`   | BOOLEAN         | NN, default `false` (opt-in recommendation) |
| `permissions`  | JSONB           | NN, default `{}`                            |
| `updated_at`   | TIMESTAMPTZ     | NN, `now()`                                 |

**Unique:** `(candidate_id, source_id)` (one current setting per source/candidate). **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; unique candidate/source; `(source_id, is_enabled)`.

#### `discovery_query`

| Column            | PostgreSQL type | Null / key / default                                         |
| ----------------- | --------------- | ------------------------------------------------------------ |
| `query_id`        | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `workflow_run_id` | UUID            | NULL, FK → `workflow_run.workflow_run_id`                    |
| `candidate_id`    | UUID            | NN, FK → `candidate_profile.candidate_id`                    |
| `source_id`       | UUID            | NN, FK → `job_source.source_id`                              |
| `role_id`         | UUID            | NULL, FK → `role_suggestion.role_id`                         |
| `search_query`    | TEXT            | NN                                                           |
| `status`          | VARCHAR(32)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `result_count`    | INTEGER         | NN, default `0`                                              |
| `executed_at`     | TIMESTAMPTZ     | NULL until execution                                         |
| `error_code`      | VARCHAR(128)    | NULL                                                         |
| `error_message`   | TEXT            | NULL; redact sensitive content                               |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(candidate_id, executed_at DESC)`; `(source_id, status, executed_at DESC)`; `(workflow_run_id)`; `(role_id)`.

#### `job`

| Column            | PostgreSQL type | Null / key / default                                                                       |
| ----------------- | --------------- | ------------------------------------------------------------------------------------------ |
| `job_id`          | UUID            | NN, PK, `gen_random_uuid()`                                                                |
| `canonical_key`   | VARCHAR(255)    | NN, UQ                                                                                     |
| `company_name`    | VARCHAR(255)    | NN                                                                                         |
| `job_title`       | VARCHAR(255)    | NN                                                                                         |
| `description`     | TEXT            | NN                                                                                         |
| `location_text`   | TEXT            | NULL                                                                                       |
| `country_code`    | CHAR(2)         | NULL                                                                                       |
| `work_mode`       | VARCHAR(16)     | NULL; C: candidate_location_preference values are not expressly defined as the JOB catalog |
| `employment_type` | VARCHAR(32)     | NULL; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE**                             |
| `seniority`       | VARCHAR(32)     | NULL; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE**                             |
| `listing_status`  | VARCHAR(32)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE**                               |
| `posted_at`       | TIMESTAMPTZ     | NULL                                                                                       |
| `deadline_at`     | TIMESTAMPTZ     | NULL                                                                                       |
| `created_at`      | TIMESTAMPTZ     | NN, `now()`                                                                                |
| `updated_at`      | TIMESTAMPTZ     | NN, `now()`                                                                                |

**Unique:** `canonical_key`. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; unique canonical key; `(listing_status, deadline_at)`; `(country_code, work_mode, listing_status)`; `(company_name, job_title)` for candidate dedup/review searches. Canonicalization algorithm/version is not represented by an ERD attribute and remains an open decision.

#### `job_source_listing`

| Column               | PostgreSQL type | Null / key / default                                                                                               |
| -------------------- | --------------- | ------------------------------------------------------------------------------------------------------------------ |
| `listing_id`         | UUID            | NN, PK, `gen_random_uuid()`                                                                                        |
| `job_id`             | UUID            | NN, FK → `job.job_id`                                                                                              |
| `source_id`          | UUID            | NN, FK → `job_source.source_id`                                                                                    |
| `query_id`           | UUID            | NULL, FK → `discovery_query.query_id`                                                                              |
| `external_job_id`    | VARCHAR(255)    | NULL                                                                                                               |
| `source_url`         | TEXT            | NN                                                                                                                 |
| `source_description` | TEXT            | NULL                                                                                                               |
| `source_status`      | VARCHAR(32)     | NN; A: must distinguish `reliable`, `invalid`, `expired`, `fake`, `uncertain`; ERD does not say this is exhaustive |
| `listing_hash`       | TEXT            | NULL; lowercase SHA-256 assumption                                                                                 |
| `first_seen_at`      | TIMESTAMPTZ     | NN, `now()`                                                                                                        |
| `last_seen_at`       | TIMESTAMPTZ     | NN, `now()`                                                                                                        |

**Unique:** partial `(source_id, external_job_id) WHERE external_job_id IS NOT NULL` (A rule, partial implementation recommendation); a source/URL UNIQUE is C/D, pending URL normalization and “where appropriate” interpretation — **NOT APPROVED — DO NOT MIGRATE**. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; source/external-ID unique index only after DDL review; `(job_id, source_id)`; `(source_id, source_status, last_seen_at DESC)`; `(query_id)`.

#### `job_listing_snapshot`

| Column                | PostgreSQL type | Null / key / default                     |
| --------------------- | --------------- | ---------------------------------------- |
| `listing_snapshot_id` | UUID            | NN, PK, `gen_random_uuid()`              |
| `listing_id`          | UUID            | NN, FK → `job_source_listing.listing_id` |
| `content_hash`        | TEXT            | NN; lowercase SHA-256 assumption         |
| `source_description`  | TEXT            | NULL                                     |
| `observed_metadata`   | JSONB           | NN, default `{}`                         |
| `observed_at`         | TIMESTAMPTZ     | NN, `now()`                              |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(listing_id, observed_at DESC)`; `(content_hash)`.

#### `job_analysis`

| Column             | PostgreSQL type | Null / key / default                                         |
| ------------------ | --------------- | ------------------------------------------------------------ |
| `analysis_id`      | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `job_id`           | UUID            | NN, FK → `job.job_id`                                        |
| `analysis_version` | INTEGER         | NN                                                           |
| `requirements`     | JSONB           | NN                                                           |
| `eligibility`      | JSONB           | NN                                                           |
| `analysis_status`  | VARCHAR(32)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `model_provider`   | VARCHAR(128)    | NULL until known                                             |
| `model_name`       | VARCHAR(128)    | NULL until known                                             |
| `analyzed_at`      | TIMESTAMPTZ     | NN, `now()`                                                  |

**Unique:** `(job_id, analysis_version)`. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; unique job/version; `(job_id, analyzed_at DESC)`; `(analysis_status, analyzed_at)`.

#### `job_match`

| Column                         | PostgreSQL type | Null / key / default                                                                        |
| ------------------------------ | --------------- | ------------------------------------------------------------------------------------------- |
| `match_id`                     | UUID            | NN, PK, `gen_random_uuid()`                                                                 |
| `candidate_id`                 | UUID            | NN, FK → `candidate_profile.candidate_id`                                                   |
| `job_id`                       | UUID            | NN, FK → `job.job_id`                                                                       |
| `analysis_id`                  | UUID            | NN, FK → `job_analysis.analysis_id`                                                         |
| `profile_version`              | INTEGER         | NN; C storage recommendation; no positive-range CHECK approved                              |
| `candidate_fact_snapshot_hash` | TEXT            | NN; lowercase SHA-256 assumption                                                            |
| `match_score`                  | NUMERIC(5,2)    | NN; C precision recommendation; D scale unresolved; **NOT APPROVED — DO NOT MIGRATE** range |
| `eligibility_status`           | VARCHAR(32)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE**                                |
| `score_breakdown`              | JSONB           | NN                                                                                          |
| `matched_skills`               | JSONB           | NN                                                                                          |
| `missing_skills`               | JSONB           | NN                                                                                          |
| `match_reasons`                | JSONB           | NN                                                                                          |
| `evaluated_at`                 | TIMESTAMPTZ     | NN, `now()`                                                                                 |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(candidate_id, match_score DESC, evaluated_at DESC)`; `(candidate_id, job_id, evaluated_at DESC)`; `(analysis_id)`; hash index is not recommended without demonstrated query need.

#### `job_match_fact`

| Column            | PostgreSQL type | Null / key / default                                         |
| ----------------- | --------------- | ------------------------------------------------------------ |
| `match_id`        | UUID            | NN, PK part, FK → `job_match.match_id`                       |
| `fact_id`         | UUID            | NN, PK part, FK → `candidate_fact.fact_id`                   |
| `relation_type`   | VARCHAR(32)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `evidence_detail` | JSONB           | NN, default `{}`                                             |

**Primary key:** `(match_id, fact_id)`. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** composite PK; `(fact_id, match_id)` reverse lookup.

### 3.3 Application preparation, approval, and history

#### `application`

| Column                   | PostgreSQL type | Null / key / default                                                                                                                              |
| ------------------------ | --------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| `application_id`         | UUID            | NN, PK, `gen_random_uuid()`                                                                                                                       |
| `candidate_id`           | UUID            | NN, FK → `candidate_profile.candidate_id`                                                                                                         |
| `job_id`                 | UUID            | NN, FK → `job.job_id`                                                                                                                             |
| `preparation_status`     | VARCHAR(32)     | NN; ERD requires draft/preparing, ready for approval, approved, submitting, submission uncertain, manual handoff, completed; exact tokens pending |
| `application_status`     | VARCHAR(32)     | NULL until supported evidence establishes a lifecycle state; known set below                                                                      |
| `duplicate_check_status` | VARCHAR(32)     | NN; A: must distinguish `pending`, `clear`, `confirmed_duplicate`, `uncertain`; ERD says “at least”                                               |
| `application_method`     | VARCHAR(32)     | NULL until selected; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE**                                                                     |
| `prepared_at`            | TIMESTAMPTZ     | NULL until prepared                                                                                                                               |
| `submitted_at`           | TIMESTAMPTZ     | NULL until submission is evidenced                                                                                                                |
| `updated_at`             | TIMESTAMPTZ     | NN, `now()`                                                                                                                                       |

**Unique:** `(candidate_id, job_id)` (A: explicit ERD invariant; blocks any second row for the pair regardless of prior status). **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; unique candidate/job; `(candidate_id, updated_at DESC)`; `(application_status, updated_at DESC)`; `(preparation_status, duplicate_check_status)`; `(job_id, application_status)`.

#### `application_duplicate_check`

| Column               | PostgreSQL type | Null / key / default                                                                                      |
| -------------------- | --------------- | --------------------------------------------------------------------------------------------------------- |
| `duplicate_check_id` | UUID            | NN, PK, `gen_random_uuid()`                                                                               |
| `application_id`     | UUID            | NN, FK → `application.application_id`                                                                     |
| `check_status`       | VARCHAR(32)     | NN; A: must distinguish `pending`, `clear`, `confirmed_duplicate`, `uncertain`; no exhaustive list stated |
| `check_method`       | VARCHAR(32)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE**                                              |
| `evidence_details`   | JSONB           | NN, default `{}`                                                                                          |
| `checked_at`         | TIMESTAMPTZ     | NN, `now()`                                                                                               |
| `resolved_at`        | TIMESTAMPTZ     | NULL                                                                                                      |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(application_id, checked_at DESC)`; `(check_status, checked_at DESC)`.

#### `application_document`

| Column                    | PostgreSQL type | Null / key / default                                         |
| ------------------------- | --------------- | ------------------------------------------------------------ |
| `application_document_id` | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `application_id`          | UUID            | NN, FK → `application.application_id`                        |
| `document_id`             | UUID            | NN, FK → `candidate_document.document_id`                    |
| `purpose`                 | VARCHAR(32)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `attached_at`             | TIMESTAMPTZ     | NN, `now()`                                                  |

**Unique:** proposed `(application_id, document_id, purpose)` is C/D — **NOT APPROVED — DO NOT MIGRATE** until multi-purpose attachment behavior is decided. **Indexes:** PK; no tuple index until approved; `(application_id, attached_at)`; `(document_id)`.

#### `application_answer`

| Column                 | PostgreSQL type | Null / key / default                                         |
| ---------------------- | --------------- | ------------------------------------------------------------ |
| `answer_id`            | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `application_id`       | UUID            | NN, FK → `application.application_id`                        |
| `source_fact_id`       | UUID            | NULL, FK → `candidate_fact.fact_id`                          |
| `question_key`         | VARCHAR(255)    | NN                                                           |
| `answer_value`         | JSONB           | NULL until answered/clarified                                |
| `is_required`          | BOOLEAN         | NN                                                           |
| `clarification_status` | VARCHAR(32)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `updated_at`           | TIMESTAMPTZ     | NN, `now()`                                                  |

**Unique:** proposed `(application_id, question_key)` is C/D — **NOT APPROVED — DO NOT MIGRATE** until stable key and repeated-question behavior are defined. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(application_id, clarification_status)`; `(source_fact_id)`.

#### `application_snapshot`

| Column             | PostgreSQL type | Null / key / default                    |
| ------------------ | --------------- | --------------------------------------- |
| `snapshot_id`      | UUID            | NN, PK, `gen_random_uuid()`             |
| `application_id`   | UUID            | NN, FK → `application.application_id`   |
| `snapshot_version` | INTEGER         | NN                                      |
| `snapshot_hash`    | TEXT            | NN; lowercase SHA-256 assumption        |
| `snapshot_data`    | JSONB           | NN; immutable exact application preview |
| `created_at`       | TIMESTAMPTZ     | NN, `now()`                             |

**Unique:** `(application_id, snapshot_version)` and alternate `(application_id, snapshot_id)` for composite approval FK. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; unique app/version; `(application_id, created_at DESC)`; unique app/snapshot.

#### `approval_batch`

| Column         | PostgreSQL type | Null / key / default                                         |
| -------------- | --------------- | ------------------------------------------------------------ |
| `batch_id`     | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `candidate_id` | UUID            | NN, FK → `candidate_profile.candidate_id`                    |
| `batch_status` | VARCHAR(32)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `created_at`   | TIMESTAMPTZ     | NN, `now()`                                                  |
| `completed_at` | TIMESTAMPTZ     | NULL                                                         |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(candidate_id, created_at DESC)`; `(batch_status, created_at)`.

#### `application_approval`

| Column                | PostgreSQL type | Null / key / default                                         |
| --------------------- | --------------- | ------------------------------------------------------------ |
| `approval_id`         | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `application_id`      | UUID            | NN, FK → `application.application_id`                        |
| `snapshot_id`         | UUID            | NN, composite FK to snapshot for same application            |
| `batch_id`            | UUID            | NULL, FK → `approval_batch.batch_id`                         |
| `approved_by_user_id` | UUID            | NN, FK → `user_account.user_id`                              |
| `decision`            | VARCHAR(16)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `decided_at`          | TIMESTAMPTZ     | NN, `now()`                                                  |
| `invalidated_at`      | TIMESTAMPTZ     | NULL                                                         |
| `invalidation_reason` | TEXT            | NULL                                                         |

**Unique:** `(application_id, approval_id)` alternate key for composite submission FK. **Composite FK:** `(application_id, snapshot_id) → application_snapshot(application_id, snapshot_id)` guarantees the approval’s snapshot belongs to its application. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(application_id, decided_at DESC)`; `(snapshot_id)`; `(batch_id)`; `(approved_by_user_id, decided_at DESC)`; partial valid-approval index is C and not migration-ready until query/state semantics are approved.

#### `submission_attempt`

| Column            | PostgreSQL type | Null / key / default                                                                                     |
| ----------------- | --------------- | -------------------------------------------------------------------------------------------------------- |
| `attempt_id`      | UUID            | NN, PK, `gen_random_uuid()`                                                                              |
| `application_id`  | UUID            | NN, FK → `application.application_id`                                                                    |
| `approval_id`     | UUID            | NN, composite FK to approval for same application                                                        |
| `idempotency_key` | VARCHAR(255)    | NN, UQ                                                                                                   |
| `attempt_number`  | INTEGER         | NN                                                                                                       |
| `attempt_status`  | VARCHAR(24)     | NN; A: required ERD values `success`, `failed`, `uncertain`, `manual_handoff`; no exhaustive list stated |
| `outcome_details` | JSONB           | NULL; redact credentials and application payloads                                                        |
| `started_at`      | TIMESTAMPTZ     | NN, `now()`                                                                                              |
| `completed_at`    | TIMESTAMPTZ     | NULL                                                                                                     |

**Unique:** global idempotency key; `(application_id, attempt_number)`; alternate `(application_id, attempt_id)` not needed. **Composite FK:** `(application_id, approval_id) → application_approval(application_id, approval_id)`. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; unique idempotency key; unique app/attempt number; `(application_id, started_at DESC)`; `(attempt_status, started_at)`.

#### `application_status_event`

| Column           | PostgreSQL type | Null / key / default                                         |
| ---------------- | --------------- | ------------------------------------------------------------ |
| `event_id`       | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `application_id` | UUID            | NN, FK → `application.application_id`                        |
| `old_status`     | VARCHAR(32)     | NULL for initial state                                       |
| `new_status`     | VARCHAR(32)     | NN; approved lifecycle values                                |
| `event_source`   | VARCHAR(32)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `changed_at`     | TIMESTAMPTZ     | NN, `now()`                                                  |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(application_id, changed_at DESC)`; `(new_status, changed_at DESC)`.

#### `status_evidence`

| Column             | PostgreSQL type | Null / key / default                                         |
| ------------------ | --------------- | ------------------------------------------------------------ |
| `evidence_id`      | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `event_id`         | UUID            | NN, FK → `application_status_event.event_id`                 |
| `evidence_type`    | VARCHAR(32)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `source_url`       | TEXT            | NULL when evidence is not a web resource                     |
| `content_hash`     | TEXT            | NULL; lowercase SHA-256 assumption                           |
| `evidence_excerpt` | TEXT            | NULL; minimize retained personal data                        |
| `captured_at`      | TIMESTAMPTZ     | NN, `now()`                                                  |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(event_id, captured_at)`; `(content_hash)`.

#### `follow_up_message`

| Column            | PostgreSQL type | Null / key / default                                         |
| ----------------- | --------------- | ------------------------------------------------------------ |
| `message_id`      | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `application_id`  | UUID            | NN, FK → `application.application_id`                        |
| `message_content` | TEXT            | NN; sensitive candidate communication                        |
| `content_hash`    | TEXT            | NN; lowercase SHA-256 assumption                             |
| `sending_status`  | VARCHAR(24)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `created_at`      | TIMESTAMPTZ     | NN, `now()`                                                  |
| `sent_at`         | TIMESTAMPTZ     | NULL until send is evidenced                                 |

**Unique:** alternate `(message_id, content_hash)` for hash-bound approval FK. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; unique message/hash; `(application_id, created_at DESC)`; `(sending_status, created_at)`.

#### `follow_up_approval`

| Column                  | PostgreSQL type | Null / key / default                                         |
| ----------------------- | --------------- | ------------------------------------------------------------ |
| `follow_up_approval_id` | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `message_id`            | UUID            | NN, FK → `follow_up_message.message_id`                      |
| `approved_by_user_id`   | UUID            | NN, FK → `user_account.user_id`                              |
| `decision`              | VARCHAR(16)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `approved_content_hash` | TEXT            | NN; hash of exact approved content                           |
| `decided_at`            | TIMESTAMPTZ     | NN, `now()`                                                  |

**Composite FK:** `(message_id, approved_content_hash) → follow_up_message(message_id, content_hash)` binds approval to the message hash. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(message_id, decided_at DESC)`; `(approved_by_user_id, decided_at DESC)`.

### 3.4 Workflows, budgets, notifications, and governance

#### `workflow_run`

| Column            | PostgreSQL type | Null / key / default                                         |
| ----------------- | --------------- | ------------------------------------------------------------ |
| `workflow_run_id` | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `candidate_id`    | UUID            | NN, FK → `candidate_profile.candidate_id`                    |
| `workflow_type`   | VARCHAR(64)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `status`          | VARCHAR(24)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `started_at`      | TIMESTAMPTZ     | NN, `now()`                                                  |
| `completed_at`    | TIMESTAMPTZ     | NULL                                                         |
| `error_code`      | VARCHAR(128)    | NULL                                                         |
| `error_message`   | TEXT            | NULL; redact sensitive payloads                              |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(candidate_id, started_at DESC)`; `(status, started_at)`; `(workflow_type, status)`.

#### `agent_run`

| Column            | PostgreSQL type | Null / key / default                                         |
| ----------------- | --------------- | ------------------------------------------------------------ |
| `agent_run_id`    | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `workflow_run_id` | UUID            | NN, FK → `workflow_run.workflow_run_id`                      |
| `agent_name`      | VARCHAR(128)    | NN; bounded agent catalog, no excluded V1 agents             |
| `status`          | VARCHAR(24)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `retry_count`     | INTEGER         | NN, default `0`                                              |
| `started_at`      | TIMESTAMPTZ     | NN, `now()`                                                  |
| `completed_at`    | TIMESTAMPTZ     | NULL                                                         |
| `error_code`      | VARCHAR(128)    | NULL                                                         |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(workflow_run_id, started_at)`; `(agent_name, status, started_at DESC)`.

#### `workflow_checkpoint`

| Column            | PostgreSQL type | Null / key / default                    |
| ----------------- | --------------- | --------------------------------------- |
| `checkpoint_id`   | UUID            | NN, PK, `gen_random_uuid()`             |
| `workflow_run_id` | UUID            | NN, FK → `workflow_run.workflow_run_id` |
| `sequence_number` | INTEGER         | NN                                      |
| `checkpoint_data` | JSONB           | NN                                      |
| `created_at`      | TIMESTAMPTZ     | NN, `now()`                             |

**Unique:** `(workflow_run_id, sequence_number)`. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; unique workflow/sequence; `(workflow_run_id, created_at)`.

#### `agent_activity_event`

| Column            | PostgreSQL type | Null / key / default                                         |
| ----------------- | --------------- | ------------------------------------------------------------ |
| `activity_id`     | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `workflow_run_id` | UUID            | NN, FK → `workflow_run.workflow_run_id`                      |
| `agent_run_id`    | UUID            | NULL, FK → `agent_run.agent_run_id`                          |
| `event_type`      | VARCHAR(64)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `message`         | TEXT            | NN; safe user-facing activity text                           |
| `details`         | JSONB           | NN, default `{}`; exclude secrets and raw documents          |
| `created_at`      | TIMESTAMPTZ     | NN, `now()`                                                  |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(workflow_run_id, created_at)`; `(agent_run_id, created_at)`; `(event_type, created_at DESC)`.

#### `budget_setting`

| Column         | PostgreSQL type | Null / key / default                                         |
| -------------- | --------------- | ------------------------------------------------------------ |
| `budget_id`    | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `candidate_id` | UUID            | NN, FK → `candidate_profile.candidate_id`, UQ                |
| `budget_cap`   | NUMERIC(18,6)   | NN                                                           |
| `currency`     | CHAR(3)         | NN; uppercase ISO 4217 recommendation                        |
| `reset_period` | VARCHAR(24)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `period_start` | DATE            | NN                                                           |
| `period_end`   | DATE            | NN                                                           |
| `updated_at`   | TIMESTAMPTZ     | NN, `now()`                                                  |

**Unique:** one budget setting per candidate. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; unique candidate; `(period_start, period_end)`.

#### `budget_reservation`

| Column               | PostgreSQL type | Null / key / default                                         |
| -------------------- | --------------- | ------------------------------------------------------------ |
| `reservation_id`     | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `candidate_id`       | UUID            | NN, FK → `candidate_profile.candidate_id`                    |
| `workflow_run_id`    | UUID            | NN, FK → `workflow_run.workflow_run_id`                      |
| `reserved_amount`    | NUMERIC(18,6)   | NN                                                           |
| `actual_amount`      | NUMERIC(18,6)   | NULL until settlement                                        |
| `currency`           | CHAR(3)         | NN; uppercase ISO 4217 recommendation                        |
| `reservation_status` | VARCHAR(24)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `created_at`         | TIMESTAMPTZ     | NN, `now()`                                                  |
| `settled_at`         | TIMESTAMPTZ     | NULL                                                         |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(candidate_id, reservation_status, created_at)`; `(workflow_run_id)`; partial unsettled-reservation index is C/D and not migration-ready until status and expiry semantics are decided. Reservation and cap accounting must be transactional/atomic; see section 12.

#### `model_usage_record`

| Column            | PostgreSQL type | Null / key / default                      |
| ----------------- | --------------- | ----------------------------------------- |
| `usage_id`        | UUID            | NN, PK, `gen_random_uuid()`               |
| `candidate_id`    | UUID            | NN, FK → `candidate_profile.candidate_id` |
| `workflow_run_id` | UUID            | NN, FK → `workflow_run.workflow_run_id`   |
| `agent_run_id`    | UUID            | NULL, FK → `agent_run.agent_run_id`       |
| `provider`        | VARCHAR(128)    | NN                                        |
| `model`           | VARCHAR(128)    | NN                                        |
| `input_tokens`    | INTEGER         | NN, default `0`                           |
| `output_tokens`   | INTEGER         | NN, default `0`                           |
| `cost`            | NUMERIC(18,8)   | NN                                        |
| `currency`        | CHAR(3)         | NN; uppercase ISO 4217 recommendation     |
| `created_at`      | TIMESTAMPTZ     | NN, `now()`                               |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(candidate_id, created_at DESC)`; `(workflow_run_id, created_at)`; `(agent_run_id)`; `(provider, model, created_at)`.

#### `notification`

| Column              | PostgreSQL type | Null / key / default                                         |
| ------------------- | --------------- | ------------------------------------------------------------ |
| `notification_id`   | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `candidate_id`      | UUID            | NN, FK → `candidate_profile.candidate_id`                    |
| `notification_type` | VARCHAR(64)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `title`             | VARCHAR(255)    | NN                                                           |
| `message`           | TEXT            | NN; avoid unnecessary sensitive details                      |
| `is_read`           | BOOLEAN         | NN, default `false`                                          |
| `created_at`        | TIMESTAMPTZ     | NN, `now()`                                                  |
| `read_at`           | TIMESTAMPTZ     | NULL                                                         |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(candidate_id, created_at DESC)`; proposed partial unread index is C and **NOT APPROVED — DO NOT MIGRATE** until query semantics are validated.

#### `candidate_privacy_setting`

| Column                     | PostgreSQL type | Null / key / default                          |
| -------------------------- | --------------- | --------------------------------------------- |
| `privacy_setting_id`       | UUID            | NN, PK, `gen_random_uuid()`                   |
| `candidate_id`             | UUID            | NN, FK → `candidate_profile.candidate_id`, UQ |
| `retention_days`           | INTEGER         | NN; minimum/zero semantics pending            |
| `allow_profile_processing` | BOOLEAN         | NN; require explicit policy choice            |
| `allow_document_storage`   | BOOLEAN         | NN; require explicit policy choice            |
| `updated_at`               | TIMESTAMPTZ     | NN, `now()`                                   |

**Unique:** one current setting per candidate. **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; unique candidate.

#### `automation_permission`

| Column               | PostgreSQL type | Null / key / default                                                 |
| -------------------- | --------------- | -------------------------------------------------------------------- |
| `permission_id`      | UUID            | NN, PK, `gen_random_uuid()`                                          |
| `candidate_id`       | UUID            | NN, FK → `candidate_profile.candidate_id`                            |
| `permission_type`    | VARCHAR(64)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE**         |
| `permission_scope`   | TEXT            | NN; D scope semantics unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `is_granted`         | BOOLEAN         | NN                                                                   |
| `permission_version` | INTEGER         | NN                                                                   |
| `granted_at`         | TIMESTAMPTZ     | NN, `now()` for a grant event                                        |
| `revoked_at`         | TIMESTAMPTZ     | NULL                                                                 |

**Unique:** `(candidate_id, permission_type, permission_scope, permission_version)` for history sequencing (B). **Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; unique permission version; `(candidate_id, permission_type, permission_scope, permission_version DESC)`; partial current-grant lookup is C/D and not migration-ready until D-23.

#### `user_consent`

| Column           | PostgreSQL type | Null / key / default                                         |
| ---------------- | --------------- | ------------------------------------------------------------ |
| `consent_id`     | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `user_id`        | UUID            | NN, FK → `user_account.user_id`                              |
| `consent_type`   | VARCHAR(64)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `policy_version` | VARCHAR(64)     | NN                                                           |
| `accepted_at`    | TIMESTAMPTZ     | NN, `now()`                                                  |
| `revoked_at`     | TIMESTAMPTZ     | NULL                                                         |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(user_id, consent_type, accepted_at DESC)`; `(consent_type, policy_version)`.

#### `audit_log`

| Column           | PostgreSQL type | Null / key / default                                         |
| ---------------- | --------------- | ------------------------------------------------------------ |
| `audit_id`       | UUID            | NN, PK, `gen_random_uuid()`                                  |
| `user_id`        | UUID            | NN, FK → `user_account.user_id`                              |
| `candidate_id`   | UUID            | NULL, FK → `candidate_profile.candidate_id`                  |
| `action_type`    | VARCHAR(64)     | NN; D catalog unresolved — **NOT APPROVED — DO NOT MIGRATE** |
| `entity_type`    | VARCHAR(64)     | NN; ERD entity identifier, not a relational FK               |
| `entity_id`      | UUID            | NULL; polymorphic target, cannot be a normal FK              |
| `action_details` | JSONB           | NN, default `{}`; redact secrets and minimize personal data  |
| `created_at`     | TIMESTAMPTZ     | NN, `now()`                                                  |

**Checks:** See section 13; only rules listed there as active A or B may be implemented. **Indexes:** PK; `(user_id, created_at DESC)`; `(candidate_id, created_at DESC)`; `(entity_type, entity_id, created_at DESC)`; `(action_type, created_at DESC)`. Audit rows are append-only; `entity_id` integrity is checked by the audit writer because the ERD intentionally models a polymorphic reference.

## 4. Unique keys, checks, and integrity rules

The table definitions specify per-table rules. The following cross-table invariants require particular attention in DDL and service transactions:

1. **One current master resume:** the partial unique index on `candidate_document(candidate_id) WHERE is_current_master` enforces at most one. The source requires the current master to be immutable. The field flag alone is not protection; database-role and trigger controls in section 17 protect content. Insertion/replacement is transactional and retains prior row and bytes. The partial index does not enforce at least one current master during incomplete onboarding; section 15 records that lifecycle limitation.
2. **Fact history:** facts and review rows are append-only. A corrected fact is a new `candidate_fact` row whose `supersedes_fact_id` points to the previous fact. Only `confirmed` facts may be consumed for matching/application generation. Rejected facts remain persisted and must not silently be reintroduced.
3. **Job-source identity and deduplication:** `job` is the canonical opportunity; each source-specific representation is a `job_source_listing`. The ERD calls for source-level external-ID uniqueness where present and URL uniqueness where appropriate. A partial unique external-ID index is a recommended interpretation; raw/canonical URL uniqueness requires a normalization policy. `canonical_key` uniquely identifies the cross-source canonical job. Source-key and merge/split algorithm choices are pending in section 15.
4. **Snapshot-bound approvals:** make `application_snapshot` immutable. Composite FK `(application_id,snapshot_id)` on `application_approval` prevents approval of another application’s snapshot. A material change creates a new snapshot and invalidates approvals for prior snapshots atomically. Pairing `invalidated_at` with `invalidation_reason` is a v1.1 physical recommendation only, pending in section 15.
5. **Approval-bound submission:** composite FK `(application_id,approval_id)` on `submission_attempt` ensures the approval belongs to that application. Before starting, the service verifies that approval decision is approved, not invalidated, bound to the latest eligible snapshot, duplicate status is `clear`, and no uncertain prior submission blocks retry.
6. **Strict duplicate prevention:** unique `(candidate_id,job_id)` on `application` implements the ERD’s no-duplicate rule. `uncertain` duplicate checks block submission. No database override path is defined.
7. **Submission idempotency:** unique `idempotency_key` plus unique `(application_id,attempt_number)` prevents duplicate attempt identity. Lock the application and persist an attempt before external I/O; return/reconcile that persisted attempt on a repeated request. An uncertain attempt is reconciled, never blindly repeated. The pre-I/O meaning of `attempt_status` remains an implementation blocker; see section 15.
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
- The current-master partial UNIQUE is an ERD integrity rule. Other partial indexes (unread notifications, open reservations, valid current permission lookups) are C and **NOT APPROVED — DO NOT MIGRATE** until lifecycle predicates and query semantics are decided. Verify query plans before adding further indexes.
- Do not index every JSONB field by default. Add a GIN index only after a concrete containment-query requirement and payload shape are known.
- Do not add vector indexes or choose an HNSW/IVFFlat operator class until embedding model, dimension, distance metric, expected row count, and recall/latency targets are approved.
- Keep time-ordered indexes on append-only event tables; consider partitioning only after measured volume and retention requirements justify it.

## 7. Deletion, immutability, and sensitive data

- Explicit FK action is `ON DELETE RESTRICT`; PostgreSQL's default is `NO ACTION`. There are no implicit cascades. This preserves source provenance, fact verification, approval decisions, submission attempts, status evidence, budget/usage history, consent, and audit records.
- Master-resume replacement adds a new document row and changes which row is current; it does not overwrite file bytes or delete the old record. Marking a row current requires it to be immutable. Tailored documents remain separate records linked to their source via `parent_document_id`.
- Store only storage locators and metadata in PostgreSQL. Encrypt controlled file storage and backups; restrict access to excerpts, application answers, approval snapshots, audit payloads, and workflow checkpoints. Never put credentials or raw account secrets in JSONB/log-like columns.
- Enforce append-only protected records with database roles and triggers as described in section 17; service permissions alone are insufficient. Updates to mutable state such as current preferences or settings must produce corresponding audit entries as required by the PRD.
- A privacy retention setting cannot by itself determine which evidence may legally be erased. Account/candidate deletion, storage-object deletion, anonymization, and legally required history retention need a separately approved retention workflow.

## 8. Status checks and migration-safe representation

Use bounded `VARCHAR` columns, not PostgreSQL enum types. Only checks marked active A or B in section 13 are migration-ready. Exact PRD `application_status` and exact ERD fact/review values may use closed checks. ERD sets worded “at least” or “includes” are non-exhaustive: preserve the listed values but do not implement a closed check until the full set is approved. All other v1.1 value lists/checks are `NOT APPROVED — DO NOT MIGRATE`. Once an unspecified vocabulary is approved, a check may be added in a staged migration (`NOT VALID` then `VALIDATE CONSTRAINT`) if populated data exists.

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

- Unit tests should cover selected physical defaults, only active A/B checks in section 13, approved JSON payload contracts, canonical-key normalization after selection, immutable snapshot hashing, and budget accounting logic.
- Database integration tests should use an isolated PostgreSQL instance matching production version and pgvector extension availability; SQLite is not an equivalent test for PostgreSQL partial indexes, composite FKs, checks, locking, or JSONB behavior.
- Migration tests should create an empty database, apply every revision, verify `Base.metadata` alignment, confirm that no unapproved tables/columns exist, and test upgrade/downgrade behavior where downgrade is safe.
- Concurrency tests should race duplicate application creation, same idempotency key submission creation, current-master replacement, and budget reservations.
- Tests must prove candidate fact history, approval/snapshot binding, uncertain-submission blocking, audit/evidence retention, and no overspend.

## 12. Confirmed source rules and physical recommendations

This section separates source-backed behavior from implementation choices. All classification and open decisions are itemized in sections 13–15.

- **Source requirements:** one account per candidate profile; immutable current master with previous masters retained; fact status `pending`/`confirmed`/`rejected` and review action `confirm`/`correct`/`reject`; preserve source listing distinctions `reliable`/`invalid`/`expired`/`fake`/`uncertain`; approved application lifecycle statuses; strict unique candidate/job pair; snapshot-bound approvals and invalidation after material changes; human approval before every external submission/follow-up; uncertain submissions block blind retries; user-controlled privacy, retention and automation permissions; history for consent, approvals, statuses and audit; atomic candidate-level budget cap.
- **Physical recommendations, not source requirements:** UUID server defaults; `now()` timestamps; string lengths; monetary/score precision; SHA-256 representation; case-insensitive email uniqueness; country/currency format checks; `ON DELETE RESTRICT`; indexes; and nullability where the ERD is silent. Each is classified in section 13 or section 14.
- **Schema boundaries:** document bytes stay in controlled external storage; `audit_log.entity_id` is polymorphic and not a normal FK; no embedding column or dimension is selected.
- **No product additions:** no new entity, attribute, relationship, status, delivery channel, retry entity, or excluded V1 agent is introduced.

## 13. Constraint classification and active database rules

### 13.1 Classification key

- **A — Explicitly approved:** directly stated in the ERD or approved PRD. An exhaustive source set may be represented by a closed CHECK; a list stated as “at least,” “includes,” or “distinguishes” is non-exhaustive and must not be closed without approval.
- **B — Structural / technical invariant:** enforces structure or a safe source-compatible invariant without setting new product semantics.
- **C — Assumption / recommendation:** implementation choice not authorized by source; decide and record before migration.
- **D — Product approval required:** affects candidate-facing behavior, workflows, permissions, retention, money, or approved lifecycle; do not implement until approved.
- **E — Withdrawn:** unsupported v1.1 proposal. **NOT APPROVED — DO NOT MIGRATE.**

Only rules explicitly listed as active A/B below are migration-ready. All other v1.1 checks, values, patterns, and defaults are pending, withdrawn, or require a decision as classified in section 14.

### 13.2 Active constraints

| ID   | Table / columns                                                                                                                                                                                                                       | Active rule                                                                                                                                                                                                                                | Class / basis                                                                    |
| ---- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------- |
| A-01 | `candidate_fact.verification_status`                                                                                                                                                                                                  | Closed CHECK: `pending`, `confirmed`, `rejected`.                                                                                                                                                                                          | A — ERD exact set.                                                               |
| A-02 | `candidate_fact_review.action`                                                                                                                                                                                                        | Closed CHECK: `confirm`, `correct`, `reject`.                                                                                                                                                                                              | A — ERD exact set.                                                               |
| A-03 | `candidate_fact_review.action`, `resulting_fact_id`                                                                                                                                                                                   | Correction requires the newly created replacement fact ID; confirmation and rejection leave it NULL. The new fact preserves parse provenance and supersedes the reviewed fact.                                                             | A — ERD candidate-fact correction and resulting-fact semantics.                  |
| A-04 | `candidate_document.is_current_master`, `is_immutable`, `document_type`                                                                                                                                                               | Current row must declare immutable and be `master_resume`.                                                                                                                                                                                 | A — ERD; trigger/privileges enforce actual immutability.                         |
| A-05 | `candidate_document.candidate_id`, `is_current_master`                                                                                                                                                                                | Partial UNIQUE on candidate where current is true.                                                                                                                                                                                         | A — enforces at most one, not at least one.                                      |
| A-06 | `candidate_location_preference.scope`, `country_code`                                                                                                                                                                                 | `specific_country` requires country; `worldwide_remote` requires NULL. Use predicates that do not reject future scope values.                                                                                                              | A — ERD; listed scope values are a minimum.                                      |
| A-07 | `application.application_status`                                                                                                                                                                                                      | Closed CHECK to the PRD set: Submitted; Application Received; Under Review; Rejected; Interview Invited; Offer Received; Offer Accepted; Offer Declined; Withdrawn; No Response / Unknown. NULL before supported external status evidence. | A — PRD.                                                                         |
| A-08 | `application_status_event.old_status`, `new_status`                                                                                                                                                                                   | Non-NULL values in A-07; `old_status` may be NULL initially. No old/new inequality constraint is approved.                                                                                                                                 | A — status values and initial-state semantics; no source-backed inequality rule. |
| B-01 | `resume_parse_run.completed_at/started_at`; `job_source_listing.last_seen_at/first_seen_at`; `application_duplicate_check.resolved_at/checked_at`; `follow_up_message.sent_at/created_at`; `budget_reservation.settled_at/created_at` | When the ending/observed timestamp is non-NULL, it cannot be earlier than its paired starting timestamp.                                                                                                                                   | B — temporal integrity recommendation; validate lifecycle semantics in tests.    |
| C-01 | `candidate_work_authorization.valid_until/valid_from`; `application.submitted_at/prepared_at`; `application_approval.invalidated_at/decided_at`                                                                                       | Proposed timestamp ordering requires confirmation of open-ended validity, preparation lifecycle, and approval invalidation semantics. Do not migrate as CHECK constraints until confirmed.                                                 | C — pending semantic confirmation.                                               |
| B-02 | `application_snapshot.snapshot_version`                                                                                                                                                                                               | Positive; UNIQUE `(application_id,snapshot_version)`.                                                                                                                                                                                      | B — version identity.                                                            |
| B-03 | `submission_attempt.attempt_number`, timestamps                                                                                                                                                                                       | Positive attempt number; completion not earlier than start.                                                                                                                                                                                | B — sequence/time integrity. Pre-I/O status is unresolved.                       |
| B-04 | `workflow_run`, `agent_run` timestamps                                                                                                                                                                                                | If completed, completion not earlier than start.                                                                                                                                                                                           | B — temporal consistency.                                                        |
| B-05 | `agent_run.retry_count`, `workflow_checkpoint.sequence_number`                                                                                                                                                                        | Nonnegative retry count; positive checkpoint sequence, unique within workflow.                                                                                                                                                             | B — count/sequence integrity.                                                    |
| B-06 | `discovery_query.result_count`, `model_usage_record.input_tokens/output_tokens`                                                                                                                                                       | Nonnegative counts.                                                                                                                                                                                                                        | B — count integrity.                                                             |
| B-07 | `budget_setting.period_start/period_end`                                                                                                                                                                                              | End not earlier than start.                                                                                                                                                                                                                | B — interval integrity; reset policy remains open.                               |
| B-08 | `candidate_privacy_setting.retention_days`                                                                                                                                                                                            | Nonnegative integer only; zero semantics remain unresolved.                                                                                                                                                                                | B for range; D for retention meaning.                                            |
| B-09 | `automation_permission.permission_version`                                                                                                                                                                                            | Positive version; UNIQUE `(candidate_id,permission_type,permission_scope,permission_version)`.                                                                                                                                             | B — version identity; state lifecycle remains open.                              |
| B-10 | `user_consent.accepted_at/revoked_at`                                                                                                                                                                                                 | If revoked, timestamp not earlier than acceptance.                                                                                                                                                                                         | B — temporal integrity.                                                          |

No other CHECK is migration-ready. Nonnegative costs/amounts; email, hash, country or currency patterns; JSON shapes; role/profile/analysis version checks; score/confidence ranges; notification read-time equivalence; approval invalidation pairing; and closed operational-state lists remain pending or withdrawn in section 14.

## 14. Complete table-by-table rules and vocabulary audit

This register classifies every table-level CHECK clause, inline `CHECK in` declaration, allowed-value annotation, default, unique proposal, and pattern/shape rule from v1.1. A pending or withdrawn note is not an active constraint.

| Table                           | Active A/B constraints                                                                                                                                                            | Pending / withdrawn — **NOT APPROVED — DO NOT MIGRATE**                                                                                                                                                      |
| ------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | --- |
| `user_account`                  | ERD email UNIQUE.                                                                                                                                                                 | Case-insensitive `lower(email)`/normalization C; account-status catalog D; v1.1 account status values/check E.                                                                                               |
| `candidate_profile`             | UNIQUE `user_id` preserves at-most-one profile per account.                                                                                                                       | Reverse participation timing; ISO country format C; `profile_version > 0` C.                                                                                                                                 |
| `candidate_document`            | Same-candidate parent composite FK; at-most-one current-master partial UNIQUE; current implies immutable master (A).                                                              | Four document types are ERD minimum, not closed: four-value CHECK E. Document-status vocabulary D; SHA/hash pattern C.                                                                                       |
| `resume_parse_run`              | Completion time ordering B.                                                                                                                                                       | All proposed parse status values E.                                                                                                                                                                          |
| `candidate_fact`                | Exact verification status A; same-candidate supersession composite FK.                                                                                                            | JSON non-SQL-NULL/object check E; parse ownership trigger required.                                                                                                                                          |
| `fact_evidence`                 | Direct FKs; trigger checks candidate and parse/source provenance.                                                                                                                 | One-based page and `>=1` check C. No candidate field may be added.                                                                                                                                           |
| `candidate_fact_review`         | Exact action and resulting-fact linkage A; ownership trigger.                                                                                                                     | Required before/after values C; JSON shape check E.                                                                                                                                                          |
| `candidate_preference`          | Candidate FK.                                                                                                                                                                     | Partial UNIQUE active/type C/D; `is_active` lifecycle/default C.                                                                                                                                             |
| `candidate_work_authorization`  | Candidate FK.                                                                                                                                                                     | Validity-date ordering C-01 pending semantic confirmation; country format C; status/evidence/verifier policy D.                                                                                              |     |
| `candidate_location_preference` | Known scope-country NULL rule A.                                                                                                                                                  | Scope list is minimum; closed scope/work-mode checks, country pattern, `priority >= 0` E/C.                                                                                                                  |
| `role_suggestion`               | Candidate FK.                                                                                                                                                                     | Version positivity C; confidence 0–1 E; JSON-array shape E; status catalog D.                                                                                                                                |
| `role_suggestion_evidence`      | Composite PK, direct FKs; trigger compares candidate ownership.                                                                                                                   | Service-only ownership check insufficient.                                                                                                                                                                   |
| `job_source`                    | UNIQUE `source_key` (ERD UK).                                                                                                                                                     | Nonempty key/name C; source/access catalogs D or engineering decision; global `is_enabled=true` default C.                                                                                                   |
| `candidate_source_setting`      | UNIQUE candidate/source.                                                                                                                                                          | Permission JSON shape E; `{}` default C; disabled default B safe recommendation, not ERD default.                                                                                                            |
| `discovery_query`               | Nonnegative result count B; candidate/source FKs.                                                                                                                                 | Status catalog D/engineering; guessed state values E.                                                                                                                                                        |
| `job`                           | UNIQUE `canonical_key` (ERD UK).                                                                                                                                                  | Country/work-mode formats C; employment/seniority/listing catalogs D; deadline order C; canonicalization D/engineering.                                                                                      |
| `job_source_listing`            | External-ID uniqueness where present (A; partial UNIQUE is a recommendation); same-source query composite FK; seen-time order B; preserve all five ERD/PRD source distinctions A. | Closed source-status list not established; URL UNIQUE requires normalization decision; hash format C.                                                                                                        |
| `job_listing_snapshot`          | Listing FK; immutable history per ERD/PRD.                                                                                                                                        | Hash pattern C; observed-metadata object check E.                                                                                                                                                            |
| `job_analysis`                  | UNIQUE job/version; positive analysis version B.                                                                                                                                  | Status catalog D/engineering; JSON shape checks E.                                                                                                                                                           |
| `job_match`                     | Candidate/job FKs; composite job-analysis ownership FK.                                                                                                                           | Score scale/range D; eligibility vocabulary D; JSON shape checks E; hash pattern C; positive `profile_version` is C and not approved.                                                                        |
| `job_match_fact`                | Composite PK, direct FKs; same-candidate trigger.                                                                                                                                 | JSON object check E; relation-type catalog D/engineering.                                                                                                                                                    |
| `application`                   | UNIQUE candidate/job pair A; exact external lifecycle A; NULL before evidence.                                                                                                    | Preparation tokens are not a closed vocabulary; duplicate statuses are “at least”; application method unresolved. No closed duplicate CHECK.                                                                 |
| `application_duplicate_check`   | Parent FK; required known states A but non-exhaustive; resolution time ordering B.                                                                                                | Check-method catalog D/engineering; evidence-object check E.                                                                                                                                                 |
| `application_document`          | Application/document FKs; ownership trigger.                                                                                                                                      | Triple UNIQUE and purpose catalog C/D.                                                                                                                                                                       |
| `application_answer`            | Application FK; optional source fact ownership trigger; mandatory/consequential unknown answer blocks readiness per PRD.                                                          | Question-key UNIQUE C; clarification catalog D; answer JSON shape E.                                                                                                                                         |
| `application_snapshot`          | UNIQUE app/version and alternate app/snapshot target; positive version B; immutable A.                                                                                            | Hash pattern C; JSON object shape E.                                                                                                                                                                         |
| `approval_batch`                | Candidate FK.                                                                                                                                                                     | Batch status catalog D; batch does not substitute for individual approval. Completion-time ordering is not listed as an active Section 13.2 constraint; retain as a recommendation pending lifecycle review. |
| `application_approval`          | Same-application snapshot FK and attempt target; actor trigger.                                                                                                                   | Decision/reapproval vocabulary D; paired reason/time C; partial current-approval index C; invalidation time ordering C-01 pending semantic confirmation.                                                     |     |
| `submission_attempt`            | Same-application approval FK; UNIQUE idempotency and app/attempt number; positive attempt/time checks B.                                                                          | Required status values are not expressly exhaustive; no closed CHECK. Pre-I/O status is blocker D/engineering.                                                                                               |
| `application_status_event`      | Lifecycle values A; nullable initial old status; transactional status projection.                                                                                                 | Event-source catalog D/engineering; old/new inequality is not approved; no distinct-transition CHECK.                                                                                                        |
| `status_evidence`               | Event FK.                                                                                                                                                                         | Evidence type catalog D/engineering; hash pattern C.                                                                                                                                                         |
| `follow_up_message`             | Application FK; hash-key target; immutable exact content and approval A.                                                                                                          | Sending catalog/failure/uncertain retry lifecycle D; hash pattern C; no attempt entity.                                                                                                                      |
| `follow_up_approval`            | Message/hash composite FK; actor ownership trigger.                                                                                                                               | Decision catalog D; hash pattern C.                                                                                                                                                                          |
| `workflow_run`                  | Candidate FK; completion time order B.                                                                                                                                            | Workflow type/status values D/engineering; excluded V1 agents must not be added.                                                                                                                             |
| `agent_run`                     | Workflow FK; retry count nonnegative and time order B.                                                                                                                            | Agent/status catalog D/engineering; no excluded agent names.                                                                                                                                                 |
| `workflow_checkpoint`           | Workflow FK; positive unique sequence B.                                                                                                                                          | JSON object shape E; minimize sensitive content is security guidance, not a shape CHECK.                                                                                                                     |
| `agent_activity_event`          | Workflow FK; same-workflow optional agent composite FK.                                                                                                                           | Event type catalog D/engineering; details object check E.                                                                                                                                                    |
| `budget_setting`                | One per candidate; period order B.                                                                                                                                                | Positive cap check C/D (zero may mean paused); currency pattern C; reset catalog, timezone/boundary D.                                                                                                       |
| `budget_reservation`            | Candidate/workflow composite ownership FK.                                                                                                                                        | Amount/currency/settlement-state rules C/D; status catalog D; expiry/recovery D.                                                                                                                             |
| `model_usage_record`            | Candidate/workflow and optional agent composite FKs; nonnegative tokens B.                                                                                                        | Cost/currency/FX/precision C/D; avoid double-counting actual vs reserved.                                                                                                                                    |
| `notification`                  | Candidate FK.                                                                                                                                                                     | Read timestamp equivalence C; notification catalog D; unread partial index C pending query validation. No new delivery channel.                                                                              |
| `candidate_privacy_setting`     | One per candidate; nonnegative retention B.                                                                                                                                       | Zero semantics and retention policy D; consent meaning of booleans D.                                                                                                                                        |
| `automation_permission`         | Candidate FK; unique and positive version B.                                                                                                                                      | Grant/revoke state/time, permission catalog and scope D; current-grant index waits for lifecycle.                                                                                                            |
| `user_consent`                  | Account FK; revocation time order B; preserve history.                                                                                                                            | Consent/policy catalogs and lifecycle D.                                                                                                                                                                     |
| `audit_log`                     | User FK; optional candidate/user composite FK; polymorphic entity ID is not FK.                                                                                                   | Action catalog D; JSON object check E; nonempty/format assumptions C.                                                                                                                                        |

### 14.1 Unique and NULL behavior

ERD unique rules include account email, one profile per account, source key, canonical job key, source/external ID where present, candidate/job application pair, one budget setting per candidate and one privacy setting per candidate. Every PK is unique. The master partial UNIQUE means **at most one**. Composite alternate keys in section 16 exist only to enforce existing ownership relationships. Candidate preference active/type, application document tuple, answer question key, and source URL uniqueness are pending, not active.

PostgreSQL UNIQUE treats NULLs as distinct by default. The external-ID partial index therefore uses `WHERE external_job_id IS NOT NULL`. Composite FKs with an optional component use default `MATCH SIMPLE`, which skips comparison if any component is NULL; this suits the optional ERD links. Do not use `MATCH FULL` without a deliberate all-null/all-present decision.

### 14.2 Defaults and physical formats

No database default is an ERD requirement. Classify every v1.1 default as follows:

| Default shown in §3                              | Class                             | Treatment                                                                                                        |
| ------------------------------------------------ | --------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `gen_random_uuid()`                              | C                                 | Safe server-generated identifier recommendation; choose at DDL review. Composite-key tables get no synthetic ID. |
| `now()` for created/started/accepted             | C                                 | Use only when insert time is event time; supply actual observed time otherwise.                                  |
| `now()` for `updated_at`                         | C                                 | Select service updates or trigger; insert default alone does not maintain it.                                    |
| Profile version 1; retry/token/result counters 0 | C/B                               | Confirm zero means initial/none; never infer completion.                                                         |
| `is_current_master=false`, `is_immutable=false`  | B safe initial state              | Master creation explicitly sets required values in one transaction.                                              |
| Candidate source setting disabled                | B safe fail-closed recommendation | Aligns with permission-aware access; still a physical default, not ERD default.                                  |
| Global source enabled; preference active         | C                                 | Confirm source and preference lifecycle before using these defaults.                                             |
| Empty JSON objects; notification unread          | C                                 | Only use after payload and read-state semantics are settled; no approved JSON shape.                             |
| All other fields                                 | None                              | Writer supplies value or uses NULL only where lifecycle allows.                                                  |

SHA-256/64 hex, case-insensitive email, ISO country/currency patterns and JSON object/array checks are not active format constraints. `CHAR(2)`/`CHAR(3)` width alone does not validate ISO codes. Fixed precision and widths remain physical sizing decisions, not business ranges.

### 14.3 Status and enum-like field inventory

Every status or catalog-like column is listed here; “not exhaustive” means the documented states must be representable, but the database must not reject additional values through a closed CHECK.

| Classification                                             | Fields and source-backed values                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| ---------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --- |
| A — exhaustive CHECK permitted                             | `candidate_fact.verification_status`: `pending`, `confirmed`, `rejected`; `candidate_fact_review.action`: `confirm`, `correct`, `reject`; `application.application_status` and non-NULL `application_status_event.old_status/new_status`: the exact ten PRD statuses in A-07. `application_status_event.old_status` may be NULL for the initial event.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |     |
| A — required values, non-exhaustive                        | `candidate_document.document_type`: at minimum `master_resume`, `tailored_resume`, `cover_letter`, `other`; `candidate_location_preference.scope`: at least `specific_country`, `worldwide_remote`; `candidate_location_preference.work_mode`: `onsite`, `hybrid`, `remote`; `job_source_listing.source_status`: distinguish `reliable`, `invalid`, `expired`, `fake`, `uncertain`; `application.duplicate_check_status` and `application_duplicate_check.check_status`: at least `pending`, `clear`, `confirmed_duplicate`, `uncertain`; `submission_attempt.attempt_status`: includes `success`, `failed`, `uncertain`, `manual_handoff`. These are not closed CHECK sets.                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| A — required semantic stages, storage tokens unresolved    | `application.preparation_status`: stages include draft/preparing, ready for approval, approved, submitting, submission uncertain, manual handoff and completed. Use distinct internal state; no employer status is invented.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| A — required distinction, storage tokens unresolved        | `candidate_work_authorization.verification_status`: distinguish candidate-declared from verified information; exact vocabulary/evidence policy is not supplied.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| D — unresolved product/operational catalogs                | `user_account.account_status`; `candidate_document.document_status`; `resume_parse_run.status`; `role_suggestion.status`; `job_source.source_type/access_method`; `discovery_query.status`; `job.work_mode/employment_type/seniority/listing_status`; `job_analysis.analysis_status`; `job_match.eligibility_status`; `job_match_fact.relation_type`; `application.application_method`; `application_duplicate_check.check_method`; `application_document.purpose`; `application_answer.clarification_status`; `approval_batch.batch_status`; `application_approval.decision`; `application_status_event.event_source`; `status_evidence.evidence_type`; `follow_up_message.sending_status`; `follow_up_approval.decision`; `workflow_run.workflow_type/status`; `agent_run.agent_name/status`; `agent_activity_event.event_type`; `budget_setting.reset_period`; `budget_reservation.reservation_status`; `notification.notification_type`; `automation_permission.permission_type/permission_scope`; `user_consent.consent_type`; `audit_log.action_type`. None has a closed approved value set unless separately identified above. |
| C/D — unconstrained string semantics, not an approved enum | `candidate_preference.preference_type`; `candidate_work_authorization.authorization_type`; `job_source.source_key`; `application_answer.question_key`; `user_consent.policy_version`; `audit_log.entity_type`. Define validation only where a feature requires it; `entity_type` must not become a polymorphic FK.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |

Every table field marked D or C above is a plain string catalog/semantic decision, not an active CHECK. Product status values and internal runtime-state values are not interchangeable.

## 15. Consolidated approval and decision register

This is the only open-decision register. Product/legal decisions are distinguished from implementation choices. “Blocked” applies to the named feature/rule; it does not imply that unrelated schema work must stop. Options and recommendations are limited to source-supported choices. No decision is made on the user's behalf.

| ID   | Entity / section                | Exact decision and why it matters                                                                                                              | Supported options / recommendation                                                                                                                                                                    | Owner approval                                                                                | Blocked / do not implement                                                                                   |
| ---- | ------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| D-01 | Account/profile/master / §§5,17 | How ERD total participation and “exactly one current master” apply during sign-in→upload onboarding. Partial UNIQUE only enforces at most one. | Allow incomplete onboarding rows; enforce one master at onboarding completion. Recommended: service completion invariant plus atomic master insert/replacement; no every-commit at-least-one trigger. | Product if an alternate persisted lifecycle is intended; record engineering choice.           | Do not block sign-in before upload or claim partial UNIQUE means at least one. At-least-one trigger blocked. |
| D-02 | All attributes / §3             | Nullability for non-key attributes is unspecified by ERD; choices affect pre-workflow and lifecycle rows.                                      | Keep per-column NN/NULL as schema proposal, review against every lifecycle before DDL.                                                                                                                | Schema owner, not product unless behavior changes.                                            | DDL for unresolved fields blocked; preserve optional relationships.                                          |
| D-03 | Catalogs / §§3,14               | Final values for all unspecified status/type/method/action/source/permission catalogs listed in §14.                                           | VARCHAR now; preserve source-required values; define catalog at feature design; no enums or guessed checks.                                                                                           | Product owner for user-visible/business catalogs; engineering owner for operational catalogs. | No v1.1 proposed catalog/check may migrate.                                                                  |
| D-04 | `document_type`                 | ERD lists minimum values, not an exhaustive set; whether V1 needs more types.                                                                  | Keep four source-listed values and extensible VARCHAR.                                                                                                                                                | Only if adding a product document type.                                                       | No closed four-value check or invented type.                                                                 |
| D-05 | Location and job work modes     | Location scope says “at least”; job work-mode catalog isn't specified by ERD.                                                                  | Preserve stated values; decide extensions when discovery/matching requires them.                                                                                                                      | Product owner for new candidate-facing behavior.                                              | No closed scope or job-mode check.                                                                           |
| D-06 | `user_account.email`            | Unique email is approved; case folding/lowercase identity is not.                                                                              | Exact UNIQUE or unique `lower(email)` expression.                                                                                                                                                     | Security/auth engineering choice.                                                             | Do not silently normalize or case-fold.                                                                      |
| D-07 | Hash fields                     | Algorithm, canonical bytes, encoding and version for file/listing/content/snapshot/fact hashes.                                                | Choose digest and byte canonicalization in implementation; SHA-256 only a proposal.                                                                                                                   | Security engineering.                                                                         | No active hash-pattern check or algorithm semantics.                                                         |
| D-08 | Candidate facts                 | Whether user-authored facts without parse provenance are supported. Current ERD makes parse_run_id required.                                   | Keep parse provenance; corrections create new fact tied to original parse run and supersession/review history.                                                                                        | Product approval + ERD revision only if independent facts are desired.                        | Do not nullable-ize parse_run_id or add a provenance field.                                                  |
| D-09 | Fact review before/after        | Whether correction before/after JSON values must be mandatory.                                                                                 | Keep existing nullability; capture when available.                                                                                                                                                    | Product if mandatory capture is required.                                                     | No unsupported NOT NULL/check.                                                                               |
| D-10 | Candidate preference            | Whether one active row per preference type is required.                                                                                        | No partial UNIQUE by default; add only if confirmed.                                                                                                                                                  | Product if enforcing one-active rule.                                                         | No active/type partial index now.                                                                            |
| D-11 | Job dedup/source identity       | Canonical URL/key normalization, external-ID scope/case, merge/split and uncertain-listing process.                                            | Enforce ERD identity rules; choose deterministic normalization algorithm before discovery implementation.                                                                                             | Engineering for algorithm; product for merge/review behavior.                                 | No source URL UQ before normalization; no new version field.                                                 |
| D-12 | Application uniqueness          | Reapply after rejection/withdrawal? ERD explicitly requires UNIQUE candidate/job.                                                              | Current rule prohibits any second row; exception needs approved ERD/PRD change.                                                                                                                       | Product approval for exception only.                                                          | Do not weaken UQ or provide duplicate override.                                                              |
| D-13 | Application states              | External status NULL until supported evidence is resolved; exact internal preparation tokens/additional duplicate values are not.              | Keep exact PRD external set; internal tokens remain unresolved VARCHAR. Duplicate uncertain blocks.                                                                                                   | Product for external status changes; engineering for internal states.                         | No synthetic employer state or closed “at least” duplicate set.                                              |
| D-14 | Application document/answer     | Whether document-purpose and question-key tuple uniqueness is intended.                                                                        | Keep only PK/FKs until UI/source behavior determines cardinality.                                                                                                                                     | Product if it changes entry behavior.                                                         | Do not add suggested tuple UNIQUEs.                                                                          |
| D-15 | Approval and batch              | Decision vocabulary and rejected/reapproval lifecycle; preserve per-application approval and bulk-preview rules.                               | Each application gets approval for exact snapshot; batch only groups; choose decision transitions before implementation.                                                                              | Product.                                                                                      | No guessed approval/batch values; no batch-level substitution.                                               |
| D-16 | Submission attempt              | Persist before I/O, but ERD has no explicit in-flight status. `uncertain` should not silently be redefined.                                    | Decide a safe semantics using only approved ERD state or obtain approved model change.                                                                                                                | Product + engineering safety review.                                                          | Submission automation blocked; do not invent `in_progress` or treat transport success as Submitted.          |
| D-17 | Follow-up                       | Failed/uncertain delivery, retry/idempotency and outcome evidence not defined; ERD lacks attempt entity.                                       | Keep exact hash approval; edit creates new message/new approval; resolve delivery representation before sending.                                                                                      | Product; ERD revision if new entity/attribute needed.                                         | No attempt entity/status/retry policy invented.                                                              |
| D-18 | Work authorization              | Meaning of verified, accepted evidence/source and declared-vs-verified workflow.                                                               | Preserve distinction; PRD says check where available.                                                                                                                                                 | Product.                                                                                      | Do not mark verified absent policy or add evidence fields.                                                   |
| D-19 | Budget and usage                | Currency/FX, precision, reset boundary/timezone, expiry, refunds/taxes and reconciliation. Cap is candidate-wide, not per provider.            | Lock candidate budget setting; count settled actual + open reservations once; define policy before charging.                                                                                          | Product/finance.                                                                              | Charging/enforcement blocked until period/currency semantics set; no silent expiry or provider cap.          |
| D-20 | Match score                     | Scale/precision/threshold meanings; PRD says relevance, not probability.                                                                       | Store numeric without range; define with matching feature.                                                                                                                                            | Product.                                                                                      | No 0–1 or 0–100 check/threshold.                                                                             |
| D-21 | Flexible JSON                   | Payload schemas/versioning and validation boundary.                                                                                            | Keep relational links relational; validate at consuming service once defined.                                                                                                                         | Engineering; product if schema encodes behavior.                                              | No guessed shape checks/GIN indexes.                                                                         |
| D-22 | Retention/privacy               | Retention days/zero, erasure/anonymization, object deletion and evidence/audit exceptions.                                                     | Preserve history; approved scoped retention workflow.                                                                                                                                                 | Product/legal.                                                                                | No destructive purge or history deletion.                                                                    |
| D-23 | Permission/consent              | `is_granted`/`revoked_at` meaning, regrant/version and current-state derivation.                                                               | Append history and specify state transitions.                                                                                                                                                         | Product.                                                                                      | No contradictory-state check or current-grant index based on guessed semantics.                              |
| D-24 | Authentication                  | Approved password-storage contract: Argon2id v19; memory 19,456 KiB; time 2; parallelism 1; salt 16 bytes; hash 32 bytes; PHC-encoded string in the existing `password_hash VARCHAR(255)` column; no pepper initially. | Use `argon2-cffi` with explicit approved parameters. Verify through its verification API and rehash outdated parameters after successful verification when the authentication flow is implemented. Never log plaintext passwords or encoded hashes. | Resolved: approved by the user for this implementation. | Password storage contract resolved. Login, sessions/JWT, registration, reset, and rate limiting remain out of scope; no schema fields added. |
| D-25 | PostgreSQL/pgvector             | Production Postgres major, extension privileges/version, backups; embedding model/dimension/metric/index.                                      | PostgreSQL+pgvector architecture approved; local 16 only target; select vector details after model.                                                                                                   | Operations for prod; ML/product for model.                                                    | No vector column/dimension/index; production ops needs review.                                               |
| D-26 | FK deletion                     | Any controlled cascade/anonymization needed under legal retention policy. PostgreSQL default is `NO ACTION`; design selects `RESTRICT`.        | Keep explicit RESTRICT unless retention decision approves another action.                                                                                                                             | Product/legal for destructive behavior.                                                       | No cascade or anonymization workflow.                                                                        |
| D-27 | Notifications                   | Notification types and whether delivery beyond in-app is needed. PRD requires summaries/critical alerts; ERD has no channel entity.            | Keep ERD notification row; define in-app types.                                                                                                                                                       | Product before adding channels/entities.                                                      | No email/SMS/push/tracking schema.                                                                           |
| D-28 | Indexes and sizing              | Query workload, retention volume, NUMERIC precision/rounding.                                                                                  | Retain indexes as recommendations; validate query plans; size precision at feature design.                                                                                                            | Engineering; monetary/score semantics per D-19/20.                                            | No guessed JSON/vector indexes or business ranges.                                                           |

## 16. Cross-table ownership and referential-integrity audit

A normal FK verifies row existence only. “Composite possible” uses existing logical attributes plus alternate UNIQUE targets. Triggers listed below are database enforcement, not service-only validation. Optional composite FKs use PostgreSQL `MATCH SIMPLE`, so NULL optional components skip the comparison as intended.

| Owner relationship                          | FK coverage / gap                                             | Required enforcement                                                                                                                                    | Composite possible?                                         |
| ------------------------------------------- | ------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------- |
| Account ↔ profile                           | Profile.user_id FK+UNIQUE; reverse existence is not enforced. | Preserve child FK and uniqueness. Onboarding completion/service invariant handles incomplete state; D-01 blocks an every-commit trigger interpretation. | Partial.                                                    |
| Document parent/child                       | Self-FK permits cross-candidate parent.                       | UNIQUE `(candidate_id,document_id)` and composite FK `(candidate_id,parent_document_id)`.                                                               | Yes.                                                        |
| Fact supersession                           | Self-FK permits cross-candidate fact.                         | UNIQUE `(candidate_id,fact_id)` and composite FK `(candidate_id,supersedes_fact_id)`.                                                                   | Yes.                                                        |
| Fact ↔ parse run/document                   | Separate FKs do not prove same candidate.                     | Trigger joins fact→parse run→document and verifies ownership; keep parse_run_id required.                                                               | No; no candidate key on parse run.                          |
| Fact evidence ↔ fact/document               | FKs allow unrelated candidate document.                       | Trigger verifies same candidate and valid fact/source-document provenance.                                                                              | No; link lacks candidate_id.                                |
| Fact review ↔ fact/reviewer/result          | FKs allow other candidate reviewer/result fact.               | Trigger validates actor owns fact candidate; result shares candidate and supersedes reviewed fact; history append-only.                                 | No; review lacks candidate_id.                              |
| Role evidence ↔ role/fact                   | FKs allow cross-candidate fact.                               | Trigger compares role and fact owner.                                                                                                                   | No; link lacks candidate_id.                                |
| Discovery query ↔ role/workflow             | FKs allow other candidate's optional role/workflow.           | UNIQUE `(candidate_id,role_id)` and `(candidate_id,workflow_run_id)` targets; composite optional FKs from query.                                        | Yes.                                                        |
| Listing ↔ query/source                      | Query and source can disagree.                                | UNIQUE `(query_id,source_id)` on query; composite optional FK from listing.                                                                             | Yes.                                                        |
| Job match ↔ analysis                        | Analysis could refer to another job.                          | UNIQUE `(job_id,analysis_id)` target; composite FK from match.                                                                                          | Yes.                                                        |
| Match fact ↔ match/fact owner               | Separate FKs allow wrong candidate.                           | Trigger compares match.candidate_id and fact.candidate_id.                                                                                              | No; link lacks candidate_id.                                |
| Application document ↔ application/document | Another candidate's document could attach.                    | Trigger compares application and document owners.                                                                                                       | No; link lacks candidate_id.                                |
| Application answer ↔ source fact            | Optional source fact could belong to another candidate.       | Trigger compares owners when source_fact_id is non-NULL.                                                                                                | No; answer lacks candidate_id.                              |
| Approval actor ↔ application                | User FK checks existence only.                                | Trigger joins application→profile and requires actor owns profile; service also authorizes authenticated action.                                        | No; approval lacks candidate_id.                            |
| Follow-up approval actor ↔ application      | User FK does not connect actor through message/application.   | Trigger joins approval→message→application→profile; verify actor ownership.                                                                             | No; no candidate_id.                                        |
| Approval batch ↔ application                | Independent FKs permit different candidates.                  | Trigger compares batch candidate and application candidate; batch remains grouping only.                                                                | No; approval lacks candidate_id.                            |
| Submission ↔ approval/application           | Composite same-application FK is present.                     | UNIQUE `(application_id,approval_id)` target and composite FK; transaction/trigger also verifies approved, valid, current snapshot and duplicate state. | Yes for parent; currentness needs lock/trigger.             |
| Status event/evidence/application           | Direct parent FKs present.                                    | Keep direct FKs; projection+event+evidence transaction; prohibit history mutation.                                                                      | Direct FK.                                                  |
| Agent activity ↔ workflow/agent             | Independent FKs permit cross-workflow run.                    | UNIQUE `(workflow_run_id,agent_run_id)` target and composite optional FK.                                                                               | Yes.                                                        |
| Budget reservation ↔ candidate/workflow     | Independent FKs permit mismatched owners.                     | UNIQUE `(candidate_id,workflow_run_id)` target and composite FK.                                                                                        | Yes.                                                        |
| Model usage ↔ candidate/workflow/agent      | FKs permit candidate/workflow or agent/workflow mismatch.     | Composite candidate/workflow FK; UNIQUE workflow/agent target and composite optional agent FK.                                                          | Yes.                                                        |
| Automation permission ↔ candidate/version   | Candidate FK alone does not enforce version/lifecycle.        | Candidate FK and version UNIQUE; preserve versioned history. State-transition and immutability enforcement require D-23 resolution.                     | Direct owner; lifecycle trigger only after D-23 resolution. |
| Consent ↔ account/history                   | Account FK does not enforce lifecycle.                        | Direct FK; preserve consent records as history. Revocation and re-consent semantics, including immutability enforcement, require D-23 resolution.       | Direct owner FK.                                            |
| Audit actor ↔ candidate                     | Independent FKs permit unrelated user/candidate pair.         | UNIQUE `(candidate_id,user_id)` on profile + composite optional audit FK; `entity_id` remains polymorphic.                                              | Yes; nullable candidate uses MATCH SIMPLE.                  |

## 17. Integrity, immutability, and concurrency

### 17.1 Facts and master documents

`candidate_fact.parse_run_id` stays required. A correction inserts a new fact preserving the source parse run and links to the prior fact through same-candidate `supersedes_fact_id`; review history records action/reviewer and before/after/resulting fact as available. Only confirmed facts are downstream-eligible; rejected facts cannot silently re-enter. Triggers/permissions prevent rewriting fact history. User facts without parse provenance would require approved ERD change; do not add a column or make parse_run nullable.

A partial UNIQUE ensures at most one current master; a CHECK requires its declared type/immutable flag. The flag is not protection. Runtime roles cannot mutate protected document content; trigger rejects protected updates/deletes. Use versioned object storage. Replacement creates new bytes and a new document row; atomically verifies object/hash, switches the current flag, retains prior bytes/history, and never overwrites the master. Tailored docs remain separate derivatives. Verify at least one current master at onboarding completion; an every-commit trigger is blocked by D-01 because sign-in precedes upload.

### 17.2 Application snapshot, approval, duplicate check, submission

Snapshots are immutable. Composite FK binds approval to snapshot of same application; trigger/serialized transaction also verifies current snapshot, valid approved decision and owner. Material edits lock application, insert new snapshot, invalidate older approvals atomically.

Before external send, lock application row and verify current snapshot approval, no invalidation, clear duplicate status and no unresolved/uncertain attempt. Candidate/job UNIQUE is the hard duplicate guard; no override. Insert attempt with unique idempotency key and attempt number, commit before external I/O; never hold a DB transaction across browser/network activity. Record evidence/outcome in short transactions. Uncertain outcomes block blind retries. `application_status` stays NULL until reliable evidence supports a PRD status; transport success alone does not establish employer receipt. D-16 blocks the pre-I/O status mapping; do not invent `in_progress`.

### 17.3 Follow-up

Approval binds exact `(message_id,content_hash)` and is checked immediately before sending. Message content/hash is immutable; edit creates a new message and requires new approval. D-17 blocks unsafe failure/uncertain retry implementation because the ERD has no follow-up attempt/idempotency entity or lifecycle. Do not invent one.

### 17.4 Budget and usage

Cap is aggregate per candidate across workflows/providers/models; no per-provider cap. Lock the candidate's `budget_setting` row with `SELECT ... FOR UPDATE` while calculating remaining budget and inserting reservation. Include open reservations and settled actual spend for the configured period. Settle actual cost once, release unused reservation once, reconcile with usage records without double-counting. Currency must match or be converted under explicit policy. D-19 blocks charging until currency, period/timezone/reset, expiry/recovery, refunds/taxes and rounding are decided. Do not silently expire in-flight work or overspend.

### 17.5 Privacy, consent, notifications, audit

Keep only ERD notification entity; PRD alerts do not authorize new delivery/tracking tables. Preserve consent records and versioned permission rows as history, but do not assume their lifecycle is fully defined: D-23 must settle revocation, re-consent, re-grant, current-state derivation and immutability enforcement before implementation. Do not introduce a separate history entity without an approved ERD change. Restrict excerpts, answers, snapshots, checkpoints and audit data. Never place credentials, tokens, passwords or raw resume bytes in JSON/log fields. `RESTRICT` prevents accidental deletion, not legal erasure. D-22/D-23 block destructive purge and ambiguous permission-current-state logic.

## 18. Migration dependencies and later test strategy

No migration is included. The v1.1 dependency order remains valid with these enforcement steps:

1. Provision PostgreSQL/roles; confirm production major, privileges and backups. PostgreSQL 16 is the local target. Do not add vector DDL before D-25.
2. `user_account`, `candidate_profile`, then account/profile alternate keys and selected ownership targets. Apply D-01 interpretation.
3. `candidate_document`, same-candidate alternate/self-FK and master partial unique/check; then `resume_parse_run`, `candidate_fact` and supersession keys/FK, evidence and review. Add ownership triggers after their parents exist.
4. Preferences, work authorization, location, roles/evidence; source catalog and candidate source settings.
5. `workflow_run`, then agent run, checkpoints and activities; build workflow composite targets.
6. Discovery query, job, listings, snapshots, analyses and matches; add source/query/job-analysis alternate targets and triggers.
7. Application and duplicate checks, application documents/answers, snapshots; enforce candidate/job unique pair.
8. Approval batch, application approvals, submission attempts, status events/evidence, follow-up messages/approvals; create snapshot/approval composite targets before downstream FKs. Keep unapproved vocab checks out.
9. Budget setting, reservations and usage after workflow targets; enable locking/settlement before paid work.
10. Notifications, privacy, permissions, consent and audit; install history/immutability triggers and runtime grants before writes.

Create alternate UNIQUE targets before dependent composite FKs and tables before self-FKs. Add triggers only after dependencies exist. Use deferred constraints only when transaction boundaries satisfy their participation semantics. Runtime write grants follow immutability controls. Use staged `NOT VALID`/validation for populated databases after data review. Do not generate migrations from unapproved checks.

Later tests must use PostgreSQL for partial indexes, composite FKs, NULL matching, JSONB and row locking; SQLite is not equivalent. Test all ownership mismatch cases from section 16; resume/snapshot/fact immutability; onboarding/master replacement; verified-fact gates; approval invalidation races; duplicate blocking; uncertain retry prevention; idempotency collisions; no transaction during network I/O; concurrent budget reservations and one-time settlement; consent/permission history and retention. Migration tests compare metadata with the 45 approved entities/358 attributes and reject extra logical objects.

## 19. Readiness and implementation blockers

This is a reconciled design, **not a ready-to-apply migration**. Affected implementation is blocked by: product-facing catalogs (D-03); any database-level at-least-one-master enforcement beyond the recommended onboarding-completion invariant (D-01); job canonicalization (D-11); approval/batch transitions (D-15); safe pre-I/O submission-attempt status (D-16); follow-up outcome/retry recording (D-17); work-authorization verification (D-18); currency and budget-period semantics (D-19); match-score scale (D-20); retention/deletion (D-22); permission lifecycle (D-23); and production Postgres/pgvector operations (D-25). Embedding features are blocked until model/dimension are selected. Independent A/B relationships can be prepared after schema-owner review; unresolved proposals remain out of migrations.

## 20. Final ERD/PRD reconciliation and change log

### 20.1 Independent ERD inventory

The ERD Mermaid entity blocks and v1.2 table field rows were independently parsed and compared by exact entity and attribute names:

| Measure                         | ERD | v1.2 | Difference |
| ------------------------------- | --: | ---: | ---------: |
| Entities / table definitions    |  45 |   45 |          0 |
| Attributes / field rows         | 358 |  358 |          0 |
| Relationships / crosswalk edges |  72 |   72 |          0 |

Exact-name comparison: missing entities 0; extra entities 0; missing attributes 0; added attributes 0; renamed attributes 0. Every ERD edge is represented with optional FK/cardinality preserved. No new logical relationship or vector attribute has been added.

### 20.2 PRD reconciliation

The six-page approved PRD text was extracted and reviewed with the ERD. v1.2 preserves resume-led onboarding; individual candidate-fact review; no fabricated or silently promoted facts; immutable master; permitted sources and source provenance; canonical vacancy deduplication; explainable fit and medium matches; truthful tailored documents; clarification for mandatory/consequential unknowns; individual and bulk per-application snapshot approvals; no unapproved external action; strict duplicate blocking; evidence-backed lifecycle status; bounded recoverable workflows and pause/resume/cancel; candidate budget cap/pause/no overspend; privacy controls; summary/critical notifications; audit history. Interview Preparation and Offer Negotiation agents remain excluded. No additional application lifecycle status is invented.

### 20.3 Audit counts and change log

- **Table definitions audited:** 45. Attribute rows audited: 358.
- **Checks and allowed values audited:** v1.1 contains 21 table-level `Checks` clauses and 7 inline `CHECK in` declarations (28 CHECK source locations). Every enumerated/catalog note, numeric range, pattern, JSON-shape rule, unique proposal and database default across the 45 table definitions was also classified in sections 13–14. Active status/value checks are limited to explicitly exhaustive source lists; “at least/includes” lists are not closed.
- **Material contradictions found and corrected:** 11: (1) withdrawn checks remained in table definitions; (2) document types said “minimum” but were treated as exhaustive; (3) required “at least/includes” values were treated as closed catalogs; (4) unapproved hash/email/default choices appeared settled; (5) at-most-one master was blurred with at-least-one; (6) exact account/profile/master participation did not address onboarding timing; (7) URL uniqueness assumed an unspecified normalizer; (8) table status/value proposals contradicted global withdrawal language; (9) attempt had no approved pre-I/O state; (10) budget amount/reset/currency/expiry semantics were assumed; (11) follow-up outcome/retry recording lacked an ERD representation. Resolved technical presentation is corrected; unresolved decisions are in section 15.
- **Approval decisions:** 28 unique decisions are registered (D-01–D-28). 10 decisions require resolution by their designated owners before the affected behavior or implementation is finalized: D-03, D-15, D-16, D-17, D-18, D-19, D-20, D-22, D-23, and D-26. Ownership is not exclusively product/legal: it includes product, engineering safety, finance, and legal input as specified in the decision register. D-01 recommends an engineering onboarding-completion invariant consistent with the PRD; product approval is needed only if onboarding behavior changes. Other entries are conditional product approvals or engineering/security/operations choices; the table states which. No item was silently decided.
- **Change log:** v1.2 is a new audited version. It preserves v1.1's useful physical table/relationship detail; removes unapproved rules from active CHECK clauses; classifies defaults, formats, ranges, status catalogs, uniqueness and JSON proposals; consolidates open decisions; and states cross-owner enforcement and implementation blockers. v1.0 and v1.1 are unchanged. No code, DDL, models, migrations, tests, Docker changes, commits or pushes were created.
