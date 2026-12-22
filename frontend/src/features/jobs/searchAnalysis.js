import { describeBlocker } from '../onboarding/aiBlockers.js'

export const searchCodeText = {
  refresh_insufficient_viable_jobs: 'There were too few viable saved opportunities in this window.',
  refresh_stale_pool: 'Most selected listings lacked a recent snapshot or verified source check.',
  refresh_no_unprocessed_jobs: 'The current window lacked fresh listings ready for a first analysis.',
  refresh_low_role_diversity: 'The selected listings covered one role, with too few unprocessed alternatives.',
  rotate_saved_pool: 'This window had no fresh jobs ready for a first analysis. The next search will inspect another window.',
  discovery_recently_attempted: 'A recent discovery run is still within the refresh interval.',
  fresh_unprocessed_jobs: 'Fresh saved opportunities are available for analysis.',
  search_analysis_limit: 'The new-analysis allowance was used before this listing.',
  search_time_limit: 'The dispatch window ended before this listing could be analyzed.',
  listing_manual_review_required: 'The listing needs manual review before analysis.',
  source_validation_required: 'The source did not confirm publication.',
  provider_rate_limited: 'The provider rate limited this operation.',
  provider_cooldown_active: 'The provider is in a cooldown. This request sent no analysis for this listing.',
  provider_transport_failure: 'The provider connection failed or timed out.',
  provider_temporarily_unavailable: 'The provider returned a temporary error.',
  provider_authentication_failed: 'The configured provider rejected authentication.',
  provider_request_failed: 'The provider did not complete the request.',
  provider_schema_rejected: 'The provider did not accept the requested structured output.',
  structured_output_parse_error: 'The response was received but could not be parsed into the analysis schema.',
  invalid_structured_output: 'The response did not match the required analysis structure.',
  provider_input_limit: 'The provider rejected the description at its input limit.',
  input_limit: 'Not all source passages fit within the input limit.',
  output_limit: 'The response reached the output limit.',
  usage_receipt_unavailable: 'Billing evidence is unavailable. The original reservation remains subject to reconciliation.',
  source_passages_omitted: 'Some source passages could not be safely included.',
  no_source_passages: 'No complete source passages were available to analyze.',
  model_reported_incomplete: 'The provider reported incomplete coverage.',
  empty_output: 'The response established no grounded requirements.',
  invalid_evidence_reference: 'A requirement referenced an unavailable passage.',
  invalid_group: 'A qualification group did not pass validation.',
  duplicate_group: 'The response repeated a qualification group.',
  analysis_storage_unavailable: 'The analysis could not be saved.',
  analysis_in_progress: 'Another request is analyzing this listing.',
  incomplete_alternatives: 'Some alternatives could not be verified.',
  unsupported_terms: 'Some terms were unsupported by the posting.',
  uncovered_requirements: 'Some explicit conditions remained uncovered.',
}

export const selectionReasonText = {
  exact_role_title: 'The title matches a current career role.',
  related_role_title: 'The title is related to a current career role.',
  related_role_context: 'The title and description support a related career role.',
  related_professional_evidence: 'Confirmed professional experience supports the related role.',
  related_internship_or_project: 'A confirmed internship or project supports the related role.',
  seniority_unverified: 'The advertised seniority still needs evidence.',
  seniority_supported: 'Confirmed evidence supports the advertised seniority.',
  entry_level_listing: 'The listing advertises an entry or early-career level.',
  explicit_duration_gap: 'Confirmed facts show a gap against an explicit experience requirement.',
  explicit_duration_supported: 'Confirmed facts support an explicit experience requirement.',
  advertised_location_restriction: 'The posting has a location restriction. Geographic eligibility is unknown.',
  advertised_work_arrangement: 'The posting states its work arrangement.',
  compatible_analysis: 'A compatible completed analysis was available.',
  prior_analysis_failed: 'An earlier analysis attempt failed. This listing remains available for review.',
  prior_analysis_incomplete: 'An earlier extraction was incomplete. This listing remains available for review.',
  not_reviewed_this_session: 'This listing was outside recent selections in this server process.',
  previously_verified_open: 'The source previously confirmed publication.',
}

export function analysisBadge(analysis) {
  if (!analysis) return undefined
  const blocker = analysis.blockers?.[0]
  if (analysis.status === 'reused') return 'Completed analysis reused'
  if (analysis.status === 'incomplete') return 'Incomplete extraction'
  if (analysis.status === 'deferred') return 'Analysis deferred'
  if (analysis.status === 'failed') return 'Analysis failed'
  if (blocker === 'search_analysis_limit') return 'Analysis allowance used'
  if (blocker === 'search_time_limit') return 'Dispatch window ended'
  if (analysis.status === 'skipped') return 'Analysis skipped'
  if (analysis.status === 'blocked') {
    if (blocker?.includes('consent')) return 'Consent required'
    if (blocker?.includes('budget')) return 'Budget blocked'
    if (blocker === 'external_processing_not_authorized') return 'AI authorization required'
    return 'Analysis blocked'
  }
  return undefined
}

export function analysisExplanations(analysis) {
  const primary = [...(analysis?.blockers ?? []), ...(analysis?.issues ?? []), ...(analysis?.diagnostics ?? [])]
  if (primary.includes('structured_output_parse_error') || primary.includes('provider_schema_rejected')) {
    const generic = primary.indexOf('invalid_structured_output')
    if (generic !== -1) primary.splice(generic, 1)
  }
  const details = [...new Set(primary.map((code) => searchCodeText[code] ?? describeBlocker(code)))]
  if (analysis?.provider_http_status === 429) details.push('Provider response: HTTP 429.')
  if (Number.isSafeInteger(analysis?.retry_after_seconds) && analysis.retry_after_seconds > 0) {
    details.push(`Wait at least ${analysis.retry_after_seconds} seconds before requesting analysis again.`)
  }
  return details
}
