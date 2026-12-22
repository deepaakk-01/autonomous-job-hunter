import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useAuth } from '../auth/AuthProvider.jsx'
import { ApiError } from '../../services/api.js'

export const labels = { technical_skill: 'Technical skills and tools', education: 'Education', employment_experience: 'Employment and professional responsibilities', project: 'Projects', certification: 'Certifications', language: 'Languages', professional_link: 'Professional links' }
export const scalarTypes = ['technical_skill', 'language', 'professional_link']
export function message(error) {
  if (error instanceof ApiError) return ({ 403: 'This action is not authorized.', 404: 'This item is no longer available.', 409: 'The data has changed or this action is unavailable. Refresh and try again.', 413: 'The file exceeds the server upload limit.', 415: 'Upload a valid PDF or DOCX file.', 422: 'The server could not validate this request or file.', 503: 'The service is temporarily unavailable.' })[error.status] || 'The request could not be completed.'
  return 'The connection failed. Check your network and try again.'
}
export function useOnboarding(path) {
  const { request, identity } = useAuth()
  return useQuery({ queryKey: ['onboarding', identity.user_id, path], queryFn: ({ signal }) => request(`/onboarding/${path}`, { signal }), retry: false })
}
export function useRefreshOnboarding() {
  const client = useQueryClient()
  return () => {
    client.removeQueries({ queryKey: ['job-discovery'] })
    return Promise.all([
      client.invalidateQueries({ queryKey: ['onboarding'] }),
      client.invalidateQueries({ queryKey: ['roles'] }),
    ])
  }
}
