import { useEffect, type RefObject } from 'react'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'

export function useOriginalMessage(
  viewport: RefObject<HTMLDivElement | null>,
  conversation: string | undefined,
  loadOlder?: (all?: boolean) => Promise<boolean>,
) {
  useEffect(() => {
    const root = viewport.current
    if (!conversation || !root || !location.pathname.endsWith('/conversations/' + conversation))
      return
    const target = /^#message=([a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12})$/i.exec(location.hash)?.[1]
    if (!target) return
    const scope = currentOrgScope()
    const href = location.href
    let stopped = false
    let frame = 0
    const current = () =>
      !stopped && root.isConnected && location.href === href && isOrgScopeCurrent(scope)
    const locate = async () => {
      if (!current()) return
      const item = root.querySelector<HTMLElement>(
        `[data-moldy-message-role="user"][data-moldy-message-id="${target}"], [data-moldy-message-role="user"][data-moldy-wire-message-id="${target}"]`,
      )
      if (item) {
        item.tabIndex = -1
        item.focus({ preventScroll: true })
        item.scrollIntoView({ block: 'center' })
        stopped = true
        return
      }
      if (loadOlder && (await loadOlder()) && current()) {
        frame = requestAnimationFrame(locate)
      }
    }
    frame = requestAnimationFrame(locate)
    return () => {
      stopped = true
      cancelAnimationFrame(frame)
    }
  }, [conversation, viewport, loadOlder])
}
