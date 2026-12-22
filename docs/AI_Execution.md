# AI execution settings and verification

Phase 2C requires recorded consent, privacy permission, explicit authorization on each request, deployment authorization, and a reserved budget before all fresh candidate-data model calls. This covers ordinary resume extraction, zero-fact recovery, and role inference. The application can reuse previously completed results without external dispatch. The synthetic CLIs have separate explicit authorization and never load candidate records.

## Configure the API and browser

Run these commands from the repository root. Set `MIGRATION_DATABASE_URL` to the `ajh_migrator` connection for a provisioned **disposable** database and `DATABASE_URL` to that database's `ajh_runtime` connection. The isolated launcher can also provision and verify its own database:

```powershell
.\.venv312\Scripts\python.exe infrastructure/postgres/verify_roles.py
Push-Location backend
..\.venv312\Scripts\python.exe -m alembic upgrade 0009_ai_execution
..\.venv312\Scripts\python.exe -m alembic current
Pop-Location
.\.venv312\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

In a second terminal, run `npm --prefix frontend run dev`. Log in to the disposable environment and open **AI settings** at `http://127.0.0.1:5173/settings/ai`.

1. Read and accept the disclosure for the specific purpose. Resume extraction consent covers ordinary extraction and explicitly requested empty recovery. Role inference has separate consent.
2. Save the profile processing permission, a retention preference in days, and a document storage choice. The preference schedules no deletion. A missing privacy record denies external processing.
3. Verify the paid cap defaults to USD 0. An enforceable free route needs no positive cap. The budget displays settled charges and outstanding exposure.
4. Open **Resume setup** and upload a synthetic master resume. Click the authorization button. Without a verified route, the API should explain the unavailable binding and create no parse run. If a trusted zero-cost route is bound, proceed with synthetic content. Verify that extracted facts are pending.
5. For an existing completed empty result, verify the status response includes `retry_empty_run_id`. Click **Authorize and retry extraction**. A blocked request leaves the prior run intact. An admitted request creates a different run.
6. Use FastAPI's `/docs` with the same candidate's Bearer token to call `POST /api/v1/roles/infer` with `{"external_processing_authorized":true}`. Confirm eligible facts before testing inference. Current persisted roles are available at `GET /api/v1/roles`.
7. Revoke consent in **AI settings**. Fresh dispatch should be refused for that purpose. Data already sent to a provider cannot be recalled.

Configuration endpoints. All use JWT-derived identity.

| Method and path | Request |
| --- | --- |
| `GET /api/v1/ai/settings` | Reads disclosures, version, acceptance and blockers per purpose, privacy, USD cap, current UTC month, settled charges and outstanding exposure. |
| `PUT /api/v1/ai/settings/consent/{purpose}` | `{"version":"2026-12-03-v1","accepted":true}` accepts the displayed version. Use `false` to revoke. |
| `PUT /api/v1/ai/settings/privacy` | `{"allow_profile_processing":true,"retention_days":90,"allow_document_storage":true}` illustrates initial setup. Later calls update the processing permission. |
| `PUT /api/v1/ai/settings/budget` | `{"cap":"0.00"}` configures the USD cap without changing the accounting period or dropping obligations. |

## Provider route requirements

The default policy is strict attestation. FreeLLMAPI Desktop 0.16.31 has a configurable request body limit, an optional unified output-token cap, and a 20-retry chat fallback loop. Its unified credential does not bind to an immutable zero-price policy. The existing `Default` chain includes catalog entries with nonzero prices and can change automatically. [FreeLLMAPI 0.16.31 source](https://github.com/tashfeenahmed/freellmapi/tree/v0.16.31) · [Named-chain documentation](https://github.com/tashfeenahmed/freellmapi/blob/main/docs/en/fallback/01-named-chains.md)

A strictly verified dynamic route requires a zero-price ceiling on every reachable model, account and fallback, bounds on retries and schema overhead, and a binding that rejects requests when the reviewed policy changes. The installed router has no binding with those guarantees. The production binder requires pinned attestation and rejects both `auto` and `auto:<name>`. It checks the actual model in the response body. FreeLLMAPI's `X-Routed-Via` and fallback headers are post-dispatch diagnostics. See the [router API documentation](https://github.com/tashfeenahmed/freellmapi/blob/main/docs/en/api/01-rest-api.md).

The simplest zero-upstream-cost alternative is direct, cloud-disabled [Ollama](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features) with an installed local model and no network egress. Ollama has a [structured output API](https://docs.ollama.com/capabilities/structured-outputs). This workstation already has Ollama 0.40.19 and a local `gemma3:4b` model layer of about 3.11 GiB. The inspection saw only about 0.8 GiB of available RAM, so this model was not loaded or qualified. A separately evaluated smaller model is an option if CPU and memory are limiting. As a cloud alternative, a dedicated [Groq Free organization](https://console.groq.com/docs/billing-faqs) without a payment method has an explicit payment-method upgrade boundary and supports [strict structured output](https://console.groq.com/docs/structured-outputs). Before use, verify the actual account, protect billing and project settings from changes, review the [data-processing terms](https://console.groq.com/docs/legal/customer-data-processing-addendum), and verify [data controls](https://console.groq.com/docs/your-data) and application schema compatibility. Neither alternative is enabled in this deployment.

Set `LLM_PROVIDER=openai_compatible`, `LLM_PROVIDER_BASE_URL` to the exact attested HTTPS endpoint or loopback HTTP endpoint, `LLM_MODEL_ID` to its pinned model (never `auto`), and `LLM_API_KEY` to the route-scoped credential. Set `LLM_EXTERNAL_PROCESSING_ENABLED=true` only for a deployment that intends to allow the requests. `LLM_MAX_INPUT_CHARS`, `LLM_MAX_OUTPUT_TOKENS` and `1 + LLM_MAX_RETRIES` must fit the signed bounds. The API client disables implicit redirects, environment proxies, and SDK retries for this binding.

The trusted routing authority issues an attestation file specified by `AI_ROUTE_ATTESTATION_PATH`. Its first line is the lowercase hex HMAC-SHA256 signature over all bytes after the first newline. The remaining bytes are UTF-8 JSON. Deploy the shared signing secret via `AI_ROUTE_ATTESTATION_KEY` with at least 32 bytes. The signing authority is responsible for verifying the enforcement policy before minting proof. Keep the signing key and gateway credentials out of Git. The proof fields are:

- `endpoint`, `model`, `credential_sha256` (lowercase SHA-256 of the exact route credential), and `expires_at` (a timezone-aware ISO timestamp).
- `max_input_chars`, `max_output_tokens`, `max_attempts` (integers).
- `currency: "USD"`, `max_cost_per_attempt: "0"`, `provider_enforces_limits: true`, `fallback: "disabled"`, and `upstream_retries: "disabled"`.

There is no attestation generator for FreeLLMAPI in this project. Do not sign hypothetical limits. The strict binder accepts only these verified zero-price routes. The ledger supports paid routes when supplied by a trusted integration that can enforce a nonzero bound and return attributable billed cost. A returned model that disagrees with the proof freezes dispatch and prevents acceptance of that response.

## Local Groq pin

Set `LLM_MODEL_ID=groq:openai/gpt-oss-120b` on FreeLLMAPI Desktop 0.16.31. The router resolves the qualified ID to a single Groq catalog entry independently of the active profile. The bare `openai/gpt-oss-120b` ID can resolve to a model group. Application admission verifies the single enabled Groq catalog row and rejects responses or fallback hops that identify another provider or model. The authenticated discovery check verifies that the router is available. Discovery may omit the qualified ID even when chat completions can use it.

This administrator-managed policy verifies a read-only snapshot of the router database and the reviewed desktop archive before dispatch. It permits one application call per operation, up to 100,000 prompt characters and 4,096 requested output tokens. The application checks the served model, provider, fallback path, and cache status. It sends `Cache-Control: no-store`. An app update requires reviewing the new build before enabling the policy again.

Before opting in, verify that the single enabled Groq credential is from the reviewed Free organization, that the Free plan is still current, and that the actual organization’s terms, data controls and local router retention settings permit the disclosed candidate processing. Keep the service bound to loopback. If the account, billing plan or privacy conditions change, stop the backend and reverify. The per-request checks can detect local configuration changes but cannot detect a billing upgrade on the same key or atomically lock the router across the HTTP request. The policy reserves USD 0 under the operator’s Free-plan assumption. This does not authorize paid spending. Reported metadata never becomes an invented charge. Without a reliable billing receipt, the ledger leaves the reservation uncertain. `GET /api/v1/ai/settings` reports `route_billing_basis: "operator_verified_free_tier"` per applicable purpose.

After verifying the Groq Free plan and privacy conditions, stop the old backend from its console with `Ctrl+C` and run from the repository root in PowerShell. Paste the current unified API key from FreeLLMAPI Desktop into the hidden prompt. Press Enter without typing to use the key already in `.env`. The launcher checks the same provider policy as `/api/v1/ai/settings` before starting FastAPI. If it reports `unified_key_mismatch`, run again with the current key from the desktop app. The pasted key applies only to the launched processes.

```powershell
@'
import hashlib
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from getpass import getpass
from pathlib import Path
from dotenv import dotenv_values

key = getpass('Current FreeLLMAPI unified key (Enter uses .env): ').strip()
key = key or dotenv_values('.env', interpolate=False).get('FREELLM_API_KEY')
if not key:
    raise SystemExit('FREELLM_API_KEY is missing')
db_path = Path(os.environ['APPDATA']) / 'FreeLLMAPI' / 'freeapi.db'
with closing(sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
    rows = db.execute("SELECT encrypted_key FROM api_keys WHERE platform='groq' AND enabled=1").fetchall()
if len(rows) != 1:
    raise SystemExit('Expected one enabled Groq credential')
encrypted = rows[0][0]
fingerprint = hashlib.sha256(encrypted.encode() if isinstance(encrypted, str) else encrypted).hexdigest()
env = os.environ | {
    'APP_ENVIRONMENT': 'local_development',
    'AI_LOCAL_FREELLMAPI_ACKNOWLEDGE_RISK': 'true',
    'AI_LOCAL_FREELLMAPI_PRIVACY_CONFIRMED': 'true',
    'AI_LOCAL_FREELLMAPI_GROQ_KEY_SHA256': fingerprint,
    'LLM_PROVIDER': 'openai_compatible',
    'LLM_PROVIDER_BASE_URL': 'http://127.0.0.1:31415/v1',
    'LLM_MODEL_ID': 'groq:openai/gpt-oss-120b',
    'LLM_API_KEY': key,
    'LLM_EXTERNAL_PROCESSING_ENABLED': 'true',
    'LLM_MAX_RETRIES': '0',
    'LLM_MAX_INPUT_CHARS': '100000',
    'LLM_MAX_OUTPUT_TOKENS': '4096',
    'LANGSMITH_TRACING': 'false',
    'LANGCHAIN_TRACING_V2': 'false',
}
preflight = """
import logging
import sys
from uuid import uuid4
sys.path.insert(0, 'backend')
from app.api.ai_admission import verified_route_resolver
from app.core.config import settings
from app.services.external_execution import ExecutionDenied, ExecutionScope, ExternalExecutionAdmission
logging.basicConfig(level=logging.INFO)
logging.getLogger('app.llm.local_freellmapi').setLevel(logging.DEBUG)
admission = ExternalExecutionAdmission(config=settings, resolve_route=verified_route_resolver())
try:
    route, _ = admission.verified_quote(ExecutionScope(uuid4(), uuid4(), uuid4(), 'resume_extraction'))
except ExecutionDenied:
    raise SystemExit('Provider preflight failed. See the admission diagnostic above.') from None
print(f'Provider preflight passed ({route.billing_basis})')
"""
result = subprocess.run([sys.executable, '-c', preflight], env=env)
if result.returncode:
    raise SystemExit(result.returncode)
raise SystemExit(subprocess.call([
    sys.executable, '-m', 'uvicorn', 'app.main:app', '--app-dir', 'backend',
    '--host', '127.0.0.1', '--port', '8000',
], env=env))
'@ | .\.venv312\Scripts\python.exe -
```

Use the browser walkthrough above with a synthetic candidate first. Confirm the AI settings route is ready, and check `route_billing_basis` in Swagger. With an existing eligible empty run, **Authorize and retry extraction** should create a new parse run if admitted. Review and confirm eligible facts, accept role-inference consent, then run `POST /api/v1/roles/infer` with `{"external_processing_authorized":true}`. Check `GET /api/v1/roles` for the current suggestions. If the chain is unavailable or has unexpected members, expect a provider blocker and no new dispatch. The optional settings are local to the backend process.

## FreeLLMAPI synthetic verification

Start the existing FreeLLMAPI desktop app and verify the Groq credential and upstream account terms before authorizing a synthetic request. The following commands are for the isolated CLI only. `dotenv_values` reads the unified credential from `.env` and passes it to the child process without printing it or changing the parent environment or file. Run from the repository root after explicitly approving the synthetic request and its routing exposure.

```powershell
Test-NetConnection 127.0.0.1 -Port 31415
@'
import os
import subprocess
import sys
from dotenv import dotenv_values

key = dotenv_values('.env', interpolate=False).get('FREELLM_API_KEY')
if not key:
    raise SystemExit('FREELLM_API_KEY is missing')
env = os.environ | {
    'LLM_PROVIDER': 'openai_compatible',
    'LLM_PROVIDER_BASE_URL': 'http://127.0.0.1:31415/v1',
    'LLM_MODEL_ID': 'groq:openai/gpt-oss-120b',
    'LLM_API_KEY': key,
    'LLM_EXTERNAL_PROCESSING_ENABLED': 'true',
    'LLM_MAX_RETRIES': '0',
    'LANGSMITH_TRACING': 'false',
    'LANGCHAIN_TRACING_V2': 'false',
    'NO_PROXY': '127.0.0.1,localhost',
}
raise SystemExit(subprocess.call([
    sys.executable, '-m', 'app.cli.llm_smoke_test', '--authorize-external-processing',
], cwd='backend', env=env))
'@ | .\.venv312\Scripts\python.exe -
```

For the non-technical PDF, use `app.cli.nontechnical_pdf_smoke_test`; for synthetic role inference, use `app.cli.role_inference_smoke_test`. Application retry limits do not control FreeLLMAPI's upstream failover. A successful synthetic response establishes compatibility for that request and does not admit candidate processing. To check denial in the browser, use the **AI settings**, **Resume setup**, and Swagger steps above with a synthetic test candidate and the applicable consent. For recovery, confirm the original empty run remains current after a provider denial. For role inference, use a profile with eligible confirmed facts and no reusable suggestions. A denied request should produce no new role suggestions. A completed result or reusable role batch may still be returned without a new dispatch.

## Reconcile uncertain reservations

Operator reconciliation is deliberately separate from candidate settings. Use a migrator connection and `PostgresExecutionLedger` for the exact user, candidate, reservation and attempt. Only interrupt a stuck execution after verifying the sending process has stopped. Supply the provider's reliable final model, token counts and actual charge to `reconcile`, then call `settle`. Keep the reservation open when the provider cannot supply a complete receipt. A completed attempt without reliable attributable billing cannot be represented in the ERD's required-cost usage row.
