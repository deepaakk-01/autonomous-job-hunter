import test from 'node:test'
import assert from 'node:assert/strict'
import { discoverJobs, discoveryError, discoveryMessages, filterJobs, filterMatches, filterValidation, requestDiscoveryPage, requestJobAnalysis, requestJobMatches, requestJobValidation, requestRequirementReview, requestValidationResults, requirementLabel, sourceLabel } from './jobData.js'

test('filters only by source-provided locations and keeps unknown locations in the unfiltered view', () => {
  const jobs = [{ location_text: 'Toronto' }, { location_text: null }]
  assert.deepEqual(filterJobs(jobs, ''), jobs)
  assert.deepEqual(filterJobs(jobs, 'Toronto'), [jobs[0]])
})

test('requirement review reads and validates a snapshot-bound draft without provider authorization', async () => {
  const signal = new AbortController().signal
  const draft = { listing_snapshot_id: 'snapshot', configuration_hash: 'config', reviewed_full_listing: true, decisions: [] }
  const calls = []
  const request = (path, options) => calls.push({ path, ...options })
  await requestRequirementReview(request, 'job/id', null, signal)
  await requestRequirementReview(request, 'job/id', draft, signal)
  await requestRequirementReview(request, 'job/id', draft, signal, { action: 'draft' })
  await requestRequirementReview(request, 'job/id', null, signal, { action: 'history', reviewId: 'review' })
  await requestJobMatches(request, ['job'], signal, 'review')
  assert.deepEqual(calls, [
    { path: '/jobs/job%2Fid/requirement-review', signal },
    { path: '/jobs/job%2Fid/requirement-review', signal, method: 'POST', body: JSON.stringify(draft) },
    { path: '/jobs/job%2Fid/requirement-review/draft', signal, method: 'POST', body: JSON.stringify(draft) },
    { path: '/jobs/job%2Fid/requirement-review/history?review_id=review', signal },
    { path: '/jobs/match', signal, method: 'POST', body: JSON.stringify({ job_ids: ['job'], review_id: 'review' }) },
  ])
})

test('initiates discovery without sending candidate identifiers or search terms', async () => {
  const signal = new AbortController().signal
  const request = async (path, options) => {
    assert.equal(path, '/jobs/discover')
    assert.deepEqual(options, { method: 'POST', signal })
    return { jobs: [] }
  }
  assert.deepEqual(await discoverJobs(request, signal), { jobs: [] })
})

test('discovery errors guide users to current roles without exposing raw server messages', () => {
  assert.match(discoveryError({ code: 'job_discovery_profile_changed' }), /Career Roles/)
  assert.doesNotMatch(discoveryError({ message: 'internal diagnostic' }), /internal diagnostic/)
})

test('distinguishes empty retrieval, partial failure, and zero relevance', () => {
  assert.deepEqual(discoveryMessages({ sources_succeeded: 2, raw_postings: 0 }), ['No postings were retrieved.'])
  assert.match(discoveryMessages({ sources_succeeded: 1, sources_failed: 1, raw_postings: 4, valid_postings: 4, results_returned: 1 })[0], /Some sources failed/)
  assert.match(discoveryMessages({ sources_succeeded: 2, raw_postings: 4, valid_postings: 4, results_returned: 0 })[0], /none matched/)
})

test('loads saved results and run pages with scoped reads and abort support', async () => {
  const signal = new AbortController().signal
  const calls = []
  const request = async (url, options) => calls.push([url, options])
  await requestDiscoveryPage(request, '/jobs', 0, 25, signal)
  await requestDiscoveryPage(request, '/jobs/discovery-runs/run-id', 25, 25, signal)
  assert.deepEqual(calls, [
    ['/jobs?offset=0&limit=25', { signal }],
    ['/jobs/discovery-runs/run-id?offset=25&limit=25', { signal }],
  ])
})

test('combines location and source filters and distinguishes coverage gaps', () => {
  const source = 'ashby:global:example'
  const job = { location_text: 'Pune', source_key: source }
  assert.deepEqual(filterJobs([job, { ...job, source_key: 'lever:global:other' }], 'Pune', source), [job])
  assert.equal(sourceLabel(source), 'Ashby')
  assert.equal(sourceLabel('smartrecruiters:global:example'), 'SmartRecruiters')
  assert.match(discoveryMessages({ sources_partial: 2, sources_unattempted: 1, raw_postings: 4, valid_postings: 4, results_returned: 1 })[1], /received no request/)
})

test('validation sends only selected job IDs and supports aborting the request', async () => {
  const signal = new AbortController().signal
  const request = async (path, options) => {
    assert.equal(path, '/jobs/validate')
    assert.equal(options.method, 'POST')
    assert.equal(options.signal, signal)
    assert.deepEqual(JSON.parse(options.body), { job_ids: ['job-id'] })
    return { jobs: [{ job_id: 'job-id' }] }
  }
  assert.deepEqual(await requestJobValidation(request, ['job-id'], signal), { jobs: [{ job_id: 'job-id' }] })
})

test('loading stored evidence and authorizing a new analysis use separate request contracts', async () => {
  const signal = new AbortController().signal
  const calls = []
  const request = async (path, options) => calls.push([path, JSON.parse(options.body), options.signal])
  await requestValidationResults(request, ['job-id'], signal)
  await requestJobAnalysis(request, ['job-id'], true, signal)
  assert.deepEqual(calls, [
    ['/jobs/validation-results', { job_ids: ['job-id'] }, signal],
    ['/jobs/analyze', { job_ids: ['job-id'], external_processing_authorized: true }, signal],
  ])
})

test('matching sends selected saved job IDs in selection order without enabling provider processing', async () => {
  const ids = ['saved-two', 'saved-one']
  const signal = new AbortController().signal
  const request = async (path, options) => {
    assert.equal(path, '/jobs/match')
    assert.deepEqual(options, { method: 'POST', body: JSON.stringify({ job_ids: ids }), signal })
    return { jobs: [] }
  }
  assert.deepEqual(await requestJobMatches(request, ids, signal), { jobs: [] })
})

test('matching filters independently preserve availability, unknown evidence, and preliminary state', () => {
  const preliminary = { availability: 'verified_open', mandatory_evidence: 'needs_evidence', comparison_state: 'preliminary' }
  const gap = { availability: 'verified_open', mandatory_evidence: 'observed_gap', comparison_state: 'current_analysis' }
  const unknown = { availability: 'uncertain', mandatory_evidence: 'needs_evidence', comparison_state: 'current_analysis' }
  const jobs = [preliminary, gap, unknown]
  assert.deepEqual(filterMatches(jobs, 'verified_open', '', ''), [preliminary, gap])
  assert.deepEqual(filterMatches(jobs, '', 'needs_evidence', ''), [preliminary, unknown])
  assert.deepEqual(filterMatches(jobs, 'verified_open', 'needs_evidence', 'preliminary'), [preliminary])
})

test('matching metrics count overlapping preliminary and further-analysis jobs without counting excluded listings as ready', async () => {
  const { summarizeMatches } = await import('./jobData.js')
  const jobs = ['current_analysis', 'preliminary', 'no_evidence', 'unavailable', 'historical']
    .map((comparison_state) => ({ comparison_state }))
  assert.deepEqual(summarizeMatches(jobs), { compared: 5, ready: 1, preliminary: 1, needsAnalysis: 2 })
  assert.deepEqual(summarizeMatches([]), { compared: 0, ready: 0, preliminary: 0, needsAnalysis: 0 })
})

test('search labels distinguish exhausted allowance, admission, reuse, and incomplete output', async () => {
  const { analysisBadge, analysisExplanations } = await import('./searchAnalysis.js')
  assert.equal(analysisBadge({ status: 'skipped', blockers: ['search_analysis_limit'] }), 'Analysis allowance used')
  assert.equal(analysisBadge({ status: 'blocked', blockers: ['recorded_consent_required'] }), 'Consent required')
  assert.equal(analysisBadge({ status: 'blocked', blockers: ['budget_exhausted'] }), 'Budget blocked')
  assert.equal(analysisBadge({ status: 'reused' }), 'Completed analysis reused')
  assert.equal(analysisBadge({ status: 'incomplete' }), 'Incomplete extraction')
  assert.equal(analysisBadge({ status: 'deferred' }), 'Analysis deferred')
  assert.deepEqual(analysisExplanations({ status: 'failed', blockers: ['provider_rate_limited'],
    diagnostics: ['usage_receipt_unavailable'], provider_http_status: 429, retry_after_seconds: 90 }), [
    'The provider rate limited this operation.',
    'Billing evidence is unavailable. The original reservation remains subject to reconciliation.',
    'Provider response: HTTP 429.',
    'Wait at least 90 seconds before requesting analysis again.',
  ])
  assert.deepEqual(analysisExplanations({ status: 'deferred', diagnostics: ['provider_cooldown_active'], retry_after_seconds: 7 }), [
    'The provider is in a cooldown. This request sent no analysis for this listing.',
    'Wait at least 7 seconds before requesting analysis again.',
  ])
})

test('autonomous search only sends explicit per-request external authorization and supports abort', async () => {
  const { requestSearchReadiness, startJobSearch } = await import('./jobData.js')
  const signal = new AbortController().signal
  const calls = []
  const request = (...args) => { calls.push(args) }
  await requestSearchReadiness(request, signal)
  await startJobSearch(request, true, signal)
  await startJobSearch(request, false, signal)
  assert.deepEqual(calls, [
    ['/jobs/search/readiness', { signal }],
    ['/jobs/search', { method: 'POST', signal, body: '{"external_processing_authorized":true}' }],
    ['/jobs/search', { method: 'POST', signal, body: '{"external_processing_authorized":false}' }],
  ])
})

test('persisted match pages use candidate-neutral authenticated reads and separate account cache keys', async () => {
  const { requestMatchPage, matchQueryKey } = await import('./jobData.js')
  const signal = new AbortController().signal
  const request = async (url, options) => {
    assert.equal(url, '/jobs/matches?view=history&offset=12&limit=12')
    assert.deepEqual(options, { signal })
    return { jobs: [], total: 0 }
  }
  assert.deepEqual(await requestMatchPage(request, 'history', 12, signal), { jobs: [], total: 0 })
  assert.notDeepEqual(matchQueryKey('first'), matchQueryKey('second'))
})

test('validation filters combine live availability and mandatory evidence without treating unknown as unmet', () => {
  const assessed = (availability, satisfied, mandatory = true) => ({
    source_availability: availability,
    requirements: [{ requirement: { mandatory }, satisfied }],
  })
  const satisfied = assessed('verified_open', true)
  const unknown = assessed('verified_open', null)
  const unmet = assessed('uncertain', false)
  const preferred = assessed('verified_open', false, false)
  const items = [satisfied, unknown, unmet, preferred]

  assert.deepEqual(filterValidation(items, 'verified_open', 'satisfied'), [satisfied])
  assert.deepEqual(filterValidation(items, 'verified_open', 'unknown'), [unknown])
  assert.deepEqual(filterValidation(items, '', 'unmet'), [unmet])
  assert.equal(requirementLabel(true), 'Satisfied')
  assert.equal(requirementLabel(false), 'Unmet')
  assert.equal(requirementLabel(null), 'Insufficient information')
  const analyzed = { ...unknown, analysis: { groups: [{ priority: 'mandatory', satisfied: true }] } }
  assert.deepEqual(filterValidation([analyzed], '', 'satisfied'), [analyzed])
  assert.deepEqual(filterValidation([analyzed], '', 'unknown'), [])
})
