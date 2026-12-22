import { useState } from 'react'
import PropTypes from 'prop-types'
import { jobsForTrack } from './discoveryView.js'

const trackLabels = { local: 'Local Jobs', remote: 'Remote Jobs' }
const statusLabels = { verified_open: 'Verified open', unverified: 'Apply status not confirmed' }
const ordinaryLabels = { 'on-site': 'On-site' }
const planningReasons = {
  authorization_required: 'Turn on “Allow AI query planning” for the next hunt.',
  external_processing_not_authorized: 'Start the backend with the AI-enabled launcher.',
  recorded_consent_required: 'Accept the Job search query planning disclosure in AI settings.',
  profile_processing_restricted: 'Enable profile processing in AI settings.',
  unverifiable_provider_cost: 'Check the configured route and billing readiness in AI settings.',
  budget_exhausted: 'Review the available AI budget in AI settings.',
  budget_configuration_required: 'Review the AI budget configuration in AI settings.',
  budget_admission_unavailable: 'Budget admission is temporarily unavailable. Try again shortly.',
  search_time_limit: 'The configured model timeout did not fit this search. Check the backend timeout.',
  invalid_query_plan: 'The model returned an unusable query plan. Try again shortly.',
  planning_no_supported_roles: 'The suggestions lacked enough supporting evidence. Try adding a target role.',
  planning_schema_validation: 'The model response did not match the role format. Try again shortly.',
  structured_output_parse_error: 'The provider returned roles the app could not parse. Try again shortly.',
  provider_schema_rejected: 'The provider rejected the structured role format. Check the configured model.',
  output_limit: 'The provider reached its output limit before finishing the role list.',
  provider_rate_limited: 'The model provider is rate limiting requests. Try again shortly.',
  provider_cooldown_active: 'The model provider requested a cooldown. Try again shortly.',
  provider_request_failed: 'The provider rejected the request. Check readiness in AI settings.',
  provider_temporarily_unavailable: 'The model provider is temporarily unavailable.',
  provider_transport_failure: 'The model provider could not be reached. Check provider availability.',
  planning_provider_rate_limited: 'The model provider is rate limiting requests. Try again shortly.',
  planning_provider_failed: 'The model provider did not complete the request. Check provider availability.',
  insufficient_profile_evidence: 'Add a target role or document relevant skills in your profile.',
}
const providerErrors = {
  subscription_inactive: 'Check the direct API subscription',
  credentials_rejected: 'Credentials rejected',
  quota_exhausted: 'Quota exhausted',
  rate_limited: 'Rate limited',
  timeout: 'Request timed out',
  invalid_response: 'Unexpected response',
  response_limit: 'Response too large',
  run_limit: 'Search time limit reached',
  source_unavailable: 'Source unavailable or unconfigured',
}
const providerStatuses = { complete: 'Complete', partial: 'Partial', unavailable: 'Unavailable' }

function source(job) {
  return job.publisher || job.sources[0]?.provider?.split(':')[0] || ''
}

export function DiscoveredJobResults({ result, onAdd, busy, draftKeys = [], onDraftPick }) {
  const [track, setTrack] = useState('local')
  const [page, setPage] = useState(1)
  const [filters, setFilters] = useState({ date: '', source: '', type: '', arrangement: '', status: '' })
  if (!result) return null

  const byTrack = { local: jobsForTrack(result, 'local'), remote: jobsForTrack(result, 'remote') }
  const activeTrack = track === 'remote' ? 'remote' : 'local'
  const jobs = byTrack[activeTrack]
  const options = {
    date: [['new', 'Newly discovered'], ['past', 'Previously discovered']],
    source: [...new Set(jobs.map(source).filter(Boolean))].sort().map((value) => [value, value]),
    type: [...new Set(jobs.map((job) => job.employment_type).filter(Boolean))].sort().map((value) => [value, value]),
    arrangement: [...new Set(jobs.map((job) => job.work_mode).filter(Boolean))].sort().map((value) => [value, ordinaryLabels[value] || value]),
    status: Object.entries(statusLabels),
  }
  const filtered = jobs.filter((job) =>
    (!filters.date || (filters.date === 'new') === job.new) &&
    (!filters.source || filters.source === source(job)) &&
    (!filters.type || filters.type === job.employment_type) &&
    (!filters.arrangement || filters.arrangement === job.work_mode) &&
    (!filters.status || filters.status === job.status))
  const { summary } = result
  const labels = { date: 'Discovery', source: 'Source', type: 'Employment', arrangement: 'Work arrangement', status: 'Verification' }

  function show(next) {
    setTrack(next)
    setFilters({ date: '', source: '', type: '', arrangement: '', status: '' })
    setPage(1)
  }

  return <section className="workspace-card" aria-live="polite">
    <h2>Discovered jobs</h2>
    <p>{byTrack.local.length} local · {byTrack.remote.length} remote · {summary.verified ?? result.local.length + result.remote.length} verified open</p>
    <p className="muted">{summary.new ?? 0} newly discovered · {summary.previous ?? 0} previously discovered · {summary.closed ?? 0} closed · {summary.expired ?? 0} expired · {summary.stale ?? 0} stale excluded</p>
    {summary.local_only && <p className="muted">Local results refreshed. The Remote tab shows saved results from earlier searches.</p>}
    <p className="muted">{summary.cached ? 'Recent results reused. ' : ''}{summary.searched_at &&
      <>Last searched {new Date(summary.searched_at).toLocaleString()}. </>}
      {summary.planning === 'llm' ? 'AI query plan.' : 'Limited search using existing roles.'}</p>
    {summary.planning !== 'llm' && <p className="muted">{planningReasons[summary.planning_reason] ||
      'AI query planning could not complete. Check readiness in AI settings.'}</p>}
    <p>{summary.providers_searched} sources searched · {summary.providers_unavailable} incomplete or unavailable
      {Number.isInteger(summary.automatic_selected) && <> · {summary.automatic_selected} automatically selected · {summary.packages_prepared} new packages · {summary.packages_reused ?? 0} packages reused</>}</p>
    {summary.new === 0 && <p className="muted">No new jobs were found. Any saved relevant jobs remain available here.</p>}
    <nav aria-label="Discovery track" className="hunt-actions">
      {Object.entries(trackLabels).map(([value, label]) => <button type="button" key={value}
        className={activeTrack === value ? 'button' : 'text-action'} aria-pressed={activeTrack === value}
        onClick={() => show(value)}>{label} ({byTrack[value].length})</button>)}
    </nav>
    <p className="muted">{activeTrack === 'local' ? summary.local_location || 'Choose a local search location.'
      : summary.remote_region || 'Remote eligibility location is unknown.'}</p>
    <p className="muted">Posting date and application status are checked separately. Listings with an unconfirmed
      apply status can still be open. Confirmed closed, expired, and stale listings are excluded.</p>
    <div className="hunt-fields">{Object.entries(options).map(([name, values]) =>
      <label key={name}>{labels[name]} <select value={filters[name]}
        onChange={(event) => { setFilters({ ...filters, [name]: event.target.value }); setPage(1) }}>
        <option value="">All</option>{values.map(([value, label]) => <option value={value} key={value}>{label}</option>)}
      </select></label>)}</div>
    <div className="discovery-cards">
      {filtered.slice(0, page * 8).map((job) => <article className="discovery-card" key={`${job.track}:${job.key}`}>
        <h3>{job.title}</h3>
        <p>{[job.employer, job.location, job.work_mode, job.employment_type].filter(Boolean).join(' · ') || 'Employer and location unconfirmed'}</p>
        <p className="muted">{[source(job), statusLabels[job.status], job.new ? 'Newly discovered' : 'Previously discovered',
          job.publication_date ? `Posted ${new Date(job.publication_date).toLocaleDateString()}` : 'Posting date unconfirmed',
          job.salary].filter(Boolean).join(' · ')}</p>
        <p>{job.relevance}</p>
        {job.match_status && <p className="muted">{{
          strong: 'Strong match', stretch: 'Stretch opportunity', uncertain: 'Qualifications need review',
        }[job.match_status]}</p>}
        {job.auto_selection && <p className="muted">{job.auto_selection}</p>}
        {job.status === 'unverified' && job.verification_outcome && <p className="muted">{{
          unsupported: 'This source could not be checked automatically. Open the listing to check how to apply.',
          verification_budget: 'Verification deferred because the request limit was reached.',
          deadline: 'Verification deferred because the search window ended.',
          official_match_not_found: 'No matching vacancy was found on a supported employer hiring site.',
          official_match_uncertain: 'An employer result was found, but the exact vacancy or its apply route could not be confirmed.',
          official_lookup_unavailable: 'The employer lookup did not complete. Open the original listing to check.',
        }[job.verification_outcome]}</p>}
        {job.last_verified && job.availability_evidence &&
          <p className="muted">{job.availability_evidence}</p>}
        {job.sources.length > 1 && <p className="muted">Also listed on {job.sources.slice(1).map((item) => (
          <a className="quiet-link" key={item.url} href={item.url} target="_blank" rel="noopener noreferrer">
            {item.publisher || new URL(item.url).hostname}
          </a>
        )).reduce((links, link) => links.length ? [...links, ', ', link] : [link], [])}.</p>}
        {job.limitations.length > 0 && <ul>{job.limitations.map((text) => <li key={text}>{text}</li>)}</ul>}
        <details><summary>View job details</summary>
          <p className="discovery-description">{job.description || 'The source did not provide a description.'}</p>
          {job.requirements.length > 0 && <ul>{job.requirements.map((item) => <li key={item}>{item}</li>)}</ul>}
          {job.experience_evidence?.length > 0 && <ul>{job.experience_evidence.map((rule, index) =>
            <li key={index}>
              {rule.priority === 'mandatory' ? 'Required' : rule.priority === 'preferred' ? 'Preferred' : 'Priority unclear'}
              {rule.minimum_months > 0 && <> · Minimum {rule.minimum_months} months</>}
              {rule.project_alternative && <> · Relevant projects accepted as an alternative</>}
              <blockquote>{rule.evidence}</blockquote>
            </li>)}</ul>}
        </details>
        <div className="hunt-actions">
          <a className="quiet-link" href={job.url} target="_blank" rel="noopener noreferrer">{job.status === 'verified_open' ? 'Open listing' : 'Open listing to check how to apply'}</a>
          {onDraftPick && (!job.selected || job.selected === 'removed') && <label className="check-line">
            <input type="checkbox" checked={draftKeys.includes(job.key)}
              disabled={busy || (!draftKeys.includes(job.key) && draftKeys.length >= 5)}
              onChange={(event) => onDraftPick(job.key, event.target.checked)}/> Select {job.title} for draft
          </label>}
          {onAdd && <button type="button" className="button" disabled={busy || Boolean(job.selected && job.selected !== 'removed')}
            onClick={() => onAdd(job.key)}>{job.selected && job.selected !== 'removed' ? 'In Applications' : 'Add to Applications'}</button>}
        </div>
      </article>)}
    </div>
    {!filtered.length && <p>No jobs match this view.</p>}
    {filtered.length > page * 8 && <button className="button" type="button" onClick={() => setPage(page + 1)}>Show more results</button>}
    <details>
      <summary>Source details</summary>
      <p>{summary.duplicates ?? 0} duplicate records omitted from relevant results · {summary.undated ?? 0} excluded for unconfirmed posting date
        {summary.backfill_requests > 0 && <> · {summary.backfill_requests} backfill requests</>}</p>
      {summary.providers?.length ? <ul>{summary.providers.map((report, index) => {
        const name = report.company_name || report.source_key?.split(':')[0] || 'Unknown source'
        const status = providerStatuses[report.status] || (report.error || !report.attempted ? 'Unavailable' : 'Complete')
        const details = [
          Number.isInteger(report.requests) && report.requests > 0 && `${report.requests} requests`,
          Number.isInteger(report.retrieved) && `${report.retrieved} records retrieved`,
          report.invalid > 0 && `${report.invalid} invalid records`,
          report.limited > 0 && `${report.limited} over source limit`,
          Number.isInteger(report.normalized) && `${report.normalized} unique normalized`,
          Number.isInteger(report.stale) && `${report.stale} stale`,
          report.unknown_publication > 0 && `${report.unknown_publication} undated`,
          report.unrelated > 0 && `${report.unrelated} unrelated`,
          Number.isInteger(report.duplicate_records) && `${report.duplicate_records} repeated records`,
          Number.isInteger(report.outside_scope) && `${report.outside_scope} outside search area`,
          report.experience_review > 0 && `${report.experience_review} need experience review`,
          report.experience_mismatch > 0 && `${report.experience_mismatch} unsuitable experience requirements`,
          report.geographic_mismatch > 0 && `${report.geographic_mismatch} geographically ineligible`,
          report.verification_attempted > 0 && `${report.verification_attempted} verification requests`,
          report.confirmed_open > 0 && `${report.confirmed_open} confirmed open by evidence`,
          report.closed > 0 && `${report.closed} closed`,
          report.expired > 0 && `${report.expired} expired`,
          report.deadline > 0 && `${report.deadline} past the verification deadline`,
          report.verification_budget > 0 && `${report.verification_budget} over verification budget`,
          report.unsupported > 0 && `${report.unsupported} not supported by automatic apply checks`,
          Number.isInteger(report.open) && `${report.open} active in shortlist`,
          Number.isInteger(report.unverified) && `${report.unverified} shown as unverified`,
        ].filter(Boolean)
        return <li key={report.source_key || index}>
          <strong>{name}</strong> · {status}
          {details.length > 0 && <p className="muted">{details.join(' · ')}</p>}
          {(report.errors || (report.error ? [report.error] : [])).map((error) =>
            <p key={error} className="muted">{providerErrors[error] || 'Incomplete source response'}</p>)}
          {Object.keys(report.verification_reasons || {}).length > 0 && <details>
            <summary>Availability reasons</summary>
            <ul>{Object.entries(report.verification_reasons).map(([reason, count]) =>
              <li key={reason}>{count} · {reason}</li>)}</ul>
          </details>}
          {Object.keys(report.geography_reasons || {}).length > 0 && <details>
            <summary>Geographic exclusions</summary>
            <ul>{Object.entries(report.geography_reasons).map(([reason, count]) =>
              <li key={reason}>{count} · {reason}</li>)}</ul>
          </details>}
          {summary.requests?.some((attempt) => attempt.provider === report.source_key) && <details>
            <summary>Search requests</summary>
            <ul>{summary.requests.filter((attempt) => attempt.provider === report.source_key).map((attempt, index) =>
              <li key={index}>{[
                attempt.track === 'remote' ? 'Remote' : 'Local', attempt.query, attempt.location,
                attempt.portal_domain ? `Public index: ${attempt.portal_domain}` : null,
                attempt.country?.toUpperCase(), attempt.date_window,
                attempt.page ? `page ${attempt.page}` : attempt.continuation ? 'next page' : 'first page',
                attempt.http_status ? `HTTP ${attempt.http_status}` : providerErrors[attempt.error],
                attempt.outcome, attempt.timeout_phase, `${attempt.duration_ms} ms`,
                attempt.read_timeout_seconds ? `read limit ${attempt.read_timeout_seconds}s` : '',
                `${attempt.raw_records} retrieved`, `${attempt.normalized} normalized`,
                ...Object.entries(attempt.normalization_rejections || {}).map(([reason, count]) => `${count} · ${reason}`),
              ].filter(Boolean).join(' · ')}</li>)}</ul>
          </details>}
        </li>
      })}</ul> : <p>Source coverage will appear after a search.</p>}
    </details>
  </section>
}

DiscoveredJobResults.propTypes = { result: PropTypes.object, onAdd: PropTypes.func, busy: PropTypes.bool,
  draftKeys: PropTypes.arrayOf(PropTypes.string), onDraftPick: PropTypes.func }
