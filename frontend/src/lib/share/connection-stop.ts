import { isRecord } from './chip-values'
import type { TraceEvent, TurnTrace } from '@/lib/types/share'

function connectionRequest(evt: TraceEvent): boolean {
  if (!('method' in evt) || evt.method !== 'input.requested') return false
  const data = evt.params?.data ?? evt.data
  return isRecord(data) && isRecord(data.payload) && data.payload.type === 'auth_required'
}

export function stoppedForConnection(trace: TurnTrace | undefined): boolean {
  return !!trace?.events.some(connectionRequest)
}
