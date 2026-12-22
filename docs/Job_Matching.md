# Job matching, eligibility and ranking

Phase 5B implements PRD §3.2–3.3 using the approved `job_match` and `job_match_fact` entities. Migration `0014_job_matching` follows `0013_job_validation`. Matching uses the authenticated candidate's current master and confirmed leaf facts, the owned saved listing and its current completed, configuration-compatible immutable analysis. Comparison and ranking are deterministic and make no provider calls.

Phase 6A.4 adds reviewed matching in `0015_job_requirement_review`. A `POST /api/v1/jobs/match` with one `job_ids` entry and `review_id` compares exactly that validated, compatible version owned by the requester. Omitting `review_id` uses the ordinary automatic analysis path. A draft or stale version cannot fall back to automatic analysis within an explicit reviewed request. The existing policy applies to both. An unresolved mandatory requirement still withholds a score even when the review passed source validation.

The current ranked view chooses one compatible stored assessment per job. A scored reviewed version takes precedence, with the highest scored review version first. An automatic assessment remains the default when no compatible scored review exists. An explicit comparison can reuse an older compatible assessment and mark it historical if a newer scored reviewed version is current. Historical rows retain their exact evidence reference and provenance.

Requirement obligation, logical relationship and candidate evidence are displayed separately. A grounded skill with unclear obligation can show a confirmed match. Individual technologies in an unresolved compound may carry evidence while the compound remains unknown. The scoring policy continues counting ambiguity as unknown.

## D-20 suitability policy v1.0

| Component | Weight | Group assignment |
| --- | ---: | --- |
| Required qualifications | 35 | Mandatory and ambiguous substantive skills and conditions, including work authorization, seniority, geography and internships, unless a category below applies |
| Professional experience | 25 | Professional experience groups, irrespective of priority. Domain-specific duration stays unknown unless the comparator can establish it |
| Education and credentials | 15 | Education and certification groups at either priority |
| Preferred qualifications | 15 | Preferred groups not assigned to professional experience or to education and credentials |
| Career-role relevance | 10 | One job-title comparison. A normalized exact title match to a current suggested role must have links to current confirmed facts. A missing or mismatched title link leaves this component unknown |

Assign each logical group once. Any-of and all-of groups count as a whole. Repeated equivalent groups count once, and contradictory repeats remain uncertain. Illustrative examples cannot establish mandatory terms. A completed, grounded analysis with no groups in a listing-driven category supplies the basis for treating that category as inapplicable. Missing candidate evidence in a listed category remains applicable and unknown. Career-role relevance remains applicable because the saved job has a title.

Normalize weights over applicable components. Score is 100 times the weighted satisfied fraction. Coverage is 100 times the weighted fraction with known outcomes. Both fractions retain unknown groups in their denominators. Compute with Decimal arithmetic and compare exact evidence counts at the 80%, 90% and 100% boundaries before rounding. Scores use two decimal places with half-up rounding. Bands follow the displayed score, with high at 80.00–100.00, medium at 55.00–79.99 and low at 0.00–54.99. Component contributions are rounded separately for display.

For example, a confirmed payroll skill contributes 50.00 points when the applicable weights are 35, 25 and 10. A professional experience component with one of two groups met contributes 17.86, and an evidence-backed career-role title contributes 14.29. The final score is **82.14** at **100.00%** coverage because the engine rounds the full-precision sum. If one of the experience groups is a confirmed mandatory failure, eligibility is ineligible even at that score.

## Eligibility and score gate

A current completed analysis establishes `ineligible` on a supported mandatory failure. `eligible` requires at least one applicable mandatory group and positive evidence for every mandatory group without material ambiguity. Otherwise the decision is `unknown`. Preferred groups cannot make a candidate ineligible. Availability is assessed independently. D-18's work-authorization data and evidence policy is deferred. Authorization remains unknown when applicable without supported evidence.

Final scoring also requires a current candidate snapshot, sufficient substantive mandatory evidence, all mandatory conditions resolved, at least 80% weighted evidence coverage, and no material ambiguity. Missing analyses, old analyses and gated results remain transient previews. A preview against current completed analysis may report ineligibility without a score. Neither empty requirements nor unavailable eligibility evidence count as satisfied.

Rank only current scored results within the same policy, eligibility, availability and coverage cohort. Coverage bands are exactly 100%, 90% to below 100%, and 80% to below 90% using unrounded coverage. Within a cohort the order is score descending, known canonical deadlines ascending before unknown, most recent recorded publication or source update with snapshot observation as fallback, and canonical job UUID. Medium and low matches remain available. The current source adapters may leave deadlines unpopulated.

## Persistence and API

- The database-enforced identity is candidate, canonical job, completed analysis, profile version, SHA-256 of the confirmed snapshot, policy version, UTC evaluation day and SHA-256 of current role evidence. UTC day binds ongoing employment calculations. Profile, listing, analysis configuration, role evidence and evaluation-day changes remove older rows from current ranking while retaining history.
- The database computes the snapshot and role fingerprints. Publication verifies the candidate's ownership, profile inputs, listing snapshot, configuration and date under locks. The expression index enforces uniqueness with required JSON discriminators. Match and evidence rows are append-only. Runtime table access is through scoped functions. The composite job/analysis FK and same-candidate evidence trigger enforce ownership. Foreign keys use `ON DELETE RESTRICT`.
- `score_breakdown` retains policy, coverage, component outcomes, confirmed evidence and the comparison as evaluated. `job_match_fact` aggregates per-requirement links with `supports_requirement`, `documents_explicit_gap`, or `supports_and_documents_explicit_gap` when the same fact has both roles. Unknown comparisons do not create explicit-gap links. The combined role requires `VARCHAR(35)`.
- `POST /api/v1/jobs/match` accepts one to four distinct `job_ids` and returns selected comparisons. Scored results include `suitability`, `eligibility_status`, `match_id`, `assessment_status` and `cohort_rank`. Unscored previews include applicable blockers. The API sends 404 for inaccessible inputs and 409 for detected input changes during evaluation.
- `GET /api/v1/jobs/matches?view=current&offset=0&limit=12` lists ranked current assessments. Use `view=history` for candidate-owned assessments in reverse evaluation order, including their current or historical status. `GET /api/v1/jobs/matches/{match_id}` returns an owned breakdown. All routes require Bearer authentication and successful responses use `Cache-Control: no-store`.

## Run locally on Windows

Configure the existing runtime and migration credentials as documented in [PostgreSQL roles](PostgreSQL_Roles_and_Permissions.md). From the repository root:

```powershell
Push-Location backend
..\.venv312\Scripts\python.exe -m alembic upgrade head
..\.venv312\Scripts\python.exe -m alembic current
Pop-Location
$env:LLM_EXTERNAL_PROCESSING_ENABLED = 'false'
.\.venv312\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

In a separate PowerShell window from the repository root:

```powershell
Set-Location frontend
npm run dev
```

Open the loopback URL printed by Vite, sign in and go to **Job Discovery → Current saved jobs**. Select saved jobs and choose **Compare selected jobs**. A scored result has a score ring, eligibility, cohort rank, breakdown and evidence. Open **Ranked matches** and **Match history**, then sign out and back in to verify persistence. To generate a new public job analysis, use the unchanged [Local Groq pin preflight](AI_Execution.md#local-groq-pin) and existing per-request authorization flow. Where extraction is incomplete or failed, the result remains a preview. Live extraction reliability, broader Internet discovery, career objectives, a professional skill category, D-18 evidence and a reusable backend launcher remain deferred.
