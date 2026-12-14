import { parseDeadline } from './hooks/use-approval-deadline'

type Notice = 'arrival' | 'minute' | 'urgent' | 'elapsed'
type RequestClock = { id: string; expires_at: string }

export function approvalNotices(seen: Map<string, number>, list: RequestClock[], now: number) {
  const notices = new Set<Notice>()
  for (const request of list) {
    const left = parseDeadline(request.expires_at) - now
    if (!Number.isFinite(left) || !request.id) continue
    const previous = seen.get(request.id) ?? 0
    const stage = left <= 0 ? 3 : left <= 60000 ? 2 : 1
    if (previous >= stage) continue
    seen.set(request.id, stage)
    notices.add(
      stage === 3 ? 'elapsed' : stage === 2 ? (previous ? 'minute' : 'urgent') : 'arrival',
    )
  }
  return [...notices]
}

const name = 'moldy:approvals-changed'
type ApprovalChange = 'arrival' | 'decision'

export function notifyApprovals(reason: ApprovalChange, conversationId?: string | null) {
  if (typeof window === 'undefined') return
  const detail = conversationId ? { reason, conversationId } : reason
  window.dispatchEvent(new CustomEvent(name, { detail }))
  if (typeof window.BroadcastChannel === 'function') {
    const channel = new BroadcastChannel(name)
    channel.postMessage(detail)
    channel.close()
  }
}

export function listenApprovals(
  refresh: (reason: ApprovalChange, peer: boolean, conversationId?: string) => void,
) {
  function receive(data: unknown, peer: boolean) {
    if (data === 'arrival' || data === 'decision') refresh(data, peer)
    else if (
      data &&
      typeof data === 'object' &&
      'reason' in data &&
      (data.reason === 'arrival' || data.reason === 'decision') &&
      'conversationId' in data &&
      typeof data.conversationId === 'string'
    ) {
      refresh(data.reason, peer, data.conversationId)
    }
  }
  const local = (event: Event) => receive((event as CustomEvent).detail, false)
  window.addEventListener(name, local)
  const channel = typeof window.BroadcastChannel === 'function' ? new BroadcastChannel(name) : null
  if (channel) channel.onmessage = ({ data }) => receive(data, true)
  return () => {
    channel?.close()
    window.removeEventListener(name, local)
  }
}
