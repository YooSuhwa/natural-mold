'use client'

import { useLayoutEffect } from 'react'
import { useSearchParams } from 'next/navigation'
import { canonicalRoomId } from './room-id'
import { visitRoomPanels } from '@/lib/rooms/room-view-location'

function validPanel(value: string | null) {
  if (value === 'work') return value
  const match = /^(agent|assignment):(.+)$/.exec(value ?? '')
  const id = match && canonicalRoomId(match[2])
  return id ? match[1] + ':' + id : null
}

/** Restore a room selected from Projects only after its current membership has been checked. */
export function useRoomPanelReturn(
  roomId: string,
  scope: string | null | undefined,
  ready: boolean,
) {
  const query = useSearchParams()?.toString() ?? ''
  useLayoutEffect(() => {
    if (!ready || !scope || location.pathname.replace(/\/$/, '') !== '/projects/' + roomId) return
    const url = new URL(location.href)
    const params = url.searchParams
    // History and explicit notification destinations take precedence over a saved panel.
    const panels = visitRoomPanels(roomId, scope)
    if (panels.enter && !params.size) {
      const saved = new URLSearchParams(panels.read())
      const thread = canonicalRoomId(saved.get('thread') ?? '')
      const panel = validPanel(saved.get('panel'))
      if (thread) params.set('thread', thread)
      if (panel) params.set('panel', panel)
      if (params.size) {
        window.history.replaceState(
          { moldyRoomVisit: window.history.state?.moldyRoomVisit },
          '',
          url.pathname + url.search + url.hash,
        )
        return
      }
    }
    const remembered = new URLSearchParams()
    const thread = canonicalRoomId(params.get('thread') ?? '')
    const assignment = canonicalRoomId(params.get('assignment') ?? '')
    const panel = validPanel(params.get('panel')) ?? (assignment && 'assignment:' + assignment)
    if (thread) remembered.set('thread', thread)
    if (panel) remembered.set('panel', panel)
    panels.write(remembered.toString())
  }, [roomId, scope, ready, query])
}
