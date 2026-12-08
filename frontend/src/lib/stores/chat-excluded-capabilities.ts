import { atom } from 'jotai'

export type ExcludedCapabilityReason = 'broken' | 'denied'

export interface ExcludedCapabilityGroup {
  readonly type: string
  readonly reason: ExcludedCapabilityReason
  readonly count: number
}

export interface ExcludedCapabilitiesNotice {
  readonly runKey: string
  readonly groups: readonly ExcludedCapabilityGroup[]
  readonly dismissed: boolean
}

export interface ConversationExclusions {
  readonly runs: readonly string[]
  readonly notice: ExcludedCapabilitiesNotice | null
}

const MAX_RUNS = 50

export const NO_CONVERSATION_SCOPE = '__no_conversation__'

export function excludedCapabilitiesScope(conversationId: string | null | undefined): string {
  return conversationId || NO_CONVERSATION_SCOPE
}

export const chatExcludedCapabilitiesAtom = atom<Record<string, ConversationExclusions>>({})

const EMPTY: ConversationExclusions = { runs: [], notice: null }

function withRun(entry: ConversationExclusions, runId: string): ConversationExclusions {
  return { runs: [...entry.runs, runId].slice(-MAX_RUNS), notice: null }
}

export const startExcludedCapabilitiesRunAtom = atom(
  null,
  (get, set, payload: { conversationId: string | null | undefined; runId: string }) => {
    const scope = excludedCapabilitiesScope(payload.conversationId)
    const current = get(chatExcludedCapabilitiesAtom)
    const entry = current[scope] ?? EMPTY
    if (entry.runs.includes(payload.runId)) return
    set(chatExcludedCapabilitiesAtom, { ...current, [scope]: withRun(entry, payload.runId) })
  },
)

export const setExcludedCapabilitiesAtom = atom(
  null,
  (
    get,
    set,
    payload: {
      conversationId: string | null | undefined
      runId: string | undefined
      groups: readonly ExcludedCapabilityGroup[]
    },
  ) => {
    const scope = excludedCapabilitiesScope(payload.conversationId)
    const current = get(chatExcludedCapabilitiesAtom)
    let entry = current[scope] ?? EMPTY
    const latest = entry.runs.at(-1)
    const runId = payload.runId ?? latest ?? 'unknown-run'
    if (entry.runs.includes(runId) && runId !== latest) return
    if (!entry.runs.includes(runId)) entry = withRun(entry, runId)
    const previous = entry.notice
    const dismissed = previous?.runKey === runId ? previous.dismissed : false
    set(chatExcludedCapabilitiesAtom, {
      ...current,
      [scope]: { ...entry, notice: { runKey: runId, groups: payload.groups, dismissed } },
    })
  },
)

export const dismissExcludedCapabilitiesAtom = atom(
  null,
  (get, set, conversationId: string | null | undefined) => {
    const scope = excludedCapabilitiesScope(conversationId)
    const current = get(chatExcludedCapabilitiesAtom)
    const entry = current[scope]
    if (!entry?.notice || entry.notice.dismissed) return
    set(chatExcludedCapabilitiesAtom, {
      ...current,
      [scope]: { ...entry, notice: { ...entry.notice, dismissed: true } },
    })
  },
)
