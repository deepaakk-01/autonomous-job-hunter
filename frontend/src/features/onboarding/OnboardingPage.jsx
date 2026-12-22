import { useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useHuntProfile } from '../hunt/data.js'
import { Link } from 'react-router-dom'
import { motion, useReducedMotion } from 'motion/react'
import { useAuth } from '../auth/AuthProvider.jsx'
import { message, useOnboarding, useRefreshOnboarding } from './data.js'
import { describeBlocker } from './aiBlockers.js'
import { QueryState } from './FactDisplay.jsx'

export function OnboardingPage() {
  const { request } = useAuth()
  const client = useQueryClient()
  const profile = useHuntProfile()
  const run = useOnboarding('processing')
  const facts = useOnboarding('facts')
  const refresh = useRefreshOnboarding()
  const [file, setFile] = useState(null)
  const [error, setError] = useState('')
  const [uploaded, setUploaded] = useState(false)
  const [confirmed, setConfirmed] = useState(false)
  const [working, setWorking] = useState('')
  const [uncertain, setUncertain] = useState(false)
  const [retryNotice, setRetryNotice] = useState('')
  const lock = useRef(false)
  const reduced = useReducedMotion()
  function choose(selected) {
    setError('')
    setConfirmed(false)
    if (!selected) return
    if (!/\.(pdf|docx)$/i.test(selected.name)) { setError('Choose a PDF or DOCX file.'); setFile(null); return }
    if (!selected.size) { setError('The file is empty.'); setFile(null); return }
    setFile(selected)
  }
  async function upload(event) {
    event.preventDefault()
    if (lock.current || !file || !confirmed) return
    lock.current = true
    setWorking('upload')
    setError('')
    setRetryNotice('')
    const body = new FormData()
    body.append('file', file)
    try {
      await request('/documents/resume', { method: 'POST', body })
      await client.invalidateQueries({ queryKey: ['hunt'] })
      await client.invalidateQueries({ queryKey: ['applications'] })
      setUploaded(true)
      setFile(null)
      setConfirmed(false)
      await refresh()
    } catch (failure) { if (failure.name !== 'AbortError') setError(message(failure)) }
    finally { lock.current = false; setWorking('') }
  }
  async function process(retryRunId = null) {
    if (lock.current) return
    lock.current = true
    setWorking('process')
    setError('')
    setRetryNotice('')
    try {
      const payload = { external_processing_authorized: true }
      if (retryRunId) payload.parse_run_id = retryRunId
      const result = await request(retryRunId ? '/onboarding/process/retry-empty' : '/onboarding/process', {
        method: 'POST', body: JSON.stringify(payload),
      })
      if (retryRunId && result.status === 'completed') {
        setRetryNotice(result.fact_count === 0
          ? 'The retry completed without extracting candidate facts.'
          : 'The retry extracted new facts. Review them before they can appear in your verified profile.')
      }
      setUncertain(false)
      await refresh()
    } catch (failure) {
      if (failure.name !== 'AbortError') {
        const recoveryErrors = {
          resume_recovery_admission_unavailable: 'Retry is unavailable until consent and budget checks can be completed.',
          resume_fact_history_exists: 'This resume already has fact history and cannot be retried.',
          resume_processing_active: 'Extraction is already running.',
          resume_master_changed: 'Your master resume changed during extraction.',
          resume_recovery_ineligible: 'This attempt is no longer eligible for a retry.',
        }
        setError(failure.blockers?.length ? failure.blockers.map(describeBlocker).join(' ') : recoveryErrors[failure.code] || message(failure))
        setUncertain(true)
        const result = await run.refetch()
        if (!result.isError) { setUncertain(false); await refresh() }
      }
    } finally { lock.current = false; setWorking('') }
  }
  const status = run.data?.status
  const retryRunId = run.isSuccess && !run.isFetching ? run.data?.retry_empty_run_id : null
  return <div className="workspace-page"><header className="workspace-heading"><h1>My Resume</h1><p>Upload your master resume to search and prepare applications.</p></header>
    <div className="workspace-grid"><section className="workspace-card"><h2>Master resume</h2><p className="muted">PDF or DOCX. The server checks file contents and its configured size limit.</p><p className="muted">Uploading a replacement keeps the previous file and its history.</p>
      <form onSubmit={upload}><div className="upload-zone" onDragOver={(event) => event.preventDefault()} onDrop={(event) => { event.preventDefault(); choose(event.dataTransfer.files[0]) }}><label htmlFor="resume-file">Choose or drop a PDF or DOCX</label><input id="resume-file" type="file" accept=".pdf,.docx" onChange={(event) => { choose(event.target.files[0]); event.target.value = '' }}/></div>{file && <p>{file.name} · {(file.size / 1024 / 1024).toFixed(2)} MiB <button type="button" className="text-action" onClick={() => setFile(null)}>Remove</button></p>}<label className="check-line"><input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)}/> I understand this upload replaces any current master and preserves its history.</label><button className="button" disabled={!file || !confirmed || !!working}>{working === 'upload' ? 'Uploading…' : 'Upload master resume'}</button></form>{uploaded && <p role="status">Master resume uploaded.</p>}{profile.data?.readable && <p><Link className="button" to="/job-hunt">Continue to Job Hunt</Link></p>}{profile.data?.has_resume && <><h3>Profile summary</h3><p>{profile.data.confirmed_fact_count} confirmed facts</p>{profile.data.suggested_roles.length > 0 && <p>Possible roles from the resume: {profile.data.suggested_roles.join(', ')}. These are search suggestions.</p>}<p className="muted">Highlights below come from the current resume and await your verification.</p>{Object.entries(profile.data.resume_highlights).map(([heading, lines]) => <div key={heading}><strong>{heading}</strong><ul>{lines.map((line, index) => <li key={index}>{line}</li>)}</ul></div>)}<Link className="quiet-link" to="/onboarding/review">Review or correct individual facts</Link></>}</section>
      <details className="workspace-card"><summary>Advanced resume diagnostics</summary><h2>AI processing</h2><p className="muted">Your resume content may be sent to the configured AI provider. Processing starts only when you authorize it below.</p><QueryState query={run}/>{run.isSuccess && <p>Status: <strong>{status === 'started' ? 'Processing' : status || 'Not started'}</strong></p>}{status === 'started' && <p className="muted">A request may still be running or may have been interrupted. A retry is rejected while the previous request remains active. <button type="button" className="text-action" onClick={() => run.refetch()}>Check status</button></p>}{status === 'completed' && facts.isSuccess && facts.data.facts.length === 0 && <p>No candidate facts were extracted. Your verified profile still needs facts for you to review.</p>}{working === 'process' && <motion.p role="status" animate={reduced ? {} : { opacity: [0.5, 1, 0.5] }} transition={{ duration: 1.4, repeat: Infinity }}>Processing your resume. This request may take some time.</motion.p>}{uncertain && <p>Processing status could not be checked. <button className="text-action" onClick={async () => { const result = await run.refetch(); if (!result.isError) setUncertain(false) }}>Check status</button></p>}<button type="button" className="button" disabled={!!working || uncertain || !run.isSuccess} onClick={() => process()}>{status === 'completed' ? 'Authorize and check completed result' : status === 'started' ? 'Authorize retry if interrupted' : 'Authorize and process resume'}</button>{retryRunId && <button type="button" className="button" disabled={!!working || uncertain} onClick={() => process(retryRunId)}>Authorize and retry extraction</button>}{retryNotice && <p role="status">{retryNotice}</p>} <Link className="quiet-link" to="/onboarding/review">Review facts →</Link> <Link className="quiet-link" to="/settings/ai">AI settings</Link></details></div>{error && <p role="alert" className="workspace-error">{error}</p>}</div>
}
