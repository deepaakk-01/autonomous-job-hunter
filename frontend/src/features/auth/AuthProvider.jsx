import PropTypes from 'prop-types'
import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { apiRequest, onboardingApi, ApiError } from '../../services/api.js'

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  const [identity, setIdentity] = useState(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const session = useRef({ token: null, expiresAt: 0, generation: 0, controllers: new Set(), timer: null })
  const client = useQueryClient()

  const clear = useCallback((message = '') => {
    const current = session.current
    current.generation += 1
    current.controllers.forEach((controller) => controller.abort())
    current.controllers.clear()
    clearTimeout(current.timer)
    current.token = null
    current.expiresAt = 0
    setIdentity(null)
    setBusy(false)
    setNotice(message)
    client.cancelQueries()
    client.clear()
  }, [client])

  useEffect(() => () => {
    const current = session.current
    clearTimeout(current.timer)
    current.controllers.forEach((controller) => controller.abort())
    current.generation += 1
  }, [])

  const request = useCallback(async (path, options = {}) => {
    const current = session.current
    if (!current.token) throw new ApiError(401)
    if (Date.now() >= current.expiresAt) {
      clear('Your session has expired. Please sign in again.')
      throw new ApiError(401)
    }
    const generation = current.generation
    const controller = new AbortController()
    current.controllers.add(controller)
    const abort = () => controller.abort()
    options.signal?.addEventListener('abort', abort, { once: true })
    if (options.signal?.aborted) controller.abort()
    try {
      const result = await apiRequest(path, { ...options, signal: controller.signal, token: current.token })
      if (generation !== current.generation) throw new DOMException('Session changed', 'AbortError')
      return result
    } catch (error) {
      if (generation === current.generation && error instanceof ApiError && error.status === 401) clear('Your session has expired. Please sign in again.')
      throw error
    } finally {
      current.controllers.delete(controller)
      options.signal?.removeEventListener('abort', abort)
    }
  }, [clear])

  const login = useCallback(async (credentials) => {
    clear()
    const current = session.current
    const generation = current.generation
    const controller = new AbortController()
    current.controllers.add(controller)
    setBusy(true)
    try {
      const token = await apiRequest('/auth/login', { method: 'POST', body: JSON.stringify(credentials), signal: controller.signal })
      if (generation !== current.generation) throw new DOMException('Session changed', 'AbortError')
      if (!token.access_token || token.token_type?.toLowerCase() !== 'bearer' || !Number.isFinite(token.expires_in) || token.expires_in <= 0) throw new Error('Invalid authentication response')
      current.token = token.access_token
      const expiresAt = Date.now() + token.expires_in * 1000
      current.expiresAt = expiresAt
      current.timer = setTimeout(() => clear('Your session has expired. Please sign in again.'), token.expires_in * 1000)
      const user = await request('/auth/me')
      if (generation !== current.generation || Date.now() >= expiresAt) throw new DOMException('Session changed', 'AbortError')
      setIdentity(user)
    } catch (error) {
      if (generation === current.generation) clear()
      throw error
    } finally {
      current.controllers.delete(controller)
      if (generation === current.generation) setBusy(false)
    }
  }, [clear, request])

  const register = useCallback((credentials, signal) => onboardingApi.register(credentials, signal), [])
  return <AuthContext.Provider value={{ identity, busy, notice, login, register, request, logout: clear }}>{children}</AuthContext.Provider>
}

AuthProvider.propTypes = { children: PropTypes.node.isRequired }
export const useAuth = () => useContext(AuthContext)
