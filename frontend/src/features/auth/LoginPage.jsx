import { ArrowLeft, LockKeyhole } from 'lucide-react'
import { useState } from 'react'
import { Link, Navigate, useLocation, useNavigate } from 'react-router-dom'
import { ApiError } from '../../services/api.js'
import { useAuth } from './AuthProvider.jsx'
import { safeDestination } from './ProtectedRoute.jsx'

export function LoginPage() {
  const { login, identity, busy, notice } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [show, setShow] = useState(false)
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const destination = safeDestination(location.state?.from)
  if (identity) return <Navigate to={destination} replace />

  async function submit(event) {
    event.preventDefault()
    if (submitting) return
    setSubmitting(true)
    setError('')
    try {
      await login({ email: email.trim(), password })
      navigate(destination, { replace: true })
    } catch (failure) {
      if (failure.name !== 'AbortError') setError(failure instanceof ApiError && failure.status === 401 ? 'Invalid email or password.' : failure instanceof ApiError && failure.status === 422 ? 'Enter a valid email address and password.' : 'Sign in is unavailable. Please try again.')
    } finally {
      setSubmitting(false)
    }
  }

  return <section className="auth-wrap"><Link className="back-link" to="/"><ArrowLeft size={15}/> Back home</Link><div className="auth-card"><span className="eyebrow"><LockKeyhole size={14}/> CANDIDATE ACCESS</span><h1>Welcome back.</h1><p className="muted">Sign in to your candidate workspace.</p>{location.state?.registered && <p role="status">Account created. Please sign in.</p>}{notice && <p role="status">{notice}</p>}<form onSubmit={submit}><label>Email address<input type="email" autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} required /></label><label>Password<input type={show ? 'text' : 'password'} autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} required /></label><button type="button" className="quiet-link" onClick={() => setShow(!show)}>{show ? 'Hide password' : 'Show password'}</button>{error && <p role="alert">{error}</p>}<button className="button button-wide" disabled={submitting || busy}>{submitting ? 'Signing in…' : 'Sign in'}</button></form><p className="auth-foot">New here? <Link to="/register">Create an account</Link></p></div></section>
}
