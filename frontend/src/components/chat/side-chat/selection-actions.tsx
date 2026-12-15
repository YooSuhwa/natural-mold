'use client'

import { useEffect, useMemo, useState, type RefObject } from 'react'
import { MessageSquarePlusIcon, QuoteIcon, SparklesIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { Popover, PopoverContent, PopoverTitle } from '@/components/ui/popover'
import { Button } from '@/components/ui/button'
import { readDocumentQuote, type DocumentQuote } from './document-quote'
import { readQuoteSelection, type QuoteSelection } from './quote-selection'
import { useSideChat } from './side-chat-context'

export function SelectionActions({
  rootRef,
}: {
  readonly rootRef: RefObject<HTMLDivElement | null>
}) {
  const t = useTranslations('chat.sideChat')
  const workspace = useSideChat()
  const [selection, setSelection] = useState<QuoteSelection | DocumentQuote | null>(null)
  const anchor = useMemo(
    () =>
      selection
        ? {
            getBoundingClientRect: () => selection.rect,
            contextElement: selection.source,
          }
        : null,
    [selection],
  )

  useEffect(() => {
    const inspect = () => {
      if (rootRef.current)
        setSelection(
          readQuoteSelection(rootRef.current, window.getSelection(), workspace?.sideId) ??
            readDocumentQuote(rootRef.current, window.getSelection(), workspace?.mainId, (page) =>
              t('documentPage', { page }),
            ),
        )
    }
    let pending = 0
    const dismiss = () => {
      window.cancelAnimationFrame(pending)
      setSelection(null)
    }
    const afterSelection = (event: Event) => {
      if (event instanceof KeyboardEvent && event.key === 'Escape') return dismiss()
      if (event.target instanceof Element && event.target.closest('[data-selection-actions]'))
        return
      window.cancelAnimationFrame(pending)
      pending = window.requestAnimationFrame(inspect)
    }
    document.addEventListener('mouseup', afterSelection)
    document.addEventListener('keyup', afterSelection)
    document.addEventListener('touchend', afterSelection)
    document.addEventListener('scroll', dismiss, true)
    window.addEventListener('resize', dismiss)
    return () => {
      window.cancelAnimationFrame(pending)
      document.removeEventListener('mouseup', afterSelection)
      document.removeEventListener('keyup', afterSelection)
      document.removeEventListener('touchend', afterSelection)
      document.removeEventListener('scroll', dismiss, true)
      window.removeEventListener('resize', dismiss)
    }
  }, [rootRef, workspace?.sideId, workspace?.mainId, t])

  if (!workspace?.mainId || !selection) return null
  const send = (target: 'main' | 'side', prompt?: string) => {
    if ('excerpt' in selection) {
      if (
        !selection.source.isConnected ||
        selection.source.dataset.documentVersion !== selection.reference.version_id ||
        selection.source.dataset.documentChat !== workspace.mainId
      ) {
        setSelection(null)
        return
      }
      workspace.deliver({ target, reference: selection.reference, excerpt: selection.excerpt })
    } else workspace.deliver({ target, reference: selection.reference, prompt })
    if (target === 'main' && window.matchMedia('(max-width: 1279px)').matches) workspace.close()
    window.getSelection()?.removeAllRanges()
    setSelection(null)
  }
  return (
    <Popover
      open
      onOpenChange={(open) => {
        if (!open) setSelection(null)
      }}
    >
      <PopoverContent
        anchor={anchor}
        align="center"
        initialFocus={false}
        finalFocus={false}
        side="top"
        className="flex w-fit flex-wrap items-center justify-center gap-0.5 p-1"
        onMouseDown={(event) => event.preventDefault()}
        data-selection-actions=""
        data-testid="chat-selection-actions"
      >
        <PopoverTitle className="sr-only">{t('selectionActions')}</PopoverTitle>
        <Button size="sm" variant="ghost" onClick={() => send('main')}>
          <QuoteIcon className="size-3.5" />
          {t('addToChat')}
        </Button>
        {!('excerpt' in selection) && (
          <Button size="sm" variant="ghost" onClick={() => send('side', t('explainPrompt'))}>
            <SparklesIcon className="size-3.5" />
            {t('explain')}
          </Button>
        )}
        <Button size="sm" variant="ghost" onClick={() => send('side')}>
          <MessageSquarePlusIcon className="size-3.5" />
          {t('askSide')}
        </Button>
      </PopoverContent>
    </Popover>
  )
}
