'use client'
import { type ComposerState, useAui, useAuiState } from '@assistant-ui/react'
import { requestThreadComposerFocus } from './composer-focus'
import { ModelReconnect } from '@/components/model/model-reconnect'

import { createContext, useCallback, useContext, useRef, useState, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import type { LocalSendFailure } from '@/lib/ag-ui/moldy-agent'
import { Button } from '@/components/ui/button'
import { ApiError } from '@/lib/api/client'

function hasDraft(composer: Pick<ComposerState, 'isEmpty' | 'text' | 'attachments' | 'runConfig'>) {
  return Boolean(
    !composer.isEmpty ||
    composer.text ||
    composer.attachments.length ||
    composer.runConfig.custom?.moldy_refs,
  )
}

export function BlockedMainEdit({
  text,
  reason,
  disabled,
  dismiss,
}: {
  text: string
  reason: 'gate' | 'budget' | 'limit'
  disabled: boolean
  dismiss: () => void
}) {
  const t = useTranslations('chat.input')
  const notice = useTranslations('chat.page.recovery')
  const aui = useAui()
  const occupied = useAuiState(({ composer }) => hasDraft(composer))
  return (
    <div data-send-recovery className="flex flex-wrap items-center gap-2 px-3 py-1 text-sm">
      {reason !== 'budget' && (
        <p role="status" className="text-muted-foreground">
          {reason === 'gate' ? notice('gate_blocked') : t('mainDraftLimit')}
        </p>
      )}
      <Button
        type="button"
        size="sm"
        variant="outline"
        disabled={disabled || occupied}
        onClick={() => {
          if (hasDraft(aui.composer.getState())) return
          aui.composer.setText(text)
          dismiss()
          requestThreadComposerFocus()
        }}
      >
        {reason === 'gate' ? t('editBlockedMessage') : t('editUnsentMessage')}
      </Button>
      <Button type="button" size="sm" variant="ghost" onClick={dismiss}>
        {t('mainDraftDiscard')}
      </Button>
    </div>
  )
}

const SEND_ISSUES = {
  credential: 'missingKey',
  connection: 'unconfirmedSend',
  keys: 'keysUnavailableSend',
} as const

export function LocalSendIssue({
  agentId,
  failure,
  disabled,
  showText,
  setBusy,
  dismiss,
  refresh,
}: {
  agentId?: string
  failure: LocalSendFailure
  disabled: boolean
  showText: boolean
  setBusy: (value: boolean) => void
  dismiss: () => void
  refresh: () => void
}) {
  const t = useTranslations('chat.page')
  const lock = useRef(false)
  const [reason, setReason] = useState(failure.reason)
  const retry = async () => {
    if (disabled || lock.current) return
    lock.current = true
    setBusy(true)
    try {
      await failure.retry()
      dismiss()
    } catch (error) {
      const gate = conversationGateFailureFromError(error)
      if (gate || (error instanceof ApiError && [401, 403, 404].includes(error.status))) {
        dismiss()
        toast.error(gate ? t(`recovery.${gate.notice}`) : t('runFailed'))
      } else {
        const code = error instanceof ApiError ? error.code : undefined
        setReason(
          code === 'llm_credential_required'
            ? 'credential'
            : code === KEYS_UNAVAILABLE
              ? 'keys'
              : 'connection',
        )
        lock.current = false
      }
    } finally {
      refresh()
      setBusy(false)
    }
  }
  return (
    <section
      data-send-recovery
      aria-label={t('unsent')}
      className="mb-2 space-y-2 rounded-lg border border-border bg-card p-3 text-sm"
    >
      {showText && failure.text && (
        <p className="max-h-24 overflow-auto whitespace-pre-wrap wrap-anywhere">{failure.text}</p>
      )}
      <p role="status">{t(SEND_ISSUES[reason])}</p>
      <div className="flex flex-wrap items-center gap-2">
        {reason === 'credential' && <ModelReconnect agentId={agentId} disabled={disabled} />}
        {reason === 'credential' && (
          <a
            className="text-primary-strong-text underline"
            href="/settings/credentials"
            target="_blank"
            rel="noopener noreferrer"
          >
            {t('addKey')}
          </a>
        )}
        <Button type="button" size="sm" disabled={disabled} onClick={() => void retry()}>
          {t('retryMessage')}
        </Button>
        <Button type="button" variant="ghost" size="sm" disabled={disabled} onClick={dismiss}>
          {t('dismissMessage')}
        </Button>
      </div>
    </section>
  )
}
import { canRetryPartialOutput, type PartialModelOutput } from '@/lib/chat/partial-model-output'
import type { ChatCommandActions } from '@/lib/chat/commands/chat-command-types'
import {
  conversationGateFailureFromError,
  KEYS_UNAVAILABLE,
} from '@/lib/chat-runs/conversation-gate-error'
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
  | {
      readonly kind: 'partial'
      readonly output: PartialModelOutput
      readonly retryAction: RetryAction
    }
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
      ? {
          kind: 'partial',
          output: context.partialOutput,
          retryAction: canRetryPartialOutput(context.partialOutput)
            ? context.retryAction
            : undefined,
        }
      : { kind: 'unavailable' }
  }
  return context.retryAction
    ? { kind: 'available', retryAction: context.retryAction }
    : { kind: 'unavailable' }
}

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
  const retryAction = 'retryAction' in resolution ? resolution.retryAction : undefined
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
