# Persistent job discovery

Sign in, open **Career Roles**, and ensure there are current suggestions. Open
**Job Discovery** and select **Discover Jobs**. The page shows source outcomes,
matching listings, a location filter, descriptions, and links supplied by
the postings. Current saved jobs and historical runs load from PostgreSQL
after sign-in. Public boards are fetched only after the user clicks Discover Jobs.

From the repository root in PowerShell, start the backend using the
provider-preflight launcher in [AI execution setup](AI_Execution.md).
Keep the existing runtime database role and provider configuration.

First apply the revision with the existing `MIGRATION_DATABASE_URL` configured
for the `ajh_migrator` login:

```powershell
Push-Location backend
..\.venv312\Scripts\python.exe -m alembic upgrade 0011_public_job_sources
..\.venv312\Scripts\python.exe -m alembic current
Pop-Location
```

In a second terminal:

```powershell
Set-Location C:\Users\HP\Desktop\autonomous-job-hunter\frontend
npm run dev
```

Open the local Vite URL. Existing provider policy applies if you need to
generate roles first. See [AI execution setup](AI_Execution.md).

## Public sources

| Source | Registry entry | Evidence |
| --- | --- | --- |
| Datadog | Greenhouse token `datadog` | [Public board](https://job-boards.greenhouse.io/datadog), [Datadog careers](https://careers.datadoghq.com/), [Job Board API](https://docs.greenhouse.io/job-board) |
| Apply Digital | Lever global site `applydigital` | [Public board](https://jobs.lever.co/applydigital/), [Postings API](https://github.com/lever/postings-api) |
| Figma | Greenhouse `figma` | [Public API](https://boards-api.greenhouse.io/v1/boards/figma/jobs) |
| Cloudflare | Greenhouse `cloudflare` | [Public API](https://boards-api.greenhouse.io/v1/boards/cloudflare/jobs) |
| Coinbase | Greenhouse `coinbase` | [Public API](https://boards-api.greenhouse.io/v1/boards/coinbase/jobs) |
| Anthropic | Greenhouse `anthropic` | [Public API](https://boards-api.greenhouse.io/v1/boards/anthropic/jobs) |
| Scale AI | Greenhouse `scaleai` | [Public API](https://boards-api.greenhouse.io/v1/boards/scaleai/jobs) |
| GitLab | Greenhouse `gitlab` | [Public API](https://boards-api.greenhouse.io/v1/boards/gitlab/jobs) |
| Canonical | Greenhouse `canonical` | [Public API](https://boards-api.greenhouse.io/v1/boards/canonical/jobs) |
| Coursera | Greenhouse `coursera` | [Public API](https://boards-api.greenhouse.io/v1/boards/coursera/jobs) |
| Discord | Greenhouse `discord` | [Public API](https://boards-api.greenhouse.io/v1/boards/discord/jobs) |
| Pure Storage | Greenhouse `purestorage` | [Public API](https://boards-api.greenhouse.io/v1/boards/purestorage/jobs) |
| SoFi | Greenhouse `sofi` | [Public API](https://boards-api.greenhouse.io/v1/boards/sofi/jobs) |
| Palantir | Lever global `palantir` | [Public API](https://api.lever.co/v0/postings/palantir?mode=json&limit=1) |

### Phase 3C registry additions

These board identifiers returned postings through the provider's public API.
Case in request paths follows the verified board.

| Provider | Verified company boards added |
| --- | --- |
| Greenhouse | Duolingo (`duolingo`), Roblox (`roblox`), MongoDB (`mongodb`), Airbnb (`airbnb`), Dropbox (`dropbox`), Elastic (`elastic`), Okta (`okta`), Affirm (`affirm`), Brex (`brex`), Chime (`chime`), Asana (`asana`), Lucid Software (`lucidsoftware`), Slice (`slice`) |
| Lever | Spotify (`spotify`) |
| Ashby | Notion (`notion`), Ramp (`ramp`), Perplexity (`Perplexity`), Cohere (`cohere`), Zapier (`zapier`), ElevenLabs (`ElevenLabs`), Lovable (`lovable`), Render (`render`), Replit (`replit`) |
| SmartRecruiters | Bosch Group (`BoschGroup`), Experian (`Experian`), NielsenIQ (`NielsenIQ`), SIXT (`SIXT`), Accor (`Accor`), Western Digital (`WesternDigital`), Avery Dennison (`AveryDennison`), SGS (`SGS`), Eurofins (`Eurofins`), Coface (`Coface`), Acumatica (`Acumatica`) |

Ashby uses its [public board API](https://developers.ashbyhq.com/docs/public-job-posting-api).
Only explicitly listed entries qualify. Identity uses the UUID in the
validated hosted posting URL, and a separately supplied ID must agree.
The publication timestamp is the provider's last publication date.

SmartRecruiters uses the anonymous, public list and detail operations in its
[Posting API](https://developers.smartrecruiters.com/docs/endpoints). Details
use the posting's exact case-sensitive `id` in the registered company path.
The connector ignores response-provided fetch links, internal postings, and
inactive details. Both new connectors keep the supplied validated listing and
application links. Canonical keys retain the existing D-11 namespace and format.

`0011_public_job_sources` seeds the 34 additions and updates the existing
function guards for the new providers. Downgrade removes unreferenced new
source rows and keeps rows required by historical observations or queries.

The registry lives in `backend/app/integrations/job_boards.py`. Use documented
public GET endpoints for employer boards. Review each board and its access
conditions before adding it. Lever also supports EU sites via its EU posting
API and hosted domain. Discovery covers the listed employers and is not
internet-wide search. The registry uses the vendors' public listing interfaces,
and a board returning errors contributes a reported source failure.

Discovery rotates up to 24 of 48 boards across providers using the candidate's
run count. It interleaves boards where India locations were observed with
other boards within a provider. Phase 3C has no persisted location or
seniority preferences to apply. Role terms stay local and all current roles
contribute to matching. Public requests send board IDs, posting IDs and
pagination parameters. There are three retrieval workers, one active
execution per API process, and zero automatic retries.

Greenhouse and Ashby use one collection request per board. Lever reads at
most three pages of 100. SmartRecruiters reads at most three pages of 50
summaries and six details per board. Role phrases prioritize titles locally,
reserving one slot for exploration when other titles exist. SmartRecruiters
requests start at least 150 ms apart per process, in addition to honoring
[provider rate limits](https://developers.smartrecruiters.com/docs/rate-limiting).

The response cap is 8 MB by default and 16 MB for specifically configured
large Greenhouse boards. A 12-second per-board and shared 45-second retrieval
window are checked before requests and between chunks. A socket read in
progress can finish or time out after that window. A 429 records a
process-local cooldown using Retry-After, or 60 seconds when the header is
absent or invalid. A later failure preserves usable earlier results.

Attempted counts boards where a request was made. Selected but unattempted
boards are separate from boards outside the selection. Raw postings include
SmartRecruiters summaries, while normalized counts include only usable
details. Raw counts also include malformed, unlisted and retrieval-limited
records. A source with usable data and an error or retrieval cap counts as
partial. Advertised remote locations and junior titles require separate
eligibility review.

## API and matching

All routes require JWT Bearer authentication. List endpoints default to
`offset=0&limit=25` and accept a limit of up to 60.

| Route | Response |
| --- | --- |
| `POST /api/v1/jobs/discover` | No request fields. Synchronous final run, persisted source outcomes, first 60 saved results, total, and live diagnostics where available. All accepted matches are persisted. Match explanations are returned for the jobs included in this first response. |
| `GET /api/v1/jobs` | Current saved jobs and total, deduplicated by canonical job. |
| `GET /api/v1/jobs/discovery-runs` | Candidate's paginated run summaries and total. |
| `GET /api/v1/jobs/discovery-runs/{run_id}` | Owned run, source outcomes, paginated snapshot results and total. |
| `GET /api/v1/jobs/{job_id}` | Job details from a snapshot the candidate observed. |

A missing or unowned run/job returns the same 404. A busy execution,
missing current roles, or change before the run opens can return 409.
A run that becomes stale during execution is recorded as interrupted.
Live aggregate diagnostics and match reasons are not persisted because
the approved observation schema has no candidate-specific text fields.
Saved history contains source statuses, counts, errors, and snapshots.

## Phase 3C live checks

Three synthetic role profiles each selected and attempted 24 of 48 boards.
Together they attempted 42 distinct boards. A separate bounded connector
probe returned postings from the six remaining boards. None of these
requests included candidate data.

| Synthetic profile | Raw | Normalized | Matches | India locations among matches | Early-career titles among matches | Complete / partial / failed |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| AI/ML and Generative AI | 4,155 | 3,144 | 112 | 4 | 7 | 16 / 8 / 0 |
| Entry-level software | 4,149 | 3,263 | 537 | 61 | 21 | 16 / 8 / 0 |
| Sales support and operations | 3,336 | 2,327 | 8 | 1 | 0 | 16 / 8 / 0 |

Early-career counts use explicit intern, junior, graduate, or entry-level
words in titles. Senior jobs may still match the same occupational phrases.
The figures measure coverage and relevance, rather than seniority,
availability or work eligibility.

LangGraph considers every current role title and up to six approved search terms
per role. It normalizes case, punctuation, and common aliases, and derives
variants from parenthetical and compound titles. Generic single words and
skill-only search terms cannot match by themselves. A posting matches when its
title contains the significant words of a role phrase, or when its title shares
the occupation and a distinctive word and its description supports the complete
phrase. A second candidate-scoped read detects profile or role changes during
retrieval.

The aggregate counts reconcile as follows. Raw postings from parsed response
pages equal valid postings plus malformed records plus records skipped by a
per-page inspection limit. Valid postings equal those excluded by relevance
plus matched duplicates plus matched jobs omitted by the display cap plus
returned jobs. A source with a late error counts as failed and can still
contribute valid rows from earlier pages. Sources attempted counts selected
connectors evaluated, including those skipped by a local cooldown or the
shared retrieval deadline. Source errors and truncated page coverage are
reported separately.

The Phase 3A.1 live verification retrieved 3,564 records across 14 boards.
Canonical supplied one malformed record and Palantir reached its 300-posting
page cap. The technical and nontechnical synthetic profiles ran locally on the
same 3,563 valid postings. The technical profile matched 101, with 60 displayed.
The nontechnical profile matched and displayed 47. The original two-board
subset yielded 3 and 11 results respectively with the new matcher.

Validation excludes malformed postings and unexpected listing hosts or
paths. Descriptions render as plain text. Within a run, source and posting ID
or equivalent validated posting URL paths identify duplicates. Display is
paginated. There is no cross-source fuzzy merging, availability
guarantee, eligibility filter, or final fit score.

## Persistence and browser check

Phase 3B uses the approved scoped D-03 and D-11 resolutions in
[Database Design v1.2](Database_Design_v1.2.md). A shared posting can have
many candidate-owned observations. Current reads select one job per
canonical identity, using only runs for the current profile and role plan.
Historical reads return the snapshots associated with the selected run.
New listings have unverified availability.

To verify persistence, generate a current set of Career Roles, open Job
Discovery, and run discovery. Inspect the saved count and source outcomes.
Reload, sign in again, and inspect the saved results without running
discovery. Open Discovery history and a run's details. Sign in to a different
account and check that the first candidate's results are absent. Confirming a
profile change should hide the old results from the current list while leaving
them visible in the first account's history.

## Job Hunt public sources

Job Hunt uses the existing employer boards, reviewed public career pages,
and the [Himalayas remote jobs API](https://himalayas.app/docs/remote-jobs-api).
Career-page discovery follows a bounded number of links to individual
postings on the same reviewed site. The remote feed sends short role and
skill terms and the candidate's country when known. Himalayas listings
retain the source credit, original application link, and listed expiry.

The summary counts local, other domestic, and accessible remote postings
as separate preliminary categories. Listings with a known location or
work-arrangement mismatch are counted separately from listings with
unresolved eligibility. The final shortlist requires a fresh source check.

## Stateful Discovered Jobs

Apply migration `0023_application_availability` before starting the updated
backend. It updates database functions and reuses existing discovery memory.
In AI settings, enable profile processing and accept the External job search
disclosure to use candidate-derived queries with configured search providers.
AI query planning also requires its own disclosure, the per-hunt checkbox,
and the existing FreeLLMAPI routing and budget admission.
If the resume has no residence, enter **Current residence** under Job Hunt
preferences for local application screening. The search city stays independent.

JSearch uses the direct OpenWeb Ninja key, `search-v2` and single-page cursor
requests. Indeed uses `INDEED_API_KEY` with its direct `search` endpoint and
one numbered page at a time. `INDEED_PAGES_PER_HUNT` defaults to four.
Tavily uses basic search with auto parameters disabled. A failure in one
subscription leaves the other sources available.
JSearch runs Local and Remote in parallel with up to 45 seconds per read,
subject to the hunt deadline. A timed-out track stops issuing JSearch requests
for that hunt. Indeed starts from unmodified occupation titles and can use
another title or broaden the date filter before spending a page on pagination.
Indeed can return HTTP job permalinks. The adapter uses the exact Indeed
job key to recover a public HTTPS listing URL. A recovered link still needs
independent availability confirmation.
If the direct JSearch endpoint returns HTTP 403, check the subscription in
the OpenWeb Ninja dashboard for the account that owns the direct key.
Activating JSearch Free is independent of any RapidAPI subscription.
Remote OK is credited and links to the original Remote OK posting. A search
result for an unreviewed domain stays an unverified lead. Supported search
results can verify exact individual Greenhouse and Lever jobs for additional
employers without fetching their entire boards. Package preparation still
uses the existing approved source registry.

Local and Remote list only vacancies with current application evidence.
Recognized application forms and explicit employer-domain email instructions
can establish availability. Indexed publication, an Apply button, and
temporary access failures leave a vacancy in Unverified Leads. Closure and
deadlines remove vacancies from active results and preserve existing packages.
The Applications page can recheck approved packages before showing the
employer link. These checks never submit a form or send an email.

Search starts with seven-day provider filters where available. Results posted
within 24 hours or three days rank first. When the recent pool falls short,
the remaining request budget can follow a cursor or widen to 30 days.
Discovery time, source updates, and verification time never supply a missing
publication date. Older listings need a freshly verified employer application
channel and a current employer deadline. An undated Himalayas posting can
qualify via its exact job-status API with an unexpired Apply link. It ranks
behind dated recent jobs. Its feed's update time remains separate from publication.

Successful availability evidence is reusable for 15 minutes. Local and Remote
share the configured provider limits. The target remains up to 50 active
opportunities. Source details distinguishes retrieved records from the unique
vacancies that reached the shortlist. **Search requests** shows query, market,
date window, page allocation, timing, and HTTP status when received.

Unchanged scopes reuse recent results for 15 minutes by default. Find more
jobs rotates through unexplored queries and available cursors. A local city
change preserves a compatible remote scope. An unverified or unresolved
manual selection remains pending in Applications. Approval remains tied to
the exact document snapshot and removed drafts stay in Package history.

The bundled city extract contains selected GeoNames cities5000 fields with
rounded coordinates and shortened alias lists. GeoNames data is licensed
under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
[GeoNames source and data format](https://download.geonames.org/export/dump/readme.txt)

LinkedIn, Indeed, Glassdoor, Naukri, Foundit, Wellfound, Instahyre, Cutshort,
and Internshala can appear through indexed discovery. These are indirect
sources. We Work Remotely, Remotive, and Remotify have no direct connector.


### Candidate-neutral discovery constraint

The selected candidate's resume-derived role evidence, experience level, and
search location drive discovery. Fresher and experienced profiles in technical
and non-technical occupations use the same flow. A test user's role, employer,
or metro is never a requirement for the feature. Local expansion uses existing
request budgets: it tries both general career searches and exact job postings on
supported public applicant-tracking hosts. Search results are leads, not proof:
keep job relevance, location, freshness, and a live independent application path
separate. Do not widen filters merely to increase counts. Local expansion neither
refreshes remote searches nor prepares or submits applications.
