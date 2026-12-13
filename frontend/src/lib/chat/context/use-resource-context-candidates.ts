'use client'

import { useDocumentCapabilities } from '@/lib/chat/use-document-uploads'
import { documentKeys } from '@/lib/api/document-keys'
import { useMemo, useDeferredValue } from 'react'
import { useAuiState } from '@assistant-ui/react'
import { useQuery, useQueries } from '@tanstack/react-query'
import { listArtifactVersions, searchDocumentAttachments } from '@/lib/api/artifacts'

import { useArtifactLibrary } from '@/lib/hooks/use-artifact-library'
import { useConversationFiles } from '@/lib/hooks/use-conversation-files'
import { useGlobalConversationPages } from '@/lib/hooks/use-conversations'
import type { SkillBrief } from '@/lib/types'

import { buildResourceContextCandidates } from './resource-context-candidates'
import type { ResourceContextCandidate } from './resource-context'

const EMPTY_SKILLS: readonly SkillBrief[] = []

export function useResourceContextCandidates({
  conversationId,
  linkedSkills = EMPTY_SKILLS,
  enabled = true,
}: {
  readonly conversationId: string | null | undefined
  readonly linkedSkills?: readonly SkillBrief[]
  readonly enabled?: boolean
}): {
  readonly candidates: readonly ResourceContextCandidate[]
  readonly isLoading: boolean
  readonly hasError: boolean
} {
  const search = useDeferredValue(
    useAuiState((state) =>
      state.composer.isEditing
        ? /(?:^|\s)@([^@\n]{0,255})$/.exec(state.composer.text)?.[1]
        : undefined,
    ),
  )
  const readable = useDocumentCapabilities(enabled).data?.read_v2 === true
  const active = enabled && readable && search !== undefined
  const documents = useQuery({
    queryKey: documentKeys.attachments(conversationId, search),
    enabled: active,
    queryFn: ({ signal }) => searchDocumentAttachments(search ?? '', signal),
    gcTime: 0,
  })
  const files = useConversationFiles(enabled ? conversationId : null)
  const artifacts = useArtifactLibrary(
    { limit: 100, ...(active && search?.trim() ? { q: search.trim() } : {}) },
    { enabled },
  )
  const conversations = useGlobalConversationPages({ limit: 100 }, { enabled })
  const artifactRows = useMemo(
    () => artifacts.data?.pages.flatMap((page) => page.items) ?? [],
    [artifacts.data?.pages],
  )
  const conversationRows = useMemo(
    () => conversations.data?.pages.flatMap((page) => page.items) ?? [],
    [conversations.data?.pages],
  )
  const historical = useQueries({
    queries: (active
      ? artifactRows
          .filter(
            (a) =>
              a.version_number > 1 &&
              `${a.display_name} ${a.conversation_title ?? ''}`
                .toLowerCase()
                .includes(search.toLowerCase()),
          )
          .slice(0, 8)
      : []
    ).map((a) => ({
      queryKey: documentKeys.versions(a.id, a.version_id, 'mention'),
      queryFn: async ({ signal }: { signal: AbortSignal }) =>
        (await listArtifactVersions(a.id, signal)).items
          .filter((v) => !v.is_current)
          .map((v) => ({ ...a, ...v, display_name: v.original_filename })),
      gcTime: 0,
      retry: false,
    })),
  })
  const candidates = useMemo(
    () =>
      buildResourceContextCandidates({
        files: [
          ...(active ? (documents.data?.items ?? []) : []).map((f) => ({
            ...f,
            source: 'attached' as const,
            name: f.filename,
          })),
          ...(files.data ?? []),
        ],
        artifacts: [...artifactRows, ...historical.flatMap((r) => r.data ?? [])],
        skills: linkedSkills,
        conversations: conversationRows,
      }),
    [active, artifactRows, conversationRows, files.data, linkedSkills, documents.data, historical],
  )

  return {
    candidates: enabled ? candidates : [],
    isLoading:
      (active && documents.isLoading) ||
      files.isLoading ||
      artifacts.isLoading ||
      conversations.isLoading,
    hasError:
      (active && documents.isError) || files.isError || artifacts.isError || conversations.isError,
  }
}
