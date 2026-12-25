'use client'

import { useEffect, useRef } from 'react'
import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import type { Appearance, AppearanceRecord } from '@moldy/moldy-character/appearance'
import { agentsApi, type AgentImageUploadRequest } from '@/lib/api/agents'
import { SaveRefusedError } from '@/lib/agents/save-refused-error'
import { ApiError } from '@/lib/api/client'
import { agentQueryKeys } from '@/lib/query-keys/agents'
import { conversationQueryKeys } from '@/lib/query-keys/conversations'
import { readinessQueryKeys } from '@/lib/query-keys/readiness'
import { toolApprovalQueryKeys } from '@/lib/query-keys/tool-approval'
import type { Agent, AgentCreateRequest, AgentImageUpload, AgentUpdateRequest } from '@/lib/types'
import { updateAgentConfirmingDelegation } from '@/lib/sharing/delegation-confirm-request'

function invalidateSkillLinkCounts(qc: QueryClient) {
  void qc.invalidateQueries({
    predicate: (query) => query.queryKey[0] === 'skills' && query.queryKey.length === 2,
  })
}

export function useAgents(options?: { readonly enabled?: boolean }) {
  return useQuery({
    queryKey: agentQueryKeys.all,
    queryFn: agentsApi.list,
    enabled: options?.enabled ?? true,
  })
}

export function useAgentSummaries() {
  return useQuery({ queryKey: agentQueryKeys.summary, queryFn: agentsApi.summary })
}

export function useAgent(id: string) {
  const qc = useQueryClient()
  return useQuery({
    queryKey: agentQueryKeys.detail(id),
    queryFn: async () => {
      const answer = await agentsApi.get(id)
      return unlessReadLater(answer)(qc.getQueryData(agentQueryKeys.detail(id)))
    },
    enabled: !!id,
  })
}

export function useToolManifestPreview(agentId: string, enabled: boolean) {
  return useQuery({
    queryKey: agentQueryKeys.toolManifestPreview(agentId),
    queryFn: () => agentsApi.toolManifestPreview(agentId),
    enabled: enabled && !!agentId,
    retry: false,
  })
}

export function useCreateAgent() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: AgentCreateRequest) => agentsApi.create(data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: agentQueryKeys.all })
      invalidateSkillLinkCounts(qc)
    },
  })
}

export function usePromptEstimate(agentId: string, draft: AgentUpdateRequest) {
  const pending = useRef<AbortController | null>(null)
  const fingerprint = JSON.stringify(draft)
  const mutation = useMutation({
    gcTime: 0,
    retry: false,
    mutationFn: (input: AgentUpdateRequest) => {
      pending.current?.abort()
      const controller = new AbortController()
      pending.current = controller
      return agentsApi.preview(
        agentId,
        input,
        Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC',
        controller.signal,
      )
    },
  })
  const { reset } = mutation
  useEffect(() => {
    reset()
    return () => pending.current?.abort()
  }, [agentId, fingerprint, reset])
  return mutation
}

async function versionAfterUploads(qc: QueryClient, id: string, opened: string) {
  let version = opened
  const uploads = qc.getMutationCache().findAll({ mutationKey: agentQueryKeys.imageUpload(id) })
  for (const answer of await Promise.allSettled(uploads.map((upload) => upload.continue()))) {
    const image = answer.status === 'fulfilled' ? (answer.value as AgentImageUpload | null) : null
    if (image?.previous_updated_at === version) version = image.updated_at
  }
  return version
}

function unlessReadLater(answer: Agent) {
  return (current: Agent | undefined) =>
    current && current.updated_at > answer.updated_at ? current : answer
}

export function useUpdateAgent(
  id: string,
  opened?: Agent,
  rebase?: (latest: Agent) => AgentUpdateRequest | Error | null,
) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (data: AgentUpdateRequest) => {
      if (!opened) return updateAgentConfirmingDelegation(id, data)
      let request = data
      let version = await versionAfterUploads(qc, id, opened.updated_at)
      for (;;) {
        try {
          return await updateAgentConfirmingDelegation(id, request, version)
        } catch (error) {
          if (!(error instanceof ApiError) || error.code !== 'stale_version') throw error
          const latest = await agentsApi.get(id).catch((cause: unknown) => {
            throw new SaveRefusedError('the latest settings could not be read', { cause })
          })
          const rebased = rebase?.(latest)
          if (!rebased || rebased instanceof Error || latest.updated_at === version) {
            qc.setQueryData(agentQueryKeys.detail(id), unlessReadLater(latest))
            throw rebased instanceof Error ? rebased : error
          }
          if (Object.keys(rebased).length === 0) return latest
          request = rebased
          version = latest.updated_at
        }
      }
    },
    onSuccess: (saved) => {
      qc.setQueryData(agentQueryKeys.detail(id), unlessReadLater(saved))
      qc.invalidateQueries({ queryKey: agentQueryKeys.all })
      qc.invalidateQueries({ queryKey: agentQueryKeys.detail(id) })
      qc.invalidateQueries({ queryKey: readinessQueryKeys.all })
      qc.invalidateQueries({ queryKey: toolApprovalQueryKeys.all })
      invalidateSkillLinkCounts(qc)
    },
  })
}

export function useDeleteAgent() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => agentsApi.delete(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: agentQueryKeys.all })
      invalidateSkillLinkCounts(qc)
    },
  })
}

export function useToggleFavorite() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => agentsApi.toggleFavorite(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: agentQueryKeys.all }),
  })
}

export function useAgentAppearance(id: string, options?: { readonly enabled?: boolean }) {
  return useQuery({
    queryKey: agentQueryKeys.appearance(id),
    queryFn: ({ signal }) => agentsApi.appearance(id, signal),
    enabled: !!id && (options?.enabled ?? true),
  })
}

export function useSaveAgentAppearance(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (input: { expectedVersion: number; appearance: Appearance | null }) =>
      agentsApi.saveAppearance(id, input.expectedVersion, input.appearance),
    onSuccess: (record) => {
      qc.setQueryData<AppearanceRecord>(agentQueryKeys.appearance(id), (current) => ({
        ...record,
        image_etag: record.image_etag ?? current?.image_etag,
      }))
    },
  })
}

function applyImageFields(
  qc: QueryClient,
  id: string,
  image: Pick<
    Agent,
    'image_url' | 'image_source' | 'image_appearance_version' | 'image_capture_version'
  >,
  updatedAt?: { previous: string; next: string },
) {
  qc.setQueryData<Agent>(agentQueryKeys.detail(id), (current) =>
    current
      ? {
          ...current,
          image_url: image.image_url,
          image_source: image.image_source,
          image_appearance_version: image.image_appearance_version,
          image_capture_version: image.image_capture_version,
          updated_at:
            updatedAt && current.updated_at === updatedAt.previous
              ? updatedAt.next
              : current.updated_at,
        }
      : current,
  )
  void qc.invalidateQueries({ queryKey: agentQueryKeys.all, exact: true })
  void qc.invalidateQueries({ queryKey: agentQueryKeys.summary })
  void qc.invalidateQueries({ queryKey: conversationQueryKeys.pageRoot })
}

function uploadReflected(agent: Agent, upload: AgentImageUploadRequest) {
  return (
    agent.image_source === '3d' &&
    agent.image_appearance_version === upload.appearanceVersion &&
    (agent.image_capture_version ?? 0) >= upload.captureVersion
  )
}

export function useSaveAgentAvatar(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationKey: agentQueryKeys.imageUpload(id),
    mutationFn: async (upload: AgentImageUploadRequest): Promise<AgentImageUpload | null> => {
      try {
        return await agentsApi.uploadImage(id, upload)
      } catch (error) {
        if (
          error instanceof ApiError &&
          (error.status !== 409 || error.code === 'GENERATED_IMAGE_KEPT')
        )
          throw error
        const latest = await agentsApi.get(id).catch(() => null)
        if (!latest) throw error
        applyImageFields(qc, id, latest)
        void qc.invalidateQueries({ queryKey: agentQueryKeys.appearance(id), exact: true })
        if (uploadReflected(latest, upload)) return null
        throw error
      }
    },
    onSuccess: (result) => {
      if (!result) return
      applyImageFields(qc, id, result, {
        previous: result.previous_updated_at,
        next: result.updated_at,
      })
      qc.setQueryData<AppearanceRecord>(agentQueryKeys.appearance(id), (current) =>
        current && current.image_etag === result.previous_image_etag
          ? { ...current, image_etag: result.image_etag }
          : current,
      )
    },
  })
}
