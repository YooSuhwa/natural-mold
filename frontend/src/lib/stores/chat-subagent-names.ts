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
  fallback?: string,
): string {
  const mapped = names?.[rawName]
  if (mapped) return mapped
  return fallback &&
    (!rawName.trim() ||
      /^(?:general[-_ ]purpose(?:[-_ ]agent)?|(?:background[-_ ])?sub[-_ ]?agent|task|assistant|child|(?:agent|task|call|run|child)[_:-][a-z0-9_-]+|[0-9a-f]{8}-(?:[0-9a-f-]{27,})|\d+)$/i.test(
        rawName,
      ))
    ? fallback
    : rawName
}
