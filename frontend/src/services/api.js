const API_BASE = '/api/v1'
export class ApiError extends Error {
  constructor(status, code, blockers) {
    super(`Request failed (${status})`)
    this.status = status
    this.code = code
    this.blockers = Array.isArray(blockers) ? blockers.filter((value) => typeof value === 'string') : []
  }
}
export async function apiRequest(path, { token, responseType, ...options } = {}) {
  if (!path.startsWith('/') || path.startsWith('//') || path.includes('\\')) throw new Error('Invalid API path')
  const headers = new Headers(options.headers)
  if (options.body && !(options.body instanceof FormData)) headers.set('Content-Type', 'application/json')
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const response = await fetch(`${API_BASE}${path}`, { ...options, headers })
  if (response.ok && responseType === 'blob') return response.blob()
  const body = response.status === 204 ? null : await response.json().catch(() => null)
  if (!response.ok) throw new ApiError(response.status, body?.detail?.code, body?.detail?.blockers)

  return body
}
export const onboardingApi = {
  register: (payload, signal) => apiRequest('/auth/register', { method: 'POST', body: JSON.stringify(payload), signal }),
  login: (payload) => apiRequest('/auth/login', { method: 'POST', body: JSON.stringify(payload) }),
  me: (token) => apiRequest('/auth/me', { token }),
  uploadResume: (token, file) => { const form = new FormData(); form.append('file', file); return apiRequest('/documents/resume', { method: 'POST', token, body: form }) },
  process: (token) => apiRequest('/onboarding/process', { method: 'POST', token, body: JSON.stringify({ external_processing_authorized: true }) }),
  processing: (token) => apiRequest('/onboarding/processing', { token }),
  facts: (token) => apiRequest('/onboarding/facts', { token }),
  review: (token, id, payload) => apiRequest(`/onboarding/facts/${encodeURIComponent(id)}/review`, { method: 'POST', token, body: JSON.stringify(payload) }),
  progress: (token) => apiRequest('/onboarding/progress', { token }),
  confirmedFacts: (token) => apiRequest('/onboarding/confirmed-facts', { token }),
}

export const rolesApi = {
  list: (request, signal) => request('/roles', { signal }),
  infer: (request, signal) => request('/roles/infer', {
    method: 'POST',
    body: JSON.stringify({ external_processing_authorized: true }),
    signal,
  }),
  aiSettings: (request, signal) => request('/ai/settings', { signal }),
}
