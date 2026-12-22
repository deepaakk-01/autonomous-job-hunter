import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider.jsx'
import { useHuntProfile } from './data.js'
import { DiscoveredJobResults } from './DiscoveredJobResults.jsx'
import { BulkDraftReview } from './BulkDraftReview.jsx'
import './hunt.css'

const errors = {
  master_resume_required: 'Upload your master resume before starting a job hunt.',
  resume_unreadable: 'Use a text-based PDF or DOCX that can be read and turned into an application document.',
  target_role_needed: 'Add a target role under Preferences so the search has a starting point.',
  job_hunt_busy: 'Job Hunt is busy. Try again in a moment.',
  unrecognized_project: 'A project link no longer matches a unique project in the current resume.',
  profile_changed: 'Your profile changed during the search. Start Job Hunt again.',
  invalid_search_terms: 'Enter a job title or a city and country.',
}

export function JobHuntPage() {
  const { request } = useAuth()
  const client = useQueryClient()
  const profile = useHuntProfile()
  const [edits, setEdits] = useState({})
  const [local, setLocal] = useState(null)
  const [profileLinks, setProfileLinks] = useState({})
  const [projectLinks, setProjectLinks] = useState({})
  const [ai, setAi] = useState(false)
  const [running, setRunning] = useState(false)
  const [selecting, setSelecting] = useState(false)
  const [draftKeys, setDraftKeys] = useState([])
  const [drafting, setDrafting] = useState(false)
  const [batch, setBatch] = useState(null)
  const [draftVersion, setDraftVersion] = useState(0)
  const [notice, setNotice] = useState('')
  const { data: result } = useQuery({ queryKey: ['discovered-jobs'], queryFn: () => request('/job-hunt/results') })
  const location = local ?? result?.summary.local_location ?? profile.data?.location ?? ''
  const preferences = {
    role: result?.summary.role_preference ?? '',
    remote_location: result?.summary.remote_override ?? '',
    current_location: result?.summary.residence_override ?? '',
    work_mode: result?.summary.work_mode ?? '',
    employment_type: result?.summary.employment_type ?? '',
    relocation: result?.summary.relocation ?? '',
    ...edits,
  }
  const [error, setError] = useState('')
  const [showPreferences, setShowPreferences] = useState(false)
  const roles = profile.data?.saved_roles.length ? profile.data.saved_roles : profile.data?.suggested_roles

  function update(event) {
    setEdits({ ...edits, [event.target.name]: event.target.value })
  }

  async function start(event, incremental = false, localOnly = false) {
    event.preventDefault()
    if (running || drafting) return
    setRunning(true)
    setError('')
    setNotice('')
    try {
      const summary = await request('/job-hunt/searches', { method: 'POST', body: JSON.stringify({
        ...preferences, location, incremental, ...(localOnly ? {local_only: true} : {}), external_processing_authorized: ai,
        profile_links: Object.fromEntries(Object.entries(profileLinks).filter(([, value]) => value.trim())),
        project_links: Object.fromEntries(Object.entries(projectLinks).filter(([, value]) => value.trim())),
      }) })
      setDraftKeys([])
      setBatch(null)
      client.setQueryData(['discovered-jobs'], summary)
      await Promise.all([
        client.invalidateQueries({ queryKey: ['applications'] }),
        client.invalidateQueries({ queryKey: ['hunt-selection'] }),
      ])
    } catch (failure) {
      if (failure.name !== 'AbortError') {
        setError(errors[failure.code] || 'Job Hunt could not complete. Your saved applications are still available.')
        if (failure.code === 'target_role_needed') setShowPreferences(true)
      }
    } finally {
      setRunning(false)
    }
  }

  async function prepareDrafts() {
    if (drafting || running || selecting || !draftKeys.length || !result?.summary?.search_id) return
    setDrafting(true)
    setError('')
    setNotice('')
    try {
      const response = await request('/job-hunt/draft-previews', { method: 'POST', body: JSON.stringify({
        search_id: result.summary.search_id, keys: draftKeys,
      }) })
      setBatch(response)
      setDraftVersion((value) => value + 1)
    } catch (failure) {
      setError(failure.status === 409
        ? 'The search changed. Refresh the listings and select the jobs again.'
        : 'Draft previews could not be prepared. Your applications were not changed.')
      if (failure.status === 409) {
        setDraftKeys([])
        await client.invalidateQueries({ queryKey: ['discovered-jobs'] })
      }
    } finally {
      setDrafting(false)
    }
  }

  function toggleDraft(key, checked) {
    setDraftKeys((keys) => checked ? [...new Set([...keys, key])].slice(0, 5) : keys.filter((item) => item !== key))
  }

  async function add(key) {
    if (selecting || running) return
    setSelecting(true)
    setNotice('')
    setError('')
    try {
      const item = await request('/job-hunt/selection/' + encodeURIComponent(key), { method: 'POST' })
      setNotice(item.status === 'prepared' ? 'Application package available.' : 'Added to Applications, pending verification or eligibility.')
      await Promise.all(['discovered-jobs', 'applications', 'hunt-selection'].map((queryKey) =>
        client.invalidateQueries({ queryKey: [queryKey] })))
    } catch {
      setError('This job could not be added. Refresh your search results and try again.')
    } finally { setSelecting(false) }
  }

  return <div className="workspace-page">
    <header className="workspace-heading">
      <h1>Discovered Jobs</h1>
      <p>Explore jobs near your search location and remote roles available where you live.</p>
    </header>
    <section className="workspace-card">
      <h2>Search from your master resume</h2>
      {profile.isPending && <p role="status">Checking your resume…</p>}
      {profile.isError && <p role="alert">Your resume could not be checked. <button type="button" className="text-action" onClick={() => profile.refetch()}>Try again</button></p>}
      {profile.data && !profile.data.has_resume && <p><Link className="quiet-link" to="/onboarding">Upload your master resume</Link> to get started.</p>}
      {profile.data?.has_resume && !profile.data.readable && <p><Link className="quiet-link" to="/onboarding">Replace your master resume</Link> with a readable PDF or DOCX.</p>}
      {roles?.length > 0 && <p>{profile.data.saved_roles.length ? 'Saved career suggestions' : 'Possible roles from your resume'}: <strong>{roles.join(', ')}</strong></p>}
      <form onSubmit={start}>
        <div className="hunt-fields"><label>Local search location
          <input name="location" value={location} maxLength={80} placeholder="City, country"
            onChange={(event) => setLocal(event.target.value)}/>
        </label></div>
        <p className="muted">Changing the search city keeps your residence and saved applications. Manage permission for external search in <Link to="/settings/ai" className="quiet-link">AI settings</Link>.</p>
        {profile.data?.readable && !profile.data.location && !preferences.current_location &&
          <p className="muted">Your resume does not state your residence. Enter your current city and country under Preferences to enable automatic local application checks.</p>}
        <details open={showPreferences} onToggle={(event) => setShowPreferences(event.currentTarget.open)}>
          <summary>Preferences (optional)</summary>
          <p className="muted">Location and work arrangement help order results. They do not establish work eligibility.</p>
          <div className="hunt-fields">
            <label>Target role <input name="role" placeholder="e.g. Payroll analyst" value={preferences.role} onChange={update} maxLength={100}/></label>
            <label>Remote eligibility location <input name="remote_location" placeholder={profile.data?.location || 'City, country'} value={preferences.remote_location} onChange={update} maxLength={80}/></label>
            <label>Current residence <input name="current_location" placeholder={profile.data?.location || 'City, country'}
              value={preferences.current_location} onChange={update} maxLength={80}/></label>
            <label>Work arrangement <select name="work_mode" value={preferences.work_mode} onChange={update}>
              <option value="">Any arrangement</option><option value="remote">Remote</option><option value="hybrid">Hybrid</option><option value="on-site">On-site</option>
            </select></label>
            <label>Employment type <select name="employment_type" value={preferences.employment_type} onChange={update}>
              <option value="">Any type</option><option value="full-time">Full-time</option><option value="part-time">Part-time</option><option value="internship">Internship</option><option value="contract">Contract</option>
            </select></label>
            <label>Open to relocation <select name="relocation" value={preferences.relocation} onChange={update}>
              <option value="">Unspecified</option><option value="yes">Yes</option><option value="no">No</option>
            </select></label>
          </div>
          <details><summary>Add profile links for this hunt</summary><div className="hunt-fields">
            {['LinkedIn', 'GitHub', 'Portfolio'].map((name) => <label key={name}>{name}
              <input type="url" value={profileLinks[name] || ''} maxLength={600} onChange={(event) => setProfileLinks({ ...profileLinks, [name]: event.target.value })}/>
            </label>)}
            {profile.data?.projects?.map((title) => <label key={title}>Repository for {title}
              <input type="url" value={projectLinks[title] || ''} maxLength={600} onChange={(event) => setProjectLinks({ ...projectLinks, [title]: event.target.value })}/>
            </label>)}
          </div></details>
        </details>
        <label className="check-line"><input type="checkbox" checked={ai} onChange={(event) => setAi(event.target.checked)}/> Allow AI query planning for this hunt.</label>
        {ai && <p className="muted">AI query planning sends short occupation and skill labels after consent, privacy, provider and budget checks.</p>}
        <div className="hunt-actions">
          <button className="button" disabled={running || !profile.data?.readable}>{running ? 'Job Hunt running…' : 'Start Job Hunt'}</button>
          {result && <button className="button" type="button" disabled={running || !profile.data?.readable}
            onClick={(event) => start(event, true)}>Find more jobs</button>}
          <button className="button" type="button" disabled={running || !profile.data?.readable || preferences.work_mode === 'remote'}
            onClick={(event) => start(event, Boolean(result), true)}>{result ? 'Find more local jobs' : 'Search local jobs'}</button>
        </div>
      </form>
      {running && <p role="status">Checking saved results and searching available sources. This may take a minute.</p>}
      {error && <p className="workspace-error" role="alert">{error}</p>}
      {notice && <p role="status">{notice} <Link className="quiet-link" to="/applications">Open Applications</Link></p>}
    </section>
    {result?.summary?.search_id && <section className="workspace-card">
      <h2>Prepare bulk drafts</h2>
      <p>Select up to five jobs below. Drafting does not approve, submit, or add them to Applications.</p>
      <button className="button" type="button" disabled={!draftKeys.length || running || selecting || drafting}
        onClick={prepareDrafts}>{drafting ? 'Preparing drafts…' : 'Prepare drafts (' + draftKeys.length + ')'}</button>
    </section>}
    {batch && <BulkDraftReview batch={batch} version={draftVersion} searchId={result?.summary?.search_id} onClear={() => setBatch(null)} />}
    <DiscoveredJobResults result={result} busy={running || selecting || drafting} onAdd={add}
      draftKeys={draftKeys} onDraftPick={result?.summary?.search_id ? toggleDraft : undefined}/>
  </div>
}
