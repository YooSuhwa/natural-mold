import { asRecord, isRecord, planMeta, resultMeta, subagentTitle, text } from './chip-values'
import { protocolChips } from './protocol-chips'
import type { ChipInfo } from './chip-values'
import type { LegacyTraceEvent, TraceEvent, TurnTrace } from '@/lib/types/share'

export type { ChipInfo, ChipKind, ChipStatus } from './chip-values'

const _isLegacyEvent = (evt: TraceEvent): evt is LegacyTraceEvent =>
  'event' in evt && typeof evt.event === 'string' && isRecord(evt.data)

function _legacyChips(events: TraceEvent[]): ChipInfo[] {
  const chips: ChipInfo[] = []
  const pendingResults: Map<string, LegacyTraceEvent[]> = new Map()
  for (const evt of events) {
    if (!_isLegacyEvent(evt) || evt.event !== 'tool_call_result') continue
    const name = text(evt.data.tool_name) ?? ''
    if (!name) continue
    const queue = pendingResults.get(name) ?? []
    queue.push(evt)
    pendingResults.set(name, queue)
  }

  for (const evt of events) {
    if (!_isLegacyEvent(evt) || evt.event !== 'tool_call_start') continue
    const toolName = text(evt.data.tool_name) ?? ''
    if (!toolName) continue
    const params = asRecord(evt.data.parameters)
    const queue = pendingResults.get(toolName) ?? []
    const matched = queue.shift()
    pendingResults.set(toolName, queue)

    if (toolName === 'task') {
      chips.push({ kind: 'subagent', status: 'success', title: subagentTitle(params) })
      continue
    }
    if (toolName === 'write_todos') {
      chips.push({ kind: 'tool', status: 'success', title: 'Plan', meta: planMeta(params) })
      continue
    }
    chips.push({
      kind: 'tool',
      status: 'success',
      title: toolName,
      meta: resultMeta(matched?.data.result),
    })
  }
  return chips
}

export function extractChips(turn: TurnTrace): ChipInfo[] {
  return [..._legacyChips(turn.events), ...protocolChips(turn.events)]
}

export function findTurnForMessage(traces: TurnTrace[], messageId: string): TurnTrace | null {
  for (const t of traces) {
    if (t.assistant_msg_id === messageId) return t
  }
  return null
}
