'use client'

import { useCallback, useSyncExternalStore } from 'react'
import { MessageSquareIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { cn } from '@/lib/utils'

const HIGHLIGHT_MS = 1500

function findMessageAnchor(messageId: string): HTMLElement | null {
  if (typeof document === 'undefined') return null
  const escaped =
    typeof CSS !== 'undefined' && typeof CSS.escape === 'function'
      ? CSS.escape(messageId)
      : messageId.replace(/["\\]/g, '\\$&')
  const el = document.querySelector(
    `[data-moldy-message-id="${escaped}"], [data-moldy-wire-message-id="${escaped}"]`,
  )
  return el instanceof HTMLElement ? el : null
}

export function messageAnchorExists(messageId: string): boolean {
  return findMessageAnchor(messageId) !== null
}

export function jumpToMessage(messageId: string): boolean {
  const el = findMessageAnchor(messageId)
  if (!el) return false
  el.scrollIntoView({ block: 'center', behavior: 'smooth' })
  el.classList.add('moldy-jump-highlight')
  window.setTimeout(() => el.classList.remove('moldy-jump-highlight'), HIGHLIGHT_MS)
  return true
}

const anchorListeners = new Set<() => void>()
let anchorObserver: MutationObserver | null = null
let anchorNotifyScheduled = false

function flushAnchorListeners(): void {
  anchorNotifyScheduled = false
  for (const listener of anchorListeners) listener()
}

function scheduleAnchorNotify(): void {
  if (anchorNotifyScheduled) return
  anchorNotifyScheduled = true
  if (typeof requestAnimationFrame === 'function') requestAnimationFrame(flushAnchorListeners)
  else flushAnchorListeners()
}

function subscribeAnchors(onStoreChange: () => void): () => void {
  if (typeof MutationObserver === 'undefined' || typeof document === 'undefined') return () => {}
  anchorListeners.add(onStoreChange)
  if (!anchorObserver) {
    anchorObserver = new MutationObserver(scheduleAnchorNotify)
    anchorObserver.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ['data-moldy-message-id', 'data-moldy-wire-message-id'],
    })
  }
  return () => {
    anchorListeners.delete(onStoreChange)
    if (anchorListeners.size === 0 && anchorObserver) {
      anchorObserver.disconnect()
      anchorObserver = null
    }
  }
}

function useMessageInLoadedPage(messageId: string | null | undefined): boolean {
  const getSnapshot = useCallback(
    () => (messageId ? messageAnchorExists(messageId) : false),
    [messageId],
  )
  return useSyncExternalStore(subscribeAnchors, getSnapshot, () => false)
}

export function JumpToMessageButton({
  messageId,
  className,
}: {
  messageId: string | null | undefined
  className?: string
}) {
  const t = useTranslations('chat.files')
  const inLoadedPage = useMessageInLoadedPage(messageId)

  if (!messageId) return null

  if (!inLoadedPage) {
    return (
      <span
        className={cn(
          'inline-flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-xs text-muted-foreground/70',
          className,
        )}
        title={t('notInLoaded')}
        aria-disabled="true"
      >
        <MessageSquareIcon className="size-3.5" aria-hidden />
        {t('notInLoaded')}
      </span>
    )
  }

  return (
    <button
      type="button"
      onClick={() => jumpToMessage(messageId)}
      className={cn(
        'inline-flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground',
        'focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring',
        className,
      )}
    >
      <MessageSquareIcon className="size-3.5" aria-hidden />
      {t('jumpToMessage')}
    </button>
  )
}
