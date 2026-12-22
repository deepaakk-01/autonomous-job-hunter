import { Navigate, Outlet, useLocation } from 'react-router-dom'
import { useAuth } from './AuthProvider.jsx'

export function safeDestination(value) {
  return ['/dashboard', '/profile', '/onboarding', '/onboarding/review', '/settings/ai', '/roles', '/jobs'].includes(value) ? value : '/onboarding'
}

export function ProtectedRoute() {
  const { identity, busy } = useAuth()
  const location = useLocation()
  if (busy) return <p role="status">Signing in…</p>
  if (!identity) return <Navigate to="/login" replace state={{ from: safeDestination(location.pathname) }} />
  return <Outlet />
}
