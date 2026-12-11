'use client'

import { createContext, useCallback, useContext, useRef, useState, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import type { PartialModelOutput } from '@/lib/chat/partial-model-output'
import type { ChatCommandActions } from '@/lib/chat/commands/chat-command-types'
import { conversationGateFailureFromError } from '@/lib/chat-runs/conversation-gate-error'
import { connectionRequirementsOf } from '@/lib/chat/connection-requirement'

type RetryAction = ChatCommandActions['retryLastFailedInput']

export interface FailedMessageRetryContextValue {
  readonly failedRunId?: string
  readonly partialOutput?: PartialModelOutput | null
  readonly retryAction: RetryAction
}

type FailedMessageRetryResolution =
  | { readonly kind: 'legacy' }
  | { readonly kind: 'unavailable' }
  | { readonly kind: 'partial'; readonly output: PartialModelOutput }
  | { readonly kind: 'available'; readonly retryAction: NonNullable<RetryAction> }

const FailedMessageRetryContext = createContext<FailedMessageRetryContextValue | null>(null)

export function FailedMessageRetryProvider({
  children,
  value,
}: {
  readonly children: ReactNode
  readonly value: FailedMessageRetryContextValue
}) {
  return (
    <FailedMessageRetryContext.Provider value={value}>
      {children}
    </FailedMessageRetryContext.Provider>
  )
}

export function failedRunIdFromTerminalMessageId(
  messageId: string | undefined,
): string | undefined {
  const prefix = 'moldy-failed-'
  if (!messageId?.startsWith(prefix)) return undefined
  const runId = messageId.slice(prefix.length)
  return runId || undefined
}

export function useFailedMessageRetryAction(
  messageId: string | undefined,
): FailedMessageRetryResolution {
  const context = useContext(FailedMessageRetryContext)
  if (!context) return { kind: 'legacy' }
  const failedRunId = failedRunIdFromTerminalMessageId(messageId)
  if (!failedRunId || failedRunId !== context.failedRunId) {
    return { kind: 'unavailable' }
  }
  if (context.partialOutput !== undefined) {
    return context.partialOutput
      ? { kind: 'partial', output: context.partialOutput }
      : { kind: 'unavailable' }
  }
  return context.retryAction
    ? { kind: 'available', retryAction: context.retryAction }
    : { kind: 'unavailable' }
}

/**
 * Reports a failed retry with a toast. A connection error gets no toast: the connection card
 * of that error explains it.
 */
export function useFailedRetryErrorToast(): (error: unknown) => void {
  const t = useTranslations('chat.page')
  return useCallback(
    (error: unknown) => {
      if (connectionRequirementsOf(error).length > 0) return
      const gate = conversationGateFailureFromError(error)
      toast.error(gate ? t(`recovery.${gate.notice}`) : t('runFailed'))
    },
    [t],
  )
}

export function FailedMessageRetryButton({
  children,
  className,
  label,
  messageId,
}: {
  readonly children: ReactNode
  readonly className?: string
  readonly label: string
  readonly messageId: string | undefined
}) {
  const resolution = useFailedMessageRetryAction(messageId)
  const reportError = useFailedRetryErrorToast()
  const submittingRef = useRef(false)
  const [isSubmitting, setIsSubmitting] = useState(false)
  const retryAction = resolution.kind === 'available' ? resolution.retryAction : undefined
  const retry = useCallback(async () => {
    if (!retryAction || submittingRef.current) return
    submittingRef.current = true
    setIsSubmitting(true)
    try {
      await retryAction.execute(retryAction.failedInputId)
    } catch (error) {
      reportError(error)
    } finally {
      submittingRef.current = false
      setIsSubmitting(false)
    }
  }, [reportError, retryAction])

  if (!retryAction) return null
  return (
    <button
      type="button"
      className={className}
      aria-label={label}
      title={label}
      disabled={isSubmitting}
      onClick={() => void retry()}
    >
      {children}
    </button>
  )
}
