import { atom } from 'jotai'

export type MemoryRecallPath = 'profile' | 'auto' | 'tool'

export interface RecalledMemoryBrief {
  readonly id?: string
  readonly lineId?: string
  readonly scope: 'user' | 'agent'
  readonly content: string
  readonly path?: MemoryRecallPath
}

export type ChatMemoryRecallState = Record<string, readonly RecalledMemoryBrief[]>

export const chatMemoryRecallAtom = atom<ChatMemoryRecallState>({})

export const setConversationMemoryRecallAtom = atom(
  null,
  (get, set, payload: { conversationId: string; memories: readonly RecalledMemoryBrief[] }) => {
    const current = get(chatMemoryRecallAtom)
    set(chatMemoryRecallAtom, {
      ...current,
      [payload.conversationId]: payload.memories,
    })
  },
)
