import PropTypes from 'prop-types'
import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider.jsx'
import { QueryState } from '../onboarding/FactDisplay.jsx'
import { useRoles } from '../roles/data.js'
import { discoverJobs, discoveryError, discoveryMessages, filterJobs, requestDiscoveryPage, sourceLabel, validationBatchLimit } from './jobData.js'
import { JobValidation } from './JobValidation.jsx'
import { JobSearchPanel } from './JobSearchPanel.jsx'

const PAGE_SIZE = 25
const outcomes = {
  started: 'Started', pending: 'Pending', completed: 'Completed',
  partial: 'Partial results', failed: 'Failed', interrupted: 'Interrupted',
}
const sourceErrors = {
  page_limit: 'Page limit reached', run_limit: 'Run time limit reached', timeout: 'Source timed out',
  rate_limited: 'Source rate limit', source_unavailable: 'Source unavailable',
  invalid_response: 'Source response could not be read', response_limit: 'Response size limit reached',
  role_context_changed: 'Career Roles changed before results could be saved',
  abandoned_run: 'The previous run ended before saving results', execution_error: 'The run ended before saving results',
}

function Paging({ offset, total, change }) {
  if (total <= PAGE_SIZE && offset === 0) return null
  return <div className="workspace-actions" aria-label="Pagination">
    <button type="button" className="workspace-secondary" disabled={offset === 0} onClick={() => change(Math.max(0, offset - PAGE_SIZE))}>Previous</button>
    <span>{offset < total ? `${offset + 1}–${Math.min(total, offset + PAGE_SIZE)} of ${total}` : `Page beyond ${total} results`}</span>
    <button type="button" className="workspace-secondary" disabled={offset + PAGE_SIZE >= total} onClick={() => change(offset + PAGE_SIZE)}>Next</button>
  </div>
}
Paging.propTypes = { offset: PropTypes.number.isRequired, total: PropTypes.number.isRequired, change: PropTypes.func.isRequired }

function JobCards({ jobs, validation }) {
  const [location, setLocation] = useState('')
  const [source, setSource] = useState('')
  const locations = [...new Set(jobs.map((job) => job.location_text).filter(Boolean))].sort()
  const sources = new Map(jobs.map((job) => [job.source_key, job.company_name]))
  const selected = locations.includes(location) ? location : ''
  const selectedSource = sources.has(source) ? source : ''
  return <>
    {jobs.length > 0 && <div className="workspace-actions">
      {locations.length > 0 && <label>Location on this page <select value={selected} onChange={(event) => setLocation(event.target.value)}>
      <option value="">All locations</option>{locations.map((name) => <option key={name}>{name}</option>)}
      </select></label>}
      <label>Source on this page <select value={selectedSource} onChange={(event) => setSource(event.target.value)}>
        <option value="">All sources</option>{Array.from(sources, ([key, name]) => <option key={key} value={key}>{name} · {sourceLabel(key)}</option>)}
      </select></label>
    </div>}
    <div className="workspace-grid mt-4">
      {filterJobs(jobs, selected, selectedSource).map((job) => {
        const inactive = job.listing_status === 'unavailable' || ['invalid', 'fake', 'expired'].includes(job.source_status)
        const availability = inactive ? 'Unavailable or excluded' : job.listing_status === 'verified_open' ? 'Availability verified' : 'Availability unverified'
        return <article className="workspace-card" key={job.job_id}>
          <h2>{job.job_title}</h2>
          {validation && (!inactive || validation.readOnly) && <label className="check-line">
            <input type="checkbox" checked={validation.selected.includes(job.job_id)}
              disabled={validation.pending || (validation.selected.length >= validationBatchLimit && !validation.selected.includes(job.job_id))}
              onChange={() => validation.toggle(job.job_id)} />
            {validation.readOnly ? 'Select saved evidence' : 'Select for comparison or validation'}: {job.job_title}
          </label>}
          <p>{[job.company_name, job.location_text, job.source_work_mode, job.source_employment_type].filter(Boolean).join(' · ')}</p>
          <p>{availability} · {sourceLabel(job.source_key)} · Snapshot {new Date(job.retrieved_at).toLocaleDateString()}</p>
          {job.source_work_mode?.toLowerCase() === 'remote' && <p>Advertised as remote. Location and work eligibility need separate verification.</p>}
          {job.match_reason && <p>{job.match_reason}</p>}
          <details className="my-3"><summary className="cursor-pointer">Job description</summary><p className="whitespace-pre-line">{job.description}</p></details>
          {!inactive && <div className="workspace-actions">
            <a className="quiet-link" href={job.source_url} target="_blank" rel="noreferrer">Original listing ↗</a>
            {job.apply_url && <a className="quiet-link" href={job.apply_url} target="_blank" rel="noreferrer">Employer application page ↗</a>}
          </div>}
        </article>
      })}
    </div>
  </>
}
JobCards.propTypes = { jobs: PropTypes.arrayOf(PropTypes.object).isRequired, validation: PropTypes.object }

function RunOutcomes({ run }) {
  return <>
    <p>{outcomes[run.status]} · {run.is_current ? 'Current Career Roles' : 'Historical profile or role plan'} · {run.total} saved results</p>
    {run.error_code && <p>{sourceErrors[run.error_code] || 'Discovery could not finish.'}</p>}
    {run.metrics && <>
      <p>{run.metrics.sources_configured} configured · {run.metrics.sources_selected} selected · {run.metrics.sources_attempted} attempted</p>
      <p>{run.metrics.sources_succeeded} complete · {run.metrics.sources_partial} partial · {run.metrics.sources_failed} failed · {run.metrics.sources_unattempted} selected but unattempted</p>
      <p>{run.metrics.raw_postings} raw postings · {run.metrics.malformed} malformed · {run.metrics.relevance_excluded} outside current roles</p>
      <p>{run.metrics.valid_postings} normalized · {run.total} relevant and saved · {run.duplicate_count} duplicate matches omitted</p>
      {run.metrics.sources_omitted_by_limit > 0 && <p>{run.metrics.sources_omitted_by_limit} configured boards were outside this run’s selected set.</p>}
      {run.metrics.sources_truncated > 0 && <p>Retrieval or detail limits affected {run.metrics.sources_truncated} sources.</p>}
      {(run.metrics.records_limited > 0 || run.metrics.unlisted > 0) && <p>{run.metrics.records_limited} records skipped within retrieval limits · {run.metrics.unlisted} unlisted or private records excluded</p>}
      {discoveryMessages(run.metrics).map((message) => <p key={message}>{message}</p>)}
      {run.result_limit_reached && <p>The full saved set is available through pagination.</p>}
    </>}
    <ul>{run.sources.map((source) => <li key={source.source_key}>
      {source.source_name} · {sourceLabel(source.source_key)} · {source.status === 'failed' && !source.executed_at ? 'Unattempted' : outcomes[source.status]} · {source.result_count} saved
      {source.error_code && ` · ${sourceErrors[source.error_code] || 'Source retrieval incomplete'}`}
    </li>)}</ul>
  </>
}
RunOutcomes.propTypes = { run: PropTypes.object.isRequired }

function useDiscoveryPage(request, key, path, offset, enabled = true) {
  return useQuery({
    queryKey: [...key, offset], enabled, retry: false,
    queryFn: ({ signal }) => requestDiscoveryPage(request, path, offset, PAGE_SIZE, signal),
  })
}

export function JobsPage() {
  const { identity, request } = useAuth()
  const roles = useRoles()
  const client = useQueryClient()
  const [window, setWindow] = useState('current')
  const [savedOffset, setSavedOffset] = useState(0)
  const [historyOffset, setHistoryOffset] = useState(0)
  const [runOffset, setRunOffset] = useState(0)
  const [selectedRun, setSelectedRun] = useState(null)
  const [execution, setExecution] = useState(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState(null)
  const active = useRef(null)
  useEffect(() => () => active.current?.abort(), [])
  const key = ['job-discovery', identity.user_id]
  const saved = useDiscoveryPage(request, [...key, 'saved'], '/jobs', savedOffset)
  const history = useDiscoveryPage(request, [...key, 'history'], '/jobs/discovery-runs', historyOffset)
  const detail = useDiscoveryPage(request, [...key, 'run', selectedRun], `/jobs/discovery-runs/${selectedRun}`, runOffset, Boolean(selectedRun))
  const roleCount = roles.data?.roles.length ?? 0

  async function run() {
    if (active.current || !roles.isSuccess || roles.isFetching || !roleCount) return
    const controller = new AbortController()
    active.current = controller
    setPending(true)
    setError(null)
    setExecution(null)
    try {
      const result = await discoverJobs(request, controller.signal)
      if (controller.signal.aborted) return
      setExecution(result)
      setSavedOffset(0)
      setHistoryOffset(0)
      if (result.status === 'interrupted') await roles.refetch()
    } catch (failure) {
      if (failure.name !== 'AbortError' && !controller.signal.aborted) {
        setError(failure)
        if (failure.status === 409 && failure.code !== 'job_discovery_busy') await roles.refetch()
      }
    } finally {
      if (!controller.signal.aborted) {
        await client.invalidateQueries({ queryKey: key })
        setPending(false)
      }
      active.current = null
    }
  }

  return <div className="workspace-page">
    <header className="workspace-heading"><h1>Job Discovery</h1><p>Search public employer boards using your current Career Roles. Saved results and run history are available after sign-in.</p></header>
    <JobSearchPanel key={identity.user_id} />
    <section className="workspace-card" id="manual-job-search" tabIndex={-1}>
      <QueryState query={roles} />
      {roles.isSuccess && <p>{roleCount ? `${roleCount} current Career Roles` : 'Generate Career Roles from your confirmed profile to start discovery.'}</p>}
      <div className="workspace-actions">
        <button type="button" className="button" disabled={!roles.isSuccess || !roleCount || roles.isFetching || pending} onClick={run}>
          {pending ? 'Discovering jobs…' : 'Discover Jobs'}
        </button>
        <Link to="/roles" className="quiet-link">Open Career Roles →</Link>
      </div>
      {pending && <p role="status">Checking public job boards…</p>}
      {error && <p role="alert" className="workspace-error">{discoveryError(error)}</p>}
    </section>
    {execution && <section className="workspace-card mt-4" aria-label="Latest discovery summary">
      <h2>Latest discovery</h2><RunOutcomes run={execution} />
      {execution.jobs.some((job) => job.match_reason) && <details className="my-3">
        <summary className="cursor-pointer">Why jobs appeared in this run</summary>
        <ul>{execution.jobs.filter((job) => job.match_reason).map((job) => <li key={job.job_id}>{job.job_title} · {job.match_reason}</li>)}</ul>
      </details>}
    </section>}
    <div className="workspace-actions">
      <button type="button" className="workspace-secondary" aria-pressed={window === 'current'} onClick={() => setWindow('current')}>Current saved jobs{saved.data ? ` (${saved.data.total})` : ''}</button>
      <button type="button" className="workspace-secondary" aria-pressed={window === 'history'} onClick={() => setWindow('history')}>Discovery history</button>
    </div>
    {window === 'current' ? <section className="mt-4" aria-label="Current saved jobs">
      <QueryState query={saved} />
      {saved.isSuccess && !saved.isFetching && <>
        {saved.data.total === 0 && <p>No jobs are saved for your current Career Roles. Earlier results are available in history.</p>}
        <JobValidation key={`${identity.user_id}-${savedOffset}`} savedJobs={saved.data.jobs}
          renderCards={(validation) => <JobCards jobs={saved.data.jobs} validation={validation} />} />
        <Paging offset={savedOffset} total={saved.data.total} change={setSavedOffset} />
      </>}
    </section> : <section className="workspace-card mt-4">
      <h2>Discovery history</h2>
      <QueryState query={history} />
      {history.isSuccess && <>
        {!history.data.total && <p>No discovery runs yet.</p>}
        <ul>{history.data.runs.map((item) => <li key={item.run_id}>
          <button type="button" className="text-action" aria-pressed={selectedRun === item.run_id} onClick={() => { setRunOffset(0); setSelectedRun(item.run_id) }}>
            {new Date(item.started_at).toLocaleString()} · {outcomes[item.status]} · {item.is_current ? 'Current context' : 'Historical context'}
          </button>
        </li>)}</ul>
        <Paging offset={historyOffset} total={history.data.total} change={setHistoryOffset} />
      </>}
      {selectedRun && <section className="mt-4" aria-label="Selected discovery run">
        <h3>Run details</h3><QueryState query={detail} />
        {detail.isSuccess && <>
          <RunOutcomes run={detail.data} />
          {detail.data.jobs.length > 0 && <JobValidation readOnly allowRecheck={detail.data.is_current}
            key={`${identity.user_id}-${selectedRun}-${runOffset}`}
            renderCards={(validation) => <JobCards jobs={detail.data.jobs} validation={validation} />} />}
          <Paging offset={runOffset} total={detail.data.total} change={setRunOffset} />
        </>}
      </section>}
    </section>}
  </div>
}
