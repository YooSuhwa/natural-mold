import { atom } from 'jotai'

export type ChatSubagentNamesState = Record<string, Record<string, string>>

export const chatSubagentNamesAtom = atom<ChatSubagentNamesState>({})

export const mergeConversationSubagentNamesAtom = atom(
  null,
  (get, set, payload: { conversationId: string; names: Record<string, string> }) => {
    const current = get(chatSubagentNamesAtom)
    const previous = current[payload.conversationId] ?? {}
    set(chatSubagentNamesAtom, {
      ...current,
      [payload.conversationId]: { ...previous, ...payload.names },
    })
  },
)

export function resolveSubagentDisplayName(
  names: Record<string, string> | undefined,
  rawName: string,
): string {
  return names?.[rawName] ?? rawName
}
