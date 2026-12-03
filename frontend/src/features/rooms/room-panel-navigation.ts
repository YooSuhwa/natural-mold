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
  const previous = url.searchParams.get(layer)
  if (previous === target) return
  const entry = window.history.state?.[entryKey] as RoomHistoryEntry | undefined
  if (target === null && entry?.room === roomId && entry.layer === layer) {
    window.history.back()
    return
  }
  if (target === null) url.searchParams.delete(layer)
  else url.searchParams.set(layer, target)
  if (layer === 'thread') url.searchParams.delete('panel')
  url.searchParams.delete('msg')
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

export function useRoomPanelLocation() {
  const params = useSearchParams()
  const thread = params?.get('thread')
  const panel = params?.get('panel')
  const message = params?.get('msg')
  return {
    thread: thread ? canonicalRoomId(thread) : null,
    assignment: panel?.startsWith('assignment:') ? canonicalRoomId(panel.slice(11)) : null,
    message: message ? canonicalRoomId(message) : null,
  }
}
