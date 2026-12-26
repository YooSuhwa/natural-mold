'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { healthApi } from '@/lib/api/health'
import { healthQueryKeys } from '@/lib/query-keys/health'
import { tenantAdminKeys } from '@/lib/query-keys/tenant-admin'
import type { HealthSummaryEntry, HealthTargetKind, RunHealthCheckInput } from '@/lib/types/health'
import { requiredQueryValue } from './required-query-value'

const DEFAULT_HISTORY_LIMIT = 30

export function useModelHealth() {
  return useQuery({
    queryKey: healthQueryKeys.models,
    queryFn: healthApi.listModels,
    staleTime: 60_000,
  })
}

export function useResetModelHealth(tenantId?: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ modelId, version }: { modelId: string; version: string }) =>
      healthApi.resetModel(modelId, version),
    onSettled: (_data, _error, { modelId }) => {
      void qc.invalidateQueries({ queryKey: healthQueryKeys.models })
      if (tenantId)
        void qc.invalidateQueries({ queryKey: tenantAdminKeys.modelRoutes(tenantId, modelId) })
    },
  })
}

export function useMcpHealth() {
  return useQuery({
    queryKey: healthQueryKeys.mcpServers,
    queryFn: healthApi.listMcpServers,
    staleTime: 60_000,
  })
}

export function useHealthHistory(
  targetKind: HealthTargetKind,
  targetId: string | null | undefined,
  limit: number = DEFAULT_HISTORY_LIMIT,
) {
  return useQuery({
    queryKey: healthQueryKeys.history(targetKind, targetId, limit),
    queryFn: () =>
      healthApi.history(targetKind, requiredQueryValue(targetId, 'health target id'), limit),
    enabled: !!targetId,
    staleTime: 30_000,
  })
}

export function useRunHealthCheck() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (input: RunHealthCheckInput) => healthApi.runCheck(input),
    onSuccess: (data, input) => {
      const listKey =
        input.targetKind === 'model' ? healthQueryKeys.models : healthQueryKeys.mcpServers
      qc.setQueryData<HealthSummaryEntry[] | undefined>(listKey, (prev) => {
        if (!prev) return prev
        const idx = prev.findIndex((row) => row.target_id === data.target_id)
        const fresh = { ...data, name: idx >= 0 ? prev[idx].name : data.name }
        if (idx === -1) return [...prev, fresh]
        const next = prev.slice()
        next[idx] = fresh
        return next
      })
      qc.invalidateQueries({ queryKey: listKey })
      qc.invalidateQueries({
        queryKey: healthQueryKeys.history(input.targetKind, input.targetId),
      })
    },
  })
}
