import PropTypes from 'prop-types'
import { labels } from './data.js'
import { evidenceGroups, highlightParts, monthsLabel } from './evidence.js'

export function FactValue({ value }) {
  if (typeof value === 'string') return <p>{value}</p>
  if (value && typeof value === 'object' && !Array.isArray(value)) return <div><p>{value.summary}</p>{Array.isArray(value.details) && value.details.length > 0 && <ul>{value.details.map((item, index) => <li key={index}>{item}</li>)}</ul>}</div>
  return <p>Value unavailable</p>
}
FactValue.propTypes = { value: PropTypes.any }

export function FactDisplay({ fact, period, children }) {
  const groups = evidenceGroups(fact.evidence)
  return <article className="workspace-card fact-card">
    <div className="workspace-card-top"><span>{labels[fact.fact_type] || fact.fact_type}</span><span className="status-label">{fact.verification_status}</span></div>
    <FactValue value={fact.fact_value}/>
    {period && <p className="muted">
      {{ employment: 'Employment', internship: 'Internship', freelance: 'Freelance' }[period.kind]}
      {period.source_range && ` · ${period.source_range}`}
      {period.full_months == null ? ' · Duration unknown' : ` · ${monthsLabel(period.full_months)} of full calendar coverage`}
      {period.stated_months != null && ` · Stated duration ${monthsLabel(period.stated_months)}`}
    </p>}
    {fact.supersedes_fact_id && <p className="muted">Candidate-provided correction · confirm separately</p>}
    {groups.length > 0 && <details>
      <summary className="cursor-pointer">Source evidence</summary>
      {groups.map(({ excerpt, references }) => <blockquote key={references[0].evidence_id}>
        {excerpt && <p className="whitespace-pre-line">“{highlightParts(excerpt, fact.fact_value).map((part, index) => (
          index % 2 ? <mark key={index}>{part}</mark> : part
        ))}”</p>}
        <ul>{references.map(({ evidence_id, evidence_type, page_number }) => <li key={evidence_id}>
          <small>{evidence_type}{page_number != null && ` · Page ${page_number}`}</small>
        </li>)}</ul>
      </blockquote>)}
    </details>}
    {children}
  </article>
}
FactDisplay.propTypes = { fact: PropTypes.object.isRequired, period: PropTypes.object, children: PropTypes.node }

export function QueryState({ query }) {
  if (query.isPending) return <p role="status">Loading…</p>
  if (query.isError) return <p role="alert">Unable to load this information. <button type="button" className="text-action" onClick={() => query.refetch()}>Try again</button></p>
  return null
}
QueryState.propTypes = { query: PropTypes.object.isRequired }
