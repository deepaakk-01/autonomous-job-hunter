import PropTypes from 'prop-types'
import { useId, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ArrowDown, ArrowUpRight, BriefcaseBusiness, Check, ChevronDown, CircleHelp,
  ClipboardCheck, FileSearch, Layers3, MapPin, ScanSearch, X,
} from 'lucide-react'
import { useAuth } from '../auth/AuthProvider.jsx'
import { filterMatches, matchQueryKey, requestMatchPage, summarizeMatches } from './jobData.js'
import { analysisBadge, analysisExplanations, selectionReasonText } from './searchAnalysis.js'
import { RequirementReviewAction } from './RequirementReview.jsx'
import './jobMatches.css'

const availabilityLabels = { verified_open: 'Verified open', unavailable: 'Unavailable', uncertain: 'Open status unconfirmed' }
const availabilityTone = { verified_open: 'positive', unavailable: 'negative', uncertain: 'caution' }
const evidenceLabels = {
  observed_gap: 'Confirmed mandatory gap', needs_evidence: 'Mandatory evidence incomplete',
  all_observed_met: 'Observed mandatory requirements met', not_assessed: 'Mandatory requirements unassessed',
}
const scopeLabels = {
  current_analysis: 'Compared with completed analysis', preliminary: 'Preliminary comparison',
  historical: 'Historical listing', unavailable: 'Comparison unavailable', no_evidence: 'No assessable evidence',
}
const analysisLabels = {
  current: 'Current analysis', stale: 'Analysis needs refresh', missing: 'No completed analysis',
  incomplete: 'Incomplete analysis', failed: 'Analysis failed', blocked: 'Analysis blocked',
}
const stateGuidance = {
  preliminary: 'Only explicit clauses in the saved posting are represented. Check the original description for additional requirements.',
  no_evidence: 'No usable requirement evidence was found for this comparison. Validate the listing or run a requirements analysis.',
  unavailable: 'This listing is excluded from comparison. Check the original posting for updates.',
  historical: 'This listing belongs to an earlier discovery context. Select jobs from your current saved results.',
}
const attemptGuidance = {
  failed: 'The last analysis attempt failed. Review the validation details before trying again.',
  incomplete: 'The last attempt could verify only part of the posting. Review the analysis details for the reported gaps.',
  blocked: 'The last attempt was blocked. Open the analysis controls to review the requirements for retrying.',
}
const evidenceGroups = [
  { value: true, key: 'satisfied', label: 'Satisfied', tone: 'positive', Icon: Check },
  { value: false, key: 'unmet', label: 'Explicitly unmet', tone: 'negative', Icon: X },
  { value: null, key: 'unknown', label: 'Unknown', tone: 'caution', Icon: CircleHelp },
]
const priorityLabels = { mandatory: 'Mandatory', preferred: 'Preferred', ambiguous: 'Obligation unclear' }
const relationLabels = { any_of: 'Any one of', all_of: 'All of', ambiguous: 'Relationship unclear' }
const eligibilityLabels = { eligible: 'Eligible', ineligible: 'Ineligible', unknown: 'Eligibility unknown' }
const eligibilityTones = { eligible: 'positive', ineligible: 'negative', unknown: 'caution' }
const bands = { high: 'High', medium: 'Medium', low: 'Low' }
const coverageBands = { '100': '100% coverage', '90_to_100': '90% to below 100% coverage', '80_to_90': '80% to below 90% coverage' }
const components = {
  required_qualifications: 'Required qualifications', professional_experience: 'Professional experience',
  education_credentials: 'Education and credentials', preferred_qualifications: 'Preferred qualifications',
  career_role_relevance: 'Career-role evidence',
}
const scoreBlockers = {
  current_completed_analysis_required: 'Scoring requires a completed analysis of the current listing.',
  insufficient_mandatory_evidence: 'The listing and confirmed profile do not establish enough mandatory evidence.',
  unresolved_mandatory_conditions: 'Some mandatory conditions remain unresolved.',
  coverage_below_80: 'Evidence coverage is below the 80% scoring threshold.',
}
const views = [['preview', 'Selected jobs'], ['current', 'Ranked matches'], ['history', 'Match history']]
const pageSize = 12

function Score({ job }) {
  const { suitability, cohort_rank } = job
  return <>
    <div className="jm-scored-heading">
      <div className="jm-score-ring" role="img" aria-label={`Suitability ${suitability.score} out of 100`}>
        <span aria-hidden="true">{suitability.score}</span>
      </div>
      <div>
        <strong>{bands[suitability.band]} suitability</strong>
        <p>{suitability.coverage}% evidence coverage · Policy {suitability.policy_version}</p>
        {cohort_rank != null && <p>Rank {cohort_rank} in cohort · {coverageBands[suitability.coverage_band]}</p>}
        <p>Relevance index · out of 100</p>
      </div>
    </div>
    <details className="jm-evidence jm-components">
      <summary>Score breakdown <ChevronDown size={16} aria-hidden="true" /></summary>
      <div className="jm-evidence-body">
        <ul className="jm-components-list">{suitability.components.map((row) => <li key={row.component}>
          <strong>{components[row.component]} <span>{row.score_points} pts</span></strong>
          <p>{row.satisfied} of {row.applicable} met · {row.unmet} unmet · {row.unknown} unknown</p>
        </li>)}</ul>
        {suitability.role_alignment.role_title && <section>
          <h4>Career-role evidence · {suitability.role_alignment.role_title}</h4>
          <ul className="jm-facts">{suitability.role_alignment.candidate_evidence.map((fact) =>
            <li key={fact.fact_id}>{fact.text}</li>)}</ul>
        </section>}
      </div>
    </details>
  </>
}
Score.propTypes = { job: PropTypes.object.isRequired }

function jumpTo(event, id) {
  const target = document.getElementById(id)
  if (target) {
    event.preventDefault()
    target.focus()
  }
}

function Filter({ label, options, value, change }) {
  return <label className="jm-filter">{label}<select value={value} onChange={(event) => change(event.target.value)}>
    <option value="">All</option>
    {Object.entries(options).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
  </select></label>
}
Filter.propTypes = {
  label: PropTypes.string.isRequired, options: PropTypes.object.isRequired,
  value: PropTypes.string.isRequired, change: PropTypes.func.isRequired,
}

function RequirementEvidence({ comparisons }) {
  return <details className="jm-evidence">
    <summary>Requirement evidence <span>{comparisons.length} {comparisons.length === 1 ? 'group' : 'groups'}</span><ChevronDown size={16} aria-hidden="true" /></summary>
    <div className="jm-evidence-body">
      {evidenceGroups.map(({ value, key, label, tone, Icon }) => {
        const entries = comparisons.filter((item) => item.satisfied === value)
        if (!entries.length) return null
        return <section key={key}>
          <h4 className={`jm-${tone}`}><Icon size={15} aria-hidden="true" />{label} · {entries.length}</h4>
          <ul className="jm-requirements">
            {entries.map(({ requirement, explanation, candidate_evidence, individual_evidence }) =>
              <li key={`${requirement.evidence_id}-${requirement.kind}`}>
                <p className="jm-priority">{priorityLabels[requirement.priority]}</p>
                <p className="jm-terms">{relationLabels[requirement.relation] && `${relationLabels[requirement.relation]} · `}
                  {requirement.items.join(' · ')}</p>
                <blockquote>{requirement.evidence}</blockquote>
                <p>{explanation}</p>
                {individual_evidence?.length > 0 && <ul className="jm-facts">{individual_evidence.map(({ item, confirmed }) =>
                  <li key={item}>{item} · {confirmed ? `Confirmed by ${confirmed.text}` : 'Evidence unverified'}</li>)}</ul>}
                {candidate_evidence.length > 0 && <>
                  <p className="jm-priority">Confirmed candidate facts</p>
                  <ul className="jm-facts">{candidate_evidence.map((fact) => <li key={fact.fact_id}>{fact.text}</li>)}</ul>
                </>}
              </li>)}
          </ul>
        </section>
      })}
    </div>
  </details>
}
RequirementEvidence.propTypes = { comparisons: PropTypes.arrayOf(PropTypes.object).isRequired }

export function MatchCard({ job, saved, validation, controlsId, selectionReasons = [], onReviewedCompare }) {
  const totals = Object.fromEntries(evidenceGroups.map(({ key }) =>
    [key, job.mandatory_coverage[key] + job.preferred_coverage[key]]))
  const canAnalyze = ['preliminary', 'no_evidence'].includes(job.comparison_state)
  const attempt = job.analysis_state !== 'current' && canAnalyze ? validation?.analysis?.status : undefined
  const guidance = attemptGuidance[attempt] ?? stateGuidance[job.comparison_state]
  const workMode = job.source_work_mode ?? saved?.source_work_mode
  const analysisNotes = analysisExplanations(validation?.analysis)
  return <article className="jm-card">
    <header className="jm-card-header">
      <span className="jm-employer"><BriefcaseBusiness size={19} aria-hidden="true" /></span>
      <div>
        <h3>{job.title}</h3>
        <p>{job.company_name}</p>
        {(job.location || workMode) && <p className="jm-location">
          <MapPin size={14} aria-hidden="true" />{[job.location, workMode].filter(Boolean).join(' · ')}
        </p>}
      </div>
    </header>
    <div className="jm-tags">
      <span className={`jm-chip jm-${availabilityTone[job.availability]}`}>{availabilityLabels[job.availability]}</span>
      <span className={`jm-chip ${job.analysis_state === 'current' ? 'jm-accent' : ''}`}>
        {job.assessment_status === 'historical' ? 'Historical analysis' : analysisBadge(validation?.analysis) ?? analysisLabels[attempt] ?? analysisLabels[job.analysis_state]}
      </span>
      {job.eligibility_status && <span className={`jm-chip jm-${eligibilityTones[job.eligibility_status]}`}>{eligibilityLabels[job.eligibility_status]}</span>}
      {job.assessment_status && <span className="jm-chip">{job.assessment_status === 'current' ? 'Current assessment' : 'Historical assessment'}</span>}
      {job.analysis_provenance && <span className="jm-chip">{job.analysis_provenance === 'human_reviewed'
        ? `Human-reviewed · Version ${job.review_version}` : 'Automatic analysis'}</span>}
      {job.evidence_fresh !== null && job.evidence_fresh !== undefined && <span className="jm-chip">{job.evidence_fresh ? 'Compatible evidence' : 'Stale evidence'}</span>}
    </div>
    {selectionReasons.some((code) => selectionReasonText[code]) && <details className="jm-evidence">
      <summary>Why this listing was selected</summary>
      <ul className="jm-evidence-body search-stages">{selectionReasons.filter((code) => selectionReasonText[code])
        .map((code) => <li key={code}>{selectionReasonText[code]}</li>)}</ul>
    </details>}
    <section className="jm-assessment" aria-label="Assessment">
      {job.suitability ? <Score job={job} /> : <div className="jm-assessment-heading">
        <span className="jm-assessment-icon"><ScanSearch size={19} aria-hidden="true" /></span>
        <div><strong>Awaiting suitability assessment</strong><p>{scopeLabels[job.comparison_state]}</p></div>
      </div>}
      {job.comparisons.length ? <>
        <dl className="jm-counts">{evidenceGroups.map(({ key, label, tone }) => <div key={key}>
          <dt>{label}</dt><dd className={`jm-${tone}`}>{totals[key]}</dd>
        </div>)}</dl>
        <table className="jm-coverage">
          <caption className="sr-only">Requirement breakdown</caption>
          <thead><tr><th scope="col">Priority</th><th scope="col">Met</th><th scope="col">Unmet</th><th scope="col">Unknown</th></tr></thead>
          <tbody>{[['Mandatory', job.mandatory_coverage], ['Preferred', job.preferred_coverage]].map(([label, group]) =>
            <tr key={label}><th scope="row">{label}</th><td>{group.satisfied}</td><td>{group.unmet}</td><td>{group.unknown}</td></tr>)}
          </tbody>
        </table>
        {job.ambiguous_count > 0 && <p>{job.ambiguous_count} {job.ambiguous_count === 1 ? 'group has' : 'groups have'} unclear obligation.</p>}
      </> : <p className="jm-unassessed">Requirement counts are unavailable.</p>}
    </section>
    {job.preliminary_basis && <p>{job.preliminary_basis.provenance === 'automatic_partial' ? 'Uses grounded groups from incomplete automatic analysis.'
      : 'Uses deterministic evidence from the saved posting.'} Additional mandatory requirements may be unassessed.</p>}
    {(job.score_blockers ?? []).some((blocker) => scoreBlockers[blocker]) && <ul className="jm-score-blockers">
      {job.score_blockers.filter((blocker) => scoreBlockers[blocker]).map((blocker) => <li key={blocker}>{scoreBlockers[blocker]}</li>)}
    </ul>}
    {(guidance || analysisNotes.length > 0) && <div className="jm-guidance">
      {analysisNotes.length > 0 ? analysisNotes.map((note) => <p key={note}>{note}</p>) : <p>{guidance}</p>}
      {canAnalyze && <a href={`#${controlsId}`} onClick={(event) => jumpTo(event, controlsId)}>Go to validation &amp; analysis <ArrowUpRight size={14} aria-hidden="true" /></a>}
    </div>}
    {job.comparisons.length > 0 && <RequirementEvidence comparisons={job.comparisons} />}
    {canAnalyze && job.preliminary_basis && <RequirementReviewAction jobId={job.job_id}
      onCompare={onReviewedCompare ? (id) => onReviewedCompare(job.job_id, id) : undefined} />}
    <footer className="jm-card-footer">
      {job.evaluated_at && <p>Evaluated {new Date(job.evaluated_at).toLocaleDateString()}</p>}
      {job.deadline_at && <p>Deadline {new Date(job.deadline_at).toLocaleString()}</p>}
      <a href={job.source_url} target="_blank" rel="noreferrer">Original listing <ArrowUpRight size={15} aria-hidden="true" /></a>
    </footer>
  </article>
}
MatchCard.propTypes = {
  job: PropTypes.object.isRequired, saved: PropTypes.object, validation: PropTypes.object, controlsId: PropTypes.string.isRequired,
  selectionReasons: PropTypes.arrayOf(PropTypes.string),
  onReviewedCompare: PropTypes.func,
}

const metrics = [
  ['compared', 'Jobs compared', Layers3], ['ready', 'Analysis ready', ClipboardCheck],
  ['preliminary', 'Preliminary', ScanSearch], ['needsAnalysis', 'Need further analysis', FileSearch],
]

export function JobMatches({ jobs, savedJobs, validation, selectedCount, loading, error, onRetry, controlsId, savedId, onReviewedCompare }) {
  const { identity, request } = useAuth()
  const [view, setView] = useState('preview')
  const [offset, setOffset] = useState(0)
  const page = useQuery({ queryKey: [...matchQueryKey(identity.user_id), view, offset],
    queryFn: ({ signal }) => requestMatchPage(request, view, offset, signal), enabled: view !== 'preview' })
  const headingId = useId()
  const [availability, setAvailability] = useState('')
  const [mandatory, setMandatory] = useState('')
  const [scope, setScope] = useState('')
  const display = view === 'preview' ? jobs : page.data?.jobs ?? []
  const visible = filterMatches(display, availability, mandatory, scope)
  const counts = summarizeMatches(display)
  const savedById = new Map(savedJobs.map((job) => [job.job_id, job]))
  const validationById = new Map(validation.map((item) => [item.job_id, item]))
  const cohorts = new Map()
  if (view === 'current') {
    for (const job of visible) {
      const key = [eligibilityLabels[job.eligibility_status], availabilityLabels[job.availability],
        coverageBands[job.suitability.coverage_band]].join(' · ')
      cohorts.set(key, [...(cohorts.get(key) ?? []), job])
    }
  }

  function cards(rows) {
    return <div className="jm-grid">{rows.map((job) => <MatchCard key={job.match_id ?? job.job_id} job={job} saved={savedById.get(job.job_id)}
      validation={validationById.get(job.job_id)} controlsId={controlsId} onReviewedCompare={onReviewedCompare} />)}</div>
  }

  function resetFilters() {
    setAvailability('')
    setMandatory('')
    setScope('')
  }

  return <section className="jm-workspace" aria-labelledby={headingId}>
    <header className="jm-header">
      <div><h2 id={headingId}>Job Matches</h2><p>See how your confirmed profile lines up with the requirements in your saved jobs.</p></div>
      <a className="jm-back" href={`#${savedId}`} onClick={(event) => jumpTo(event, savedId)}>Saved jobs <ArrowDown size={15} aria-hidden="true" /></a>
    </header>
    <nav className="jm-views" aria-label="Assessment views">{views.map(([value, label]) => <button key={value}
      type="button" aria-pressed={view === value} onClick={() => { setView(value); setOffset(0); resetFilters() }}>
      {label}
    </button>)}</nav>
    {(view === 'preview' ? loading : page.isPending) ? <>
      <p className="jm-announcement" role="status">{view === 'preview' ? 'Comparing saved jobs with confirmed facts…' : 'Loading saved assessments…'}</p>
      <div className="jm-grid" aria-hidden="true">{Array.from({ length: view === 'preview' ? selectedCount : 2 }, (_, index) =>
        <div key={index} className="jm-card jm-skeleton"><i /><i /><i /></div>)}</div>
    </> : (view === 'preview' ? error : page.isError) ? <div className="jm-empty">
      <p role="alert">{view === 'preview' ? error : 'Saved assessments could not be loaded.'}</p>
      <button type="button" className="workspace-secondary" onClick={view === 'preview' ? onRetry : () => page.refetch()}>Retry</button>
    </div> : !display.length ? <div className="jm-empty">
      <ScanSearch size={22} aria-hidden="true" />
      <div><h3>{view === 'preview' ? 'No comparisons yet' : 'No saved assessments in this view'}</h3>
        <p>{view === 'preview' ? 'Select up to four saved jobs, then choose Compare selected jobs.' : 'Scored assessments appear here after a comparison meets the scoring requirements.'}</p></div>
    </div> : <>
      {view === 'preview' && <dl className="jm-metrics">{metrics.map(([key, label, Icon]) => <div key={key}>
        <Icon size={18} aria-hidden="true" /><dt>{label}</dt><dd>{counts[key]}</dd>
      </div>)}</dl>}
      <div className="jm-filters" aria-label="Filter job matches">
        <Filter label="Availability" options={availabilityLabels} value={availability} change={setAvailability} />
        <Filter label="Mandatory evidence" options={evidenceLabels} value={mandatory} change={setMandatory} />
        <Filter label="Comparison state" options={scopeLabels} value={scope} change={setScope} />
        {(availability || mandatory || scope) && <button type="button" className="workspace-secondary" onClick={resetFilters}>Clear filters</button>}
      </div>
      <p className="jm-announcement" role="status">Showing {visible.length} of {display.length} {view === 'preview' ? 'in selection order' : 'on this page'}</p>
      {visible.length === 0 && <p className="jm-empty">No comparisons match these filters.</p>}
      {view === 'current' ? Array.from(cohorts, ([label, rows]) => <section className="jm-cohort" key={label} aria-label={label}>
        <h3>{label}</h3>{cards(rows)}
      </section>) : cards(visible)}
      {view !== 'preview' && (offset > 0 || page.data?.total > pageSize) && <div className="workspace-actions" aria-label="Assessment pages">
        <button type="button" className="workspace-secondary" disabled={offset === 0} onClick={() => setOffset(offset - pageSize)}>Previous</button>
        <button type="button" className="workspace-secondary" disabled={offset + pageSize >= page.data.total} onClick={() => setOffset(offset + pageSize)}>Next</button>
      </div>}
    </>}
  </section>
}
JobMatches.propTypes = {
  jobs: PropTypes.array.isRequired, savedJobs: PropTypes.array.isRequired, validation: PropTypes.array.isRequired,
  selectedCount: PropTypes.number.isRequired, loading: PropTypes.bool, error: PropTypes.string, onRetry: PropTypes.func.isRequired,
  controlsId: PropTypes.string.isRequired, savedId: PropTypes.string.isRequired, onReviewedCompare: PropTypes.func,
}
