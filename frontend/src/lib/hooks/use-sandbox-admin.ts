'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError } from '@/lib/api/client'
import { sandboxAdminApi } from '@/lib/api/sandbox-admin'

const key = ['sandbox-admin'] as const

export function useSandboxAdmin() {
  const client = useQueryClient()
  const query = useQuery({
    queryKey: key,
    queryFn: sandboxAdminApi.get,
    refetchInterval: (query) => (query.state.data === null ? false : 5_000),
    retry: false,
  })
  const update = useMutation({
    mutationFn: sandboxAdminApi.update,
    onMutate: () => client.cancelQueries({ queryKey: key }),
    onSuccess: (data) => {
      client.setQueryData(key, data)
      void client.invalidateQueries({ predicate: (q) => q.queryKey.includes('features') })
    },
    onSettled: () => client.invalidateQueries({ queryKey: key }),
  })
  return {
    query,
    update,
    conflict: update.error instanceof ApiError && update.error.status === 409,
  }
}
