import { useQuery } from '@tanstack/react-query'
import { rolesApi } from '../../services/api.js'
import { useAuth } from '../auth/AuthProvider.jsx'
import { roleQueryKey } from './roleData.js'

export { roleQueryKey }

export function useRoles() {
  const { request, identity } = useAuth()
  return useQuery({
    queryKey: roleQueryKey(identity.user_id),
    queryFn: ({ signal }) => rolesApi.list(request, signal),
    retry: false,
  })
}
