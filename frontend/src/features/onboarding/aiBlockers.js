const descriptions = {
  external_processing_not_authorized: 'External AI processing is disabled or has not been authorized for this action.',
  profile_processing_restricted: 'In AI settings, review Allow AI profile processing and Document storage. Resume extraction and application tailoring also require Document storage set to Allow.',
  recorded_consent_required: 'Accept the current disclosure for this purpose in AI settings.',
  budget_configuration_required: 'Set a spending cap in AI settings to use this paid route.',
  budget_exhausted: 'The available budget is too low for this execution.',
  unverifiable_provider_cost: 'The configured provider cannot verify its maximum charge or fallback routing.',
  current_master_required: 'Upload a master resume to check readiness.',
  ai_execution_stale: 'Your master resume or processing attempt changed. Refresh and try again.',
  active_inference: 'Role inference is already running.',
}

export function describeBlocker(code) {
  return descriptions[code] || 'AI processing is currently unavailable.'
}
