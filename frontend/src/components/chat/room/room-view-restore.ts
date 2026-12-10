'use client'

import { useLayoutEffect, type RefObject } from 'react'
import { roomViewLocation, type RoomAnchor } from '@/lib/rooms/room-view-location'

const rows = 'article[data-moldy-message-id]'

export function useRoomViewRestore(
  root: RefObject<HTMLElement | null>,
  scope: string | null | undefined,
  entry: RoomAnchor | undefined,
  thread?: string,
) {
  useLayoutEffect(() => {
    const view = root.current?.querySelector<HTMLElement>('[data-room-read-viewport]')
    if (!view || !scope) return
    const location = roomViewLocation(scope, thread)
    const element = view
    let correcting = Boolean(entry)
    let settle: number | undefined
    let saveTimer: number | undefined
    let last: RoomAnchor | undefined

    function save() {
      if (element.clientHeight === 0) return
      const top = element.getBoundingClientRect().top
      const row = Array.from(element.querySelectorAll<HTMLElement>(rows)).find((candidate) => {
        const bounds = candidate.getBoundingClientRect()
        return bounds.height > 0 && bounds.bottom > top && bounds.top < top + element.clientHeight
      })
      const id = row?.dataset.moldyMessageId
      if (id && row) last = { id, offset: row.getBoundingClientRect().top - top }
      if (last) location.write(last)
    }

    function settled() {
      delete element.dataset.roomRestoring
      element.dispatchEvent(new Event('room-view-settled'))
    }
    function align() {
      if (!correcting || !entry || !element.clientHeight) return
      const row = element.querySelector<HTMLElement>(
        `article[data-moldy-message-id="${CSS.escape(entry.id)}"]`,
      )
      if (!row) return
      const shift =
        row.getBoundingClientRect().top - element.getBoundingClientRect().top - entry.offset
      if (Math.abs(shift) > 0.5) element.scrollTop += shift
      element.dataset.roomRestoring = 'true'
      window.clearTimeout(settle)
      settle = window.setTimeout(settled, 300)
    }
    const resize = new ResizeObserver(align)
    function observeRows() {
      resize.disconnect()
      if (!correcting) return
      resize.observe(element)
      for (const row of element.querySelectorAll(rows)) resize.observe(row)
      align()
    }
    const mutations = new MutationObserver(observeRows)
    function cancel() {
      if (!correcting) return
      correcting = false
      window.clearTimeout(settle)
      resize.disconnect()
      mutations.disconnect()
      settled()
    }
    function key(event: KeyboardEvent) {
      if (
        ['ArrowDown', 'ArrowUp', 'PageDown', 'PageUp', 'Home', 'End', ' '].includes(event.key) ||
        (event.key === 'Enter' &&
          event.target instanceof Element &&
          event.target.closest('button, a'))
      )
        cancel()
    }
    function scrolled() {
      window.clearTimeout(saveTimer)
      saveTimer = window.setTimeout(save, 300)
    }
    if (correcting) {
      mutations.observe(element, { childList: true, subtree: true })
      observeRows()
    }
    element.addEventListener('wheel', cancel, { passive: true })
    element.addEventListener('touchstart', cancel, { passive: true })
    element.addEventListener('pointerdown', cancel)
    element.addEventListener('keydown', key)
    element.addEventListener('scroll', scrolled, { passive: true })
    window.addEventListener('pagehide', save)
    return () => {
      save()
      window.clearTimeout(saveTimer)
      window.clearTimeout(settle)
      mutations.disconnect()
      resize.disconnect()
      delete element.dataset.roomRestoring
      element.removeEventListener('wheel', cancel)
      element.removeEventListener('touchstart', cancel)
      element.removeEventListener('pointerdown', cancel)
      element.removeEventListener('keydown', key)
      element.removeEventListener('scroll', scrolled)
      window.removeEventListener('pagehide', save)
    }
  }, [root, scope, entry, thread])
}
