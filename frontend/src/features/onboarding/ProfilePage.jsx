import { Link } from 'react-router-dom'
import { labels, useOnboarding } from './data.js'
import { FactDisplay, QueryState } from './FactDisplay.jsx'
import { monthsLabel } from './evidence.js'

export function ProfilePage() {
  const facts = useOnboarding('confirmed-facts')
  const intelligence = useOnboarding('intelligence')
  const experience = intelligence.data
  const periods = new Map(experience?.periods.map((period) => [period.fact_id, period]))
  return <div className="workspace-page">
    <header className="workspace-heading"><span className="eyebrow">YOUR VERIFIED PROFILE</span><h1>Experience you confirmed.</h1><p>Confirmed current facts provide the foundation for your profile.</p></header>
    <QueryState query={facts}/>
    <QueryState query={intelligence}/>
    {experience && <section className="workspace-card">
      <h2>Confirmed employment coverage</h2>
      <p>{experience.professional_months == null ? 'Dated professional coverage is unknown.' : `${monthsLabel(experience.professional_months)} of full calendar coverage across dated professional roles.`}</p>
      {experience.internship_months != null && <p>Internship coverage · {monthsLabel(experience.internship_months)}</p>}
      {experience.explicitly_reported_total_months != null && <p>Explicitly reported professional total · {monthsLabel(experience.explicitly_reported_total_months)}</p>}
      {experience.undated_professional_records > 0 && <p className="muted">{experience.undated_professional_records} professional records have insufficient dates for this calculation.</p>}
    </section>}
    {facts.isSuccess && facts.data.facts.length === 0 && <div className="workspace-card"><h2>No confirmed facts yet</h2><p>Review extracted facts and confirm the ones you want to keep.</p><Link to="/onboarding/review" className="quiet-link">Review facts →</Link></div>}
    {Object.entries(labels).map(([type, label]) => {
      const group = facts.data?.facts.filter((fact) => fact.fact_type === type) || []
      return group.length ? <section key={type}><h2 className="group-heading">{label}</h2><div className="facts-grid">
        {group.map((fact) => <FactDisplay key={fact.fact_id} fact={fact} period={periods.get(fact.fact_id)}/>)}</div></section> : null
    })}
  </div>
}
