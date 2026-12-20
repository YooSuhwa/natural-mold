'use client'

import { createContext, useContext, useMemo, type ReactNode } from 'react'
import { useAuiState } from '@assistant-ui/react'
import { indexAgUiToolCards } from './activity-card-owner'
import { useSetAtom } from 'jotai'
import type { DeepAgentFile } from '@/lib/chat/deepagents-state'
import { chatRightRailAtom } from '@/lib/stores/chat-right-rail'
import { indexMoldyMessageActivities, messageActivityPresentation } from './activity-projection'
import { useMoldyAgUiFileActivities } from './activity-file-hydration'
import { selectAgUiStateFiles } from './activity-state-files'
import type { AgUiActivitySnapshot, AgUiMessageLink } from './chat-history-types'

const NO_LINKS: readonly AgUiMessageLink[] = []

function rootReferences<K extends 'referenceLabels' | 'agentResults'>(
  links: readonly AgUiMessageLink[],
  field: K,
) {
  const result = new Map<string, NonNullable<AgUiMessageLink[K]>>()
  const seen = new Set<string>()
  for (const link of links) {
    const rows = link[field]
    if (seen.has(link.messageId)) result.delete(link.messageId)
    else if (rows && link.physicalRunId && !link.subagentRunId && !link.parentToolCallId)
      result.set(link.messageId, rows)
    seen.add(link.messageId)
  }
  return result
}

interface ActivityScope {
  readonly references: ReturnType<typeof rootReferences<'referenceLabels'>>
  readonly agentResults: ReturnType<typeof rootReferences<'agentResults'>>
  readonly conversationId: string
  readonly activities: readonly AgUiActivitySnapshot[]
  readonly links: readonly AgUiMessageLink[]
  readonly index: ReturnType<typeof indexMoldyMessageActivities>
  readonly toolCards: ReturnType<typeof indexAgUiToolCards>
  readonly stateFiles: {
    readonly files: readonly DeepAgentFile[]
    readonly openPreview: (file: DeepAgentFile) => void
  }
}

const ActivityContext = createContext<ActivityScope | null>(null)

export function AgUiActivityProvider({
  conversationId,
  activities,
  physicalRunId,
  links = NO_LINKS,
  children,
}: {
  readonly conversationId: string
  readonly activities: readonly AgUiActivitySnapshot[]
  readonly physicalRunId?: string | null
  readonly links?: readonly AgUiMessageLink[]
  readonly children: ReactNode
}) {
  const fileActivities = useMoldyAgUiFileActivities(conversationId, activities)
  const setRail = useSetAtom(chatRightRailAtom)
  const stateFiles = useMemo(() => {
    const files = selectAgUiStateFiles(fileActivities, conversationId, physicalRunId)
    return {
      files,
      openPreview(file: DeepAgentFile) {
        if (!file.previewUrl || !files.includes(file)) return
        setRail({
          mode: 'artifacts',
          artifacts: { conversationId, selectedArtifactId: file.id, view: 'preview' },
        })
      },
    }
  }, [conversationId, fileActivities, physicalRunId, setRail])
  const value = useMemo(
    () => ({
      conversationId,
      activities,
      links,
      references: rootReferences(links, 'referenceLabels'),
      agentResults: rootReferences(links, 'agentResults'),
      index: indexMoldyMessageActivities(fileActivities, links),
      toolCards: indexAgUiToolCards(activities),
      stateFiles,
    }),
    [conversationId, activities, links, fileActivities, stateFiles],
  )
  return <ActivityContext.Provider value={value}>{children}</ActivityContext.Provider>
}

export function useMoldyAgUiActivities() {
  return useContext(ActivityContext)
}

export function useAgUiStateFiles() {
  return useMoldyAgUiActivities()?.stateFiles
}

export function useAgUiMessageActivity() {
  const scope = useMoldyAgUiActivities()
  const message = useAuiState((s) => (scope ? s.message : null))
  return useMemo(
    () =>
      scope && message
        ? messageActivityPresentation(scope.index, message, scope.conversationId)
        : undefined,
    [scope, message],
  )
}
