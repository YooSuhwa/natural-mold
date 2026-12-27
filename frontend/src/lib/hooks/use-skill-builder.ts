'use client'

import { useIsMutating, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRouter } from 'next/navigation'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { ApiError } from '@/lib/api/errors'
import { skillBuilderApi } from '@/lib/api/skill-builder'
import { skillQueryKeys } from '@/lib/query-keys/skills'
import { requireQueryId } from './query-id'
import type {
  SkillBuilderSessionListParams,
  SkillBuilderStartRequest,
  SkillDraftPackage,
} from '@/lib/types/skill-builder'

export const skillBuilderKeys = {
  all: ['skill-builder'] as const,
  lists: ['skill-builder', 'list'] as const,
  start: ['skill-builder', 'start'] as const,
  list: (params?: SkillBuilderSessionListParams) =>
    ['skill-builder', 'list', params ?? {}] as const,
  detail: (sessionId: string | null | undefined) => ['skill-builder', sessionId] as const,
  files: (sessionId: string | null | undefined) => ['skill-builder', sessionId, 'files'] as const,
  fileContent: (sessionId: string | null | undefined, path: string | null) =>
    ['skill-builder', sessionId, 'files', path] as const,
}

export function useSkillBuilderSessions(params?: SkillBuilderSessionListParams) {
  return useQuery({
    queryKey: skillBuilderKeys.list(params),
    queryFn: () => skillBuilderApi.list(params),
    staleTime: 15_000,
  })
}

export function useSkillBuilderSession(sessionId: string | null | undefined) {
  return useQuery({
    queryKey: skillBuilderKeys.detail(sessionId),
    queryFn: () => skillBuilderApi.get(requireQueryId(sessionId, 'sessionId')),
    enabled: !!sessionId,
  })
}

export function useSkillBuilderFiles(sessionId: string | null | undefined) {
  return useQuery({
    queryKey: skillBuilderKeys.files(sessionId),
    queryFn: () => skillBuilderApi.files(requireQueryId(sessionId, 'sessionId')),
    enabled: !!sessionId,
  })
}

export function useSkillBuilderFileContent(
  sessionId: string | null | undefined,
  path: string | null,
) {
  return useQuery({
    queryKey: skillBuilderKeys.fileContent(sessionId, path),
    queryFn: () => skillBuilderApi.fileContent(requireQueryId(sessionId, 'sessionId'), path ?? ''),
    enabled: !!sessionId && !!path,
  })
}

export function useStartSkillBuilder() {
  const qc = useQueryClient()
  return useMutation({
    mutationKey: skillBuilderKeys.start,
    mutationFn: (data: SkillBuilderStartRequest) => skillBuilderApi.start(data),
    onSuccess: (session) => {
      qc.setQueryData(skillBuilderKeys.detail(session.id), session)
      qc.invalidateQueries({ queryKey: skillBuilderKeys.lists })
    },
  })
}

export function useBuilderSessionLauncher() {
  const router = useRouter()
  const t = useTranslations('skill.builderChat')
  const startBuilder = useStartSkillBuilder()
  const client = useQueryClient()
  const pending = useIsMutating({ mutationKey: skillBuilderKeys.start }) > 0

  async function launch(payload: SkillBuilderStartRequest): Promise<boolean> {
    if (client.isMutating({ mutationKey: skillBuilderKeys.start })) return false
    const originHref = window.location.pathname + window.location.search
    try {
      const session = await startBuilder.mutateAsync(payload)
      if (window.location.pathname + window.location.search === originHref) {
        router.push(`/skills/builder/${session.id}`)
      }
      return true
    } catch (error) {
      const needsModel = error instanceof ApiError && error.code === 'SYSTEM_LLM_NOT_CONFIGURED'
      toast.error(t(needsModel ? 'modelRequired' : 'startFailed'))
      return false
    }
  }

  return {
    pending,
    startCreate: (request: string) => launch({ mode: 'create', user_request: request }),
    startImprove: (skillId: string) =>
      launch({
        mode: 'improve',
        user_request: t('improveDefaultRequest'),
        source_skill_id: skillId,
      }),
  }
}

export function useValidateSkillBuilderSession(sessionId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (draft: SkillDraftPackage) => skillBuilderApi.validate(sessionId, draft),
    onSuccess: (session) => {
      qc.setQueryData(skillBuilderKeys.detail(session.id), session)
    },
  })
}

export function useConfirmSkillBuilderSession() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (sessionId: string) => skillBuilderApi.confirm(sessionId),
    onSuccess: (skill) => {
      invalidateInstalledSkillCaches(qc, skill.id)
    },
  })
}

function invalidateInstalledSkillCaches(
  qc: ReturnType<typeof useQueryClient>,
  skillId: string,
): void {
  qc.invalidateQueries({ queryKey: skillQueryKeys.all })
  qc.invalidateQueries({ queryKey: skillQueryKeys.detail(skillId) })
  qc.invalidateQueries({ queryKey: skillQueryKeys.files(skillId) })
  qc.invalidateQueries({ queryKey: skillQueryKeys.content(skillId) })
  qc.invalidateQueries({ queryKey: skillBuilderKeys.lists })
}
