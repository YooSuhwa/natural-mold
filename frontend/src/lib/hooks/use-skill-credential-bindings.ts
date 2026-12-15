'use client'

import { useCallback } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { isNotFoundError } from '@/lib/api/client'
import { credentialsApi } from '@/lib/api/credentials'
import { skillCredentialApi } from '@/lib/api/marketplace'
import { marketplaceQueryKeys } from '@/lib/query-keys/marketplace'
import { skillQueryKeys } from '@/lib/query-keys/skills'
import type { Credential } from '@/lib/types/credential'
import type { CredentialRequirement, SkillCredentialBinding } from '@/lib/types/marketplace'

import { requireQueryId } from './query-id'
import { skillEvaluationKeys } from './use-skill-evaluations'

export const skillCredentialBindingKeys = {
  requirements: (skillId: string | null | undefined) =>
    ['skills', skillId, 'credential-requirements'] as const,
  bindings: (skillId: string | null | undefined) =>
    ['skills', skillId, 'credential-bindings'] as const,
  runKeys: (skillId: string | null | undefined, agentId: string | null | undefined) =>
    ['skills', skillId, 'run-keys', agentId] as const,
}

export function useSkillCredentialRequirements(skillId: string | null | undefined) {
  return useQuery({
    queryKey: skillCredentialBindingKeys.requirements(skillId),
    queryFn: () => skillCredentialApi.listRequirements(requireQueryId(skillId, 'skillId')),
    enabled: !!skillId,
  })
}

export function useSkillCredentialBindings(skillId: string | null | undefined) {
  return useQuery({
    queryKey: skillCredentialBindingKeys.bindings(skillId),
    queryFn: () => skillCredentialApi.listBindings(requireQueryId(skillId, 'skillId')),
    enabled: !!skillId,
  })
}

export function useSkillRunKeys(skillId: string, agentId: string | null | undefined) {
  return useQuery({
    queryKey: skillCredentialBindingKeys.runKeys(skillId, agentId),
    queryFn: () => skillCredentialApi.runKeys(requireQueryId(agentId, 'agentId'), skillId),
    enabled: !!agentId,
    retry: false,
  })
}

export function useSetSkillCredentialBinding(skillId: string) {
  const qc = useQueryClient()

  return useMutation({
    mutationFn: ({
      requirementKey,
      credentialId,
    }: {
      readonly requirementKey: string
      readonly credentialId: string
    }) => skillCredentialApi.setBinding(skillId, requirementKey, credentialId),
    onSuccess: () => {
      invalidateSkillCredentialBindingCaches(qc, skillId)
    },
  })
}

export function useDeleteSkillCredentialBinding(skillId: string) {
  const qc = useQueryClient()

  return useMutation({
    mutationFn: (requirementKey: string) =>
      skillCredentialApi.deleteBinding(skillId, requirementKey),
    onSuccess: () => {
      invalidateSkillCredentialBindingCaches(qc, skillId)
    },
  })
}

export function skillKeyUsable(
  credential: Credential | undefined,
  requirement: CredentialRequirement,
): boolean {
  return (
    credential !== undefined &&
    credential.status === 'active' &&
    !credential.is_system &&
    credential.definition_key === requirement.definition_key
  )
}

export function skillRunKeysBound(
  requirements: readonly CredentialRequirement[],
  bindings: readonly SkillCredentialBinding[],
  credentials: readonly Credential[],
): boolean {
  const byId = new Map(credentials.map((credential) => [credential.id, credential]))
  const bound = new Map(bindings.map((binding) => [binding.requirement_key, binding.credential_id]))
  return requirements
    .filter((req) => req.required && req.scope === 'user' && req.injection === 'env')
    .every((req) => {
      const credentialId = bound.get(req.key)
      return !!credentialId && skillKeyUsable(byId.get(credentialId), req)
    })
}

export function useSkillRunKeysCheck(skillId: string, agentId?: string | null) {
  return useCallback(async (): Promise<boolean | null> => {
    try {
      if (agentId) {
        try {
          return (await skillCredentialApi.runKeys(agentId, skillId)).ready
        } catch (error) {
          if (!isNotFoundError(error)) throw error
        }
      }
      const [requirements, bindings, credentials] = await Promise.all([
        skillCredentialApi.listRequirements(skillId),
        skillCredentialApi.listBindings(skillId),
        credentialsApi.list(),
      ])
      return skillRunKeysBound(requirements, bindings, credentials)
    } catch {
      return null
    }
  }, [skillId, agentId])
}

function invalidateSkillCredentialBindingCaches(
  qc: ReturnType<typeof useQueryClient>,
  skillId: string,
): void {
  qc.invalidateQueries({ queryKey: skillCredentialBindingKeys.bindings(skillId) })
  qc.invalidateQueries({ queryKey: skillQueryKeys.all })
  qc.invalidateQueries({ queryKey: skillQueryKeys.detail(skillId) })
  qc.invalidateQueries({ queryKey: marketplaceQueryKeys.items })
  qc.invalidateQueries({ queryKey: skillEvaluationKeys.sets(skillId) })
}
