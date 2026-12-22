import PropTypes from 'prop-types'
import { useEffect, useRef, useState } from 'react'
import { useAuth } from '../auth/AuthProvider.jsx'
import { requestRequirementReview, requirementLabel } from './jobData.js'
import { searchCodeText } from './searchAnalysis.js'

const categories = {
  qualifications: 'Applicant qualifications', preferred_qualifications: 'Preferred qualifications',
  responsibilities: 'Job responsibilities', employment_conditions: 'Employment and working conditions',
  benefits: 'Benefits', employer_information: 'Employer information', recruitment_warnings: 'Recruitment warnings',
  ambiguous: 'Ambiguous passage',
}
const provenanceLabels = {
  automatic_partial: 'Grounded automatic extraction', deterministic: 'Deterministic source check',
  human_review_draft: 'Human-reviewed draft',
  human_reviewed: 'Human-reviewed analysis',
}
const findings = {
  review_category_not_supported: 'This passage does not support the proposed category.',
  review_priority_not_supported: 'The proposed obligation conflicts with the source wording or heading.',
  review_preserve_complete_passage: 'Keep the complete passage when its meaning or relationship is unresolved.',
  review_unresolved: 'This passage still needs review.',
}
const priorities = { mandatory: 'Mandatory', preferred: 'Preferred', ambiguous: 'Obligation unclear' }
const relations = { single: 'Single requirement', all_of: 'All of', any_of: 'Any of', ambiguous: 'Unresolved relationship' }
const errorText = {
  requirement_review_inputs_changed: 'The listing or analysis configuration changed. Close and reopen to review the current version.',
  requirement_review_job_not_available: 'This job is no longer available in your current saved results.',
  requirement_review_checks_failed: 'The changes could not be saved or finalized. Validate the draft and review the findings.',
  requirement_review_confirmation_required: 'Confirm finalization explicitly.',
}
const label = (text) => text.replaceAll('_', ' ')
const describe = (code) => findings[code] ?? searchCodeText[code] ?? label(code)

function Passage({ passage, decision, onDecision, readOnly }) {
  const first = passage.groups[0]
  const action = decision?.action ?? ''
  const canKeep = !passage.allowed_kinds.length || passage.groups.length > 0
  const edit = decision?.groups?.[0]
  const selection = (value) => {
    const groups = value === 'correct' ? [{
      evidence_id: passage.evidence_id, kind: first && passage.allowed_kinds.includes(first.kind) ? first.kind : passage.allowed_kinds[0],
      priority: passage.source_priority, relation: first?.relation ?? 'ambiguous', items: first?.items ?? [passage.text],
    }] : []
    onDecision({ evidence_id: passage.evidence_id, action: value, groups })
  }
  const editGroup = (change) => onDecision({ ...decision, groups: [{ ...edit, ...change }] })

  return <details className="jm-evidence">
    <summary>{passage.heading ? `${passage.heading} · ` : ''}{categories[passage.category]} · {passage.unresolved ? (passage.reviewed ? 'Uncertainty retained' : 'Needs review') : passage.reviewed ? 'Reviewed' : priorities[passage.source_priority]}</summary>
    <div className="jm-evidence-body">
      <blockquote>{passage.text}</blockquote>
      {passage.provenance && <p>{provenanceLabels[passage.provenance]}</p>}
      {passage.groups.length > 0 && <ul>{passage.groups.map((group) => <li key={group.kind}>
        {label(group.kind)} · {priorities[group.priority]} · {relations[group.relation]} · {group.items.join(' / ')}
      </li>)}</ul>}
      {passage.findings.length > 0 && <ul>{passage.findings.map((code) => <li key={code}>{describe(code)}</li>)}</ul>}
      {!readOnly && <label>Review decision <select value={action} onChange={(event) => selection(event.target.value)}>
        <option value="">Choose a decision</option>
        {canKeep && <option value="keep">Keep as shown</option>}
        {passage.allowed_kinds.length > 0 && <option value="correct">Correct using this passage</option>}
        <option value="unresolved">Leave unresolved</option>
      </select></label>}
      {!readOnly && edit && <div className="workspace-actions">
        <label>Category <select value={edit.kind} onChange={(event) => editGroup({ kind: event.target.value })}>
          {passage.allowed_kinds.map((kind) => <option key={kind} value={kind}>{label(kind)}</option>)}
        </select></label>
        <label>Obligation <select value={edit.priority} onChange={(event) => editGroup({ priority: event.target.value })}>
          {Object.entries(priorities).map(([key, value]) => <option key={key} value={key}>{value}</option>)}
        </select></label>
        <label>Relationship <select value={edit.relation} onChange={(event) => editGroup({ relation: event.target.value })}>
          {Object.entries(relations).map(([key, value]) => <option key={key} value={key}>{value}</option>)}
        </select></label>
        <label>Exact source terms, one per line <textarea rows={3} value={edit.items.join('\n')}
          onChange={(event) => editGroup({ items: event.target.value.split('\n') })} /></label>
      </div>}
    </div>
  </details>
}
Passage.propTypes = { passage: PropTypes.object.isRequired, decision: PropTypes.object, onDecision: PropTypes.func.isRequired, readOnly: PropTypes.bool }

export function RequirementReviewAction({ jobId, onCompare }) {
  const { request } = useAuth()
  const controller = useRef(null)
  const [preview, setPreview] = useState(null)
  const [decisions, setDecisions] = useState({})
  const [attested, setAttested] = useState(false)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [dirty, setDirty] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const [history, setHistory] = useState(null)
  const [historyOffset, setHistoryOffset] = useState(0)
  const [historical, setHistorical] = useState(null)

  useEffect(() => () => controller.current?.abort(), [])

  async function run(draft = null, action, reviewId, offset = 0) {
    if (controller.current) return
    const active = new AbortController()
    controller.current = active
    setPending(true)
    setError('')
    try {
      const result = await requestRequirementReview(request, jobId, draft, active.signal, { action, reviewId, offset })
      if (active.signal.aborted) return
      if (action === 'history') {
        if (reviewId) setHistorical(result)
        else { setHistory(result); setHistoryOffset(offset) }
        return
      }
      setPreview(result)
      setDecisions(Object.fromEntries(result.decisions.map((decision) => [decision.evidence_id, decision])))
      setAttested(result.reviewed_full_listing)
      if (!draft || action === 'draft' || action === 'finalize') {
        setDirty(false)
        setConfirm(false)
        const rows = await requestRequirementReview(request, jobId, null, active.signal, { action: 'history' })
        if (!active.signal.aborted) { setHistory(rows); setHistoryOffset(0) }
      }
    } catch (failure) {
      if (!active.signal.aborted) setError(errorText[failure.code] ?? 'Requirements review is temporarily unavailable.')
    } finally {
      controller.current = null
      if (!active.signal.aborted) setPending(false)
    }
  }

  function submit(action) {
    const selected = Object.values(decisions).filter((decision) => decision.action)
    const draft = selected.map((decision) => ({ ...decision, groups: decision.groups.map((group) => ({
      ...group, items: group.items.map((item) => item.trim()).filter(Boolean),
    })) }))
    if (draft.some((decision) => decision.groups.some((group) => !group.items.length || group.items.length > 8))) {
      setError('Enter one to eight exact source terms for each correction.')
      return
    }
    const edit = preview.persisted?.review_status === 'draft' ? {
      review_id: preview.persisted.review_id, edit_version: preview.persisted.edit_version,
    } : {}
    return run({ listing_snapshot_id: preview.listing_snapshot_id, configuration_hash: preview.configuration_hash,
      reviewed_full_listing: attested, decisions: draft, ...edit }, action)
  }

  const isFinal = preview?.persisted?.review_status === 'validated'
  const requiredBasis = preview ? { listing_snapshot_id: preview.listing_snapshot_id, configuration_hash: preview.configuration_hash } : {}
  const amend = () => run({ ...requiredBasis, reviewed_full_listing: false, decisions: [] })

  return <section aria-label="Requirements review" className="mt-4">
    {!preview && <button type="button" className="workspace-secondary" disabled={pending} onClick={() => run()}>
      {pending ? 'Loading requirements…' : 'Review Requirements'}
    </button>}
    {error && <p className="workspace-error" role="alert">{error}</p>}
    {preview && <>
      <div className="workspace-actions">
        <h4>Review Requirements · {preview.title}</h4>
        <button type="button" className="workspace-secondary" disabled={pending} onClick={() => { setPreview(null); setDecisions({}); setAttested(false); setError('') }}>Close review</button>
      </div>
      <p>{preview.persisted ? `Version ${preview.persisted.review_version} · ${isFinal ? 'Validated human review' : 'Saved draft'}` : 'Unsaved review'}
        {dirty && ' · Unsaved changes'}</p>
      <p role="status">{preview.reviewed_passages} of {preview.relevant_passages} relevant passages validated.
        {preview.review_checks_passed ? ' Source review checks passed.' : ' Review the remaining passages.'} Unresolved evidence remains uncertain.</p>
      {!preview.source_inventory_complete && <p>The source inventory is incomplete. Review cannot clear that coverage gap.</p>}
      {preview.automatic_findings.length > 0 && <ul>{preview.automatic_findings.map((code) => <li key={code}>{describe(code)}</li>)}</ul>}
      <details className="jm-evidence"><summary>Original saved job description</summary>
        <p className="whitespace-pre-line jm-evidence-body">{preview.description}</p>
      </details>
      {preview.passages.map((passage) => <Passage key={passage.evidence_id} passage={passage} decision={decisions[passage.evidence_id]}
        onDecision={(decision) => { setDecisions((previous) => ({ ...previous, [passage.evidence_id]: decision })); setDirty(true) }} readOnly={isFinal} />)}
      {isFinal ? <div className="workspace-actions">
        {onCompare && <button type="button" className="workspace-secondary" disabled={pending} onClick={() => onCompare(preview.persisted.review_id)}>Compare reviewed version {preview.persisted.review_version}</button>}
        <button type="button" className="workspace-secondary" disabled={pending || history?.reviews.some((row) => !row.stale && row.review_status === 'draft')} onClick={amend}>Start new version</button>
      </div> : <>
        <label className="check-line"><input type="checkbox" checked={attested} onChange={(event) => { setAttested(event.target.checked); setDirty(true) }} />
          I reviewed the complete relevant listing content.</label>
        <div className="workspace-actions">
          <button type="button" className="workspace-secondary" disabled={pending} onClick={() => submit('draft')}>Save draft</button>
          <button type="button" className="workspace-secondary" disabled={pending} onClick={() => submit()}>Validate draft review</button>
        </div>
        {preview.persisted?.review_status === 'draft' && <>
          <label className="check-line"><input type="checkbox" checked={confirm} onChange={(event) => setConfirm(event.target.checked)} /> I confirm finalization of this saved version.</label>
          <button type="button" className="workspace-secondary" disabled={pending || dirty || !confirm || !preview.review_checks_passed}
            onClick={() => run({ ...requiredBasis, review_id: preview.persisted.review_id, edit_version: preview.persisted.edit_version, confirm }, 'finalize')}>Finalize reviewed analysis</button>
        </>}
      </>}
      {history && <details className="jm-evidence"><summary>Version history ({history.total})</summary>
        <ul className="jm-evidence-body">{history.reviews.map((row) => <li key={row.review_id}>
          Version {row.review_version} · {row.review_status === 'validated' ? 'Validated' : 'Draft'} · {row.stale ? 'Stale evidence' : 'Compatible evidence'} · {new Date(row.reviewed_at).toLocaleString()}
          <button type="button" className="text-action" disabled={pending} onClick={() => run(null, 'history', row.review_id)}>View version {row.review_version} evidence</button>
          {!row.stale && <button type="button" className="text-action" disabled={pending} onClick={() => run(null, undefined, row.review_id)}>Open version {row.review_version}</button>}
        </li>)}</ul>
        {historyOffset > 0 && <button type="button" className="text-action" disabled={pending} onClick={() => run(null, 'history', null, historyOffset - 25)}>Previous versions</button>}
        {historyOffset + 25 < history.total && <button type="button" className="text-action" disabled={pending} onClick={() => run(null, 'history', null, historyOffset + 25)}>Next versions</button>}
        {historical?.evidence && <div className="jm-evidence-body"><h5>Version {historical.reviews[0].review_version} saved evidence</h5>
          <ul>{historical.evidence.validated_groups.map((group) => <li key={`${group.evidence_id}-${group.kind}`}><q>{group.evidence}</q></li>)}</ul>
        </div>}
      </details>}
      {preview.comparisons.length > 0 && <details className="jm-evidence"><summary>Candidate evidence preview</summary>
        <ul className="jm-evidence-body">{preview.comparisons.map((comparison) => <li key={`${comparison.requirement.evidence_id}-${comparison.requirement.kind}`}>
          {comparison.requirement.items.join(' / ')} · {requirementLabel(comparison.satisfied)}. {comparison.explanation}
        </li>)}</ul>
      </details>}
    </>}
  </section>
}
RequirementReviewAction.propTypes = { jobId: PropTypes.string.isRequired, onCompare: PropTypes.func }
