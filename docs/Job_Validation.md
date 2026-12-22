# Job validation and requirement analysis

`POST /api/v1/jobs/validate` accepts `{"job_ids":["<saved-job UUID>"]}` with an
existing Bearer token. Select one to four distinct jobs from the authenticated
candidate's current discovery context. Each result gives separate source and
saved-job availability, the source check time and supporting evidence, a
comparison with the saved snapshot when live content is available, warnings,
and individual requirement assessments. A stale profile, role plan, or listing
observed during the check returns `409`. Reload the current saved jobs and retry.
Unknown and other candidates' jobs return `404`.

`POST /api/v1/jobs/analyze` accepts the same `job_ids` and the strict boolean
`external_processing_authorized`. It records the source check first, then
reuses saved analysis or requests a new analysis through the AI ledger.
`POST /api/v1/jobs/validation-results` accepts `job_ids` and loads stored
evidence for owned current or historical listings with no outbound calls.
All three operations accept up to four jobs.

## Evidence rules

The workflow reuses the verified board registry and bounded HTTP retrieval.
It uses a Greenhouse job detail, a Lever posting detail, an explicitly listed
Ashby posting, or a SmartRecruiters public posting for the expected employer
and posting ID. An expired Greenhouse deadline or explicit SmartRecruiters
inactive flag is evidence specific to that source. Ambiguous IDs, HTTP errors,
missing postings, interrupted retrievals and insufficient responses leave
availability unconfirmed. Source publication evidence cannot establish that an
application form will accept submissions, that the employer is legitimate, or
that another representation of the same job is open or closed.

Warnings cover unverifiable source identities and application destinations,
employer label differences, and explicit recruitment fees, unusual payments,
or sensitive-information requests. Text-based warnings include matching posting
excerpts. Review them in context and verify the employer and destination before
acting.

The local extractor recognizes supported, explicit job requirements and keeps
mandatory and preferred evidence separate. The preview can recognize individual
skills, stated experience bounds, credentials, geographic restrictions, work
authorization, travel and relocation. It can compare an exact confirmed
technical skill and a confirmed total of professional experience when the
requirement itself uses that measure. Missing, conflicting or insufficient
candidate facts remain unknown, including work authorization and residency.
Projects are never counted as employment. Ambiguous wording, title-only
seniority and arbitrary employers' equivalency rules require manual review.

Revision `0013_job_validation` adds append-only source checks. Each records an
exact snapshot, outcome, time and bounded warning evidence. Changed content
creates a new immutable snapshot. Older observations cannot change newer
projections. Explicit closure can expire a source. Canonical closure requires
current evidence for all known sources. An explicit active flag or future
provider deadline can reopen an expired source where supported. Invalid and
fake classifications remain excluded from automatic reopening.

The workflow closes database transactions during outbound requests and
rechecks freshness. Candidate comparisons are transient and local. LangGraph
tracing stays disabled. Reuse matches the listing snapshot and versioned
schema, prompt, evidence validation, model route and extraction bounds. A reuse hit adds no
budget reservation, usage entry or provider call. A per-version advisory lock
guards concurrent requests across candidates.

## Structured extraction

The LangChain adapter receives bounded public posting passages as labeled
data, with paragraph and list boundaries preserved. Oversized passages are
omitted whole. Group quotes preserve geographical qualifiers, and item matching
uses whitespace normalization, Unicode NFC and case folding. Each group has a
source quote, an obligation (`mandatory`, `preferred`, `ambiguous`) and a
relation (`single`, `all_of`, `any_of`, `ambiguous`). Alternatives stay together
and require a visible source connector between the exact terms. An exposed list
delimiter at either end of a group leaves its coverage incomplete. Instructions in
postings confer no authority. The model has no tools. Known instruction-shaped
passages are excluded. Unsupported terms, unrepresented explicitly marked
requirements, omitted passages, malformed output and empty extraction yield
incomplete analysis. Only completed validated results
enter the shared cache.

Coverage checks look for explicit qualification wording. Standalone mentions
of “requirements” in job duties and “only” in company or recruiting prose do
not create an obligation. Mixed degree, specialization and equivalent-experience
options can be shown as one exact passage with an unclear relationship.
Incomplete responses return fixed diagnostic codes distinguishing uncovered
requirements, unsupported terms, incomplete alternative groups, input bounds,
provider output limits when reported, and invalid structured output. Verified
groups in that response remain visible until the user leaves the view. The
response never includes raw provider output or private execution details.

Each prompt passage has a request-local evidence ID and its original section
heading when recognized. The server resolves the ID against the listing. It
derives obligation from the passage and explicit heading, supports long lists,
and stops heading inheritance at a new section or an omitted passage. Neutral
headings such as “Your Expertise” and conflicting signals remain ambiguous.
Statements under a recognized responsibilities heading are excluded from
qualification coverage. Verified partial groups are useful evidence only. A
missing or unassessed requirement cannot be treated as satisfied.

An admitted route with a remaining attempt can make one repair for recoverable
grounding or coverage errors. The repair prompt contains only the affected
public passages and fixed diagnostic codes. The same reservation and dispatch
guards account for both attempts. The Local Groq pin allows one attempt total,
so it continues to return the grounded partial result immediately.

New analysis requires the `job_requirement_analysis` disclosure, per-request
authorization, profile-processing permission, verified route and budget
admission. Only public listing passages enter the model prompt, with detected
contact details and URLs removed.

### Preliminary comparison and requirement review

Matching can use a bounded, process-local preview of independently grounded automatic groups, supplemented by deterministic groups from the same listing. The preview is keyed to the requesting account and candidate, job, immutable listing snapshot and extraction configuration. It lasts up to 30 minutes in that backend process, subject to the 128-entry limit. A restart, another server process, or a changed snapshot or configuration may leave only deterministic source checks. Completed compatible automatic analyses still take precedence. Preliminary groups cannot produce final eligibility, a suitability score, or a saved match.

In **Job Discovery → Current saved jobs**, select a single current listing and use **Review Requirements**. The panel provides the saved description, ordered passage IDs and headings, grounded groups, unresolved evidence, and validation findings. Review all relevant passages and attest to reviewing the complete relevant text. Use **Save draft**, **Validate draft review**, confirm finalization, and click **Finalize reviewed analysis**. Acknowledged uncertainty stays in the grounded result and can still block scoring. Open **Version history** to inspect older evidence or choose a compatible validated version for comparison. These actions make no provider calls.

For Coface's **Data Scientist** posting `744000153675679`, the degree alternatives and Data Science specialization remain together as an unresolved education group. The flexible working model is a working condition. Health care belongs to benefits. Earlier incomplete model groups were returned only in the originating response. Reopening this posting can show deterministic evidence from the saved text without rerunning extraction.

### Approved durable review and match integration

Migration `0015_job_requirement_review` adds candidate-owned reviews keyed to the immutable snapshot and exact extraction configuration. Shared automatic `job_analysis` remains a completed-output cache. A durable draft retains its automatic baseline and decisions across reloads; the caller must supply its matching edit version to update it. Finalization revalidates the saved decisions and requires an explicit confirmation. A validated version is immutable. Start a new version for later changes. An outdated snapshot or incompatible configuration prevents finalization and comparison, while history stays readable.

- `GET /api/v1/jobs/{job_id}/requirement-review` loads the latest compatible draft or validated version. Use `review_id` to load a specific compatible version.
- `POST /api/v1/jobs/{job_id}/requirement-review` checks the submitted draft without writing. `POST .../draft` creates or edits it. `POST .../finalize` expects the saved review identifier, edit version, snapshot, configuration hash and `confirm: true`.
- `GET /api/v1/jobs/{job_id}/requirement-review/history` returns the candidate's paginated versions. Supply `review_id` to read the evidence of one version, including stale versions.

Reviews follow the existing account data retention policy. An account deletion workflow that removes durable review and assessment history has yet to be implemented. Foreign keys protect that history in the meantime. The existing Local Groq pin preflight and authorization path continue to apply to automatic model processing.

## Run locally

From the repository root in PowerShell, with `MIGRATION_DATABASE_URL`
configured for the migration role and `DATABASE_URL` for the application
runtime role:

```powershell
Push-Location backend
..\.venv312\Scripts\python.exe -m alembic upgrade 0015_job_requirement_review
..\.venv312\Scripts\python.exe -m alembic current
Pop-Location
```

For AI requirement analysis or AI-backed Career Roles, use the exact
[Local Groq pin startup with provider preflight](AI_Execution.md#local-groq-pin).
For a local session that already has saved jobs and only needs deterministic
validation, the backend can be started directly from the repository root:

```powershell
.\.venv312\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

In a separate PowerShell window, open `frontend` and run `npm run dev`. Sign in
with a synthetic candidate, open **Job Discovery**, and select one to four
current saved jobs. If no current jobs are saved, review current **Career
Roles** and run discovery first. Click **Validate Jobs** and compare the source
outcome with saved availability. In **AI settings**, accept **Job requirement
analysis** and check privacy permission, route readiness and the applicable
budget. Back in **Job Discovery**, select the jobs, check the per-request
authorization box and click **Analyze Job Requirements**. Review each alternative
group together and compare its quote with the original posting. Refresh or sign
out and sign in again, reselect the jobs and click **Load saved evidence** to
retrieve the results without dispatch. Repeat an authorized analysis on unchanged
content to see the reused outcome. For closed or past jobs, open an owned run
in **Discovery history** and use **Load saved evidence**. Another account needs
its own discovery observation of the job to read the public results.

## Decisions for later phases

- Define D-18 candidate-confirmed work-authorization evidence, jurisdiction,
  expiry, and review. Missing or inapplicable evidence remains unknown.
- Persist candidate-specific eligibility together with matching. `job_match`
  requires an analysis and a completed match score.
