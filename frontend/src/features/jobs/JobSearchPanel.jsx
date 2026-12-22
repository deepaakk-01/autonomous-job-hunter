import PropTypes from 'prop-types'
import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { Radar, ShieldCheck } from 'lucide-react'
import { useAuth } from '../auth/AuthProvider.jsx'
import { describeBlocker } from '../onboarding/aiBlockers.js'
import { roleQueryKey } from '../roles/roleData.js'
import { matchQueryKey, requestSearchReadiness, startJobSearch } from './jobData.js'
import { MatchCard } from './JobMatches.jsx'
import { searchCodeText } from './searchAnalysis.js'
import './jobMatches.css'

const outcomes = {
  completed: 'Completed', partial: 'Partially completed', blocked: 'Blocked', failed: 'Failed',
  interrupted: 'Interrupted', skipped: 'Skipped',
}
const names = {
  profile: 'Confirmed profile', career_roles: 'Career roles', saved_opportunities: 'Saved opportunities',
  discovery: 'Public source discovery', opportunity_selection: 'Opportunity selection', listing_validation: 'Listing validation',
  requirements_analysis: 'Requirements analysis', matching: 'Matching and ranking',
}
const sourceIssues = {
  timeout: 'Timed out', rate_limited: 'Rate limited', source_unavailable: 'Source unavailable',
  invalid_response: 'Response could not be validated', response_limit: 'Response limit reached',
  run_limit: 'Retrieval window ended', page_limit: 'Page limit reached',
}
const explanations = {
  roles_reused: 'Current career roles were reused.',
  roles_inferred: 'New career roles were saved.',
  saved_batch_ready: 'The current saved jobs already fill the comparison batch.',
  no_suitable_saved_opportunities: 'No matching current postings were found in the sources checked.',
  insufficient_confirmed_facts: 'Upload a current resume and confirm usable facts in Resume setup.',
  search_inputs_changed: 'Your profile, career roles, or saved listing changed. Start a new search.',
  search_time_limit: 'The search reached its dispatch limit. Review saved results and try again.',
  search_analysis_limit: 'This search used its new-analysis allowance. Compare more listings in a separate action.',
  source_validation_required: 'The source could not confirm publication. Review the listing before analyzing it.',
  listing_manual_review_required: 'The posting needs manual review before sending it for analysis.',
  public_source_busy: 'Public source checks are busy. Try again shortly.',
  job_sources_unavailable: 'The selected public sources were unavailable.',
  source_failure: 'Some public sources failed. Available results were retained.',
  search_storage_unavailable: 'Saved search data could not be read or updated.',
  provider_authentication_failed: 'The configured provider rejected authentication.',
  provider_temporarily_unavailable: 'The configured provider could not complete the request.',
  provider_unavailable: 'The configured provider could not complete the request.',
  provider_request_failed: 'The configured provider did not complete the request.',
  invalid_model_output: 'The provider did not return usable career roles.',
  invalid_structured_output: 'The provider response did not match the required analysis format.',
  incomplete_alternatives: 'Some alternative qualification groups could not be verified.',
  unsupported_terms: 'Some returned terms were unsupported by the listing.',
  uncovered_requirements: 'Some explicit requirements lacked grounded coverage.',
  analysis_storage_unavailable: 'The analysis could not be saved.',
  no_suggestions: 'No new grounded career roles were produced.',
}

function AssessmentCards({ title, jobs, validation, selection }) {
  if (!jobs.length) return null
  return <section className="jm-cohort">
    <h3>{title}</h3>
    <div className="jm-grid">{jobs.map((job) => <MatchCard key={job.match_id ?? job.job_id} job={job}
      validation={validation.get(job.job_id)} selectionReasons={selection?.[job.job_id]} controlsId="manual-job-search" />)}</div>
  </section>
}
AssessmentCards.propTypes = { title: PropTypes.string.isRequired, jobs: PropTypes.array.isRequired, validation: PropTypes.instanceOf(Map).isRequired, selection: PropTypes.object }

export function JobSearchPanel() {
  const { request, identity } = useAuth()
  const cache = useQueryClient()
  const active = useRef(null)
  const [authorized, setAuthorized] = useState(false)
  const [pending, setPending] = useState(false)
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')
  const readiness = useQuery({ queryKey: ['job-search-readiness', identity.user_id],
    queryFn: ({ signal }) => requestSearchReadiness(request, signal) })
  useEffect(() => () => active.current?.abort(), [])

  async function run() {
    if (active.current || !readiness.data?.profile_ready) return
    const controller = new AbortController()
    active.current = controller
    setPending(true)
    setResult(null)
    setError('')
    try {
      const response = await startJobSearch(request, authorized, controller.signal)
      if (controller.signal.aborted) return
      setResult(response)
      for (const key of [matchQueryKey(identity.user_id), ['job-discovery', identity.user_id],
        ['job-search-readiness', identity.user_id], roleQueryKey(identity.user_id)]) {
        void cache.invalidateQueries({ queryKey: key })
      }
    } catch (failure) {
      if (!controller.signal.aborted && failure.name !== 'AbortError') {
        setError(failure.code === 'job_search_busy' ? 'A search is already running for this account.'
          : 'The search could not finish. Open saved jobs or match history to review completed work.')
      }
    } finally {
      active.current = null
      if (!controller.signal.aborted) {
        setAuthorized(false)
        setPending(false)
      }
    }
  }

  const limits = readiness.data?.limits
  const validation = new Map((result?.validations ?? []).map((row) => [row.job_id, row]))
  const coverage = result?.source_coverage
  const stages = result?.stages ?? []
  const showSettings = stages.some((stage) => stage.codes.some((code) => /consent|budget|provider|processing/.test(code)))
  const metrics = result ? [
    ['Discovered', result.discovered], ['Source checks', result.source_checks], ['Confirmed open', result.verified_open],
    ['Completed analyses', result.completed_analyses], ['Incomplete analyses', result.incomplete_analyses],
    ['Scored', result.scored], ['Unscored', result.unscored],
  ] : []

  return <section className="jm-workspace search-panel" aria-labelledby="autonomous-job-search">
    <header className="jm-header">
      <div>
        <h2 id="autonomous-job-search">Find Suitable Jobs</h2>
        <p>Check saved jobs and public employer boards, then compare opportunities with your confirmed profile.</p>
      </div>
      <span className="jm-employer"><Radar size={20} aria-hidden="true" /></span>
    </header>
    {readiness.isPending && <p role="status">Checking profile readiness…</p>}
    {readiness.isError && <div className="workspace-actions"><p role="alert">Profile readiness could not be loaded.</p>
      <button type="button" className="workspace-secondary" onClick={() => readiness.refetch()}>Retry readiness check</button></div>}
    {readiness.data && <>
      <div className="search-readiness">
        <ShieldCheck size={18} aria-hidden="true" />
        <p><strong>{readiness.data.profile_ready ? 'Profile ready' : 'Profile needs confirmed facts'}</strong>
          {` · ${readiness.data.confirmed_facts} confirmed facts · ${readiness.data.current_roles} current career roles`}</p>
        {!readiness.data.profile_ready && <Link className="jm-back" to="/onboarding">Open Resume setup</Link>}
      </div>
      <p className="search-bounds">Up to {limits.max_sources} public boards when discovery is needed, {limits.max_listings} listings checked, and {limits.dispatch_seconds} seconds to start work.
        AI is limited to {limits.max_new_role_operations} role operation and {limits.max_new_analysis_operations} new listing analyses, with up to {limits.attempts_per_operation} attempts per operation under the configured policy.</p>
      {readiness.data.external_processing_enabled ? <label className="check-line">
        <input type="checkbox" checked={authorized} disabled={pending} onChange={(event) => setAuthorized(event.target.checked)} />
        Allow external AI for this search. Role inference can send confirmed profile facts. Requirements analysis sends public listing text. Each purpose still needs its own consent, privacy permission, and budget approval.
      </label> : <p>External AI is disabled. The search can reuse existing career roles and completed analyses.</p>}
    </>}
    <div className="workspace-actions">
      <button type="button" className="button" disabled={pending || !readiness.data?.profile_ready} onClick={run}>
        <Radar size={16} aria-hidden="true" />{pending ? 'Searching…' : 'Find Suitable Jobs'}
      </button>
      <a href="#manual-job-search" className="quiet-link" onClick={(event) => {
        event.preventDefault()
        document.getElementById('manual-job-search')?.focus()
      }}>Manual controls</a>
    </div>
    {pending && <p className="jm-announcement" role="status">Search in progress. The stage summary appears when this request returns.</p>}
    {error && <p className="workspace-error jm-announcement" role="alert">{error}</p>}
    {result && <div className="search-summary">
      <h3 role="status">{outcomes[result.outcome]}</h3>
      <dl className="jm-metrics">{metrics.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
      {coverage && <p>Public sources · {coverage.sources_attempted} of {coverage.sources_selected} attempted · {coverage.sources_succeeded} complete · {coverage.sources_partial} partial · {coverage.sources_failed} failed</p>}
      {result.sources.length > 0 && <details className="jm-evidence">
        <summary>Source coverage</summary>
        <ul className="jm-evidence-body search-stages">{result.sources.map((source, index) => <li key={`${source.source_name}-${index}`}>
          {source.source_name} · {outcomes[source.status] ?? 'Pending'} · {source.result_count} saved
          {sourceIssues[source.error_code] && ` · ${sourceIssues[source.error_code]}`}
        </li>)}</ul>
      </details>}
      <p>{result.saved_considered} of {result.saved_total} saved listings reviewed · {result.selected} selected · {result.reused_analyses} analyses reused · {result.failed_analyses} analyses failed</p>
      <details className="jm-evidence">
        <summary>Stage summary</summary>
        <ol className="jm-evidence-body search-stages">{stages.map((stage) => <li key={stage.name}>
          <strong>{names[stage.name]} · {outcomes[stage.status]}</strong>
          {stage.codes.map((code) => <p key={code}>{searchCodeText[code] ?? explanations[code] ?? describeBlocker(code)}</p>)}
        </li>)}</ol>
      </details>
      {showSettings && <Link className="jm-back" to="/settings/ai">Review AI settings</Link>}
      {result.validations.some((row) => row.warnings.length > 0 || row.source_availability === 'unavailable') && <details className="jm-evidence">
        <summary>Listings needing review</summary>
        <ul className="jm-evidence-body search-stages">{result.validations.filter((row) => row.warnings.length || row.source_availability === 'unavailable')
          .map((row) => <li key={row.job_id}><strong>{row.title}</strong><p>{row.source_evidence}</p>
            {row.warnings.map((warning) => <p key={warning.message}>{warning.message}</p>)}</li>)}</ul>
      </details>}
      <AssessmentCards title="Ranked opportunities" jobs={result.ranked_opportunities} validation={validation} selection={result.selection_reasons} />
      <AssessmentCards title="Unscored opportunities" jobs={result.unscored_opportunities} validation={validation} selection={result.selection_reasons} />
      <AssessmentCards title="Ineligible assessments" jobs={result.ineligible_assessments} validation={validation} selection={result.selection_reasons} />
    </div>}
  </section>
}
