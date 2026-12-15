import { hashKey, useQueryClient, type Query } from '@tanstack/react-query'
import { useMemo, useSyncExternalStore } from 'react'
import { artifactKeys } from '@/lib/api/artifacts'
import { ApiError } from '@/lib/api/errors'
import { conversationQueryKeys } from '@/lib/query-keys/conversations'

export function retryFileList(failures: number, error: Error) {
  return (
    failures < 1 && (!(error instanceof ApiError) || error.status === 429 || error.status >= 500)
  )
}

// A refetch with no prior data clears Query.state.error while the request is still pending.
const blocked = new WeakMap<Query, ApiError>()

function deniedBy(query: Query | undefined) {
  if (!query || query.state.status === 'success') return null
  const error = query.state.error
  if (error instanceof ApiError && [401, 403, 404, 410].includes(error.status)) return error
  return blocked.get(query) ?? null
}

function rememberAccess(query: Query | undefined) {
  if (!query) return
  const denied = deniedBy(query)
  if (denied) blocked.set(query, denied)
  else if (query.state.status === 'success') blocked.delete(query)
}

// Both lists check ownership of the same conversation. Either can report a revocation first.
export function useConversationFileDenial(id: string | null | undefined) {
  const client = useQueryClient()
  const access = useMemo(() => {
    const cache = client.getQueryCache()
    const keys = [conversationQueryKeys.files(id), artifactKeys.conversation(id)]
    const hashes = new Set(keys.map((key) => hashKey(key)))
    return {
      subscribe(notify: () => void) {
        if (!id) return () => {}
        for (const hash of hashes) rememberAccess(cache.get(hash))
        return cache.subscribe((event) => {
          if (!hashes.has(event.query.queryHash)) return
          if (event.type === 'updated') rememberAccess(event.query)
          if (event.type === 'updated' || event.type === 'removed') notify()
        })
      },
      read() {
        if (!id) return null
        for (const hash of hashes) {
          const error = deniedBy(cache.get(hash))
          if (error) return error
        }
        return null
      },
    }
  }, [client, id])
  return useSyncExternalStore(access.subscribe, access.read, access.read)
}
