export function filterJobs(jobs, location, source = '') {
  return jobs.filter((job) => (!location || job.location_text === location) && (!source || job.source_key === source))
}

export function discoveryMessages(metrics) {
  const messages = []
  if (metrics.sources_failed || metrics.sources_partial) messages.push(metrics.sources_succeeded || metrics.sources_partial
    ? 'Some sources failed or could only be read in part.'
    : 'No attempted source completed successfully.')
  if (metrics.sources_unattempted) messages.push('Some selected sources received no request.')
  if (!metrics.raw_postings) messages.push('No postings were retrieved.')
  else if (!metrics.valid_postings) messages.push('Postings were retrieved, but none passed validation.')
  else if (!metrics.results_returned) messages.push('Valid postings were retrieved, but none matched your current Career Roles.')
  return messages
}

export function sourceLabel(sourceKey) {
  const [provider] = sourceKey.split(':')
  return { greenhouse: 'Greenhouse', lever: 'Lever', ashby: 'Ashby', smartrecruiters: 'SmartRecruiters' }[provider] ?? provider
}

export function discoveryError(error) {
  switch (error?.code) {
    case 'current_roles_required':
    case 'job_discovery_profile_changed':
      return 'Review your current Career Roles before running discovery again.'
    case 'job_discovery_busy':
      return 'A discovery request is already running. Try again in a moment.'
    default:
      return 'Job discovery is temporarily unavailable. Try again in a moment.'
  }
}

export function discoverJobs(request, signal) {
  return request('/jobs/discover', { method: 'POST', signal })
}

export function requestSearchReadiness(request, signal) {
  return request('/jobs/search/readiness', { signal })
}

export function startJobSearch(request, authorized, signal) {
  return request('/jobs/search', { method: 'POST', signal, body: JSON.stringify({ external_processing_authorized: authorized }) })
}

export function requestDiscoveryPage(request, path, offset, limit, signal) {
  return request(`${path}?${new URLSearchParams({ offset, limit })}`, { signal })
}

export const validationBatchLimit = 4

export function requestJobValidation(request, ids, signal) {
  return request('/jobs/validate', { method: 'POST', body: JSON.stringify({ job_ids: ids }), signal })
}

export function requestJobAnalysis(request, ids, authorized, signal) {
  return request('/jobs/analyze', { method: 'POST', body: JSON.stringify({ job_ids: ids, external_processing_authorized: authorized }), signal })
}

export function requestRequirementReview(request, jobId, draft, signal, { action, reviewId, offset } = {}) {
  const query = new URLSearchParams()
  if (reviewId) query.set('review_id', reviewId)
  if (offset) query.set('offset', offset)
  const path = `/jobs/${encodeURIComponent(jobId)}/requirement-review${action ? `/${action}` : ''}${query.size ? `?${query}` : ''}`
  const options = draft ? { method: 'POST', body: JSON.stringify(draft), signal } : { signal }
  return request(path, options)
}

export function requestValidationResults(request, ids, signal) {
  return request('/jobs/validation-results', { method: 'POST', body: JSON.stringify({ job_ids: ids }), signal })
}

export function requestJobMatches(request, ids, signal, reviewId) {
  return request('/jobs/match', { method: 'POST', body: JSON.stringify({ job_ids: ids, ...(reviewId ? { review_id: reviewId } : {}) }), signal })
}

export function matchQueryKey(userId) {
  return ['job-matches', userId]
}

export function requestMatchPage(request, view, offset, signal) {
  return request(`/jobs/matches?${new URLSearchParams({ view, offset, limit: 12 })}`, { signal })
}

export function filterMatches(jobs, availability, mandatory, scope) {
  return jobs.filter((job) => (!availability || job.availability === availability)
    && (!mandatory || job.mandatory_evidence === mandatory)
    && (!scope || job.comparison_state === scope))
}

export function summarizeMatches(jobs) {
  return {
    compared: jobs.length,
    ready: jobs.filter((job) => job.comparison_state === 'current_analysis').length,
    preliminary: jobs.filter((job) => job.comparison_state === 'preliminary').length,
    needsAnalysis: jobs.filter((job) => ['preliminary', 'no_evidence'].includes(job.comparison_state)).length,
  }
}

export function requirementLabel(value) {
  return value === true ? 'Satisfied' : value === false ? 'Unmet' : 'Insufficient information'
}

export function filterValidation(items, availability, assessment) {
  return items.filter((item) => {
    if (availability && item.source_availability !== availability) return false
    if (!assessment) return true
    const groups = item.analysis?.groups ?? []
    const mandatory = groups.length ? groups.filter((group) => group.priority === 'mandatory')
      : item.requirements.filter((entry) => entry.requirement.mandatory)
    return mandatory.some(({ satisfied }) => assessment === 'unknown' ? satisfied == null : satisfied === (assessment === 'satisfied'))
  })
}
