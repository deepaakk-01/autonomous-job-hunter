# Candidate intelligence

Phase 4A uses the existing confirmed-fact contract in Database Design v1.2. All
facts still require individual review, and historical facts, role batches and
discovery observations remain existing records. The profile reads calculated
employment coverage from `GET /api/v1/onboarding/intelligence`. The API uses
the signed-in account's current confirmed leaf facts and makes no model call.

## Classification and duration

- New technical skills and tools must appear as distinct terms in their cited
  source excerpts. General communication, customer coordination and order
  management are business responsibilities. Preserve supported duties in the
  existing employment record details. Standalone business skills, tool-specific
  categories and career objectives need a separately approved fact contract.
- Preserve each explicitly named professional, internship or freelance role
  and its source dates, current status and stated duration in the existing
  employment summary/details. Academic and personal projects remain project
  records. Project or objective wording alone cannot establish employment.
- Dates use explicit English month/year or ISO month/day precision, including
  paired start/end details and explicit `Present`, `Current` or `Now`. Use only
  full calendar months. Month-precision endpoints are inclusive when closed.
  Day-precision partial boundary months and the current open month are
  excluded. Missing, year-only, contradictory, invalid and future dates are
  unknown. Overlapping professional/freelance spans count each month once;
  internships have their own deduplicated coverage. An explicit duration or
  career total is displayed separately and never added to dated coverage.
  Unknown dates or absent employment do not establish zero experience.
- Career Roles receives this derived context and the original confirmed
  fact references. Project-only evidence can support internships and junior
  opportunities. Explicit mid-level and senior labels in titles or search
  phrases require cited employment-title evidence at that level. Established
  business occupations are considered alongside technical occupations.
  Suggested roles are inferred opportunities and confidence is a relevance
  heuristic. The workflow preserves the established admission, usage and
  profile-version protections.

Review and Profile group repeated excerpts within each card behind expandable
source evidence. Exact supported terms are highlighted where found. Original
excerpts and page references remain intact. Current role batches are reused
until the confirmed profile changes. For a previously populated resume, upload
a new immutable master and individually review its pending facts to obtain a
fresh extraction. The existing retry path supports eligible empty runs. Neither
path runs automatically for existing candidates.

## Product decisions still needed

- Approve distinct, individually reviewable professional-skill and stated
  career-objective facts, with source evidence. Decide whether tools stay under
  the technical label or get a separate category. Keep career interests,
  confirmed qualifications, inferred opportunities and employment preferences
  separate. Decide whether structured dated roles need a new fact value version
  for multilingual dates, partial endpoints, and explicit employment kinds.
- D-18 proposal for approval: record the work jurisdiction, candidate-declared
  authorization type/status, and validity dates only when relevant. Capture
  candidate confirmation and allow a correction to supersede the old assertion
  through a reviewed, versioned history. Treat undated claims that require
  validity, expired claims, conflicting evidence, and claims outside the job's
  jurisdiction as unknown. Candidate declarations do not themselves establish
  independent verification. Keep the evidence limitation visible and request
  no identity documents for this proposal. Until approval, the application
  stores no new authorization attributes and infers nothing from a name or
  address.

## Job requirement analysis backlog

Persistent publication and completed LLM analysis are separate. Keep incomplete
and failed analysis outside matching until the matching phase defines its rules.
Open items are live provider reliability, preventing illustrative “such as”
lists from becoming all-of requirements, incomplete alternatives, unsupported
terms, incomplete coverage, and nested qualification relationships. The ledger
does not bind these failed runs to a public posting or preserve raw provider
responses. Aggregate settlement records alone cannot identify the specific
provider error for an individual listing.

The bounded local check found three snapshots, one verification check and no
completed analysis for “Research Engineer, Machine Learning (Reinforcement
Learning).” Six recent job-analysis workflows showed `unsettled_execution`
with `receipt_unavailable` attempts. Those aggregate records do not establish
which failure occurred for the reported posting. No reservations were altered.
