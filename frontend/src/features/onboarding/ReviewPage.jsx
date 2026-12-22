import PropTypes from 'prop-types'
import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider.jsx'
import { labels, message, scalarTypes, useOnboarding, useRefreshOnboarding } from './data.js'
import { FactDisplay, QueryState } from './FactDisplay.jsx'

function ReviewCard({ fact, period }) {
  const { request } = useAuth()
  const refresh = useRefreshOnboarding()
  const lock = useRef(false)
  const [busy, setBusy] = useState(false)
  const [editing, setEditing] = useState(false)
  const [summary, setSummary] = useState(typeof fact.fact_value === 'string' ? fact.fact_value : fact.fact_value?.summary || '')
  const [details, setDetails] = useState(fact.fact_value?.details?.join('\n') || '')
  const [error, setError] = useState('')
  async function review(action) {
    if (lock.current) return
    if (action === 'correct' && !summary.trim()) { setError('Enter a value before submitting.'); return }
    lock.current = true
    setBusy(true)
    setError('')
    const payload = { action }
    if (action === 'correct') payload.new_value = scalarTypes.includes(fact.fact_type) ? summary : { summary, details: details ? details.split('\n') : [] }
    try {
      await request(`/onboarding/facts/${encodeURIComponent(fact.fact_id)}/review`, { method: 'POST', body: JSON.stringify(payload) })
      await refresh()
    } catch (failure) {
      if (failure.name !== 'AbortError') { setError(message(failure)); await refresh() }
    } finally { lock.current = false; setBusy(false) }
  }
  return <FactDisplay fact={fact} period={period}>{fact.verification_status === 'pending' && <><div className="workspace-actions"><button className="button" disabled={busy} onClick={() => review('confirm')}>Confirm</button><button className="workspace-secondary" disabled={busy} onClick={() => setEditing(!editing)}>Correct</button><button className="workspace-secondary" disabled={busy} onClick={() => review('reject')}>Reject</button></div>{editing && <div className="correction"><label>{scalarTypes.includes(fact.fact_type) ? 'Corrected value' : 'Summary'}<input value={summary} onChange={(event) => setSummary(event.target.value)}/></label>{!scalarTypes.includes(fact.fact_type) && <label>Details, one per line<textarea value={details} onChange={(event) => setDetails(event.target.value)}/></label>}<p className="muted">A correction creates a new pending fact without the original evidence. Confirm it separately.</p><button className="workspace-secondary" disabled={busy} onClick={() => review('correct')}>Submit correction</button></div>}</>}{error && <p role="alert" className="workspace-error">{error}</p>}</FactDisplay>
}
ReviewCard.propTypes = { fact: PropTypes.object.isRequired, period: PropTypes.object }

export function ReviewPage() {
  const facts = useOnboarding('facts')
  const progress = useOnboarding('progress')
  const intelligence = useOnboarding('intelligence')
  const periods = new Map(intelligence.data?.periods.map((period) => [period.fact_id, period]))
  const [filter, setFilter] = useState('all')
  const items = facts.data?.facts.filter((fact) => filter === 'all' || fact.verification_status === filter) || []
  return <div className="workspace-page"><header className="workspace-heading"><span className="eyebrow">YOUR PROFILE · STEP 2</span><h1>Review your facts.</h1><p>Review the evidence and decide what belongs in your profile.</p></header><section className="workspace-card"><h2>Review progress</h2><QueryState query={progress}/>{progress.data && <div className="progress-grid">{['total', 'pending', 'confirmed', 'rejected'].map((key) => <div key={key}><strong>{progress.data[key]}</strong><span>{key}</span></div>)}</div>}<p className="muted">These counts describe current facts. They do not declare onboarding complete.</p><Link className="quiet-link" to="/profile">View confirmed profile →</Link></section><div className="workspace-toolbar"><h2>Extracted facts</h2><label>Show <select value={filter} onChange={(event) => setFilter(event.target.value)}><option value="all">All</option><option value="pending">Pending</option><option value="confirmed">Confirmed</option><option value="rejected">Rejected</option></select></label></div><QueryState query={facts}/>{facts.isSuccess && items.length === 0 && <p className="workspace-card">No facts to show. <Link className="quiet-link" to="/onboarding">Go to resume processing →</Link></p>}{Object.entries(labels).map(([type, label]) => { const group = items.filter((fact) => fact.fact_type === type); return group.length ? <section key={type}><h2 className="group-heading">{label}</h2><div className="facts-grid">{group.map((fact) => <ReviewCard key={fact.fact_id} fact={fact} period={periods.get(fact.fact_id)}/>)}</div></section> : null })}</div>
}
