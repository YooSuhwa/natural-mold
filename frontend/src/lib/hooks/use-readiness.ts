'use client'

import { useCallback } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { agentsApi } from '@/lib/api/agents'
import { credentialBindingsApi } from '@/lib/api/credential-bindings'
import { mcpApi } from '@/lib/api/mcp'
import { readinessApi } from '@/lib/api/readiness'
import { readinessSummaryBatcher } from '@/lib/api/readiness-summary-batcher'
import { toolsApi } from '@/lib/api/tools'
import { agentQueryKeys } from '@/lib/query-keys/agents'
import { readinessQueryKeys } from '@/lib/query-keys/readiness'
import { mcpServerQueryKeys } from '@/lib/query-keys/mcp-servers'
import { toolApprovalQueryKeys } from '@/lib/query-keys/tool-approval'
import { toolQueryKeys } from '@/lib/query-keys/tools'
import { updateAgentConfirmingDelegation } from '@/lib/sharing/delegation-confirm-request'
import type {
  BindableResourceType,
  CredentialMode,
  ReadinessToolCandidate,
} from '@/lib/types/readiness'
import { isStaleConnection, refreshConnections } from './use-connections'
import { requiredQueryValue } from './required-query-value'

const SUMMARY_STALE_MS = 60_000

export function useAgentReadiness(agentId: string | null | undefined, enabled = true) {
  return useQuery({
    queryKey: readinessQueryKeys.detail(agentId ?? ''),
    queryFn: () => readinessApi.get(requiredQueryValue(agentId, 'agent id')),
    enabled: !!agentId && enabled,
    retry: false,
  })
}

export function useReadinessSummary(agentId: string) {
  return useQuery({
    queryKey: readinessQueryKeys.summary(agentId),
    queryFn: () => readinessSummaryBatcher.load(agentId),
    staleTime: SUMMARY_STALE_MS,
    retry: false,
  })
}

export function useNotifyOwner(agentId: string) {
  return useMutation({ mutationFn: () => readinessApi.notifyOwner(agentId) })
}

export function useLinkSkillTool(agentId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ kind, id }: ReadinessToolCandidate) => {
      const { tools, mcp_tools, skills, sub_agents, updated_at } = await agentsApi.get(agentId)
      const linked = (kind === 'tool' ? tools : mcp_tools).map((tool) => tool.id)
      const ids = [...new Set([...linked, id])]
      const shown = [...tools, ...mcp_tools, ...skills, ...sub_agents].map((link) => link.id)
      return updateAgentConfirmingDelegation(
        agentId,
        { [kind === 'tool' ? 'tool_ids' : 'mcp_tool_ids']: ids, shown_link_ids: shown },
        updated_at,
      )
    },
    onSettled: async () => {
      void qc.invalidateQueries({ queryKey: agentQueryKeys.all })
      void qc.invalidateQueries({ queryKey: toolApprovalQueryKeys.all })
      await qc.invalidateQueries({ queryKey: readinessQueryKeys.all })
    },
  })
}

export type BindCredentialInput = {
  resourceType: BindableResourceType
  resourceId: string
} & ({ credentialId: string } | { profileId: string; isDefault: boolean; version: string })

export function useBindCredential() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (input: BindCredentialInput) =>
      'profileId' in input
        ? credentialBindingsApi.bindProfile(
            input.resourceType,
            input.resourceId,
            input.profileId,
            input.isDefault,
            input.version,
          )
        : credentialBindingsApi.bind(input.resourceType, input.resourceId, input.credentialId),
    onSuccess: () => refreshConnections(qc),
    onError: (error) => (isStaleConnection(error) ? refreshConnections(qc) : undefined),
  })
}

export interface SetCredentialModeInput {
  resourceType: BindableResourceType
  resourceId: string
  mode: CredentialMode
  definitionKey?: string | null
}

export function useSetCredentialMode() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ resourceType, resourceId, mode, definitionKey }: SetCredentialModeInput) =>
      credentialBindingsApi.setMode(resourceType, resourceId, mode, definitionKey),
    onSuccess: async (_result, { resourceType }) => {
      await qc.invalidateQueries({
        queryKey: resourceType === 'tool' ? toolQueryKeys.all : mcpServerQueryKeys.all,
      })
      await qc.invalidateQueries({ queryKey: readinessQueryKeys.all })
    },
  })
}

export type SharedCredentialLookup =
  | { readonly known: true; readonly credentialId: string | null }
  | { readonly known: false }

export function useSharedCredentialOf() {
  const qc = useQueryClient()
  const fromReadiness = useCallback(
    async (
      resourceType: BindableResourceType,
      resourceId: string,
      agentId: string,
    ): Promise<SharedCredentialLookup> => {
      const readiness = await qc.fetchQuery({
        queryKey: readinessQueryKeys.detail(agentId),
        queryFn: () => readinessApi.get(agentId),
        staleTime: 0,
      })
      const credential = readiness.items.find(
        (item) => item.kind === resourceType && item.id === resourceId,
      )?.credential
      if (credential?.mode === 'per_user') return { known: true, credentialId: null }
      return credential?.credential_id
        ? { known: true, credentialId: credential.credential_id }
        : { known: false }
    },
    [qc],
  )
  return useCallback(
    async (
      resourceType: BindableResourceType,
      resourceId: string,
      agentId?: string | null,
    ): Promise<SharedCredentialLookup> => {
      try {
        const row =
          resourceType === 'tool'
            ? await qc.fetchQuery({
                queryKey: toolQueryKeys.detail(resourceId),
                queryFn: () => toolsApi.get(resourceId),
                staleTime: 0,
              })
            : await qc.fetchQuery({
                queryKey: mcpServerQueryKeys.detail(resourceId),
                queryFn: () => mcpApi.get(resourceId),
                staleTime: 0,
              })
        return {
          known: true,
          credentialId: row.credential_mode === 'per_user' ? null : row.credential_id,
        }
      } catch {
        if (!agentId) return { known: false }
        return fromReadiness(resourceType, resourceId, agentId).catch(
          (): SharedCredentialLookup => ({ known: false }),
        )
      }
    },
    [qc, fromReadiness],
  )
}
