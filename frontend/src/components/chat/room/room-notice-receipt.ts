'use client'

import { useEffect, useRef, type RefObject } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { notificationsApi } from '@/lib/api/notifications'
import { notificationQueryKeys } from '@/lib/query-keys/notifications'
import { ApiError } from '@/lib/api/errors'
import { roomRowIsPainted } from './room-read-visibility'

/** A destination URL carries intent. A painted, currently admitted target completes the click. */
export function useRoomNoticeReceipt(
  surface: RefObject<HTMLElement | null>,
  roomId: string,
  notice: string | null,
  message: string | null,
  enabled: boolean,
  item?: string,
) {
  const cache = useQueryClient()
  const acknowledged = useRef<string | null>(null)
  useEffect(() => {
    if (!enabled || !notice || !message || !surface.current || acknowledged.current === notice)
      return
    const root = surface.current
    const controller = new AbortController()
    let timer: number | undefined
    let stopped = false
    const check = async () => {
      if (stopped || controller.signal.aborted) return
      const viewport = item
        ? root.closest<HTMLElement>('[role="dialog"]')
        : root.querySelector<HTMLElement>('[data-room-read-viewport]')
      const row = item
        ? root
        : viewport?.querySelector<HTMLElement>(
            'article[data-moldy-message-id="' + CSS.escape(message) + '"]',
          )
      if (
        document.visibilityState === 'visible' &&
        document.hasFocus() &&
        viewport &&
        row &&
        (item ||
          row.dataset.moldyMessageState === 'posted' ||
          row.dataset.moldyMessageState === 'edited') &&
        !viewport.closest('[data-room-restoring="true"]') &&
        roomRowIsPainted(row, viewport)
      ) {
        try {
          await notificationsApi.markRoomRead(notice, roomId, message, controller.signal, item)
          if (!controller.signal.aborted) {
            acknowledged.current = notice
            void cache.invalidateQueries({ queryKey: notificationQueryKeys.all })
          }
          return
        } catch (error) {
          if (
            controller.signal.aborted ||
            (error instanceof ApiError && [401, 403, 404].includes(error.status))
          )
            return
        }
      }
      if (!stopped) timer = window.setTimeout(check, 500)
    }
    timer = window.setTimeout(check, 100)
    return () => {
      stopped = true
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [surface, roomId, notice, message, enabled, cache, item])
}
