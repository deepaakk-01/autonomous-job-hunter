# Role inference

`RoleInferenceService` runs an internal LangGraph workflow. It checks authorization, loads a candidate snapshot, prepares the prompt, invokes the model, validates its suggestions, then reloads the snapshot before returning a result. Conditional edges stop on terminal outcomes and retry invalid output or transient failures up to `1 + LLM_MAX_RETRIES`. The synthetic smoke path permits one call. The existing OpenAI-compatible adapter has SDK retries disabled.

`PostgresRoleContext(SessionLocal)` reads the current master document ID, profile version, and verified facts in a read-only PostgreSQL transaction. It uses the existing candidate-scoped, current-master, completed-run, confirmed-leaf filter. Confirmed corrections remain eligible. The fingerprint includes the master, profile version, and canonical fact IDs, categories, and values. The read transaction closes before inference. A later change causes the entire provisional result to be discarded.

The provider receives structured facts and request-local references such as `F1`. Its strict response contains a `roles` array with `role_title`, `search_terms`, `reasoning`, `confidence`, and `evidence` on each item. Confidence must be finite and between 0 and 1 inclusive. It expresses heuristic role relevance. Each evidence item has a `fact_ref` and `explanation`. Unknown references, invalid shapes, excess output, duplicate terms, and normalized duplicate titles are rejected. Reference validation cannot establish that reasoning is semantically supported or recognize every paraphrased duplicate. Treat role suggestions as hypotheses and search phrases as data.

The internal `PersistentRoleInference` service uses a candidate-scoped PostgreSQL advisory lock across processes, with no transaction held during the model call. It returns a reusable batch from the current version if one exists. After inference it takes the candidate profile row lock and rechecks the master, version and fingerprint before writing the batch and evidence in one transaction. An empty result has no durable record. Historical versions remain stored and are excluded from current reads.

| Endpoint | Contract |
| --- | --- |
| `GET /api/v1/roles` | JWT required. Returns `{"roles": [...]}` limited to the authenticated candidate's current profile version and `suggested` status. Includes role ID, title, version, search terms, reasoning, confidence, status, timestamps, and fact IDs with explanations. |
| `POST /api/v1/roles/infer` | JWT required. Accepts only `{"external_processing_authorized": true}` or `{}`. Reusable results return 200 with `outcome: "reused"` and the roles array. A fresh batch can return `outcome: "completed"` when a trusted internal caller has wired an offline model. The deployed HTTP endpoint has no such model configured. |
| Errors | Missing JWT returns 401. Deployment or request authorization denial returns 403. Active inference or stale context returns 409. Insufficient facts or context limits return 422. Rejected provider output maps to 502. Unavailable storage, provider, or governance maps to 503 with safe codes. |

The deployment flag and the request flag do not create a consent record. Fresh role inference and zero-fact resume recovery use the same external execution admission service. It requires a trusted route binding and a durable ledger. The route supplies an enforceable upper cost bound per attempt for the configured input and output limits. Admission rounds the total bound up to six decimals and reserves for the initial call plus all allowed retries. The ledger must check candidate ownership, consent, privacy and candidate-wide headroom atomically, mark possible charges before dispatch, and settle only proven costs. A missing receipt is passed to the ledger as an unknown cost. A ledger implementation must coordinate locks in candidate-then-budget order and avoid reacquiring the caller's candidate row lock on a second connection.

The durable PostgreSQL ledger and authenticated configuration API are available through Phase 2C. Actual candidate dispatch requires a provider route attested by a trusted routing authority. The existing FreeLLMAPI `auto` route cannot satisfy that requirement. Ordinary extraction and recovery share the same guard. See [AI execution setup](AI_Execution.md) for current behavior.

Future Job Discovery code can consume `current_roles(session, user_id=…, candidate_id=…)` for titles, terms and evidence IDs, then recheck the version before using those terms under the approved source rules.

## Isolated database verification

From the repository root with Docker running, use the existing disposable launcher:

```powershell
.\.venv312\Scripts\python.exe infrastructure/postgres/verify_roles.py
```

For an already provisioned **disposable** database, set `MIGRATION_DATABASE_URL` to its `ajh_migrator` URL and run this from the repository root:

```powershell
Push-Location backend
..\.venv312\Scripts\python.exe -m alembic upgrade 0008_role_suggestions
..\.venv312\Scripts\python.exe -m alembic current
Pop-Location
```

## Authenticated API verification

Start FastAPI from the repository root with `DATABASE_URL` pointing to the disposable database's runtime role:

```powershell
.\.venv312\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/docs` and authenticate with an isolated test account's Bearer token. Use the integration fixtures to prepare verified facts or a completed zero-fact resume without a live provider.

1. Call `GET /api/v1/roles` to verify that only current suggestions for the authenticated candidate are returned.
2. With no reusable suggestions, call `POST /api/v1/roles/infer` with `{"external_processing_authorized": true}`. With verified facts and deployment authorization, expect 503 and the missing admission prerequisites.
3. For a candidate with a completed empty result, call `GET /api/v1/onboarding/processing`, then pass the returned `retry_empty_run_id` as `parse_run_id` to `POST /api/v1/onboarding/process/retry-empty` along with `"external_processing_authorized": true`. Expect 503 with the same admission blockers. A second status read should still show the original completed attempt.

Candidate dispatch requires the signed route configuration described in [AI execution setup](AI_Execution.md). The application's existing `auto` configuration lacks that proof.

## Synthetic live smoke test

Run these commands from the repository root in PowerShell. Use the live flag only after checking the FreeLLMAPI routing and costs for `auto`. The child process reads the existing key from the root `.env` and sends only the canned profile. It creates no database records.

```powershell
.\.venv312\Scripts\python.exe -m pip install 'langgraph>=1.2.25,<2.0'
@'
import os
import subprocess
import sys
from dotenv import dotenv_values

key = dotenv_values(".env").get("FREELLM_API_KEY")
if not key:
    raise SystemExit("FREELLM_API_KEY is missing in the root .env")
env = {
    **os.environ,
    "LLM_PROVIDER": "openai_compatible",
    "LLM_PROVIDER_BASE_URL": "http://127.0.0.1:31415/v1",
    "LLM_MODEL_ID": "auto",
    "LLM_API_KEY": key,
    "LLM_EXTERNAL_PROCESSING_ENABLED": "true",
    "LANGSMITH_TRACING": "false",
    "LANGCHAIN_TRACING_V2": "false",
}
raise SystemExit(subprocess.call([
    sys.executable, "-m", "app.cli.role_inference_smoke_test",
    "--authorize-external-processing",
], cwd="backend", env=env))
'@ | .\.venv312\Scripts\python.exe -
```
