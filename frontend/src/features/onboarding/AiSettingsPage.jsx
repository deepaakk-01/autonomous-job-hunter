import { useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider.jsx'
import { QueryState } from './FactDisplay.jsx'
import { describeBlocker } from './aiBlockers.js'

const endpoint = '/ai/settings'
const purposeLabels = {
  resume_extraction: 'Resume extraction and recovery',
  role_inference: 'Role inference',
  job_requirement_analysis: 'Job requirement analysis',
  application_tailoring: 'Application tailoring',
  job_query_planning: 'Job search query planning',
  job_external_search: 'External job search',
}
const errors = {
  ai_disclosure_changed: 'The disclosure changed. Review the current version before accepting.',
  ai_privacy_choices_required: 'Choose a retention preference and a document storage permission.',
  ai_budget_has_obligations: 'The cap cannot fall below current charges and outstanding reservations.',
}

export function AiSettingsPage() {
  const { request, identity } = useAuth()
  const query = useQuery({
    queryKey: ['ai-settings', identity.user_id],
    queryFn: ({ signal }) => request(endpoint, { signal }),
    retry: false,
  })
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const [busy, setBusy] = useState(false)
  const lock = useRef(false)

  async function update(path, payload) {
    if (lock.current) return
    lock.current = true
    setBusy(true)
    setError('')
    setSaved(false)
    try {
      await request(`${endpoint}/${path}`, { method: 'PUT', body: JSON.stringify(payload) })
      const result = await query.refetch()
      if (result.isError) setError('Saved, but the updated settings could not be loaded.')
      else setSaved(true)
    } catch (failure) {
      if (failure.name !== 'AbortError') {
        setError(errors[failure.code] || 'The change could not be saved.')
        if (failure.code === 'ai_disclosure_changed') await query.refetch()
      }
    } finally {
      lock.current = false
      setBusy(false)
    }
  }

  const data = query.data
  return (
    <div className="workspace-page">
      <header className="workspace-heading">
        <h1>AI processing settings</h1>
        <p>Choose what can be processed and set your monthly spending cap.</p>
        <Link className="quiet-link" to="/onboarding">Back to resume setup</Link>
      </header>
      <QueryState query={query} />
      {error && <p role="alert" className="workspace-error">{error}</p>}
      {saved && <p role="status">Settings saved.</p>}
      {data && (
        <div className="workspace-grid">
          {Object.entries(data.purposes).map(([purpose, disclosure]) => (
            <section className="workspace-card" key={purpose}>
              <h2>{purposeLabels[purpose]}</h2>
              <p>{disclosure.text}</p>
              <p>{data.revocation_notice}</p>
              <p>Disclosure {data.policy_version} · {disclosure.accepted ? 'Accepted' : 'Consent required'}</p>
              <button className="button" disabled={busy} onClick={() => update(`consent/${purpose}`, {
                version: data.policy_version, accepted: !disclosure.accepted,
              })}>{disclosure.accepted ? 'Revoke consent' : 'Accept disclosure'}</button>
              <h3>Processing readiness</h3>
              {disclosure.blockers.length > 0
                ? <ul>{disclosure.blockers.map((code) => <li key={code}>{describeBlocker(code)}</li>)}</ul>
                : <p>Ready for an explicit processing request. Admission is checked again at dispatch.</p>}
            </section>
          ))}
          <section className="workspace-card">
            <h2>Privacy permissions</h2>
            <form key={JSON.stringify(data.privacy)} onSubmit={(event) => {
              event.preventDefault()
              const fields = new FormData(event.currentTarget)
              const payload = { allow_profile_processing: fields.has('processing') }
              if (!data.privacy) payload.retention_days = Number(fields.get('retention'))
              const storageAllowed = fields.get('storage') === 'allow'
              if (!data.privacy || storageAllowed !== data.privacy.allow_document_storage) {
                payload.allow_document_storage = storageAllowed
              }
              update('privacy', payload)
            }}>
              <label className="check-line"><input type="checkbox" name="processing" defaultChecked={data.privacy?.allow_profile_processing} /> Allow AI profile processing</label>
              <div className="correction">
                {data.privacy ? <p>Retention preference: {data.privacy.retention_days} days.</p>
                  : <label>Retention preference (days)<input name="retention" type="number" min="1" max="2147483647" required /></label>}
                <label>Document storage <select name="storage" required defaultValue={data.privacy ? (data.privacy.allow_document_storage ? 'allow' : 'restrict') : ''}>
                  <option value="">Choose permission</option><option value="allow">Allow</option><option value="restrict">Restrict</option>
                </select></label>
                <p>Resume extraction and application tailoring require Allow in addition to their own disclosure and your explicit request.</p>
              </div>
              <p>The retention preference does not schedule deletion.</p>
              <button className="button" disabled={busy}>Save privacy permissions</button>
            </form>
          </section>
          <section className="workspace-card">
            <h2>Monthly budget (USD)</h2>
            <p>{data.budget.period_start} to {data.budget.period_end} UTC</p>
            <p>Settled charges: ${data.budget.spent}</p>
            <p>Outstanding: ${data.budget.outstanding} across {data.budget.unresolved_reservations} reservations</p>
            <form key={data.budget.cap} className="correction" onSubmit={(event) => {
              event.preventDefault()
              update('budget', { cap: new FormData(event.currentTarget).get('cap') })
            }}>
              <label>Spending cap (USD)<input name="cap" type="number" min="0" step="0.000001" required defaultValue={data.budget.cap} /></label>
              <button className="button" disabled={busy}>Save spending cap</button>
            </form>
          </section>
        </div>
      )}
    </div>
  )
}
