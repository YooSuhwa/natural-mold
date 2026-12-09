import { atom } from 'jotai'
import { atomWithStorage } from 'jotai/utils'
import type { AgentSort, ConversationSort, NavigatorMode } from '@/lib/types'

export type ConversationRuntimeStatus = 'idle' | 'running'

export const navigatorModeAtom = atomWithStorage<NavigatorMode>(
  'moldy.chatNavigator.mode',
  'agent_grouped',
)
export const agentSortAtom = atomWithStorage<AgentSort>('moldy.chatNavigator.agentSort', 'recent')
export const sessionSortAtom = atomWithStorage<ConversationSort>(
  'moldy.chatNavigator.sessionSort',
  'updated',
)
export const singleExpandedAgentAtom = atomWithStorage(
  'moldy.chatNavigator.singleExpandedAgent',
  false,
)
export const expandedAgentIdsAtom = atomWithStorage<string[]>(
  'moldy.chatNavigator.expandedAgentIds',
  [],
)
export const collapsedAgentIdsAtom = atomWithStorage<string[]>(
  'moldy.chatNavigator.collapsedAgentIds',
  [],
)
export const expandedListScopesAtom = atomWithStorage<string[]>(
  'moldy.chatNavigator.expandedListScopes',
  [],
)
export const shortcutPreviewActiveAtom = atom(false)
export const conversationRuntimeStatusAtom = atom<Record<string, ConversationRuntimeStatus>>({})
