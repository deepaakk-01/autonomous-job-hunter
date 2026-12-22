# Candidate Fact Extraction

## Scope and contract

`CandidateFactExtractionService.extract(parsed_resume)` converts the existing
`ParsedResume` output into in-memory candidate fact proposals. The extraction
categories supported by this first slice are `education`, `technical_skill`,
`employment_experience`, `project`, `certification`, `language`, and
`professional_link`. They are application-level supported categories, not a
database enum or a new constraint on the ERD's `fact_type VARCHAR(64)`.

Each proposal has a JSON-compatible value, one or more source quotations with
parser-assigned segment identifiers and trusted document/hash/location
metadata, and application-assigned `pending` verification status. The model
does not receive or set candidate/document identity, hashes, verification
status, or database identifiers. The provider-facing contract uses native
`fact_value` values: a string for technical skills, languages, and professional
links, and an object with `summary` and `details` for education, employment,
projects, and certifications. This is the approved application-level version 1
contract for the existing `candidate_fact.fact_value` JSONB column, validated
before persistence without a new schema field or JSONB CHECK. Technical skills are
emitted as one proposal per skill; arrays are rejected. Education, employment,
and project records remain coherent. Missing details use an empty list; neither
JSON text inside a string nor Python literal syntax is repaired or evaluated.
Exact duplicate type/value proposals are
deduplicated deterministically and their evidence is combined; distinct values
are retained as separate proposals.

Evidence matching uses Unicode NFC, normalized line endings and nonbreaking
spaces, whitespace collapsing, and trim; comparison is case-sensitive. A
quote must occur in its referenced source segment. Invalid references reject
the extraction result. This check establishes textual provenance only, not
semantic truth. Candidate review remains mandatory, and only human-confirmed
facts may later be used as verified profile information.

## Provider and privacy

The service accepts an injectable `StructuredExtractionModel`. The production
adapter uses LangChain `ChatOpenAI` strict JSON-schema structured output against
an explicitly configured OpenAI-compatible base URL, key, and model. It has no
provider/model/key fallback and supplies no tools. Network/model imports are
lazy. External model calls require both `LLM_EXTERNAL_PROCESSING_ENABLED=true`
and `external_processing_authorized=True` on the extraction call. A local or
fake model can be injected without that external-processing gate.

This strict mode requires an endpoint and selected model that support OpenAI's
JSON Schema structured output. The adapter does not fall back to JSON mode or
tool/function calling. It captures only token counts when the response reports
them. LangSmith tracing is disabled for each model invocation, and the adapter
passes an empty callback list so ambient tracing configuration cannot send
resume content to LangSmith.

Resume source text is passed as untrusted data with an instruction to ignore
embedded commands. The service does not fetch links, log prompt/response/resume
content, or expose provider exception text. Input and output sizes, fact and
evidence counts, timeout, retries, and backoff are bounded by settings. Input
is rejected rather than truncated. Only transient provider failures are
retried; authentication and unsupported structured-output failures are
returned safely without retry or fallback.

Configuration is environment-based: `LLM_PROVIDER`,
`LLM_PROVIDER_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL_ID`,
`LLM_EXTERNAL_PROCESSING_ENABLED`, `LLM_REQUEST_TIMEOUT_SECONDS`,
`LLM_MAX_RETRIES`, `LLM_RETRY_BACKOFF_SECONDS`, `LLM_MAX_INPUT_CHARS`,
`LLM_MAX_OUTPUT_TOKENS`, `LLM_MAX_OUTPUT_CHARS`, `LLM_MAX_FACTS`, and
`LLM_MAX_EVIDENCE_PER_FACT`. No real provider secret belongs in the repository.

## Persistence boundary and outstanding design decisions

`CandidateFactPersistenceService.process` now admits a candidate-owned current
master, commits a `started` parse run, parses and extracts outside the admission
transaction, and atomically commits pending facts, excerpts, and a `completed`
run. Failed and interrupted attempts are retained. Completed requests reuse
persisted facts and their current verification state. The database enforces
fact ownership and evidence source provenance and protects terminal history.
The service stores validated excerpts and one-based PDF pages; DOCX page numbers
are NULL. It does not store complete parsed text, raw model responses, prompts,
or request-local segment IDs. Original immutable documents remain the source
for later review. Exact DOCX paragraph/cell locations are unavailable under the
current ERD. Retention and data-erasure policy remain unresolved under D-22.

Human confirmation, correction, and rejection are implemented by the
candidate-scoped review service and authenticated onboarding API. Confirm and
reject update only verification status with an atomic append-only review row.
Correction preserves the original and creates a new pending fact linked by
supersession; it does not inherit the original excerpt as evidence for the
candidate-supplied replacement value. Current confirmed-fact reads exclude
pending, rejected, superseded, and prior-master facts. See
`docs/Onboarding_API.md` for the request and response contract.

## Opt-in live smoke test

Run from `backend` with Python 3.12 after configuring the selected provider:

```powershell
..\.venv312\Scripts\python.exe -m app.cli.llm_smoke_test --authorize-external-processing
```

The command requires the explicit flag above and
`LLM_EXTERNAL_PROCESSING_ENABLED=true`. It creates an in-memory SQLite schema
and a temporary storage directory, writes only a generated synthetic DOCX,
then runs the normal verified document reader, resume parser, and extraction
service. It removes the temporary database and file after reporting validated
facts, evidence, pending status, elapsed time, model ID, and token counts if
the provider returns them. It does not persist records in the application
database. Provider availability and strict structured-output support still
need a real configured smoke run; automated tests use injected models.

For failures involving the generated resume only, add
`--debug-synthetic-response`. It prints the failure stage, application or
LangChain origin, fact category, value type, a bounded escaped value preview,
schema error code, and routed model metadata when supplied. It never prints
the whole provider response, credentials, headers, or environment values. The
diagnostic option is unavailable in the normal candidate extraction API.

