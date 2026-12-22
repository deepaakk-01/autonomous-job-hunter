const blockerCopy = {
  external_processing_not_authorized: ['External AI processing is not enabled for this request.', '/settings/ai'],
  recorded_consent_unavailable: ['Role-inference consent could not be verified. Try again after reviewing AI settings.', '/settings/ai'],
  profile_processing_restricted: ['Review your AI profile-processing privacy permission.', '/settings/ai'],
  recorded_consent_required: ['Accept the current role-inference disclosure in AI settings.', '/settings/ai'],
  budget_configuration_required: ['Configure a spending cap in AI settings before using this route.', '/settings/ai'],
  budget_exhausted: ['Your remaining budget is below the amount reserved for this request.', '/settings/ai'],
  budget_admission_unavailable: ['Budget admission could not be verified. Try again after reviewing AI settings.', '/settings/ai'],
  external_attempt_limit: ['The configured request limit was reached. Try again later or review AI settings.', '/settings/ai'],
  unverifiable_provider_cost: ['The configured provider route cannot currently be admitted safely.', '/settings/ai'],
  current_master_required: ['Upload a current master resume before generating roles.', '/onboarding'],
  ai_execution_stale: ['Your resume or processing settings changed. Refresh and check readiness again.', '/settings/ai'],
  active_inference: ['Role inference is already running. Refresh this page in a moment.', '/roles'],
  roles_already_available: ['Current career suggestions are already available for this profile version.', '/roles'],
  confirmed_facts_required: ['Confirm eligible facts from your resume before generating roles.', '/onboarding/review'],
}

export const roleQueryKey = (userId) => ['roles', userId, 'suggestions']

export function canRequestInference({ inFlight, authorized, blockers }) {
  return !inFlight && authorized && blockers.length === 0
}

export function inferenceNotice(outcome) {
  if (outcome === 'reused') return 'Your current role suggestions were reused for this profile version.'
  if (outcome === 'no_suggestions') return 'The inference completed, but did not return career role suggestions.'
  return 'Career role suggestions are ready.'
}

export function rankRoles(roles = []) {
  return [...roles].sort((left, right) => Number(right.confidence) - Number(left.confidence))
}

export function roleMetrics(roles = []) {
  return roles.reduce((totals, role) => ({
    roles: totals.roles + 1,
    searchTerms: totals.searchTerms + (Array.isArray(role.suggested_search_terms) ? role.suggested_search_terms.length : 0),
    evidence: totals.evidence + (Array.isArray(role.evidence) ? role.evidence.length : 0),
  }), { roles: 0, searchTerms: 0, evidence: 0 })
}

export function isRoleEligibleFact(fact) {
  return fact?.verification_status === 'confirmed'
    && !['professional_link', 'language'].includes(fact.fact_type)
}

export function confirmedFactMap(facts = []) {
  return new Map(facts.filter((fact) => fact?.verification_status === 'confirmed').map((fact) => [fact.fact_id, fact]))
}

export function factDisplayValue(value) {
  if (typeof value === 'string') return value
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    return [value.summary, ...(Array.isArray(value.details) ? value.details : [])]
      .filter((part) => typeof part === 'string' && part.trim())
  }
  return null
}

export function resolveRoleEvidence(role, factsById) {
  return (role.evidence || []).map((item) => ({
    fact: factsById.get(item.fact_id) || null,
    reason: item.evidence_reason,
  }))
}

export function blockerGuidance(code) {
  const [message, to] = blockerCopy[code] || ['AI role inference is currently unavailable. Check AI settings and try again later.', '/settings/ai']
  return { message, to }
}

export function roleErrorGuidance(error) {
  if (error?.status === 401) return { message: 'Your session has expired. Sign in again to continue.', to: '/login' }
  if (error?.code === 'role_storage_unavailable') return { message: 'Saved career suggestions could not be retrieved. Try loading this page again.', to: '/roles' }
  if (error?.status === 422 || error?.code === 'insufficient_facts') {
    return { message: 'There are not enough eligible confirmed facts yet. Review your resume facts first.', to: '/onboarding/review' }
  }
  if (error?.status === 409) {
    if (error?.code === 'active_inference') return blockerGuidance('active_inference')
    if (error?.code === 'roles_already_available') return blockerGuidance('roles_already_available')
    if (error?.code === 'stale_context') return { message: 'Your confirmed profile changed during inference. Review your current profile, then return to roles.', to: '/profile' }
    return { message: 'Your profile changed or another request completed. Review the current profile and refresh role suggestions.', to: '/profile' }
  }
  if (error?.status === 502) return { message: 'The AI response could not be validated. Your profile was not updated; try again later.', to: '/settings/ai' }
  if (error?.blockers?.length) return blockerGuidance(error.blockers[0])
  if (error?.status === 503) return { message: 'AI role inference is temporarily unavailable. Review processing readiness in AI settings.', to: '/settings/ai' }
  if (error?.status === 403) return blockerGuidance('external_processing_not_authorized')
  return { message: 'Career roles could not be loaded. Check your connection and try again.', to: '/roles' }
}
