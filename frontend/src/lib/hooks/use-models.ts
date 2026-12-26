'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { modelsApi } from '@/lib/api/models'
import { agentQueryKeys } from '@/lib/query-keys/agents'
import { modelQueryKeys } from '@/lib/query-keys/models'
import type {
  ModelCreate,
  ModelKind,
  ModelListKind,
  ModelTestPreviewRequest,
  ModelUpdate,
} from '@/lib/types/model'

interface UseModelsOptions {
  includeHidden?: boolean
  kind?: ModelListKind
}

export function useModels(options?: UseModelsOptions) {
  const includeHidden = options?.includeHidden ?? false
  const kind = options?.kind ?? 'chat'
  return useQuery({
    queryKey: modelQueryKeys.list(includeHidden, kind),
    queryFn: () =>
      modelsApi.list({ include_hidden: includeHidden, ...(kind === 'chat' ? {} : { kind }) }),
    staleTime: 60_000,
  })
}

export function useModel(id: string) {
  return useQuery({
    queryKey: modelQueryKeys.detail(id),
    queryFn: () => modelsApi.get(id),
    enabled: !!id,
  })
}

export function useCreateModel() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: ModelCreate) => modelsApi.create(data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: modelQueryKeys.all })
    },
  })
}

export function useUpdateModel() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, data, version }: { id: string; data: ModelUpdate; version?: string }) =>
      modelsApi.update(id, data, version),
    onSettled: (_data, _error, { id }) => {
      qc.invalidateQueries({ queryKey: modelQueryKeys.all })
      qc.invalidateQueries({ queryKey: modelQueryKeys.detail(id) })
    },
  })
}

export function useDeleteModel() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => modelsApi.delete(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: modelQueryKeys.all })
      qc.invalidateQueries({ queryKey: agentQueryKeys.all })
    },
  })
}

export function useDiscoverModels() {
  return useMutation({
    mutationFn: ({ credentialId, kind }: { credentialId: string; kind: ModelKind }) =>
      modelsApi.discoverFromCredential(credentialId, kind),
  })
}

export function useTestModel() {
  return useMutation({
    mutationFn: (
      input:
        | { mode: 'registered'; modelId: string; credentialId: string }
        | { mode: 'preview'; payload: ModelTestPreviewRequest },
    ) => {
      if (input.mode === 'registered') {
        return modelsApi.testRegistered(input.modelId, input.credentialId)
      }
      return modelsApi.testPreview(input.payload)
    },
  })
}
