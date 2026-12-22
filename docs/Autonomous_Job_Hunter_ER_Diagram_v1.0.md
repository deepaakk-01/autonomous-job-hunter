# Autonomous Job Hunter AI --- Final Entity Relationship Diagram

**Document:** ER Diagram v1.0\
**Product baseline:** Approved PRD v1.2.0\
**Status:** Proposed final ERD for review and database-design handoff\
**Purpose:** This is the authoritative logical data model to give Codex.
Codex must derive the physical database design from this ERD without
silently changing its entities, attributes, or relationships.

## Instructions for Codex

1.  Treat this ERD as the source of truth for database structure.
2.  Do not add, remove, rename, or reinterpret entities, attributes, or
    relationships without first documenting the issue and asking for
    approval.
3.  Produce the physical database design in
    `docs/Database_Design_v1.0.md`, including PostgreSQL types,
    nullability, PKs, FKs, unique constraints, check constraints,
    indexes, deletion rules, and migration order.
4.  Preserve the approved PRD v1.2.0 behaviours: verified candidate
    facts, immutable master resume, job-source provenance, truthful
    tailored documents, snapshot-bound human approvals, duplicate
    prevention, uncertain-submission safety, auditable status history,
    bounded agent workflows, budget caps, and permission/consent
    history.
5.  Where a physical detail is intentionally not fixed by this logical
    ERD (for example, the exact pgvector dimension), record it as a
    pending implementation decision. Do not guess.

## Modeling conventions

-   Entity and attribute names use `snake_case`.
-   Every `*_id` marked `PK` is the entity primary key. Unless the
    physical design justifies otherwise, use UUID identifiers.
-   `FK` means foreign key; `UK` means unique business key or unique
    constraint.
-   Timestamps are stored in UTC.
-   Statuses are represented as constrained values in the physical
    design; exact values are listed where important below.
-   JSONB is reserved for genuinely flexible payloads/snapshots, not as
    a substitute for relational links.
-   File bytes live in controlled object/file storage. The database
    stores `storage_key` and metadata.
-   The pgvector extension is part of the approved PostgreSQL stack.
    Physical embedding columns and dimensions must be finalized when the
    embedding model/dimension is selected.

## Complete ER diagram

``` mermaid
erDiagram
    USER_ACCOUNT {
        uuid user_id PK
        string email UK
        string password_hash
        string account_status
        timestamp created_at
        timestamp updated_at
    }

    CANDIDATE_PROFILE {
        uuid candidate_id PK
        uuid user_id FK,UK
        string country_code
        string linkedin_url
        string github_url
        int profile_version
        timestamp created_at
        timestamp updated_at
    }

    CANDIDATE_DOCUMENT {
        uuid document_id PK
        uuid candidate_id FK
        uuid parent_document_id FK
        string document_type
        string storage_key UK
        string file_hash
        string mime_type
        string document_status
        boolean is_current_master
        boolean is_immutable
        timestamp created_at
    }

    RESUME_PARSE_RUN {
        uuid parse_run_id PK
        uuid document_id FK
        string parser_version
        string status
        timestamp started_at
        timestamp completed_at
        string error_code
        string error_message
    }

    CANDIDATE_FACT {
        uuid fact_id PK
        uuid candidate_id FK
        uuid parse_run_id FK
        uuid supersedes_fact_id FK
        string fact_type
        json fact_value
        string verification_status
        timestamp created_at
    }

    FACT_EVIDENCE {
        uuid evidence_id PK
        uuid fact_id FK
        uuid document_id FK
        string evidence_type
        int page_number
        string excerpt
        timestamp created_at
    }

    CANDIDATE_FACT_REVIEW {
        uuid review_id PK
        uuid fact_id FK
        uuid reviewed_by_user_id FK
        uuid resulting_fact_id FK
        string action
        json previous_value
        json new_value
        string review_note
        timestamp reviewed_at
    }

    CANDIDATE_PREFERENCE {
        uuid preference_id PK
        uuid candidate_id FK
        string preference_type
        json preference_value
        boolean is_active
        timestamp created_at
        timestamp updated_at
    }

    CANDIDATE_WORK_AUTHORIZATION {
        uuid authorization_id PK
        uuid candidate_id FK
        string country_code
        string authorization_type
        string verification_status
        string verification_source
        date valid_from
        date valid_until
        string notes
        timestamp created_at
        timestamp updated_at
    }

    CANDIDATE_LOCATION_PREFERENCE {
        uuid location_preference_id PK
        uuid candidate_id FK
        string scope
        string country_code
        string work_mode
        boolean relocation_allowed
        int priority
        timestamp created_at
        timestamp updated_at
    }

    ROLE_SUGGESTION {
        uuid role_id PK
        uuid candidate_id FK
        int based_on_profile_version
        string role_title
        json suggested_search_terms
        string reasoning
        decimal confidence
        string status
        timestamp created_at
        timestamp updated_at
    }

    ROLE_SUGGESTION_EVIDENCE {
        uuid role_id PK,FK
        uuid fact_id PK,FK
        string evidence_reason
    }

    JOB_SOURCE {
        uuid source_id PK
        string source_key UK
        string source_name
        string source_type
        string access_method
        string terms_url
        boolean is_enabled
        timestamp created_at
        timestamp updated_at
    }

    CANDIDATE_SOURCE_SETTING {
        uuid setting_id PK
        uuid candidate_id FK
        uuid source_id FK
        boolean is_enabled
        json permissions
        timestamp updated_at
    }

    DISCOVERY_QUERY {
        uuid query_id PK
        uuid workflow_run_id FK
        uuid candidate_id FK
        uuid source_id FK
        uuid role_id FK
        string search_query
        string status
        int result_count
        timestamp executed_at
        string error_code
        string error_message
    }

    JOB {
        uuid job_id PK
        string canonical_key UK
        string company_name
        string job_title
        string description
        string location_text
        string country_code
        string work_mode
        string employment_type
        string seniority
        string listing_status
        timestamp posted_at
        timestamp deadline_at
        timestamp created_at
        timestamp updated_at
    }

    JOB_SOURCE_LISTING {
        uuid listing_id PK
        uuid job_id FK
        uuid source_id FK
        uuid query_id FK
        string external_job_id
        string source_url
        string source_description
        string source_status
        string listing_hash
        timestamp first_seen_at
        timestamp last_seen_at
    }

    JOB_LISTING_SNAPSHOT {
        uuid listing_snapshot_id PK
        uuid listing_id FK
        string content_hash
        string source_description
        json observed_metadata
        timestamp observed_at
    }

    DISCOVERY_QUERY_LISTING {
        uuid query_id PK,FK
        uuid listing_id PK,FK
        uuid source_id FK
        uuid listing_snapshot_id FK
    }

    JOB_LISTING_VERIFICATION {
        uuid verification_id PK
        uuid listing_id FK
        uuid listing_snapshot_id FK
        timestamp checked_at
        string outcome
        json evidence
    }

    JOB_ANALYSIS {
        uuid analysis_id PK
        uuid job_id FK
        uuid listing_snapshot_id FK
        int analysis_version
        json analysis_configuration
        string configuration_hash
        json requirements
        json eligibility
        string analysis_status
        string model_provider
        string model_name
        timestamp analyzed_at
    }

    JOB_REQUIREMENT_REVIEW {
        uuid review_id PK
        uuid candidate_id FK
        uuid job_id FK
        uuid listing_snapshot_id FK
        string configuration_hash
        integer review_version
        uuid reviewed_by_user_id FK
        datetime reviewed_at
        string review_status
        json review_evidence
        integer edit_version
    }

    JOB_MATCH {
        uuid match_id PK
        uuid candidate_id FK
        uuid job_id FK
        uuid analysis_id FK
        uuid review_id FK
        int profile_version
        string candidate_fact_snapshot_hash
        decimal match_score
        string eligibility_status
        json score_breakdown
        json matched_skills
        json missing_skills
        json match_reasons
        timestamp evaluated_at
    }

    JOB_MATCH_FACT {
        uuid match_id PK,FK
        uuid fact_id PK,FK
        string relation_type
        json evidence_detail
    }

    APPLICATION {
        uuid application_id PK
        uuid candidate_id FK
        uuid job_id FK
        string preparation_status
        string application_status
        string duplicate_check_status
        string application_method
        timestamp prepared_at
        timestamp submitted_at
        timestamp updated_at
    }

    APPLICATION_DUPLICATE_CHECK {
        uuid duplicate_check_id PK
        uuid application_id FK
        string check_status
        string check_method
        json evidence_details
        timestamp checked_at
        timestamp resolved_at
    }

    APPLICATION_DOCUMENT {
        uuid application_document_id PK
        uuid application_id FK
        uuid document_id FK
        string purpose
        timestamp attached_at
    }

    APPLICATION_ANSWER {
        uuid answer_id PK
        uuid application_id FK
        uuid source_fact_id FK
        string question_key
        json answer_value
        boolean is_required
        string clarification_status
        timestamp updated_at
    }

    APPLICATION_SNAPSHOT {
        uuid snapshot_id PK
        uuid application_id FK
        int snapshot_version
        string snapshot_hash
        json snapshot_data
        timestamp created_at
    }

    APPROVAL_BATCH {
        uuid batch_id PK
        uuid candidate_id FK
        string batch_status
        timestamp created_at
        timestamp completed_at
    }

    APPLICATION_APPROVAL {
        uuid approval_id PK
        uuid application_id FK
        uuid snapshot_id FK
        uuid batch_id FK
        uuid approved_by_user_id FK
        string decision
        timestamp decided_at
        timestamp invalidated_at
        string invalidation_reason
    }

    SUBMISSION_ATTEMPT {
        uuid attempt_id PK
        uuid application_id FK
        uuid approval_id FK
        string idempotency_key UK
        int attempt_number
        string attempt_status
        json outcome_details
        timestamp started_at
        timestamp completed_at
    }

    APPLICATION_STATUS_EVENT {
        uuid event_id PK
        uuid application_id FK
        string old_status
        string new_status
        string event_source
        timestamp changed_at
    }

    STATUS_EVIDENCE {
        uuid evidence_id PK
        uuid event_id FK
        string evidence_type
        string source_url
        string content_hash
        string evidence_excerpt
        timestamp captured_at
    }

    FOLLOW_UP_MESSAGE {
        uuid message_id PK
        uuid application_id FK
        string message_content
        string content_hash
        string sending_status
        timestamp created_at
        timestamp sent_at
    }

    FOLLOW_UP_APPROVAL {
        uuid follow_up_approval_id PK
        uuid message_id FK
        uuid approved_by_user_id FK
        string decision
        string approved_content_hash
        timestamp decided_at
    }

    WORKFLOW_RUN {
        uuid workflow_run_id PK
        uuid candidate_id FK
        string workflow_type
        string status
        timestamp started_at
        timestamp completed_at
        string error_code
        string error_message
        json discovery_context
    }

    AGENT_RUN {
        uuid agent_run_id PK
        uuid workflow_run_id FK
        string agent_name
        string status
        int retry_count
        timestamp started_at
        timestamp completed_at
        string error_code
    }

    WORKFLOW_CHECKPOINT {
        uuid checkpoint_id PK
        uuid workflow_run_id FK
        int sequence_number
        json checkpoint_data
        timestamp created_at
    }

    AGENT_ACTIVITY_EVENT {
        uuid activity_id PK
        uuid workflow_run_id FK
        uuid agent_run_id FK
        string event_type
        string message
        json details
        timestamp created_at
    }

    BUDGET_SETTING {
        uuid budget_id PK
        uuid candidate_id FK,UK
        decimal budget_cap
        string currency
        string reset_period
        date period_start
        date period_end
        timestamp updated_at
    }

    BUDGET_RESERVATION {
        uuid reservation_id PK
        uuid candidate_id FK
        uuid workflow_run_id FK
        decimal reserved_amount
        decimal actual_amount
        string currency
        string reservation_status
        timestamp created_at
        timestamp settled_at
    }

    MODEL_USAGE_RECORD {
        uuid usage_id PK
        uuid candidate_id FK
        uuid workflow_run_id FK
        uuid agent_run_id FK
        string provider
        string model
        int input_tokens
        int output_tokens
        decimal cost
        string currency
        timestamp created_at
    }

    NOTIFICATION {
        uuid notification_id PK
        uuid candidate_id FK
        string notification_type
        string title
        string message
        boolean is_read
        timestamp created_at
        timestamp read_at
    }

    CANDIDATE_PRIVACY_SETTING {
        uuid privacy_setting_id PK
        uuid candidate_id FK,UK
        int retention_days
        boolean allow_profile_processing
        boolean allow_document_storage
        timestamp updated_at
    }

    AUTOMATION_PERMISSION {
        uuid permission_id PK
        uuid candidate_id FK
        string permission_type
        string permission_scope
        boolean is_granted
        int permission_version
        timestamp granted_at
        timestamp revoked_at
    }

    USER_CONSENT {
        uuid consent_id PK
        uuid user_id FK
        string consent_type
        string policy_version
        timestamp accepted_at
        timestamp revoked_at
    }

    AUDIT_LOG {
        uuid audit_id PK
        uuid user_id FK
        uuid candidate_id FK
        string action_type
        string entity_type
        uuid entity_id
        json action_details
        timestamp created_at
    }

    USER_ACCOUNT ||--|| CANDIDATE_PROFILE : owns
    USER_ACCOUNT ||--o{ CANDIDATE_FACT_REVIEW : performs
    USER_ACCOUNT ||--o{ APPLICATION_APPROVAL : approves
    USER_ACCOUNT ||--o{ FOLLOW_UP_APPROVAL : approves
    USER_ACCOUNT ||--o{ USER_CONSENT : gives
    USER_ACCOUNT ||--o{ AUDIT_LOG : generates

    CANDIDATE_PROFILE ||--o{ CANDIDATE_DOCUMENT : owns
    CANDIDATE_DOCUMENT o|--o{ CANDIDATE_DOCUMENT : derives_from
    CANDIDATE_DOCUMENT ||--o{ RESUME_PARSE_RUN : parsed_by
    RESUME_PARSE_RUN ||--o{ CANDIDATE_FACT : extracts
    CANDIDATE_PROFILE ||--o{ CANDIDATE_FACT : has
    CANDIDATE_FACT o|--o{ CANDIDATE_FACT : supersedes
    CANDIDATE_FACT ||--o{ FACT_EVIDENCE : supported_by
    CANDIDATE_DOCUMENT ||--o{ FACT_EVIDENCE : source_document
    CANDIDATE_FACT ||--o{ CANDIDATE_FACT_REVIEW : reviewed_in
    CANDIDATE_FACT o|--o{ CANDIDATE_FACT_REVIEW : results_in
    CANDIDATE_PROFILE ||--o{ CANDIDATE_PREFERENCE : sets
    CANDIDATE_PROFILE ||--o{ CANDIDATE_WORK_AUTHORIZATION : declares
    CANDIDATE_PROFILE ||--o{ CANDIDATE_LOCATION_PREFERENCE : prefers
    CANDIDATE_PROFILE ||--o{ ROLE_SUGGESTION : receives
    ROLE_SUGGESTION ||--o{ ROLE_SUGGESTION_EVIDENCE : supported_by
    CANDIDATE_FACT ||--o{ ROLE_SUGGESTION_EVIDENCE : supports

    CANDIDATE_PROFILE ||--o{ CANDIDATE_SOURCE_SETTING : configures
    JOB_SOURCE ||--o{ CANDIDATE_SOURCE_SETTING : configured_for
    CANDIDATE_PROFILE ||--o{ DISCOVERY_QUERY : initiates
    JOB_SOURCE ||--o{ DISCOVERY_QUERY : executes_on
    ROLE_SUGGESTION o|--o{ DISCOVERY_QUERY : informs
    WORKFLOW_RUN o|--o{ DISCOVERY_QUERY : contains
    DISCOVERY_QUERY o|--o{ JOB_SOURCE_LISTING : first_discovered
    DISCOVERY_QUERY ||--o{ DISCOVERY_QUERY_LISTING : records
    JOB_SOURCE_LISTING ||--o{ DISCOVERY_QUERY_LISTING : observed_by
    JOB_LISTING_SNAPSHOT ||--o{ DISCOVERY_QUERY_LISTING : captured_as
    JOB_SOURCE ||--o{ DISCOVERY_QUERY_LISTING : verifies_source
    JOB_SOURCE ||--o{ JOB_SOURCE_LISTING : publishes
    JOB ||--o{ JOB_SOURCE_LISTING : represented_by
    JOB_SOURCE_LISTING ||--o{ JOB_LISTING_SNAPSHOT : observed_as
    JOB_SOURCE_LISTING ||--o{ JOB_LISTING_VERIFICATION : checked_as
    JOB_LISTING_SNAPSHOT ||--o{ JOB_LISTING_VERIFICATION : verified_version
    JOB_LISTING_SNAPSHOT ||--o{ JOB_ANALYSIS : analyzed_version
    JOB ||--o{ JOB_ANALYSIS : analyzed_in
    CANDIDATE_PROFILE ||--o{ JOB_MATCH : receives
    JOB ||--o{ JOB_MATCH : matched_to
    CANDIDATE_PROFILE ||--o{ JOB_REQUIREMENT_REVIEW : owns
    USER_ACCOUNT ||--o{ JOB_REQUIREMENT_REVIEW : reviews
    JOB ||--o{ JOB_REQUIREMENT_REVIEW : reviewed_for
    JOB_LISTING_SNAPSHOT ||--o{ JOB_REQUIREMENT_REVIEW : reviewed_version
    JOB_ANALYSIS o|--o{ JOB_MATCH : evaluated_against
    JOB_REQUIREMENT_REVIEW o|--o{ JOB_MATCH : evaluated_against
    JOB_MATCH ||--o{ JOB_MATCH_FACT : explained_by
    CANDIDATE_FACT ||--o{ JOB_MATCH_FACT : contributes

    CANDIDATE_PROFILE ||--o{ APPLICATION : creates
    JOB ||--o{ APPLICATION : applied_for
    APPLICATION ||--o{ APPLICATION_DUPLICATE_CHECK : checked_by
    APPLICATION ||--o{ APPLICATION_DOCUMENT : uses
    CANDIDATE_DOCUMENT ||--o{ APPLICATION_DOCUMENT : attached_as
    APPLICATION ||--o{ APPLICATION_ANSWER : contains
    CANDIDATE_FACT o|--o{ APPLICATION_ANSWER : source_for
    APPLICATION ||--o{ APPLICATION_SNAPSHOT : versioned_as
    CANDIDATE_PROFILE ||--o{ APPROVAL_BATCH : groups
    APPROVAL_BATCH o|--o{ APPLICATION_APPROVAL : groups_approvals
    APPLICATION ||--o{ APPLICATION_APPROVAL : receives
    APPLICATION_SNAPSHOT ||--o{ APPLICATION_APPROVAL : authorizes
    APPLICATION_APPROVAL ||--o{ SUBMISSION_ATTEMPT : permits
    APPLICATION ||--o{ SUBMISSION_ATTEMPT : submitted_through
    APPLICATION ||--o{ APPLICATION_STATUS_EVENT : status_history
    APPLICATION_STATUS_EVENT ||--o{ STATUS_EVIDENCE : evidenced_by
    APPLICATION ||--o{ FOLLOW_UP_MESSAGE : has
    FOLLOW_UP_MESSAGE ||--o{ FOLLOW_UP_APPROVAL : approved_through

    CANDIDATE_PROFILE ||--o{ WORKFLOW_RUN : runs
    WORKFLOW_RUN ||--o{ AGENT_RUN : contains
    WORKFLOW_RUN ||--o{ WORKFLOW_CHECKPOINT : checkpoints
    WORKFLOW_RUN ||--o{ AGENT_ACTIVITY_EVENT : logs
    AGENT_RUN o|--o{ AGENT_ACTIVITY_EVENT : emits
    CANDIDATE_PROFILE ||--o| BUDGET_SETTING : configures
    CANDIDATE_PROFILE ||--o{ BUDGET_RESERVATION : reserves
    WORKFLOW_RUN ||--o{ BUDGET_RESERVATION : consumes_budget
    CANDIDATE_PROFILE ||--o{ MODEL_USAGE_RECORD : incurs
    WORKFLOW_RUN ||--o{ MODEL_USAGE_RECORD : records_usage
    AGENT_RUN o|--o{ MODEL_USAGE_RECORD : generates_usage
    CANDIDATE_PROFILE ||--o{ NOTIFICATION : receives

    CANDIDATE_PROFILE ||--o| CANDIDATE_PRIVACY_SETTING : configures
    CANDIDATE_PROFILE ||--o{ AUTOMATION_PERMISSION : grants_or_revokes
    USER_ACCOUNT ||--o{ USER_CONSENT : records
    CANDIDATE_PROFILE o|--o{ AUDIT_LOG : relates_to
```

## Important lifecycle values and invariants

### Candidate facts

-   `verification_status`: `pending`, `confirmed`, `rejected`.
-   Facts are evidence-backed. A correction creates a new fact and links
    it through `supersedes_fact_id`; do not overwrite the historical
    fact.
-   A rejected fact must not silently re-enter the usable profile.
    Re-extraction/reconsideration must preserve the rejection history
    and be explicit.
-   `CANDIDATE_FACT_REVIEW.action`: `confirm`, `correct`, `reject`.
-   `resulting_fact_id` is populated when a correction creates a
    replacement fact.

### Documents

-   `document_type` includes at minimum `master_resume`,
    `tailored_resume`, `cover_letter`, `other`.
-   Exactly one current master resume per candidate. The current master
    is immutable. A replacement master is a new document record; retain
    the old document history.
-   Tailored resumes and cover letters are separate derived documents
    linked through `parent_document_id`.
-   `storage_key` points to secured external storage; do not store raw
    file bytes in PostgreSQL.

### Location and work authorization

-   `CANDIDATE_LOCATION_PREFERENCE.scope` distinguishes at least
    `specific_country` and `worldwide_remote`.
-   `country_code` is required for `specific_country` and null for
    `worldwide_remote`.
-   `work_mode` distinguishes `onsite`, `hybrid`, `remote`.
-   `relocation_allowed` describes willingness to relocate; it does not
    grant work authorization.
-   `CANDIDATE_WORK_AUTHORIZATION` records authorization by country and
    must distinguish candidate-declared information from verified
    information. A remote preference must never be treated as worldwide
    legal work authorization.

### Job discovery and provenance

-   A `JOB_REQUIREMENT_REVIEW` belongs to one candidate and the owning
    account, a canonical job, an immutable listing snapshot, and one
    extraction configuration. The lifecycle is `draft` → `validated`.
    Validated versions are immutable. A `JOB_MATCH` references exactly
    one completed automatic analysis or validated review. A reviewed
    match must have the same candidate and canonical job as its review.

-   `JOB` is the canonical deduplicated job record.
-   `JOB_SOURCE_LISTING` preserves each source-specific listing,
    external ID, URL, source status, and source description.
-   `JOB_LISTING_SNAPSHOT` preserves changes observed in a source
    listing over time.
-   Phase 3B uses `JOB_SOURCE_LISTING.query_id` as immutable optional
    first-discovery provenance. `DISCOVERY_QUERY_LISTING` records each
    subsequent query/listing observation against the exact snapshot. Its
    composite references enforce query/listing source and snapshot ownership.
-   A `job_discovery` workflow carries `discovery_context` with the
    profile version and role-plan digest. Current candidate/job associations
    are derived from candidate-owned observations for that context and
    deduplicated by canonical job. Historical runs remain separately accessible.
-   Enforce source-level uniqueness for external IDs where present;
    prevent duplicate listing URLs per source where appropriate.
-   `JOB_ANALYSIS` is versioned. A changed job description or materially
    changed requirements must result in a new analysis version.
-   Phase 3D.1 binds each completed public analysis to the exact immutable
    listing snapshot and versioned extraction configuration. Global public
    requirements and prerequisites are separate from candidate comparisons.
    `JOB_LISTING_VERIFICATION` records append-only source checks tied to the
    exact observed snapshot. Candidate ownership is established through saved
    discovery observations before verification or evidence retrieval.
-   `JOB_MATCH` records which profile version, fact snapshot, and automatic
    analysis or candidate-owned reviewed version were used. Policy version, UTC evaluation day and role-evidence
    fingerprint are stored in the existing score breakdown. Scored matches
    use the approved v1.0 eligibility and relevance policy.
    `JOB_MATCH_FACT` provides relational
    traceability to facts behind the match.

### Applications, approvals, and submission safety

-   `APPLICATION.preparation_status` is internal workflow state;
    `application_status` is the externally tracked application
    lifecycle. Do not mix these two.
-   `application_status` values: `Submitted`, `Application Received`,
    `Under Review`, `Rejected`, `Interview Invited`, `Offer Received`,
    `Offer Accepted`, `Offer Declined`, `Withdrawn`,
    `No Response / Unknown`.
-   `preparation_status` should cover the internal stages needed by the
    implementation, including draft/preparing, ready for approval,
    approved, submitting, submission uncertain, manual handoff, and
    completed.
-   `duplicate_check_status` distinguishes at least `pending`, `clear`,
    `confirmed_duplicate`, and `uncertain`. `uncertain` blocks
    submission until resolved.
-   One candidate must not have multiple active applications for the
    same canonical job. Enforce this with a unique constraint on
    `(candidate_id, job_id)` unless a future approved requirement
    explicitly changes the rule.
-   Every approval is bound to one immutable `APPLICATION_SNAPSHOT`.
    Material changes create a new snapshot and invalidate the old
    approval.
-   A bulk approval batch groups individual application approvals; it
    does not replace per-application snapshot approval.
-   `SUBMISSION_ATTEMPT.attempt_status` includes `success`, `failed`,
    `uncertain`, `manual_handoff`. Never blindly retry an uncertain
    submission.
-   `idempotency_key` prevents duplicate execution of the same
    submission attempt.
-   Follow-up approval is bound to `approved_content_hash`; any content
    change requires a new approval.
-   External submission and follow-up sending always require human
    approval.

### Workflow, budget, and usage

-   Workflow and agent runs are separately tracked. Checkpoints support
    resumability; checkpoints must not duplicate sensitive resume
    content unnecessarily.
-   `AGENT_ACTIVITY_EVENT` is the auditable activity stream used by the
    dashboard.
-   Budget enforcement must use atomic reservations, not just post-hoc
    usage totals. Reserve budget transactionally before model work, then
    settle against actual usage.
-   `MODEL_USAGE_RECORD` captures provider/model, token usage, cost, and
    currency.
-   Reaching the configured budget cap pauses further paid model work;
    no overspend.

### Privacy, permissions, consent, and audit

-   `AUTOMATION_PERMISSION` and `USER_CONSENT` are historical records.
    Revocation must not erase the earlier grant/consent event.
-   `CANDIDATE_PRIVACY_SETTING` stores the current privacy/retention
    configuration; changes must also be auditable.
-   `AUDIT_LOG` records consequential user/system actions, including
    approvals, submission events, permission changes, consent changes,
    and privacy-setting changes.
-   Retention/deletion workflows must respect legal obligations, user
    settings, and evidence required for application history.

## Physical design decisions to resolve in `Database_Design_v1.0.md`

These are not permission to alter the logical ERD. Codex must document
and recommend physical implementations for review:

1.  Exact PostgreSQL types, lengths, nullability, defaults, and checks
    for every attribute.
2.  Unique and partial unique constraints, including one current master
    resume per candidate, one active preference per type if required,
    source external listing identity, and candidate/job application
    uniqueness.
3.  Composite constraints ensuring an approval's snapshot belongs to the
    same application and a submission attempt references an approval for
    that same application.
4.  Indexes for candidate lookups, job discovery, source listing
    deduplication, match ranking, application tracking, activity
    timelines, and budget-period queries.
5.  Deletion and retention policy for each entity, including immutable
    evidence and audit history.
6.  Transaction/locking strategy for budget reservations and submission
    idempotency.
7.  Whether status values use constrained VARCHAR + CHECK constraints or
    another migration-safe representation.
8.  pgvector embedding tables/columns and vector dimensions after the
    embedding model is selected. Do not invent a dimension now.
9.  Security controls for storage keys, resume content, application
    snapshots, and audit data.
10. Migration dependency order and test strategy.

## Scope note

This ERD covers the approved V1 product domains: account and candidate
onboarding, resume/document processing, candidate fact verification,
inferred roles, source-controlled job discovery, canonical jobs and
matching, application preparation and approval, safe submission and
tracking, follow-ups, agent workflows, activity, budgets, notifications,
privacy, permissions, consent, and audit.

It does **not** add the excluded Interview Preparation Agent or Offer
Negotiation Agent. Interview and offer application statuses remain
supported as tracking states.
