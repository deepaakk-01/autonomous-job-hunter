import { Link } from 'react-router-dom'
import { useApplications, useHuntProfile, useLatestHunt } from '../hunt/data.js'

export function DashboardPage() {
  const profile = useHuntProfile()
  const applications = useApplications()
  const { data: lastHunt } = useLatestHunt()
  const records = applications.data || []
  const ready = records.filter((item) => item.status === 'ready_for_approval' && item.current_resume).length
  const awaiting = records.filter((item) => item.status === 'awaiting_action').length
  const submitted = records.filter((item) => item.status === 'submitted').length
  return <div className="workspace-page">
    <header className="workspace-heading"><h1>Your job search</h1><p>Upload your resume, start a search and review your application packages.</p></header>
    <div className="workspace-grid">
      <section className="workspace-card">
        <h2>Next step</h2>
        {profile.isPending && <p role="status">Checking your resume…</p>}
        {profile.isError && <p role="alert">Resume status could not be loaded.</p>}
        {profile.data?.readable ? <><p>Your master resume is ready to search from.</p><Link className="button" to="/job-hunt">Open Job Hunt</Link></>
          : <Link className="button" to="/onboarding">{profile.data?.has_resume ? 'Manage my resume' : 'Upload my resume'}</Link>}
      </section>
      <section className="workspace-card">
        <h2>Recent applications</h2>
        {applications.isPending && <p role="status">Loading applications…</p>}
        {applications.isError && <p role="alert">Applications could not be loaded.</p>}
        {applications.isSuccess && <ul><li>{ready} ready for approval</li><li>{awaiting} awaiting your action</li><li>{submitted} submitted</li></ul>}
        {records.length === 25 && <p className="muted">Showing the latest 25 packages.</p>}
        <Link className="quiet-link" to="/applications">View applications</Link>
      </section>
      {lastHunt && <section className="workspace-card">
        <h2>Latest hunt this session</h2>
        <p>{lastHunt.sources_checked} sources checked · {lastHunt.discovered} related postings · {lastHunt.verified} verified at the source</p>
        <Link className="quiet-link" to="/job-hunt">View search results</Link>
      </section>}
    </div>
  </div>
}
