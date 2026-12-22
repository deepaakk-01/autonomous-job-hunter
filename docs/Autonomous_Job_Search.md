# Autonomous job search

Phase 6A connects the existing role inference, public discovery, listing validation, requirement analysis, and matching agents in a request-scoped LangGraph. The governing product requirements are PRD §3.2–3.3 and §4–6. The existing ERD and Database Design v1.2 define durable records for public discovery and admitted AI operations. D-03 leaves the parent workflow type and lifecycle open.

## Run an autonomous search

1. Open **Job Discovery**. **Find Suitable Jobs** reports readiness using the current master and eligible confirmed facts.
2. Select the optional external processing authorization for this request when you want the workflow to infer missing career roles or analyze public postings. Inference sends confirmed profile facts. Requirement analysis sends public listing text. The existing AI settings enforce separate versioned consent, privacy, a verified route, and budget admission for every operation.
3. Click **Find Suitable Jobs**. The screen shows the request in progress and reports actual stage outcomes after it returns. Manual discovery, validation, analysis and comparison remain available.
4. Review the ranked, unscored and ineligible groups. The existing policy v1.0 and 80% evidence gate still control scoring. Match history and Discovery history expose completed intermediate work after reloading or signing in again.

## Selection and limits

- The graph authenticates at the HTTP boundary, loads the current confirmed profile, and reuses current roles or offers one admitted role inference operation. It scans a rotating window of up to 40 current saved listings per request. A discovery refresh can read a second window. The cursor and recent job outcomes are bounded in memory for each current candidate profile and analysis configuration. They reset on backend restart and are local to each server process.
- The discovery decision considers the four-slot batch, a seven-day window for listing retrieval or a verified-open check on the current snapshot, role diversity, and fresh jobs without a recent analysis attempt. Discovery can run once per search. It observes a 15-minute cooldown based on the most recent current-profile discovery or an in-process refresh report. The discovery stage reports the reason it refreshed or skipped.
- Existing discovery can probe up to 24 approved public boards in a 45-second retrieval window. Listing validation takes up to four jobs, with a 20-second retrieval window. There are two slots for new listing analyses. An admission denial can use a slot. Completed compatible analyses are reused before taking a slot.
- Selection compares current role relevance with explicit seniority and duration, confirmed relevant professional experience, internship or project evidence, verified availability, advertised restrictions and work arrangements, and recent analysis outcomes. It interleaves relevant roles, reserves one slot for a compatible completed analysis when present, and deprioritizes earlier failed or incomplete analyses among otherwise comparable jobs. Clearly adverse listings and known risk warnings are excluded from automated selection. A fresh validation warning routes the listing to manual review. New analyses require the selected source to confirm publication. Selection signals are independent of the final suitability score.
- The profile has no approved work-location preference or remote preference fields. The search does not treat citizenship, address, country code, or an advertised work arrangement as authorization or a geographic preference. D-18 is deferred.
- The 120-second dispatch window applies to new public or model work. Each provider attempt must have enough remaining time for the configured provider request timeout before it can dispatch. In-flight requests still use their existing transport timeouts. The workflow can finish bookkeeping and return partial results after the dispatch window. The Local Groq pin continues to permit a single configured application attempt per operation.
- A transaction-free PostgreSQL advisory lock prevents two parent searches for one candidate across application processes. Each stage uses short reads or writes around I/O. The parent checks the candidate, roles, and relevant listing revisions before new analysis and matching. Signed-in users cannot supply a candidate or job ID to the orchestrator.

## Authenticated API and recovery

- `GET /api/v1/jobs/search/readiness` returns current profile readiness, fact and role counts, external processing availability, and execution limits, without dispatching anything.
- `POST /api/v1/jobs/search` requires a strict boolean `{"external_processing_authorized":true}` or `false`. A second simultaneous request for the same account returns 409 `job_search_busy`. Its 200 response includes status, stages, discovery coverage, source checks, analysis outcomes, and separate ranked, unscored and ineligible results. Responses use `Cache-Control: no-store`.
- Discovery, source verification, completed analysis, budget and attempt records, and scored matches are persisted by the existing agents. The parent summary lives in the current HTTP response. A new request rechecks the profile and reuses compatible committed work. Browser disconnection does not cancel an in-flight synchronous request.
- Parent persistence, live progress, background scheduling, pause, cancel and resume require a separate D-03 approval. The proposed minimum is `workflow_type=job_search`, reusing `started`, `completed`, `partial`, `failed` and `interrupted`; a blocked stage could use a typed reason. Confirm the blocking representation, recovery rules, and retention requirements before using the existing workflow checkpoint and activity entities.

Phase 6A.4 requires revision `0015_job_requirement_review`. Autonomous searches continue to use automatic analysis. For a human-reviewed result, explicitly select the validated version in the review panel. An automatic search does not replace the current ranked assessment from a compatible scored review. Ranked reads expose one current assessment per job and retain previous automatic and reviewed assessments in history.

## Existing analysis diagnostics

A Phase 6A.1 read-only aggregate of the development database found eight interrupted requirement-analysis workflows with `unsettled_execution` and agent attempts marked `receipt_unavailable`, and zero completed job analyses. The earlier Phase 6A check found six. These aggregate records cannot assign the latest failures to individual postings or identify a provider failure category. The ledger sets those codes when a verifiable charge receipt is incomplete. The local operator-verified route may know the provider and token counts while lacking charge evidence.

The shared guard invokes the trusted route receipt verifier when a successful provider response fails structured parsing. The search reports missing usage or charge evidence separately from rate limits, transport errors, malformed output, length limits, grounding failures, admission denials and the per-search allowance. Historical reservations remain intact. Extraction preserves attached geographic qualifiers and omits plain duty passages from the model payload. The extraction configuration changes when the prompt or evidence validation changes. Earlier analyses remain in history. Complex alternatives, unsupported terms and incomplete coverage can still produce partial results.

## Requirement-analysis cooldown and single-listing check

An HTTP 429 remains a failed operation. The backend uses the reported Retry-After or a usable reset for an exhausted request or token bucket. If neither is available, it pauses new job analyses for 30 seconds. Later analyses on the same configured route in the same backend process are deferred before dispatch while that cooldown is active. The app shows the remaining wait and continues to return saved verification, reusable analysis and grounded partial results. It does not schedule retries. The Local Groq pin still permits one attempt per operation.

The Local Groq pin can verify route identity and capture provider-reported tokens on successful HTTP responses, even when structured parsing fails. It has no trusted billed-cost receipt. The usage ledger requires verified attribution, token counts and cost before writing a usage record and settling an attempted reservation. A 429 does not establish a charge. Existing uncertain reservations remain available for reconciliation.

To verify an isolated listing, use **Job Discovery → Current saved jobs**. Select only **Coface — Data Scientist** (SmartRecruiters posting `744000153675679`). It was on page 2 in the development account at verification time. In **Validate Jobs**, run **Validate Jobs (1)** and confirm the posting is still open. Check the **Job requirement analysis** purpose in **AI settings**, authorize sending the selected public job description, then use **Analyze Job Requirements** once. Check the result under **Job requirements**. For a saved completed analysis, use **Compare selected jobs (1)** separately. A suitability score requires the existing evidence and eligibility gates. A cooldown, incomplete extraction or missing candidate evidence can leave these two acceptance checks with different outcomes.

## Windows startup and local verification

From the repository root, use the existing [Local Groq pin launcher](AI_Execution.md#local-groq-pin) when authorizing external processing. For a search that reuses ready local data with the deployment's current analysis configuration:

```powershell
$env:LLM_EXTERNAL_PROCESSING_ENABLED = 'false'
.\.venv312\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

In a second PowerShell window:

```powershell
Set-Location frontend
npm run dev
```

Open Vite's loopback URL, sign in, and open **Job Discovery**. Check readiness. To allow provider operations, first review both applicable purposes in **AI settings**, then enable the per-search checkbox and click **Find Suitable Jobs**. Expand **Stage summary** and **Source coverage**, then open any scored or unscored evidence cards. Existing compatible analyses require the same extraction configuration under which they were stored.

Deferred work includes broader Internet discovery, candidate career preferences, professional skill categories, D-18 authorization evidence, and a reusable backend launcher.
