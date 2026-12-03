'use client'

import { useEffect, useLayoutEffect, useRef, type RefObject } from 'react'

import { readVisibleWindow, acknowledgeVisibleRows } from '../presets/room-history-access'
import { currentOrgScope, signalForOrgScope } from '@/lib/org-scope/org-scope-signal'

const selector = 'article[data-moldy-message-id][data-room-side="other"]'

function floatingLayers(): HTMLElement[] {
  return Array.from(document.body.querySelectorAll<HTMLElement>('*')).filter((node) => {
    const style = getComputedStyle(node)
    return (
      style.display !== 'none' &&
      style.visibility === 'visible' &&
      (['absolute', 'fixed', 'sticky'].includes(style.position) ||
        style.transform !== 'none' ||
        node.hasAttribute('data-room-read-occluder'))
    )
  })
}

function fullyVisible(row: HTMLElement, viewport: HTMLElement, layers: HTMLElement[]): boolean {
  const bounds = row.getBoundingClientRect()
  const frame = viewport.getBoundingClientRect()
  const top = Math.max(frame.top, 0)
  const bottom = Math.min(frame.bottom, window.innerHeight)
  const left = Math.max(bounds.left, frame.left, 0)
  const right = Math.min(bounds.right, frame.right, window.innerWidth)
  if (right - left + 1 < bounds.width) return false
  if (right - left < 2 || bottom - top < 2 || bounds.height < 2) return false
  const height = bottom - top
  const visibleHeight = Math.min(bounds.bottom, bottom) - Math.max(bounds.top, top)
  if (visibleHeight + 1 < Math.min(bounds.height, height)) return false
  const y1 = Math.max(bounds.top, top) + 1
  const y2 = Math.min(bounds.bottom, bottom) - 1
  for (const y of [y1, (y1 + y2) / 2, y2]) {
    for (const x of [left + 1, (left + right) / 2, right - 1]) {
      if (!row.contains(document.elementFromPoint(x, y))) return false
    }
  }
  // Intersect the actual floating surfaces so a small overlay between the
  // hit-test points still blocks this row.
  for (const layer of layers) {
    if (row.contains(layer) || layer.contains(row)) continue
    const rect = layer.getBoundingClientRect()
    const x1 = Math.max(left, rect.left),
      x2 = Math.min(right, rect.right)
    const upper = Math.max(y1, rect.top),
      lower = Math.min(y2, rect.bottom)
    if (x2 <= x1 || lower <= upper) continue
    if (
      layer.hasAttribute('data-room-read-occluder') ||
      !row.contains(document.elementFromPoint((x1 + x2) / 2, (upper + lower) / 2))
    )
      return false
  }
  return true
}

type Seen = { id: string; version: number; since: number; cursor: string }

export function roomRowIsPainted(row: HTMLElement, viewport: HTMLElement) {
  return fullyVisible(row, viewport, floatingLayers())
}

export function useRoomReadVisibility(
  root: RefObject<HTMLElement | null>,
  roomId: string,
  cursor: string | null,
  enabled: boolean,
  threadId?: string,
) {
  const appliedCursor = useRef(cursor)
  useLayoutEffect(() => {
    appliedCursor.current = cursor
  }, [cursor])
  useEffect(() => {
    const surface = root.current
    const viewport = surface?.querySelector<HTMLElement>('[data-room-read-viewport]')
    if (!enabled || !surface || !viewport || typeof IntersectionObserver === 'undefined') return
    const controller = new AbortController()
    const signal =
      signalForOrgScope(currentOrgScope(), '/api/rooms', controller.signal) ?? controller.signal
    const intersecting = new Set<HTMLElement>()
    const watched = new Set<HTMLElement>()
    const dwell = new Map<HTMLElement, Seen>()
    const acknowledged = new WeakMap<HTMLElement, number>()
    const pending = new Map<string, Seen>()
    let sending = false
    let nextReport = 0
    let timer: number | undefined

    async function flush() {
      const anchor = pending.values().next().value
      if (!anchor || sending || signal.aborted) return
      sending = true
      try {
        const page = await readVisibleWindow(roomId, threadId, anchor, signal)
        const window = page.readWindow
        const covered = page.messages.filter((m) => pending.get(m.id)?.version === m.version)
        const observed = covered.flatMap((m) =>
          window?.rows[m.id] ? [{ messageId: m.id, proof: window.rows[m.id] }] : [],
        )
        if (window && observed.length)
          await acknowledgeVisibleRows(roomId, threadId, window.token, observed, signal)
        signal.throwIfAborted()
        for (const message of covered) pending.delete(message.id)
        // A row edited during the read needs a fresh dwell for its new version.
        if (pending.get(anchor.id) === anchor) pending.delete(anchor.id)
      } catch {
        // Reconsider still-visible rows after a transport failure or projection reset.
        for (const row of intersecting) acknowledged.delete(row)
        pending.clear()
      } finally {
        sending = false
      }
    }

    function active() {
      return (
        document.visibilityState === 'visible' &&
        document.hasFocus() &&
        surface?.contains(document.activeElement) &&
        !viewport?.closest('[data-room-restoring="true"]') &&
        !signal.aborted
      )
    }
    let layers: HTMLElement[] | undefined
    function sample() {
      if (!active()) {
        dwell.clear()
        return
      }
      const now = performance.now()
      const cursor = appliedCursor.current
      if (!cursor || !intersecting.size) return
      layers ??= floatingLayers()
      for (const row of intersecting) {
        const id = row.dataset.moldyMessageId
        const version = Number(row.dataset.moldyMessageVersion)
        if (!id || acknowledged.get(row) === version) continue
        if (
          !['posted', 'edited'].includes(row.dataset.moldyMessageState ?? '') ||
          !viewport ||
          !fullyVisible(row, viewport, layers)
        ) {
          dwell.delete(row)
          continue
        }
        const start = dwell.get(row)
        if (!start || start.id !== id || start.version !== version)
          dwell.set(row, { id, version, cursor, since: now })
        else if (now - start.since >= 300) {
          if (!pending.size) nextReport = now + 1000
          pending.set(id, start)
          acknowledged.set(row, version)
          dwell.delete(row)
        }
      }
      if (pending.size && now >= nextReport) {
        nextReport = now + 1000
        void flush()
      }
    }
    function focusChanged() {
      dwell.clear()
      window.clearInterval(timer)
      if (active()) timer = window.setInterval(sample, 100)
    }
    const observer = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          const row = e.target as HTMLElement
          if (e.isIntersecting && watched.has(row)) intersecting.add(row)
          else {
            intersecting.delete(row)
            dwell.delete(row)
          }
        }
      },
      { root: viewport },
    )
    function sync() {
      if (!viewport) return
      const rows = new Set(viewport.querySelectorAll<HTMLElement>(selector))
      for (const row of watched)
        if (!rows.has(row)) {
          observer.unobserve(row)
          watched.delete(row)
          intersecting.delete(row)
          dwell.delete(row)
        }
      for (const row of rows)
        if (!watched.has(row)) {
          watched.add(row)
          observer.observe(row)
        }
    }
    const layerChanges = new MutationObserver(() => {
      layers = undefined
    })
    layerChanges.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ['class', 'style', 'open', 'hidden'],
    })
    const mutations = new MutationObserver(sync)
    mutations.observe(viewport, { subtree: true, childList: true })
    const clearDwell = () => dwell.clear()
    viewport.addEventListener('room-view-settled', focusChanged, { signal })
    viewport.addEventListener('scroll', clearDwell, { signal, passive: true })
    document.addEventListener('visibilitychange', focusChanged, { signal })
    document.addEventListener('focusin', focusChanged, { signal })
    document.addEventListener('focusout', clearDwell, { signal })
    window.addEventListener('focus', focusChanged, { signal })
    window.addEventListener('blur', focusChanged, { signal })
    sync()
    focusChanged()
    return () => {
      controller.abort()
      window.clearInterval(timer)
      observer.disconnect()
      mutations.disconnect()
      layerChanges.disconnect()
      pending.clear()
    }
  }, [root, roomId, enabled, threadId])
}
