# Candidate fact review and onboarding API

These endpoints are synchronous for the local MVP. Uploading a resume never
starts external processing. Processing requires both
`LLM_EXTERNAL_PROCESSING_ENABLED=true` in deployment configuration and an
explicit `external_processing_authorized: true` request. The configured
OpenAI-compatible provider is reused; no provider credentials appear in API
requests. Parsing and model calls may take time. There is no durable background
queue in this slice, and a process crash leaves a `started` run for bounded
recovery on the next admission.

All paths below are under `/api/v1`; all except registration and login require
`Authorization: Bearer <access_token>`. Candidate identity always comes from
that token. API errors contain safe messages and do not return provider output,
database details, storage paths, or credentials.

| Method and path | Request | Response |
| --- | --- | --- |
| `POST /documents/resume` | Multipart field `file`, PDF or DOCX | `201 {"document_id":"…","document_status":"uploaded"}` |
| `POST /onboarding/process` | `{"external_processing_authorized":true}` | `200 {"parse_run_id":"…","status":"completed","reused":false,"fact_count":3}`; a completed duplicate has `reused:true` |
| `GET /onboarding/processing` | None | Latest current-master run ID, document ID, status; `null` before processing |
| `GET /onboarding/facts` | None | `{"facts":[…]}` with category, value, status, source IDs, supersession ID, and available evidence excerpts/page numbers |
| `POST /onboarding/facts/{fact_id}/review` | `{"action":"confirm"}`, `{"action":"reject"}`, or `{"action":"correct","new_value":"PostgreSQL"}` | `201` with review ID, original fact ID, action, and optional resulting fact ID |
| `GET /onboarding/progress` | None | Counts of current leaf facts: `total`, `pending`, `confirmed`, `rejected` |
| `GET /onboarding/confirmed-facts` | None | Only confirmed, unsuperseded facts from completed runs on the current master |
| `POST /onboarding/process/retry-empty` | `{"parse_run_id":"…","external_processing_authorized":true}` | Same result shape as ordinary processing. A new attempt returns a new run ID with `reused:false`; `fact_count:0` explicitly reports another empty extraction. |

The processing status response includes `retry_empty_run_id` when the current master has a completed empty run, has no persisted facts in any attempt, and has no active run within the recovery window. Use that ID for an explicit retry. The server rechecks the candidate, master, prior attempt, fact history, and concurrency under its candidate lock. Previous attempts and the original document remain intact. Ordinary processing still reuses completed results. Each further empty result requires a new explicit action directed at the newly completed run.

The recovery endpoint requires a valid JWT, the deployment authorization flag, and a literal `true` in the request. It returns 403 when external processing is disabled or unapproved, 409 when the target is stale, has fact history, is already processing, or the master changes during extraction, 422 for extraction validation errors, and 503 for unavailable admission or provider services. It uses the same admission guard as role inference and obtains admission before committing a new attempt. Both processing endpoints use the durable ledger, current recorded consent, privacy and a verified route binding for fresh attempts. An unavailable binding is reported in `detail.blockers`; existing completed ordinary results can be reused without provider dispatch. See [AI execution setup](AI_Execution.md).

For a structured category, `new_value` must be an object such as
`{"summary":"BSc Computer Science","details":["2022"]}`. Scalar skills,
languages, and professional links use strings. A correction creates a new
pending fact without reusing the old resume excerpt; confirm that new fact in
a separate review request to make it eligible. The original fact and evidence
remain historical. A duplicate, concurrent, or stale review returns `409`;
a fact outside the authenticated candidate returns `404`.

## Swagger UI walkthrough with synthetic information

1. Start the backend with the **migration already applied**, a test provider
   configuration, and a test-only JWT secret. Open `http://127.0.0.1:8000/docs`.
2. Call `POST /api/v1/auth/register` with
   `{"email":"synthetic.candidate@example.com","password":"synthetic test password"}`.
3. Call `POST /api/v1/auth/login` with the same credentials. Use Swagger's
   **Authorize** control to enter the returned Bearer access token.
4. Call `POST /api/v1/documents/resume` with a synthetic PDF or DOCX in the
   `file` field. The response is `uploaded`; it does not claim parsing or
   verification completed.
5. Call `POST /api/v1/onboarding/process` with
   `{"external_processing_authorized":true}`. Use only synthetic content
   when testing an external provider. Inspect the run with
   `GET /api/v1/onboarding/processing`.
6. Call `GET /api/v1/onboarding/facts`. Inspect each fact and its evidence.
   Confirm a supported claim, reject an unsupported claim, and correct one
   value via `POST /api/v1/onboarding/facts/{fact_id}/review`.
7. Call `GET /api/v1/onboarding/progress` and
   `GET /api/v1/onboarding/confirmed-facts`. Confirmed facts are the internal
   source for future LangGraph role inference through
   `CandidateFactReviewService.current_facts(session, candidate_id=..., confirmed_only=True)`.
   Neither completed extraction nor these counts declare onboarding complete.

The current-master filter excludes historical facts after a new master upload.
Production retention and data-erasure rules remain unresolved under D-22.

## Local live HTTP smoke test

Run from the repository root in PowerShell. Start only a loopback-bound API
process with provider settings inherited by that process; this does not write
to `.env`:

```powershell
$env:LLM_PROVIDER = "openai_compatible"
$env:LLM_PROVIDER_BASE_URL = "http://127.0.0.1:31415/v1"
$env:LLM_MODEL_ID = "auto"
$env:LLM_API_KEY = (python -c "from dotenv import load_dotenv; import os; load_dotenv('.env'); print(os.environ['FREELLM_API_KEY'])")
$env:LLM_EXTERNAL_PROCESSING_ENABLED = "true"
$env:LANGSMITH_TRACING = "false"
$env:LANGCHAIN_TRACING_V2 = "false"
.\.venv312\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

In a second PowerShell window, from the repository root, run:

```powershell
.\.venv312\Scripts\python.exe -m app.cli.onboarding_smoke_test --base-url http://127.0.0.1:8000 --acknowledge-persistent-test-records --authorize-live-llm
```

Both flags are mandatory. The acknowledgement means the generated synthetic
account, resume document, parse run, facts, evidence, and review records will
remain in the development database; the smoke test never deletes existing
records or bypasses history protections. `--authorize-live-llm` authorizes
sending only its generated synthetic resume to the configured local provider.
The script refuses non-loopback API addresses, prints no credentials or token,
and removes its temporary DOCX directory on completion. It needs at least three
pending facts and a supported correction value shape to cover all review
operations; otherwise it reports the missing live-model coverage as a failure.
