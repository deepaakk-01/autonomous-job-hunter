import PropTypes from 'prop-types'
import { useEffect, useId, useRef, useState } from 'react'
import { ScanSearch } from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider.jsx'
import { filterValidation, matchQueryKey, requestJobAnalysis, requestJobMatches, requestJobValidation, requestValidationResults, requirementLabel, sourceLabel, validationBatchLimit } from './jobData.js'
import { JobMatches } from './JobMatches.jsx'
import { RequirementReviewAction } from './RequirementReview.jsx'
import { analysisExplanations } from './searchAnalysis.js'

const availabilityLabels = {
  verified_open: 'Publication confirmed at this source',
  unavailable: 'Unavailable at this source',
  uncertain: 'Availability unconfirmed',
}

const savedAvailabilityLabels = { verified_open: 'Verified open', unavailable: 'Unavailable', uncertain: 'Unconfirmed' }
const analysisStatuses = {
  current: 'Current saved analysis', generated: 'New analysis saved', reused: 'Saved analysis reused',
  missing: 'No AI analysis saved', stale: 'A prior analysis needs refresh', blocked: 'AI analysis blocked',
  incomplete: 'Incomplete analysis', failed: 'AI analysis failed', unavailable: 'Analysis unavailable for this listing',
  deferred: 'Analysis deferred', skipped: 'Analysis skipped',
}
const priorities = { mandatory: 'Mandatory', preferred: 'Preferred', ambiguous: 'Obligation unclear' }
const relations = { any_of: 'Any one of', all_of: 'All of', ambiguous: 'Relationship unclear' }
function Analysis({ analysis }) {
  const details = analysisExplanations(analysis)
  return <section>
    <h4>Job requirements</h4>
    <p>{analysisStatuses[analysis.status]}{analysis.analyzed_at && ` · ${new Date(analysis.analyzed_at).toLocaleString()}`}</p>
    {analysis.status === 'incomplete' && <>
      <p>Review the original posting for full coverage. Any groups shown below passed evidence checks.</p>
    </>}
    {details.length > 0 && <ul>{details.map((detail) => <li key={detail}>{detail}</li>)}</ul>}
    {analysis.groups.length > 0 && <ul>{analysis.groups.map((group) => <li key={`${group.evidence_id}-${group.kind}`}>
      <p><strong>{priorities[group.priority]} · {requirementLabel(group.satisfied)}</strong></p>
      {relations[group.relation] && <p>{relations[group.relation]}<span>{` — ${group.items.join(' · ')}`}</span></p>}
      <p><q className="whitespace-pre-line">{group.evidence}</q> {group.explanation}</p>
    </li>)}</ul>}
  </section>
}
Analysis.propTypes = { analysis: PropTypes.object.isRequired }

function Report({ item, onReviewedCompare }) {
  return <article className="workspace-card">
    <h3>{item.title}</h3>
    <p><strong>{availabilityLabels[item.source_availability]}</strong> · {sourceLabel(item.source_key)} · {new Date(item.checked_at).toLocaleString()}</p>
    <p>Saved job availability <strong>{savedAvailabilityLabels[item.saved_availability]}</strong></p>
    <p>{item.source_evidence}</p>
    {item.content_changed && <p>The live posting differs from the saved discovery snapshot.</p>}
    {item.warnings.length > 0 && <section>
      <h4>Warnings to review</h4>
      <ul>{item.warnings.map((warning) => <li key={warning.message}>{warning.message} <q>{warning.evidence}</q></li>)}</ul>
    </section>}
    {item.verification_history.length > 0 && <details>
      <summary>Saved source checks ({item.verification_history.length})</summary>
      <ul>{item.verification_history.map((check) => <li key={check.verification_id}>
        <strong>{availabilityLabels[check.outcome]}</strong> · {new Date(check.checked_at).toLocaleString()}
        <p>{check.evidence}</p>
        {check.warnings.map((warning) => <p key={warning.message}>{warning.message} <q>{warning.evidence}</q></p>)}
      </li>)}</ul>
    </details>}
    {item.analysis && <Analysis analysis={item.analysis} />}
    {onReviewedCompare && ['incomplete', 'failed'].includes(item.analysis?.status) && <RequirementReviewAction jobId={item.job_id}
      onCompare={(reviewId) => onReviewedCompare(item.job_id, reviewId)} />}
    {item.requirements.length > 0 && !item.analysis?.groups.length && <>
      <h4>Local requirements preview</h4>
      <p>Evidence from the {item.used_live_content ? 'live posting' : 'saved snapshot'}.</p>
      <ul>{item.requirements.map(({ requirement, satisfied, explanation }, index) => <li key={`${requirement.kind}-${index}`}>
        <p><strong>{requirement.mandatory ? 'Mandatory' : 'Preferred'} · {requirementLabel(satisfied)}</strong></p>
        <p><q>{requirement.evidence}</q> {explanation}</p>
      </li>)}</ul>
    </>}
  </article>
}
Report.propTypes = { item: PropTypes.object.isRequired, onReviewedCompare: PropTypes.func }

export function JobValidation({ renderCards, savedJobs = [], readOnly = false, allowRecheck = false }) {
  const { request, identity } = useAuth()
  const queryClient = useQueryClient()
  const [selected, setSelected] = useState([])
  const [status, setStatus] = useState(null)
  const [results, setResults] = useState([])
  const [matches, setMatches] = useState([])
  const [availability, setAvailability] = useState('')
  const [assessment, setAssessment] = useState('')
  const [authorized, setAuthorized] = useState(false)
  const controller = useRef(null)
  const controlsId = useId()
  const savedId = useId()
  useEffect(() => () => controller.current?.abort(), [])

  function toggle(id) {
    setMatches([])
    if (status?.action === 'match') setStatus(null)
    setSelected((previous) => previous.includes(id)
      ? previous.filter((value) => value !== id)
      : previous.length < validationBatchLimit ? [...previous, id] : previous)
  }

  async function run(action, jobId, reviewId) {
    const ids = reviewId ? [jobId] : selected
    if (controller.current || ids.length === 0) return
    if (action === 'analyze' && !authorized) return
    const active = new AbortController()
    controller.current = active
    setStatus({ pending: true, action, jobId, reviewId })
    setMatches([])
    if (action !== 'match') {
      setResults([])
      setAvailability('')
      setAssessment('')
    }
    try {
      const result = action === 'match' ? await requestJobMatches(request, ids, active.signal, reviewId)
        : action === 'analyze' ? await requestJobAnalysis(request, selected, authorized, active.signal)
          : action === 'load' ? await requestValidationResults(request, selected, active.signal)
            : await requestJobValidation(request, selected, active.signal)
      if (!active.signal.aborted) {
        if (action === 'match') setMatches(result.jobs)
        else setResults(result.jobs)
        if (action !== 'load') void queryClient.invalidateQueries({ queryKey: matchQueryKey(identity.user_id) })
        setStatus({ count: result.jobs.length, action, jobId, reviewId })
      }
    } catch (error) {
      if (!active.signal.aborted && error.name !== 'AbortError') {
        const messages = {
          validation_inputs_changed: 'Your profile or a saved posting changed during validation. Reload the list and try again.',
          validation_job_not_available: 'One of these jobs is no longer in your current saved results.',
          job_validation_busy: 'Another public-source check is running. Try again shortly.',
          match_inputs_changed: 'Your confirmed profile or saved job evidence changed during comparison. Reload and compare again.',
          match_job_not_available: 'One of these jobs is no longer available to compare.',
        }
        const operation = action === 'match' ? 'Comparison' : 'Validation'
        setStatus({ action, jobId, reviewId, error: messages[error.code] || `${operation} is temporarily unavailable. Try again shortly.` })
      }
    } finally {
      controller.current = null
      if (action === 'analyze' && !active.signal.aborted) setAuthorized(false)
    }
  }

  const visible = filterValidation(results, availability, assessment)
  const compareReview = (jobId, reviewId) => run('match', jobId, reviewId)
  return <>
    {(readOnly || savedJobs.length > 0) && <section className="workspace-card mt-4" id={controlsId} tabIndex={-1}>
      <h2>{readOnly ? 'Saved source checks and analysis' : 'Validate Jobs'}</h2>
      <p>Select up to {validationBatchLimit} jobs.</p>
      <div className="workspace-actions">
      {(!readOnly || allowRecheck) && <button type="button" className="workspace-secondary" disabled={!selected.length || status?.pending} onClick={() => run('validate')}>
        {`Validate Jobs (${selected.length})`}
      </button>}
      <button type="button" className="workspace-secondary" disabled={!selected.length || status?.pending} onClick={() => run('load')}>
        Load saved evidence
      </button>
      {!readOnly && <button type="button" className="button justify-center" disabled={!selected.length || status?.pending} onClick={() => run('match')}>
        <ScanSearch size={16} aria-hidden="true" /> Compare selected jobs{selected.length > 0 && ` (${selected.length})`}
      </button>}
      </div>
      {!readOnly && <>
        <label className="check-line"><input type="checkbox" checked={authorized} disabled={status?.pending}
          onChange={(event) => setAuthorized(event.target.checked)} /> Authorize sending the selected public job descriptions to the configured AI provider for this request.</label>
        <div className="workspace-actions">
          <button type="button" className="workspace-secondary" disabled={!selected.length || !authorized || status?.pending} onClick={() => run('analyze')}>Analyze Job Requirements</button>
          <Link className="quiet-link" to="/settings/ai">AI settings</Link>
        </div>
        {selected.length === 1 && !results.some((item) => item.job_id === selected[0]
          && ['incomplete', 'failed'].includes(item.analysis?.status))
          && <RequirementReviewAction key={selected[0]} jobId={selected[0]} onCompare={(id) => compareReview(selected[0], id)} />}
      </>}
      {status?.pending && status.action !== 'match' && <p role="status">{status.action === 'load' ? 'Loading saved evidence' : 'Checking selected jobs'}…</p>}
      {status?.error && status.action !== 'match' && <p role="alert" className="workspace-error">{status.error}</p>}
      {status?.count != null && status.action !== 'match' && <p role="status">{status.count ? `${status.count} job results.` : 'No saved evidence for these jobs yet.'}</p>}
    </section>}
    {!readOnly && <JobMatches jobs={matches} savedJobs={savedJobs} validation={results} selectedCount={selected.length}
      loading={status?.action === 'match' && status.pending} error={status?.action === 'match' ? status.error : undefined}
      onRetry={() => run('match', status?.jobId, status?.reviewId)} controlsId={controlsId} savedId={savedId} onReviewedCompare={compareReview} />}
    {results.length > 0 && <section className="mt-4" aria-label="Validation preview">
      <div className="workspace-actions">
        <label>Source availability <select value={availability} onChange={(event) => setAvailability(event.target.value)}>
          <option value="">All</option>{Object.entries(availabilityLabels).map(([key, value]) => <option key={key} value={key}>{value}</option>)}
        </select></label>
        <label>Mandatory requirements <select value={assessment} onChange={(event) => setAssessment(event.target.value)}>
          <option value="">All</option><option value="satisfied">Has a satisfied requirement</option>
          <option value="unmet">Has an unmet requirement</option><option value="unknown">Needs more information</option>
        </select></label>
      </div>
      {visible.length === 0 && <p>No checks match these filters.</p>}
      <div className="workspace-grid mt-4">{visible.map((item) => <Report key={item.job_id} item={item}
        onReviewedCompare={readOnly ? undefined : compareReview} />)}</div>
    </section>}
    <div id={savedId} tabIndex={-1}>{renderCards({ selected, toggle, pending: Boolean(status?.pending), readOnly })}</div>
  </>
}
JobValidation.propTypes = { renderCards: PropTypes.func.isRequired, savedJobs: PropTypes.array, readOnly: PropTypes.bool, allowRecheck: PropTypes.bool }
