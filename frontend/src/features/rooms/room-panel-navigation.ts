'use client'

import { useSearchParams } from 'next/navigation'
import { canonicalRoomId } from './room-id'

type Layer = 'thread' | 'panel'
type RoomHistoryEntry = { room: string; layer: Layer }
const entryKey = 'moldyRoomLayer'

/** Opening a deeper view adds a Back destination. A direct link closes to its room. */
export function changeRoomLayer(roomId: string, layer: Layer, target: string | null) {
  const url = new URL(window.location.href)
  if (url.pathname !== '/projects/' + roomId) return
  const legacy = layer === 'panel' ? url.searchParams.get('assignment') : null
  const previous = url.searchParams.get(layer) ?? (legacy ? 'assignment:' + legacy : null)
  if (previous === target) return
  const entry = window.history.state?.[entryKey] as RoomHistoryEntry | undefined
  if (target === null && entry?.room === roomId && entry.layer === layer) {
    window.history.back()
    return
  }
  if (target === null) url.searchParams.delete(layer)
  else url.searchParams.set(layer, target)
  url.searchParams.delete('assignment')
  if (layer === 'thread') url.searchParams.delete('panel')
  url.searchParams.delete('msg')
  url.searchParams.delete('notice')
  url.searchParams.delete('item')
  const href = url.pathname + url.search + url.hash
  const visit = window.history.state?.moldyRoomVisit
  const sameVisit = typeof visit === 'string' ? { moldyRoomVisit: visit } : {}
  if (target && !previous)
    window.history.pushState({ ...sameVisit, [entryKey]: { room: roomId, layer } }, '', href)
  else
    window.history.replaceState(
      entry && target ? { ...sameVisit, [entryKey]: entry } : sameVisit,
      '',
      href,
    )
}

/** A selected work row keeps the queue as its immediate Back destination. */
export function openRoomWorkTarget(
  roomId: string,
  threadId: string,
  messageId: string,
  assignmentId: string | null,
) {
  const url = new URL(window.location.href)
  const source = url.searchParams.get('panel')
  if (
    url.pathname !== '/projects/' + roomId ||
    !(source === 'work' || source?.startsWith('agent:'))
  )
    return
  url.searchParams.delete('assignment')
  url.searchParams.set('thread', threadId)
  url.searchParams.delete('item')
  url.searchParams.delete('notice')
  url.searchParams.set('msg', messageId)
  if (assignmentId) url.searchParams.set('panel', 'assignment:' + assignmentId)
  else url.searchParams.delete('panel')
  window.history.pushState(
    {
      moldyRoomVisit: window.history.state?.moldyRoomVisit,
      [entryKey]: { room: roomId, layer: assignmentId ? 'panel' : 'thread' },
    },
    '',
    url.pathname + url.search + url.hash,
  )
}

export function useRoomPanelLocation() {
  const params = useSearchParams()
  const thread = params?.get('thread')
  const legacy = params?.get('assignment')
  const panel = params?.get('panel') ?? (legacy ? 'assignment:' + legacy : null)
  const message = params?.get('msg')
  return {
    thread: thread ? canonicalRoomId(thread) : null,
    item: canonicalRoomId(params?.get('item') ?? ''),
    notice: canonicalRoomId(params?.get('notice') ?? ''),
    work: panel === 'work',
    agent: panel?.startsWith('agent:') ? canonicalRoomId(panel.slice(6)) : null,
    assignment: panel?.startsWith('assignment:') ? canonicalRoomId(panel.slice(11)) : null,
    file: panel?.startsWith('file:') ? { versionId: canonicalRoomId(panel.slice(5)) } : null,
    message: message ? canonicalRoomId(message) : null,
  }
}
