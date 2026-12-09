import { atom } from 'jotai'
import { atomWithStorage } from 'jotai/utils'

export const followupEnabledAtom = atomWithStorage<boolean>('moldy-followup-enabled', true)

export type ChatFollowupState = Record<string, string | null>

export const chatFollowupSuggestionAtom = atom<ChatFollowupState>({})

export const setConversationFollowupAtom = atom(
  null,
  (get, set, payload: { conversationId: string; suggestion: string | null }) => {
    const current = get(chatFollowupSuggestionAtom)
    set(chatFollowupSuggestionAtom, {
      ...current,
      [payload.conversationId]: payload.suggestion,
    })
  },
)
