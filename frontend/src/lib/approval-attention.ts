import { parseDeadline } from './hooks/use-approval-deadline'

type Notice = 'arrival' | 'minute' | 'urgent' | 'elapsed'
type RequestClock = { id: string; expires_at: string }

// Only keep IDs and the last threshold reached for this organization and session.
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

// No request data crosses tabs. Every receiver checks its own server session.
const name = 'moldy:approvals-changed'
export function notifyApprovals(reason: 'arrival' | 'decision') {
  if (typeof window === 'undefined') return
  window.dispatchEvent(new CustomEvent(name, { detail: reason }))
  if (typeof window.BroadcastChannel === 'function') {
    const channel = new BroadcastChannel(name)
    channel.postMessage(reason)
    channel.close()
  }
}
export function listenApprovals(refresh: (reason: 'arrival' | 'decision', peer: boolean) => void) {
  const local = (event: Event) => refresh((event as CustomEvent).detail, false)
  window.addEventListener(name, local)
  const channel = typeof window.BroadcastChannel === 'function' ? new BroadcastChannel(name) : null
  if (channel)
    channel.onmessage = ({ data }) => {
      if (data === 'arrival' || data === 'decision') refresh(data, true)
    }
  return () => {
    channel?.close()
    window.removeEventListener(name, local)
  }
}
