import { BriefcaseBusiness, CircleUserRound, FileCheck2, Files, LayoutDashboard, Menu, Orbit, Settings, Sparkles } from 'lucide-react'
import { useState } from 'react'
import { Link, NavLink, Outlet } from 'react-router-dom'
import { useAuth } from '../features/auth/AuthProvider.jsx'
import { ThemeToggle } from '../components/ui/ThemeToggle.jsx'

const primary = [
  ['/dashboard', 'Dashboard', LayoutDashboard], ['/onboarding', 'My Resume', FileCheck2],
  ['/job-hunt', 'Job Hunt', BriefcaseBusiness], ['/applications', 'Applications', Files],
]
const advanced = [
  ['/profile', 'Verified profile', CircleUserRound], ['/onboarding/review', 'Fact review', FileCheck2],
  ['/roles', 'Career Roles', Sparkles], ['/jobs', 'Discovery and matching', BriefcaseBusiness],
  ['/settings/ai', 'AI settings', Settings],
]

export function AppLayout() {
  const [open, setOpen] = useState(false)
  const { identity, logout } = useAuth()
  const links = (items) => items.map(([to, label, Icon]) => (
    <NavLink key={to} to={to} end className={({ isActive }) => `side-link ${isActive ? 'side-active' : ''}`} onClick={() => setOpen(false)}>
      <Icon size={17}/>{label}
    </NavLink>
  ))
  return <div className="app-shell">
    <aside className={`sidebar ${open ? 'sidebar-open' : ''}`}>
      <Link to="/" className="brand"><span className="brand-mark"><Orbit size={18}/></span>autonomous<span className="brand-light">.ai</span></Link>
      <nav aria-label="Candidate workspace">
        {links(primary)}
        <details className="advanced-nav"><summary>Advanced</summary>{links(advanced)}</details>
      </nav>
      <div className="sidebar-bottom"><span>{identity.email}</span><button type="button" onClick={() => logout()} className="quiet-link">Sign out</button></div>
    </aside>
    <section className="app-main">
      <header className="app-topbar"><button type="button" className="icon-button mobile-menu" onClick={() => setOpen(!open)} aria-label="Toggle navigation"><Menu size={18}/></button><span className="crumb"><BriefcaseBusiness size={15}/> Candidate workspace</span><ThemeToggle /></header>
      <main className="app-content"><Outlet /></main>
    </section>
    {open && <button type="button" className="scrim" aria-label="Close navigation" onClick={() => setOpen(false)}/>}
  </div>
}
