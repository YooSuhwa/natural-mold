'use client'
import { Button } from '@/components/ui/button'
import { ModelReconnect } from '@/components/model/model-reconnect'

import {
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type SyntheticEvent,
} from 'react'
import { useParams } from 'next/navigation'
import type { ToolCallMessagePartProps } from '@assistant-ui/react'
import { KeyRoundIcon } from 'lucide-react'
import { useFormatter, useLocale, useTranslations } from 'next-intl'
import {
  ConnectionActions,
  type ConnectionActionsProps,
} from '@/components/chat/connection/connection-actions'
import { useConnectionWaitActions } from '@/components/chat/connection/connection-wait-card'
import { useConnectionCopy } from '@/components/chat/connection/use-connection-copy'
import { useCheckpointConnectionWait } from '@/components/chat/connection/use-connection-waits'
import { LegacyAuthRequiredForm } from '@/components/chat/tool-ui/legacy-auth-required-card'
import {
  awaitsOtherSlots,
  awaitsOtherSlotsFor,
  isActiveConnectionWait,
} from '@/lib/chat/connection-wait'
import type { ConnectionWaitStore, TrackedConnectionWait } from '@/lib/chat/connection-wait-store'
import { useHiTL, type HiTLContextValue } from '@/lib/chat/hitl-context'
import { canRespondToAction, useApprovalGeneration } from '@/lib/chat/hitl-readiness'
import {
  authRequiredDecision,
  authRequiredItems,
  type AuthRequiredResponse,
} from '@/lib/chat/auth-required-interrupt'
import {
  connectionBodyKey,
  connectionReasonCopyKey,
  hasApiKeyItem,
  refusalStatusOf,
  sortConnectionRequirements,
  type ConnectionRequirement,
} from '@/lib/chat/connection-requirement'

interface AuthRequiredArgs {
  reason?: string
  items?: unknown
  attempt?: number
  hitl_action_index?: number
  hitl_interrupt_id?: string | null
}

export function AuthRequiredCard({
  args,
  result,
  status,
}: ToolCallMessagePartProps<AuthRequiredArgs, unknown>) {
  return (
    <AuthRequiredForm
      args={args}
      resolved={status.type === 'complete' || result !== undefined}
      checkpointWait
    />
  )
}

type ConnectionWaitBinding = {
  readonly store: ConnectionWaitStore
  readonly wait: TrackedConnectionWait
}

type AuthRequiredFormProps = Pick<ToolCallMessagePartProps<AuthRequiredArgs, unknown>, 'args'> & {
  allowConnections?: boolean
  resolved?: boolean
  checkpointWait?: boolean
}

export function AuthRequiredForm(props: AuthRequiredFormProps) {
  if (authRequiredItems(props.args).some((item) => item.hasConnection)) {
    return <ConnectionAuthRequiredForm {...props} />
  }
  if (props.checkpointWait && !props.resolved)
    return <LegacyCheckpointAuthRequiredForm {...props} />
  return (
    <LegacyAuthRequiredForm
      args={props.args}
      allowConnections={props.allowConnections}
      resolved={props.resolved}
    />
  )
}

function LegacyCheckpointAuthRequiredForm({ args, allowConnections }: AuthRequiredFormProps) {
  const waiting = useCheckpointConnectionWait()
  const attempt = typeof args?.attempt === 'number' ? args.attempt : undefined
  return (
    <LegacyAuthRequiredForm
      args={args}
      allowConnections={allowConnections}
      connectedSlot={
        !!waiting && awaitsOtherSlotsFor(waiting.wait, args?.hitl_interrupt_id, attempt)
      }
    />
  )
}

function ConnectionAuthRequiredForm({
  args,
  allowConnections = true,
  resolved = false,
  checkpointWait = false,
}: AuthRequiredFormProps) {
  const hitl = useHiTL()
  const generation = useApprovalGeneration(hitl)
  const waiting = useCheckpointConnectionWait()
  const routeAgentId = useParams<{ agentId?: string }>()?.agentId
  const agentId = allowConnections ? hitl?.agentId || routeAgentId : undefined
  return (
    <AuthRequiredAttempt
      key={JSON.stringify([
        agentId,
        allowConnections,
        args?.hitl_interrupt_id,
        args?.hitl_action_index,
        args?.attempt,
        generation,
      ])}
      args={args}
      resolved={resolved}
      agentId={agentId}
      allowConnections={allowConnections}
      hitl={hitl}
      connectionWait={checkpointWait && !resolved ? waiting : null}
    />
  )
}

function WaitingConnectionActions({
  waiting,
  onCanceling,
  onCancelFallback,
  ...actions
}: ConnectionActionsProps & {
  readonly waiting: ConnectionWaitBinding
  readonly onCanceling: (canceling: boolean) => void
  readonly onCancelFallback: () => void
}) {
  const { active, canceling, statusEvent, refusal, check, cancel } = useConnectionWaitActions(
    waiting.store,
    waiting.wait,
    { onCancelFallback },
  )
  return (
    <ConnectionActions
      {...actions}
      disabled={actions.disabled || !active || canceling}
      initialStatus={statusEvent.status}
      statusEvent={statusEvent}
      refusal={refusal}
      onCheck={check}
      onRetry={check}
      onCancel={() => {
        onCanceling(true)
        void cancel().finally(() => onCanceling(false))
      }}
    />
  )
}

function withoutConnectControls(req: ConnectionRequirement): ConnectionRequirement {
  return {
    ...req,
    resource: { ...req.resource, id: null },
    connect: { ...req.connect, credential_id: null, scope: null },
  }
}

function AuthRequiredAttempt({
  args,
  resolved,
  agentId,
  allowConnections,
  hitl,
  connectionWait,
}: Omit<AuthRequiredFormProps, 'checkpointWait'> & {
  agentId?: string
  hitl: HiTLContextValue | null
  connectionWait: ConnectionWaitBinding | null
}) {
  const copy = useConnectionCopy()
  const t = useTranslations('chat.connection')
  const format = useFormatter()
  const locale = useLocale()
  const [state, setState] = useState<'idle' | 'sending' | 'sent'>('idle')
  const [answered, setAnswered] = useState<AuthRequiredResponse | null>(null)
  const [canceling, setCanceling] = useState(false)
  const [failures, setFailures] = useState(0)
  const [open, setOpen] = useState<number | null>(null)
  const failed = failures > 0
  const requiresSlot = hitl?.canRespond !== undefined || hitl?.canRespondTo !== undefined
  const canRespond =
    !resolved && canRespondToAction(hitl, args) && (!requiresSlot || !!hitl?.registerDecision)
  const permission = useMemo(() => ({ canRespond }), [canRespond])
  const currentPermission = useRef<typeof permission | null>(null)
  const submitted = useRef(false)
  useLayoutEffect(() => {
    currentPermission.current = permission
    return () => {
      currentPermission.current = null
    }
  }, [permission])
  const attempt = typeof args?.attempt === 'number' ? args.attempt : undefined
  const askedAttempt = attempt ?? 1
  const parsed = useMemo(
    () => sortConnectionRequirements(authRequiredItems(args).map((item) => item.requirement)),
    [args],
  )
  const requirements = useMemo(
    () => (allowConnections ? parsed : parsed.map(withoutConnectControls)),
    [parsed, allowConnections],
  )

  function mayAct() {
    return (
      permission.canRespond &&
      currentPermission.current === permission &&
      !submitted.current &&
      canRespondToAction(hitl, args)
    )
  }

  function checkConnectionAction(event: SyntheticEvent) {
    if (mayAct()) return
    event.preventDefault()
    event.stopPropagation()
  }

  async function answer(response: AuthRequiredResponse, displayText: string) {
    if (!mayAct()) return
    submitted.current = true
    setState('sending')
    setAnswered(response)
    await decide(response, displayText)
  }

  async function decide(response: AuthRequiredResponse, displayText: string) {
    try {
      const decision = authRequiredDecision(response, attempt)
      if (typeof args?.hitl_action_index === 'number' && hitl?.registerDecision) {
        await hitl.registerDecision(
          args.hitl_action_index,
          decision,
          displayText,
          args.hitl_interrupt_id,
        )
      } else {
        await hitl?.onResumeDecisions([decision], displayText)
      }
      setState('sent')
    } catch {
      submitted.current = false
      setState('idle')
      setAnswered(null)
      setFailures((count) => count + 1)
    }
  }

  const recheckText = copy.secondary('recheck')
  const slotConnected =
    !!connectionWait &&
    !failed &&
    !canceling &&
    (!answered || answered === 'retry') &&
    awaitsOtherSlotsFor(connectionWait.wait, args?.hitl_interrupt_id, attempt)
  const registerConnectedSlot = useEffectEvent(() => {
    if (!mayAct()) return
    submitted.current = true
    void decide('retry', recheckText)
  })
  useEffect(() => {
    if (slotConnected && canRespond) registerConnectedSlot()
  }, [slotConnected, canRespond])
  const canceled = connectionWait?.wait.status === 'canceled' && connectionWait.wait.seenActive
  const resourceNames = requirements.map((req) => req.resource.name)
  const names =
    locale === 'ko' ? resourceNames.join(', ') : format.list(resourceNames, { type: 'conjunction' })
  const [first] = requirements
  const multi = requirements.length > 1
  const done = resolved || state === 'sent'
  const shownOpen = done ? null : open
  const modelText = useTranslations('model.connection')
  const image =
    !multi &&
    first?.resource.type === 'skill' &&
    first.resource.name === 'image-generation' &&
    first.fixable_by === 'me' &&
    first.resource.id
  const title = canceled
    ? copy.endedTitle('canceled')
    : image
      ? modelText('blocked')
      : !first
        ? t('status.sharedRecord')
        : !multi
          ? copy.title(connectionReasonCopyKey(first, 'inrun'), first.resource.name)
          : shownOpen === 0
            ? copy.multiConnectedTitle()
            : copy.multiTitle(shownOpen ?? requirements.length)
  const body = canceled
    ? copy.endedBody('canceled')
    : image
      ? modelText('imageHelp')
      : first && !multi
        ? copy.body(connectionBodyKey(first, 'inrun'), first.resource.name)
        : null
  const waiting =
    connectionWait &&
    (isActiveConnectionWait(connectionWait.wait) ||
      (connectionWait.wait.status === 'released' &&
        (!awaitsOtherSlots(connectionWait.wait) || slotConnected)))
      ? connectionWait
      : null

  return (
    <section
      aria-label={title}
      className="moldy-chat-card moldy-status-warn w-full overflow-hidden border border-border bg-card text-foreground wrap-anywhere"
    >
      <div className="flex items-center gap-2 border-b border-border/60 px-4 py-3">
        <KeyRoundIcon className="moldy-status-icon size-4 shrink-0" />
        <h3 className="min-w-0 flex-1 text-sm font-medium break-keep">{title}</h3>
      </div>
      <div className="space-y-3 p-4 text-sm">
        {body && <p className="text-muted-foreground break-keep">{body}</p>}
        {!canceled && first && !multi && hasApiKeyItem(requirements) && (
          <p className="text-muted-foreground break-keep">{copy.apiKeyWarning()}</p>
        )}
        {!canceled && failed && !resolved && (
          <p role="alert" className="text-xs text-destructive break-keep">
            {copy.status('resumeFailed', names)}
          </p>
        )}
        {canceled ? null : done ? (
          <p role="status" className="text-xs text-muted-foreground break-keep">
            {answered === 'skip' && !resolved
              ? copy.status('skipping', names)
              : copy.status('sent', names)}
          </p>
        ) : (
          <div onClickCapture={checkConnectionAction} onSubmitCapture={checkConnectionAction}>
            {image && !waiting ? (
              <div className="flex flex-wrap gap-2">
                <ModelReconnect
                  agentId={agentId}
                  skillId={image}
                  disabled={!canRespond || state === 'sending'}
                />
                <Button
                  type="button"
                  size="sm"
                  disabled={!canRespond || state === 'sending'}
                  onClick={() => void answer('retry', modelText('retry'))}
                >
                  {modelText('retry')}
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={!canRespond || state === 'sending'}
                  onClick={() => void answer('skip', copy.secondary('skip'))}
                >
                  {copy.secondary('skip')}
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={!canRespond || state === 'sending'}
                  onClick={() => void answer('cancel', copy.secondary('cancel'))}
                >
                  {copy.secondary('cancel')}
                </Button>
              </div>
            ) : waiting ? (
              <WaitingConnectionActions
                key={failures}
                waiting={waiting}
                requirements={requirements}
                surface="inrun"
                agentId={agentId}
                disabled={!canRespond || state === 'sending'}
                canContinue={mayAct}
                initiallyAttempted
                onOpenCountChange={setOpen}
                onSkip={() => void answer('skip', copy.secondary('skip'))}
                onCanceling={setCanceling}
                onCancelFallback={() => void answer('cancel', copy.secondary('cancel'))}
              />
            ) : (
              <ConnectionActions
                key={failures}
                requirements={requirements}
                surface="inrun"
                agentId={agentId}
                disabled={!canRespond || state === 'sending'}
                canContinue={mayAct}
                initiallyAttempted={askedAttempt > 1 || failed}
                initialStatus={askedAttempt > 1 && !failed ? refusalStatusOf(parsed) : null}
                onOpenCountChange={setOpen}
                onItemDone={agentId ? undefined : () => void answer('retry', recheckText)}
                onAllDone={() => void answer('retry', recheckText)}
                onRecheck={() => void answer('retry', recheckText)}
                onRetry={() => void answer('retry', copy.secondary('retry'))}
                onSkip={() => void answer('skip', copy.secondary('skip'))}
                onCancel={() => void answer('cancel', copy.secondary('cancel'))}
              />
            )}
          </div>
        )}
      </div>
    </section>
  )
}
