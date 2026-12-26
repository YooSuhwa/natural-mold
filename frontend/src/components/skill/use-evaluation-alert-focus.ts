'use client'

import { useLayoutEffect, useRef } from 'react'

export function useEvaluationAlertFocus(message: string | null | undefined) {
  const alert = useRef<HTMLParagraphElement>(null)
  useLayoutEffect(() => {
    const notice = alert.current
    if (!message || !notice) return
    const { activeElement, body } = notice.ownerDocument
    if (
      !activeElement ||
      activeElement === body ||
      activeElement.matches(':disabled, [aria-disabled="true"]')
    ) {
      notice.focus()
      if (notice.ownerDocument.activeElement === notice) {
        notice.scrollIntoView({ block: 'nearest', inline: 'nearest' })
      }
    }
  }, [message])
  return alert
}
