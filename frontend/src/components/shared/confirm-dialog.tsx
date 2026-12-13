'use client'

import { useCallback, useLayoutEffect, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { DeleteConfirmDialog } from './delete-confirm-dialog'

interface Question {
  title: string
  confirmLabel: string
}

// Keep the decision at the call site. A second request must never replace the
// pending target, and leaving its scope cancels the outstanding promise.
export function useConfirmDialog(scope?: string | null) {
  const t = useTranslations('common')
  const [question, setQuestion] = useState<Question | null>(null)
  const pending = useRef<((accepted: boolean) => void) | null>(null)
  const finish = useCallback((accepted: boolean) => {
    const resolve = pending.current
    pending.current = null
    if (!resolve) return
    setQuestion(null)
    resolve(accepted)
  }, [])

  useLayoutEffect(() => () => finish(false), [scope, finish])

  const ask = useCallback(
    (title: string, confirmLabel?: string) => {
      if (pending.current) return Promise.resolve(false)
      return new Promise<boolean>((resolve) => {
        pending.current = resolve
        setQuestion({ title, confirmLabel: confirmLabel ?? t('discardChanges') })
      })
    },
    [t],
  )

  const dialog = question && (
    <DeleteConfirmDialog
      {...question}
      destructive={false}
      open
      onOpenChange={(open) => {
        if (!open) finish(false)
      }}
      onConfirm={() => finish(true)}
    />
  )
  return { ask, dialog }
}
