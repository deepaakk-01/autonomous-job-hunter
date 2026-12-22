import { Outlet } from 'react-router-dom'
import { PublicNav } from './PublicNav.jsx'
export function PublicLayout() { return <><PublicNav /><main><Outlet /></main><footer className="footer"><span>© 2026 Autonomous Job Hunter AI</span><span>Candidate control, at every step.</span></footer></> }
