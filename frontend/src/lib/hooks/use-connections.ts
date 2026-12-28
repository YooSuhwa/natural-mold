'use client'

import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { ApiError } from '@/lib/api/client'
import { connectionsApi } from '@/lib/api/connections'
import { credentialBindingsApi } from '@/lib/api/credential-bindings'
import { useSession } from '@/lib/auth/session'
import { useActiveOrganization } from './use-organizations'
import { connectionKeys } from '@/lib/query-keys/connections'
import { credentialQueryKeys } from '@/lib/query-keys/credentials'
import { credentialBindingQueryKeys, readinessQueryKeys } from '@/lib/query-keys/readiness'
import type { ConnectionUpdate, ConnectionUse } from '@/lib/types/connections'

export function useConnectionCatalog(enabled = true) {
  const { data: user, isError: userFailed } = useSession()
  const { activeOrganization: org, isError: orgFailed } = useActiveOrganization()
  const scope = !userFailed && !orgFailed && user?.id && org?.id ? `${user.id}:${org.id}` : ''
  const catalog = useQuery({
    queryKey: connectionKeys.catalog(scope),
    queryFn: connectionsApi.catalog,
    enabled: enabled && !!scope,
    retry: false,
  })
  return { scope, catalog }
}

export function useConnections(scope: string, definitionKey?: string) {
  return useQuery({
    queryKey: connectionKeys.list(scope, definitionKey),
    queryFn: () => connectionsApi.list(definitionKey),
    enabled: !!scope,
    retry: false,
  })
}

export async function refreshConnections(client: QueryClient) {
  await Promise.all([
    client.invalidateQueries({ queryKey: connectionKeys.all }),
    client.invalidateQueries({ queryKey: credentialBindingQueryKeys.all }),
    client.invalidateQueries({ queryKey: credentialQueryKeys.all }),
    client.invalidateQueries({ queryKey: readinessQueryKeys.all }),
  ])
}

export function isStaleConnection(error: unknown) {
  return error instanceof ApiError && error.code === 'stale_version'
}

type Selection = { id: string; version: string }

export function useConnectionChanges() {
  const client = useQueryClient()
  const refresh = () => refreshConnections(client)
  const onError = (error: unknown) => (isStaleConnection(error) ? refresh() : undefined)
  const update = useMutation({
    mutationFn: ({ id, changes, version }: Selection & { changes: ConnectionUpdate }) =>
      connectionsApi.update(id, changes, version),
    onSuccess: refresh,
    onError,
  })
  const remove = useMutation({
    mutationFn: ({ id, version }: Selection) => connectionsApi.remove(id, version),
    onSuccess: refresh,
    onError,
  })
  const unbind = useMutation({
    mutationFn: ({ id, use, version }: Selection & { use: ConnectionUse }) =>
      credentialBindingsApi.unbind(use.resource_type, use.resource_id, id, version),
    onSuccess: refresh,
    onError,
  })
  return { update, remove, unbind }
}
