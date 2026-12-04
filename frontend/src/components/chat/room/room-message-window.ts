'use client'

import { useLayoutEffect, useMemo, useRef, useState, type RefObject } from 'react'
import type { RoomTimelineMessage } from '@/lib/ag-ui/room-types'
import type { RoomAnchor } from '@/lib/rooms/room-view-location'

const limit = 200
const step = limit / 2

function topRow(view: HTMLElement): RoomAnchor | undefined {
  const top = view.getBoundingClientRect().top
  const visible = [...view.querySelectorAll<HTMLElement>('article[data-moldy-message-id]')].find(
    (row) => row.getBoundingClientRect().bottom > top,
  )
  const id = visible?.dataset.moldyMessageId
  if (id && visible) return { id, offset: visible.getBoundingClientRect().top - top }
}

/** Keep an overlapping window in each independently scrollable timeline. */
export function useRoomMessageWindow(
  rows: readonly RoomTimelineMessage[],
  root: RefObject<HTMLElement | null>,
) {
  const [origin, setOrigin] = useState<{ id: string; before: number } | null>(null)
  const correction = useRef<RoomAnchor | undefined>(undefined)
  const last = Math.max(0, rows.length - limit)
  const index = origin ? rows.findIndex((row) => row.id === origin.id) : -1
  const start = origin && index >= 0 ? Math.min(last, Math.max(0, index - origin.before)) : last
  const end = Math.min(rows.length, start + limit)
  const windowRows = useMemo(
    () => (rows.length <= limit ? rows : rows.slice(start, end)),
    [rows, start, end],
  )

  function shift(direction: 'before' | 'after') {
    const view = root.current?.querySelector<HTMLElement>('[data-room-read-viewport]')
    if (view) correction.current = topRow(view)
    const boundary = direction === 'before' ? rows[start] : rows[end - 1]
    if (boundary) setOrigin({ id: boundary.id, before: step })
  }

  useLayoutEffect(() => {
    const view = root.current?.querySelector<HTMLElement>('[data-room-read-viewport]')
    const anchor = correction.current
    if (!view || !anchor) return
    const row = view.querySelector<HTMLElement>(
      `article[data-moldy-message-id="${CSS.escape(anchor.id)}"]`,
    )
    if (row)
      view.scrollTop +=
        row.getBoundingClientRect().top - view.getBoundingClientRect().top - anchor.offset
    correction.current = undefined
  }, [root, origin, start, end])

  // Once someone scrolls up, a burst of new posts must not evict the row they are reading.
  useLayoutEffect(() => {
    const view = root.current?.querySelector<HTMLElement>('[data-room-read-viewport]')
    if (!view) return
    function scroll() {
      if (!view) return
      if (end === rows.length && view.scrollHeight - view.clientHeight - view.scrollTop <= 1) {
        if (origin) setOrigin(null)
      } else if (!origin && rows[start]) setOrigin({ id: rows[start].id, before: 0 })
    }
    view.addEventListener('scroll', scroll, { passive: true })
    return () => view.removeEventListener('scroll', scroll)
  }, [rows, start, end, root, origin])
  return { rows: windowRows, before: start > 0, after: end < rows.length, shift }
}
