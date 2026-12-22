import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import PropTypes from 'prop-types'
import { useAuth } from '../auth/AuthProvider.jsx'
import { applicationStatus, exactSelection, useApplications } from './data.js'
import './hunt.css'

const files = ['resume.pdf', 'resume.docx', 'cover-letter.pdf', 'cover-letter.docx']

function DocumentPreview({ rows, fallback }) {
  if (!rows?.length) return <div className="hunt-preview">{fallback}</div>
  return <div className="hunt-preview application-document">{rows.map(({ kind, spans }, index) => (
    <p key={index} data-kind={kind}>{kind === 'bullet' && '• '}{spans.map(({ text, url, bold }, part) => (
      /^(https?:\/\/|mailto:)/i.test(url)
        ? <a key={part} href={url} target="_blank" rel="noopener noreferrer">{text}</a>
        : bold ? <strong key={part}>{text}</strong> : <span key={part}>{text}</span>
    ))}</p>
  ))}</div>
}
DocumentPreview.propTypes = { rows: PropTypes.array, fallback: PropTypes.string }

export function ApplicationsPage() {
  const { request } = useAuth()
  const client = useQueryClient()
  const [page, setPage] = useState(0)
  const [collection, setCollection] = useState('current')
  const query = useApplications(page, collection)
  const { data: queue = [] } = useQuery({ queryKey: ['hunt-selection'],
    queryFn: () => request('/job-hunt/selection') })
  const [selected, setSelected] = useState({})
  const [working, setWorking] = useState(false)
  const [confirmed, setConfirmed] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [regenerating, setRegenerating] = useState(false)
  const choices = Object.values(selected)
  const pending = queue.filter((item) => item.status === 'pending')

  async function updateSelection(item, method) {
    if (working || regenerating) return
    setWorking(true)
    setError('')
    setNotice('')
    try {
      const result = await request('/job-hunt/selection/' + encodeURIComponent(item.posting_key), { method })
      if (method === 'DELETE' && item.application_id) toggle({ application_id: item.application_id }, false)
      setNotice(method === 'DELETE' ? 'Removed from current applications.' :
        result.status === 'prepared' ? 'Application package prepared.' : 'The job still needs verification or eligibility information.')
      await Promise.all(['applications', 'discovered-jobs', 'hunt-selection'].map((key) =>
        client.invalidateQueries({ queryKey: [key] })))
    } catch (failure) {
      setError(failure.status === 409 ? 'Approved applications cannot be removed.' : 'The selection could not be changed.')
    } finally { setWorking(false) }
  }

  function toggle(application, checked) {
    const next = { ...selected }
    if (checked) next[application.application_id] = exactSelection(application)
    else delete next[application.application_id]
    setSelected(next)
    setConfirmed(false)
  }

  async function approve(event) {
    event.preventDefault()
    if (working || !confirmed || !choices.length) return
    setWorking(true)
    setError('')
    setNotice('')
    try {
      const result = await request('/applications/approve', {
        method: 'POST', body: JSON.stringify({ confirmed: true, packages: choices }),
      })
      setSelected({})
      setConfirmed(false)
      setNotice(`${result.approved} approved. Check availability before opening an employer application.`)
      await client.invalidateQueries({ queryKey: ['applications'] })
    } catch (failure) {
      if (failure.name !== 'AbortError') {
        setError(failure.status === 409
          ? 'An application or your profile changed. Refresh or run Job Hunt again, then review and reselect the current drafts.'
          : 'Approval could not be completed. Refresh applications before trying again.')
        setSelected({})
        setConfirmed(false)
        await client.invalidateQueries({ queryKey: ['applications'] })
      }
    } finally {
      setWorking(false)
    }
  }

  async function download(application, file) {
    setError('')
    try {
      const data = await request(`/applications/${application.application_id}/files/${file}?snapshot_id=${application.snapshot_id}`, { responseType: 'blob' })
      const url = URL.createObjectURL(data)
      const link = document.createElement('a')
      link.href = url
      link.download = file.replace('.', `-v${application.snapshot_version}.`)
      link.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (failure) {
      if (failure.name !== 'AbortError') setError('This file could not be downloaded. Refresh the application and try again.')
    }
  }

  async function regenerate(application, ai) {
    if (regenerating || working) return
    setRegenerating(true)
    setError('')
    setNotice('')
    try {
      const result = await request('/job-hunt', { method: 'POST', body: JSON.stringify({
        regenerate_application_id: application.application_id, external_processing_authorized: ai,
      }) })
      const item = result.eligibility_review?.[0]
      setNotice(result.applications.length
        ? 'Draft checked. If the documents changed, review the new version and approve it again.'
        : item ? `A new draft needs eligibility information. ${item.gaps.join(' ')}`
          : 'A new draft could not be prepared. Your saved package is still available.')
      toggle(application, false)
      await client.invalidateQueries({ queryKey: ['applications'] })
    } catch (failure) {
      if (failure.name !== 'AbortError') setError('The application could not be regenerated.')
    } finally { setRegenerating(false) }
  }

  async function recheck(application) {
    if (working || regenerating) return
    setWorking(true)
    setNotice('')
    setError('')
    try {
      const updated = await request('/applications/' + application.application_id + '/availability', { method: 'POST' })
      const outcome = { open: 'The employer is accepting applications.', closed: 'Applications are closed.',
        expired: 'The application deadline has passed.', unverified: 'Application availability could not be verified.' }
      setNotice(outcome[updated.application_availability])
      if (['closed', 'expired'].includes(updated.application_availability)) toggle(application, false)
      await Promise.all(['applications', 'discovered-jobs'].map((key) => client.invalidateQueries({ queryKey: [key] })))
    } catch {
      setError('The application availability check could not complete.')
    } finally { setWorking(false) }
  }

  return <div className="workspace-page">
    <header className="workspace-heading"><h1>Applications</h1><p>Preview each application package and approve the drafts you want to use.</p></header>
    <nav aria-label="Application package versions" className="hunt-actions">
      {[['current', 'Current applications'], ['history', 'Package history']].map(([value, label]) => (
        <button type="button" key={value} className={collection === value ? 'button' : 'text-action'} aria-pressed={collection === value}
          onClick={() => { setCollection(value); setPage(0); setSelected({}); setConfirmed(false) }}>{label}</button>
      ))}
    </nav>
    {collection === 'current' && <form onSubmit={approve} className="hunt-actions">
      <label className="check-line"><input type="checkbox" checked={confirmed} disabled={!choices.length || working} onChange={(event) => setConfirmed(event.target.checked)}/> I have reviewed the selected documents.</label>
      <button className="button" disabled={!choices.length || !confirmed || working}>{working ? 'Approving…' : `Approve ${choices.length || ''} selected`.replace('  ', ' ')}</button>
      <span className="muted">Up to 10 at a time. Approval makes the documents ready for manual application.</span>
    </form>}
    {error && <p className="workspace-error" role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {collection === 'current' && pending.length > 0 && <section className="workspace-card">
      <h2>Pending applications</h2>
      {pending.map((item) => <article className="discovery-card" key={item.posting_key}>
        <h3>{item.title}{item.employer && ' · ' + item.employer}</h3>
        <p>Manually selected · Package pending</p>
        <p>{item.reason}</p>
        <div className="hunt-actions">
          <a className="quiet-link" href={item.url} target="_blank" rel="noopener noreferrer">Original listing</a>
          <button className="text-action" type="button" disabled={working} onClick={() => updateSelection(item, 'POST')}>Retry preparation</button>
          <button className="text-action" type="button" disabled={working} onClick={() => updateSelection(item, 'DELETE')}>Remove selection</button>
        </div>
      </article>)}
    </section>}
    {query.isPending && <p role="status">Loading applications…</p>}
    {query.isError && <p role="alert">Applications could not be loaded. <button type="button" className="text-action" onClick={() => query.refetch()}>Try again</button></p>}
    {query.data?.length === 0 && <p>{page ? 'No more applications.' : collection === 'history' ? 'No previous packages.' : 'You have no current packages yet.'} {!page && collection === 'current' && <Link className="quiet-link" to="/job-hunt">Open Job Hunt</Link>}</p>}
    <div className="hunt-list">
      {query.data?.map((application) => {
        const selectedVersion = selected[application.application_id]
        const checked = selectedVersion?.snapshot_id === application.snapshot_id
        const unavailable = ['closed', 'expired'].includes(application.application_availability)
        const ready = application.status === 'ready_for_approval' && application.current_resume && !unavailable
        const origin = queue.find((item) => item.application_id === application.application_id)
        return <article className="workspace-card" key={application.snapshot_id}>
          <p className="muted">{applicationStatus(application)}{origin && (origin.origin === 'manual' ? ' · Manually selected' : ' · Automatically selected')}</p>
          {unavailable && <p role="status">{application.application_availability === 'closed'
            ? 'Applications closed' : 'Application deadline passed'}. Your documents are still available.</p>}
          {application.availability_evidence && <p className="muted">{application.availability_evidence}</p>}
          <h2>{application.title} · {application.company}</h2>
          <p>{application.location || 'Location unspecified'} · {application.source_expired ? 'Posting expired'
            : <a className="quiet-link" href={application.listing_url} target="_blank" rel="noopener noreferrer">{application.source_name || 'Source listing'}</a>}</p>
          {application.relevance_explanation && <p>{application.relevance_explanation}</p>}
          <p className="muted">Version {application.snapshot_version} · {application.template_version ? 'A4 engineering template' : 'Legacy template'} · {new Date(application.generated_at).toLocaleString()}</p>
          <p className="muted">{application.tailoring_mode === 'ai_tailored' ? 'AI-tailored wording' : application.tailoring_mode === 'ai_assisted' ? 'AI-assisted evidence selection' : 'Locally prepared from resume evidence'}</p>
          <details><summary>Qualifications to check</summary><ul>{application.gaps.map((gap) => <li key={gap}>{gap}</li>)}</ul></details>
          <details><summary>Preview tailored resume</summary><DocumentPreview rows={application.resume_preview} fallback={application.resume_text}/></details>
          <details><summary>Preview cover letter</summary><DocumentPreview rows={application.cover_letter_preview} fallback={application.cover_letter_text}/></details>
          <div className="hunt-actions">{files.map((file) => <button type="button" className="text-action" key={file} onClick={() => download(application, file)}>Download {file}</button>)}</div>
          {ready && <label className="check-line"><input type="checkbox" checked={checked} disabled={working || (!selectedVersion && choices.length >= 10)} onChange={(event) => toggle(application, event.target.checked)}/> Select {application.title} for approval</label>}
          {collection === 'current' && origin && application.status === 'ready_for_approval' &&
            <button className="text-action" type="button" disabled={working} onClick={() => updateSelection(origin, 'DELETE')}>Remove selection</button>}
          {application.status === 'ready_for_approval' && !application.current_resume && <p>Your profile changed. Run Job Hunt again to prepare a current version.</p>}
          {application.is_latest && !unavailable && !application.selection_removed && !application.submitted_at && !application.source_expired && <details><summary>Regenerate documents</summary><div className="hunt-actions">
            <button type="button" className="text-action" disabled={regenerating || working} onClick={() => regenerate(application, false)}>Regenerate locally</button>
            <button type="button" className="text-action" disabled={regenerating || working} onClick={() => regenerate(application, true)}>Authorize AI and regenerate</button>
          </div><p className="muted">AI uses your existing tailoring consent, privacy and budget settings.</p></details>}
          {application.status === 'awaiting_action' && <div className="hunt-actions">
            {!unavailable && <p>Check availability before applying on the employer’s site with your approved files.</p>}
            <button type="button" className="button" disabled={working} onClick={() => recheck(application)}>
              Recheck application availability
            </button>
            {application.destination && <a className="button" href={application.destination} target="_blank" rel="noopener noreferrer">Open employer application</a>}
          </div>}
        </article>
      })}
    </div>
    {(page > 0 || query.data?.length === 25) && <div className="hunt-actions">
      <button className="text-action" type="button" disabled={!page} onClick={() => setPage(page - 1)}>Previous page</button>
      <button className="text-action" type="button" disabled={query.data?.length !== 25} onClick={() => setPage(page + 1)}>Next page</button>
    </div>}
  </div>
}
