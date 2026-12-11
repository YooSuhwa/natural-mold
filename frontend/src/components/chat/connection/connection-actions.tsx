'use client'

import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Loader2Icon } from 'lucide-react'

import { CredentialBindingDialog } from '@/components/readiness/credential-binding-dialog'
import { watchWindowClosed } from '@/lib/browser/window-open'
import {
  bindingTargetOf,
  connectionCompletionStatus,
  connectionPrimaryAction,
  connectionReasonCopyKey,
  connectionRecheckOutcome,
  connectionRequirementKey,
  hasApiKeyItem,
  skippedItemKind,
  sortConnectionRequirements,
  type ConnectionPrimaryAction,
  type ConnectionRequirement,
  type ConnectionSurface,
} from '@/lib/chat/connection-requirement'
import {
  openOAuthPopup,
  useOAuthAuthorize,
  useOAuthCompletion,
} from '@/lib/hooks/use-oauth-completion'
import { cn } from '@/lib/utils'

import { useConnectionCopy, type ConnectionStatus } from './use-connection-copy'
import { useConnectionReadinessCheck } from './use-connection-readiness'

export interface ConnectionActionsProps {
  readonly requirements: readonly ConnectionRequirement[]
  readonly surface: ConnectionSurface
  readonly agentId: string | null | undefined
  readonly disabled?: boolean
  /** Checked before every action and callback; `false` makes the card inert (stale slot). */
  readonly canContinue?: () => boolean
  /** Replaces the card's own status line when set; `null` hides it. */
  readonly status?: ConnectionStatus | null
  /** The status line at mount; any later status of the card (popup, dialog, check) replaces it. */
  readonly initialStatus?: ConnectionStatus | null
  /** The card follows an earlier connection attempt, so "다시 확인" shows from the start. */
  readonly initiallyAttempted?: boolean
  /** One item's connect flow finished (OAuth completion, binding saved, key saved). */
  readonly onItemDone?: (requirement: ConnectionRequirement) => void
  /** Every gating item is verified connected. Called at most once per mount. */
  readonly onAllDone?: () => void
  /**
   * "다시 확인" found nothing still missing and only items without a resource id are left
   * unverified (decision 2): re-run once and let the server decide. Without it the card shows a
   * check-failed status.
   */
  readonly onRecheck?: () => void
  /** "다시 시도" of a transient item. */
  readonly onRetry?: () => void
  readonly onCancel?: () => void
  /** "연결 없이 계속" (in-run cards). */
  readonly onSkip?: () => void
}

const CONNECT_ACTIONS = new Set<ConnectionPrimaryAction>([
  'oauth',
  'oauthReconnect',
  'oauthScope',
  'binding',
  'apiKey',
])

const buttonBase =
  'flex items-center gap-1.5 rounded-full px-4 py-2 text-xs font-medium transition-[background-color,color,opacity] disabled:cursor-not-allowed disabled:opacity-60'
const primaryButton = 'bg-primary text-primary-foreground hover:bg-primary/90'
const secondaryButton = 'bg-muted text-foreground hover:bg-muted/80'

/**
 * Buttons and status line of a connection card, shared by the start-stage, failed-run,
 * in-run and skipped cards. Surfaces talk to it only through callbacks.
 */
export function ConnectionActions({
  requirements,
  surface,
  agentId,
  disabled = false,
  canContinue,
  status,
  initialStatus = null,
  initiallyAttempted = false,
  onItemDone,
  onAllDone,
  onRecheck,
  onRetry,
  onCancel,
  onSkip,
}: ConnectionActionsProps) {
  const copy = useConnectionCopy()
  const { check, definitionKey } = useConnectionReadinessCheck(agentId)
  const items = useMemo(() => sortConnectionRequirements(requirements), [requirements])
  const [localStatus, setLocalStatus] = useState<ConnectionStatus | null>(initialStatus)
  const [attempted, setAttempted] = useState(initiallyAttempted)
  const [completed, setCompleted] = useState<ReadonlySet<number>>(() => new Set())
  const [allDone, setAllDone] = useState(false)
  const completedRef = useRef(new Set<number>())
  const allDoneRef = useRef(false)
  const checkSeq = useRef(0)
  const mounted = useRef(true)
  // One OAuth window per card: a new start replaces the previous item's watcher and spinner.
  const [activeOAuth, setActiveOAuth] = useState<number | null>(null)
  const [oauthSlot] = useState(createOAuthSlot)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      oauthSlot.stop()
    }
  }, [oauthSlot])

  const continues = surface !== 'skipped' && surface !== 'noContinue'
  const live = () => mounted.current && canContinue?.() !== false
  const actions = items.map(connectionPrimaryAction)
  const rows = items.length > 1 || surface === 'skipped'
  const shownStatus = status === undefined ? localStatus : status

  async function verify(trigger: 'completion' | 'recheck', index?: number) {
    const seq = ++checkSeq.current
    setLocalStatus('checking')
    const verdict = await check(items, { surface, completed: completedRef.current })
    if (seq !== checkSeq.current || !live()) return
    if (verdict.ready) {
      setLocalStatus('connected')
      if (!allDoneRef.current) {
        allDoneRef.current = true
        setAllDone(true)
        onAllDone?.()
      }
      return
    }
    if (trigger === 'recheck') {
      const outcome = connectionRecheckOutcome(verdict, !!onRecheck)
      if (outcome === 'rerun') onRecheck?.()
      else setLocalStatus(outcome)
      return
    }
    const own = index === undefined ? undefined : items[index]
    setLocalStatus(own ? connectionCompletionStatus(own, verdict) : null)
  }

  function complete(index: number) {
    if (!live()) return
    completedRef.current.add(index)
    setCompleted(new Set(completedRef.current))
    onItemDone?.(items[index])
    if (continues) void verify('completion', index)
    else setLocalStatus(null)
  }

  function connectButton(req: ConnectionRequirement, index: number, emphasized: boolean) {
    const action = actions[index]
    if (!CONNECT_ACTIONS.has(action)) return null
    const label = copy.primary(action, req.resource.name)
    if (action === 'binding' || action === 'apiKey') {
      const target = bindingTargetOf(req)
      if (!target) return null
      return (
        <ConnectionDialogButton
          label={label}
          disabled={disabled}
          emphasized={emphasized}
          canContinue={live}
          target={target}
          resolveDefinitionKey={() => definitionKey(req)}
          create={action === 'apiKey'}
          notice={action === 'apiKey' ? copy.apiKeyWarning() : undefined}
          onAttempt={() => setAttempted(true)}
          onStatus={(next) => {
            if (live()) setLocalStatus(next)
          }}
          onCompleted={() => complete(index)}
        />
      )
    }
    return (
      <ConnectionOAuthButton
        label={label}
        disabled={disabled}
        emphasized={emphasized}
        canContinue={live}
        credentialId={req.connect.credential_id ?? ''}
        scope={req.connect.scope}
        active={activeOAuth === index}
        slot={oauthSlot}
        onActivate={() => setActiveOAuth(index)}
        onAttempt={() => setAttempted(true)}
        onStatus={(next) => {
          if (live()) setLocalStatus(next)
        }}
        onCompleted={() => complete(index)}
      />
    )
  }

  const everyRecheck = actions.every((action) => action === 'recheck')
  const everyRetry = actions.every((action) => action === 'retry')
  const showRecheck =
    continues && !allDone && (attempted || actions.some((action) => action === 'recheck'))
  const showRetry = continues && !!onRetry && actions.some((action) => action === 'retry')
  const single = rows || items.length === 0 ? null : connectButton(items[0], 0, true)
  // Single-item cards put the key warning after their body; lists put it under the list.
  const listKeyWarning = rows && hasApiKeyItem(items)

  return (
    <div className="space-y-3">
      {rows && (
        <ul className="space-y-2">
          {items.map((req, index) => (
            <li
              key={connectionRequirementKey(req, index)}
              className="flex flex-wrap items-center justify-between gap-2"
            >
              <ConnectionRowText req={req} surface={surface} done={completed.has(index)} />
              {!(surface === 'skipped' && completed.has(index)) &&
                (surface !== 'skipped' || skippedItemKind(req) === 'connect') &&
                connectButton(req, index, false)}
            </li>
          ))}
        </ul>
      )}
      {listKeyWarning && (
        <p className="text-xs text-muted-foreground break-keep">{copy.apiKeyWarning()}</p>
      )}
      {shownStatus && (
        <p role="status" className="text-xs text-muted-foreground break-keep">
          {copy.status(shownStatus, items[0]?.resource.name ?? '')}
        </p>
      )}
      {(single || showRecheck || showRetry || onSkip || (onCancel && surface !== 'skipped')) && (
        <div className="flex flex-wrap justify-end gap-2">
          {single}
          {showRetry && (
            <button
              type="button"
              disabled={disabled}
              onClick={() => {
                if (!live()) return
                setLocalStatus('retrying')
                onRetry?.()
              }}
              className={cn(buttonBase, everyRetry ? primaryButton : secondaryButton)}
            >
              {copy.secondary('retry')}
            </button>
          )}
          {showRecheck && (
            <button
              type="button"
              disabled={disabled || shownStatus === 'checking'}
              onClick={() => {
                if (live()) void verify('recheck')
              }}
              className={cn(buttonBase, everyRecheck ? primaryButton : secondaryButton)}
            >
              {shownStatus === 'checking' && <Loader2Icon className="size-3 animate-spin" />}
              {copy.secondary('recheck')}
            </button>
          )}
          {onSkip && (
            <button
              type="button"
              disabled={disabled}
              onClick={() => {
                if (live()) onSkip()
              }}
              className={cn(buttonBase, secondaryButton)}
            >
              {copy.secondary('skip')}
            </button>
          )}
          {onCancel && surface !== 'skipped' && (
            <button
              type="button"
              disabled={disabled}
              onClick={() => {
                if (live()) onCancel()
              }}
              className={cn(buttonBase, secondaryButton)}
            >
              {copy.secondary('cancel')}
            </button>
          )}
        </div>
      )}
    </div>
  )
}

function ConnectionRowText({
  req,
  surface,
  done,
}: {
  readonly req: ConnectionRequirement
  readonly surface: ConnectionSurface
  readonly done: boolean
}) {
  const copy = useConnectionCopy()
  let text: ReactNode
  if (surface === 'skipped') {
    const kind = skippedItemKind(req)
    if (done) text = copy.skippedConnectedTitle(req.resource.name)
    else text = kind === 'connect' ? req.resource.name : copy.skippedItem(kind, req.resource.name)
  } else {
    text = copy.title(connectionReasonCopyKey(req, surface), req.resource.name)
  }
  return <span className="min-w-0 flex-1 text-sm break-words">{text}</span>
}

/** The card's one OAuth window: a start in flight, and the closed-window watcher. */
function createOAuthSlot() {
  let starting = false
  let stopWatching: (() => void) | null = null
  const stop = () => {
    stopWatching?.()
    stopWatching = null
  }
  return {
    stop,
    /** `false` while another start is in flight (a quick second click). */
    begin(): boolean {
      if (starting) return false
      starting = true
      return true
    },
    end() {
      starting = false
    },
    watch(popup: Window, onClosed: () => void) {
      const watcher = watchWindowClosed(popup, () => {
        if (stopWatching === watcher) stopWatching = null
        onClosed()
      })
      stopWatching = watcher
    },
  }
}

type OAuthSlot = ReturnType<typeof createOAuthSlot>

function ConnectionOAuthButton({
  label,
  disabled,
  emphasized,
  canContinue,
  credentialId,
  scope,
  active,
  slot,
  onActivate,
  onAttempt,
  onStatus,
  onCompleted,
}: {
  readonly label: string
  readonly disabled: boolean
  readonly emphasized: boolean
  readonly canContinue: () => boolean
  readonly credentialId: string
  readonly scope: string | null
  /** This item owns the card's OAuth window; another item's start takes it over. */
  readonly active: boolean
  readonly slot: OAuthSlot
  readonly onActivate: () => void
  readonly onAttempt: () => void
  readonly onStatus: (status: ConnectionStatus) => void
  readonly onCompleted: () => void
}) {
  const { authorize } = useOAuthAuthorize()
  const [phase, setPhase] = useState<'idle' | 'starting' | 'waiting'>('idle')
  const busy = active && phase !== 'idle'

  useOAuthCompletion({
    credentialId,
    enabled: active && phase === 'waiting',
    onCompleted: () => {
      slot.stop()
      setPhase('idle')
      if (canContinue()) onCompleted()
    },
  })

  async function start() {
    // Not the mutation state: a second click before the re-render must not start again.
    if (disabled || !canContinue() || !slot.begin()) return
    try {
      onAttempt()
      // Open the window inside the click, or the browser blocks it.
      const popup = openOAuthPopup()
      if (!popup) {
        onStatus('popupBlocked')
        return
      }
      // Only a window that opened takes the card's sign-in over from another item.
      slot.stop()
      onActivate()
      setPhase('starting')
      const result = await authorize(credentialId, popup, canContinue, { scope })
      if (!canContinue()) {
        setPhase('idle')
        return
      }
      if (result !== 'started') {
        setPhase('idle')
        onStatus(result === 'blocked' ? 'popupBlocked' : 'startFailed')
        return
      }
      setPhase('waiting')
      onStatus('popupOpen')
      slot.watch(popup, () => {
        setPhase('idle')
        onStatus('popupClosed')
      })
    } finally {
      slot.end()
    }
  }

  return (
    <button
      type="button"
      disabled={disabled || (busy && phase === 'starting')}
      onClick={() => void start()}
      className={cn(buttonBase, emphasized ? primaryButton : secondaryButton)}
    >
      {busy && <Loader2Icon className="size-3 animate-spin" />}
      {label}
    </button>
  )
}

type BindingTarget = NonNullable<ReturnType<typeof bindingTargetOf>>

function ConnectionDialogButton({
  label,
  disabled,
  emphasized,
  canContinue,
  onAttempt,
  onStatus,
  onCompleted,
  target,
  resolveDefinitionKey,
  create,
  notice,
}: {
  readonly label: string
  readonly disabled: boolean
  readonly emphasized: boolean
  readonly canContinue: () => boolean
  readonly onAttempt: () => void
  readonly onStatus: (status: ConnectionStatus) => void
  readonly onCompleted: () => void
  readonly target: BindingTarget
  /** Fills a missing definition key (in-run items) so the dialog lists only matching kinds. */
  readonly resolveDefinitionKey: () => Promise<string | null>
  readonly create: boolean
  readonly notice?: ReactNode
}) {
  const [open, setOpen] = useState(false)
  const [shownTarget, setShownTarget] = useState<BindingTarget>(target)
  const resolving = useRef(false)

  async function openDialog() {
    if (resolving.current || !canContinue()) return
    onAttempt()
    let next = target
    if (!target.definitionKey && target.resourceId) {
      resolving.current = true
      try {
        next = { ...target, definitionKey: await resolveDefinitionKey().catch(() => null) }
      } finally {
        resolving.current = false
      }
      if (!canContinue()) return
    }
    setShownTarget(next)
    setOpen(true)
    onStatus('dialogOpen')
  }

  return (
    <>
      <button
        type="button"
        disabled={disabled}
        onClick={() => void openDialog()}
        className={cn(buttonBase, emphasized ? primaryButton : secondaryButton)}
      >
        {label}
      </button>
      {open ? (
        <CredentialBindingDialog
          open
          mode={create ? 'create' : 'choose'}
          createNotice={notice}
          target={shownTarget}
          canContinue={canContinue}
          onOpenChange={(next) => {
            if (next) return
            setOpen(false)
            // A successful save closes the dialog and then reports onConnected in the same
            // tick, so that status replaces this one.
            onStatus('dialogClosed')
          }}
          onConnected={onCompleted}
        />
      ) : null}
    </>
  )
}
