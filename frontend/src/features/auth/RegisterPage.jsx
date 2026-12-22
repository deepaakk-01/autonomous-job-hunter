import { ArrowLeft, UserRoundPlus } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { ApiError } from '../../services/api.js'
import { useAuth } from './AuthProvider.jsx'

export function RegisterPage() {
  const { register } = useAuth()
  const navigate = useNavigate()
  const controller = useRef(null)
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [show, setShow] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => () => controller.current?.abort(), [])

  async function submit(event) {
    event.preventDefault()
    if (controller.current) return
    const request = new AbortController()
    controller.current = request
    setBusy(true)
    setError('')
    try {
      await register({ email: email.trim(), password }, request.signal)
      if (!request.signal.aborted) navigate('/login', { replace: true, state: { registered: true } })
    } catch (failure) {
      if (failure.name !== 'AbortError') setError(failure instanceof ApiError && failure.status === 409 ? 'An account with this email already exists.' : failure instanceof ApiError && failure.status === 422 ? 'Enter a valid email address and password.' : 'Registration is unavailable. Please try again.')
    } finally {
      controller.current = null
      if (!request.signal.aborted) setBusy(false)
    }
  }

  return <section className="auth-wrap"><Link className="back-link" to="/"><ArrowLeft size={15}/> Back home</Link><div className="auth-card"><span className="eyebrow"><UserRoundPlus size={14}/> YOUR NEXT CHAPTER</span><h1>Start with your story.</h1><p className="muted">Create your candidate account.</p><form onSubmit={submit}><label>Email address<input type="email" autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} required /></label><label>Password<input type={show ? 'text' : 'password'} autoComplete="new-password" value={password} onChange={(event) => setPassword(event.target.value)} required /></label><button type="button" className="quiet-link" onClick={() => setShow(!show)}>{show ? 'Hide password' : 'Show password'}</button>{error && <p role="alert">{error}</p>}<button className="button button-wide" disabled={busy}>{busy ? 'Creating account…' : 'Create account'}</button></form><p className="auth-foot">Already registered? <Link to="/login">Sign in</Link></p></div></section>
}
