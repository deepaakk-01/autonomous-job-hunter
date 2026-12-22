import PropTypes from 'prop-types'
import { useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { ApiError, rolesApi } from '../../services/api.js'
import { useAuth } from '../auth/AuthProvider.jsx'
import { useOnboarding } from '../onboarding/data.js'
import { QueryState } from '../onboarding/FactDisplay.jsx'
import { blockerGuidance, canRequestInference, confirmedFactMap, factDisplayValue, inferenceNotice, isRoleEligibleFact, rankRoles, resolveRoleEvidence, roleErrorGuidance, roleMetrics } from './roleData.js'
import { roleQueryKey, useRoles } from './data.js'
import './roles.css'

function RoleCard({ role, factsById, factsQuery }) {
  const evidence = resolveRoleEvidence(role, factsById)
  return <article className="workspace-card role-card">
    <div className="workspace-card-top"><span>AI SUGGESTION</span><span className="status-label">{role.status}</span></div>
    <div className="role-title-row"><h2>{role.role_title}</h2><span className="role-confidence">{Math.round(Number(role.confidence) * 100)}% confidence</span></div>
    <p className="role-disclaimer">Indicative AI assessment of role relevance. This is not a probability of employment or hiring success.</p>
    <section className="role-section"><h3>Why this role</h3><p>{role.reasoning}</p></section>
    <section className="role-section"><h3>Suggested job search terms</h3><ul className="role-terms">{role.suggested_search_terms.map((term) => <li key={term}>{term}</li>)}</ul></section>
    <details className="role-evidence">
      <summary>Supporting evidence <span>({evidence.length})</span></summary>
      {factsQuery.isPending ? <p role="status" className="muted">Loading confirmed candidate evidence…</p>
        : factsQuery.isError ? <p className="muted">Confirmed candidate evidence is temporarily unavailable. Refresh the page to try again.</p>
          : evidence.length === 0 ? <p className="muted">No supporting fact references were returned for this suggestion.</p> : <ul>
        {evidence.map(({ fact, reason }, index) => {
          const value = fact ? factDisplayValue(fact.fact_value) : null
          return <li key={fact?.fact_id || `unavailable-${index}`}>
            <p><strong>{fact && value ? (Array.isArray(value) ? value[0] : value) : 'Confirmed fact unavailable'}</strong></p>
            {fact && Array.isArray(value) && value.length > 1 && <p>{value.slice(1).join(' · ')}</p>}
            <p className="muted">{reason}</p>
            <small>Candidate-confirmed fact reference</small>
          </li>
        })}
      </ul>}
    </details>
  </article>
}

RoleCard.propTypes = {
  role: PropTypes.object.isRequired,
  factsById: PropTypes.instanceOf(Map).isRequired,
  factsQuery: PropTypes.object.isRequired,
}

export function RolesPage() {
  const { request, identity } = useAuth()
  const queryClient = useQueryClient()
  const roles = useRoles()
  const facts = useOnboarding('confirmed-facts')
  const aiSettings = useQuery({
    queryKey: ['ai-settings', identity.user_id],
    queryFn: ({ signal }) => rolesApi.aiSettings(request, signal),
    retry: false,
  })
  const [authorized, setAuthorized] = useState(false)
  const [pending, setPending] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState(null)
  const lock = useRef(false)

  const roleItems = Array.isArray(roles.data?.roles) ? roles.data.roles : []
  const rankedRoles = rankRoles(roleItems)
  const metrics = roleMetrics(roleItems)
  const factsById = confirmedFactMap(facts.data?.facts || [])
  const eligibleFacts = (facts.data?.facts || []).filter(isRoleEligibleFact)
  const blockers = aiSettings.data?.purposes?.role_inference?.blockers || []
  const readinessBlockers = eligibleFacts.length === 0
    ? [...blockers, 'confirmed_facts_required']
    : blockers

  async function generate() {
    if (!canRequestInference({ inFlight: lock.current, authorized, blockers: readinessBlockers })) return
    lock.current = true
    setPending(true)
    setError(null)
    setNotice('')
    try {
      const result = await rolesApi.infer(request)
      const response = { roles: Array.isArray(result.roles) ? result.roles : [] }
      queryClient.setQueryData(roleQueryKey(identity.user_id), response)
      setNotice(inferenceNotice(result.outcome))
      setAuthorized(false)
    } catch (failure) {
      if (failure.name !== 'AbortError') {
        setError(failure instanceof ApiError ? failure : failure)
        if (failure.status === 409) await roles.refetch()
      }
    } finally {
      lock.current = false
      setPending(false)
    }
  }

  return <div className="workspace-page roles-page">
    <header className="workspace-heading">
      <span className="eyebrow">YOUR NEXT MOVE</span>
      <h1>Career Roles</h1>
      <p>Explore advisory role suggestions grounded in your eligible, confirmed profile facts.</p>
      <p className="muted">Suggestions reflect the current master resume and profile version.</p>
    </header>

    <QueryState query={roles} />
    {roles.isError && <div className="workspace-card"><p role="alert">{roleErrorGuidance(roles.error).message}</p><Link className="quiet-link" to={roleErrorGuidance(roles.error).to}>Take the next step →</Link></div>}

    {roles.isSuccess && roleItems.length > 0 && <>
      <section className="role-metrics" aria-label="Current career role summary">
        <div><strong>{metrics.roles}</strong><span>current role suggestions</span></div>
        <div><strong>{metrics.searchTerms}</strong><span>suggested search terms</span></div>
        <div><strong>{metrics.evidence}</strong><span>supporting evidence references</span></div>
      </section>
      {notice && <p role="status" className="workspace-notice">{notice}</p>}
      <div className="role-grid">{rankedRoles.map((role) => <RoleCard key={role.role_id} role={role} factsById={factsById} factsQuery={facts} />)}</div>
      <Link className="quiet-link mt-4" to="/jobs">Open Job Discovery →</Link>
      <p className="muted role-freshness">These results are the current suggestions returned for your profile. Confirmed profile changes may make them unavailable until a new inference is authorized.</p>
    </>}

    {roles.isSuccess && roleItems.length === 0 && <section className="workspace-card role-empty">
      <h2>No current career suggestions</h2>
      <p>Generate advisory role ideas from eligible confirmed facts. This sends those facts to the configured AI provider only after your explicit authorization below.</p>
      <QueryState query={facts} />
      <QueryState query={aiSettings} />
      {facts.isSuccess && eligibleFacts.length === 0 && <div className="role-guidance"><p>First confirm eligible facts from your resume. Pending, rejected, or language and professional-link facts are not sufficient for role inference.</p><Link className="quiet-link" to="/onboarding/review">Review candidate facts →</Link></div>}
      {aiSettings.isSuccess && readinessBlockers.length > 0 && <div className="role-guidance" aria-label="Role inference readiness">
        <h3>Processing readiness</h3>
        <ul>{readinessBlockers.map((code, index) => <li key={`${code}-${index}`}>
          {blockerGuidance(code).message} <Link to={blockerGuidance(code).to}>Review settings →</Link>
        </li>)}</ul>
      </div>}
      <label className="check-line role-authorization">
        <input type="checkbox" checked={authorized} onChange={(event) => setAuthorized(event.target.checked)} disabled={pending || !facts.isSuccess || !aiSettings.isSuccess || readinessBlockers.length > 0} />
        I authorize sending my eligible confirmed candidate facts to the configured AI provider for this role inference request.
      </label>
      <button type="button" className="button" onClick={generate} disabled={!canRequestInference({ inFlight: pending, authorized, blockers: readinessBlockers }) || !facts.isSuccess || !aiSettings.isSuccess}>
        {pending ? 'Generating career roles…' : 'Generate career roles'}
      </button>
      {pending && <p role="status">Checking current admission safeguards and generating suggestions…</p>}
      {notice && <p role="status" className="workspace-notice">{notice}</p>}
      {error && <div className="role-guidance" role="alert"><p>{roleErrorGuidance(error).message}</p><Link className="quiet-link" to={roleErrorGuidance(error).to}>Take the next step →</Link></div>}
    </section>}
  </div>
}
