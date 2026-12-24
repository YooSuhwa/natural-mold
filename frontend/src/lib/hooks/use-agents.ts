'use client'

import { useEffect, useRef } from 'react'
import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import type { Appearance, AppearanceRecord } from '@moldy/moldy-character/appearance'
import { agentsApi, type AgentImageUploadRequest } from '@/lib/api/agents'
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
  return useQuery({
    queryKey: agentQueryKeys.detail(id),
    queryFn: () => agentsApi.get(id),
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

interface SavedAvatar {
  readonly image?: AgentImageUpload
  readonly version?: { readonly previous: string; readonly next: string }
}

async function versionAfterUploads(qc: QueryClient, id: string, opened: string) {
  let version = opened
  const uploads = qc.getMutationCache().findAll({ mutationKey: agentQueryKeys.imageUpload(id) })
  for (const answer of await Promise.allSettled(uploads.map((upload) => upload.continue()))) {
    const moved = answer.status === 'fulfilled' ? (answer.value as SavedAvatar).version : undefined
    if (moved?.previous === version) version = moved.next
  }
  return version
}

export function useUpdateAgent(id: string, version?: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (data: AgentUpdateRequest) =>
      updateAgentConfirmingDelegation(
        id,
        data,
        version && (await versionAfterUploads(qc, id, version)),
      ),
    onSuccess: () => {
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
  updatedAt?: SavedAvatar['version'],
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

export function useSaveAgentAvatar(
  id: string,
  sameSettings: (opened: Agent, latest: Agent) => boolean,
) {
  const qc = useQueryClient()
  return useMutation({
    mutationKey: agentQueryKeys.imageUpload(id),
    mutationFn: async (upload: AgentImageUploadRequest): Promise<SavedAvatar> => {
      const opened = qc.getQueryData<Agent>(agentQueryKeys.detail(id))
      try {
        const image = await agentsApi.uploadImage(id, upload)
        return { image, version: { previous: image.previous_updated_at, next: image.updated_at } }
      } catch (error) {
        if (
          error instanceof ApiError &&
          (error.status !== 409 || error.code === 'GENERATED_IMAGE_KEPT')
        )
          throw error
        const latest = await agentsApi.get(id).catch(() => null)
        if (!latest) throw error
        const version =
          opened && sameSettings(opened, latest)
            ? { previous: opened.updated_at, next: latest.updated_at }
            : undefined
        applyImageFields(qc, id, latest, version)
        void qc.invalidateQueries({ queryKey: agentQueryKeys.appearance(id), exact: true })
        if (uploadReflected(latest, upload)) return { version }
        throw error
      }
    },
    onSuccess: ({ image, version }) => {
      if (!image) return
      applyImageFields(qc, id, image, version)
      qc.setQueryData<AppearanceRecord>(agentQueryKeys.appearance(id), (current) =>
        current && current.image_etag === image.previous_image_etag
          ? { ...current, image_etag: image.image_etag }
          : current,
      )
    },
  })
}
