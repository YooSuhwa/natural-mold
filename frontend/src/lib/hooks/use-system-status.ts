'use client'

import { useQuery } from '@tanstack/react-query'

import { systemStatusApi } from '@/lib/api/system-status'
import { systemStatusQueryKeys } from '@/lib/query-keys/system-status'

export function useSystemStatus() {
  return useQuery({
    queryKey: systemStatusQueryKeys.all,
    queryFn: systemStatusApi.get,
    refetchInterval: 30_000,
    staleTime: 10_000,
  })
}
