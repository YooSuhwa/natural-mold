'use client'

import { useLayoutEffect, useRef, type RefObject } from 'react'

export function useEvaluationAlertFocus(
  message: string | null | undefined,
  submittedButton?: RefObject<HTMLButtonElement | null>,
) {
  const alert = useRef<HTMLParagraphElement>(null)
  useLayoutEffect(() => {
    const notice = alert.current
    if (!message || !notice) return
    const { activeElement, body } = notice.ownerDocument
    if (
      !activeElement ||
      activeElement === body ||
      activeElement === submittedButton?.current ||
      activeElement.matches(':disabled, [aria-disabled="true"]')
    ) {
      notice.focus()
      if (notice.ownerDocument.activeElement === notice) {
        notice.scrollIntoView({ block: 'nearest', inline: 'nearest' })
      }
    }
  }, [message, submittedButton])
  return alert
}
