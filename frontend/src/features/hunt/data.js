import { useQuery } from '@tanstack/react-query'
import { useAuth } from '../auth/AuthProvider.jsx'

export function useHuntProfile() {
  const { request } = useAuth()
  return useQuery({
    queryKey: ['hunt', 'profile'],
    queryFn: ({ signal }) => request('/job-hunt/profile', { signal }),
  })
}

export function useApplications(page = 0, collection = 'current') {
  const { request } = useAuth()
  return useQuery({
    queryKey: ['applications', page, collection],
    queryFn: ({ signal }) => request(`/applications?offset=${page * 25}&collection=${collection}`, { signal }),
  })
}

export function useLatestHunt() {
  return useQuery({ queryKey: ['hunt-summary'], enabled: false })
}

export function applicationStatus(application) {
  if (application.status === 'historical') return application.is_latest ? 'Older template · regenerate to review' : 'Previous version'
  if (application.status === 'submitted') return 'Submitted'
  if (application.status === 'awaiting_action') return 'Awaiting your action'
  return application.current_resume ? 'Ready for approval' : 'Needs a fresh draft'
}

export function exactSelection(application) {
  return {
    application_id: application.application_id,
    snapshot_id: application.snapshot_id,
    snapshot_hash: application.snapshot_hash,
  }
}
