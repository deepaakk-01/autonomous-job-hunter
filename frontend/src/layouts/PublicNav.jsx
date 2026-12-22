import { ArrowUpRight, Orbit } from 'lucide-react'
import { Link, NavLink } from 'react-router-dom'
import { ThemeToggle } from '../components/ui/ThemeToggle.jsx'
export function PublicNav() { return <header className="topbar"><Link to="/" className="brand"><span className="brand-mark"><Orbit size={18} /></span><span>autonomous<span className="brand-light">.ai</span></span></Link><nav className="nav-links"><a href="/#workflow">How it works</a><a href="/#principles">Principles</a></nav><div className="nav-actions"><ThemeToggle /><NavLink className="nav-login" to="/login">Sign in</NavLink><NavLink className="button button-small" to="/register">Get started <ArrowUpRight size={15} /></NavLink></div></header> }
