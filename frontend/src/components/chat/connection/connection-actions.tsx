'use client'

import { useEffect, useEffectEvent, useMemo, useRef, useState, type ReactNode } from 'react'
import { Loader2Icon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { AccountPicker } from '@/features/connections/account-picker'
import { CredentialBindingDialog } from '@/components/readiness/credential-binding-dialog'
import { SharedKeyReplaceDialog } from '@/components/readiness/shared-key-replace-dialog'
import { DialogShell } from '@/components/shared/dialog-shell'
import { SkillCredentialBindingsPanel } from '@/components/skill/skill-credential-bindings-panel'
import { Button } from '@/components/ui/button'
import { watchWindowClosed } from '@/lib/browser/window-open'
import {
  bindingTargetOf,
  providerTargetOf,
  type ProviderConnectionTarget,
  connectionCompletionStatus,
  connectionPrimaryAction,
  connectionReasonCopyKey,
  connectionRecheckOutcome,
  connectionRequirementKey,
  hasApiKeyItem,
  skillTargetOf,
  skippedItemKind,
  sortConnectionRequirements,
  type ConnectionPrimaryAction,
  type ConnectionReadinessVerdict,
  type ConnectionRequirement,
  type ConnectionSurface,
  type SkillConnectionTarget,
} from '@/lib/chat/connection-requirement'
import {
  openOAuthPopup,
  useOAuthAuthorize,
  useOAuthCompletion,
} from '@/lib/hooks/use-oauth-completion'
import { useSharedCredentialOf } from '@/lib/hooks/use-readiness'
import { useSkillRunKeysCheck } from '@/lib/hooks/use-skill-credential-bindings'
import { cn } from '@/lib/utils'

import {
  useConnectionCopy,
  type ConnectionStatus,
  type SkillKeyContinuation,
} from './use-connection-copy'
import { useConnectionReadinessCheck } from './use-connection-readiness'

export interface ConnectionActionsProps {
  readonly requirements: readonly ConnectionRequirement[]
  readonly surface: ConnectionSurface
  readonly agentId: string | null | undefined
  readonly disabled?: boolean
  readonly canContinue?: () => boolean
  readonly status?: ConnectionStatus | null
  readonly initialStatus?: ConnectionStatus | null
  readonly initiallyAttempted?: boolean
  readonly statusEvent?: { readonly id: number; readonly status: ConnectionStatus | null }
  readonly refusal?: number
  readonly onItemDone?: (requirement: ConnectionRequirement) => void
  readonly onOpenCountChange?: (open: number) => void
  readonly onAllDone?: () => void
  readonly onCheck?: () => void
  readonly onRecheck?: () => void
  readonly onRetry?: () => void
  readonly onCancel?: () => void
  readonly onSkip?: () => void
}

const CONNECT_ACTIONS = new Set<ConnectionPrimaryAction>([
  'oauth',
  'oauthReconnect',
  'oauthScope',
  'binding',
  'apiKey',
])

const WINDOW_STATUSES = new Set<ConnectionStatus>([
  'popupOpen',
  'dialogOpen',
  'popupClosed',
  'dialogClosed',
  'popupBlocked',
  'startFailed',
])

const buttonBase =
  'flex max-w-full items-center gap-1.5 rounded-full px-4 py-2 text-xs font-medium break-keep transition-[background-color,color,opacity] pointer-coarse:min-h-11 disabled:cursor-not-allowed disabled:opacity-60'
const primaryButton = 'bg-primary text-primary-foreground hover:bg-primary/90'
const secondaryButton = 'bg-muted text-foreground hover:bg-muted/80'

export function ConnectionActions({
  requirements,
  surface,
  agentId,
  disabled = false,
  canContinue,
  status,
  initialStatus = null,
  initiallyAttempted = false,
  statusEvent,
  refusal,
  onItemDone,
  onOpenCountChange,
  onAllDone,
  onCheck,
  onRecheck,
  onRetry,
  onCancel,
  onSkip,
}: ConnectionActionsProps) {
  const copy = useConnectionCopy()
  const { check, definitionKey } = useConnectionReadinessCheck(agentId)
  const items = useMemo(() => sortConnectionRequirements(requirements), [requirements])
  const [localStatus, setLocalStatus] = useState<ConnectionStatus | null>(initialStatus)
  const [appliedEvent, setAppliedEvent] = useState(statusEvent?.id)
  if (statusEvent && statusEvent.id !== appliedEvent) {
    setAppliedEvent(statusEvent.id)
    if (statusEvent.status || !localStatus || !WINDOW_STATUSES.has(localStatus))
      setLocalStatus(statusEvent.status)
  }
  const [attempted, setAttempted] = useState(initiallyAttempted)
  const [completed, setCompleted] = useState<ReadonlySet<string>>(() => new Set())
  const [allDone, setAllDone] = useState(false)
  const completedRef = useRef(new Map<string, number>())
  const confirmedRef = useRef(new Map<string, number>())
  const allDoneRef = useRef(false)
  const rootRef = useRef<HTMLDivElement>(null)
  const lastCompleted = useRef<{ index: number; focus: Element | null } | null>(null)
  const [appliedItems, setAppliedItems] = useState(items)
  if (items !== appliedItems) {
    setAppliedItems(items)
    const kept = new Set(items.map(doneKeyOf).filter((key) => completed.has(key)))
    if (kept.size !== completed.size) setCompleted(kept)
  }
  useEffect(() => {
    const present = new Set(items.map(doneKeyOf))
    for (const key of completedRef.current.keys()) {
      if (!present.has(key)) completedRef.current.delete(key)
    }
    for (const key of confirmedRef.current.keys()) {
      if (!present.has(key)) confirmedRef.current.delete(key)
    }
  }, [items])
  const [appliedRefusal, setAppliedRefusal] = useState(refusal)
  if (refusal !== appliedRefusal) {
    setAppliedRefusal(refusal)
    setCompleted(new Set())
    setAllDone(false)
  }
  useEffect(() => {
    completedRef.current = new Map()
    confirmedRef.current = new Map()
    allDoneRef.current = false
  }, [refusal])
  const checkSeq = useRef(0)
  const mounted = useRef(true)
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
  const cancelShown = !!onCancel && surface !== 'skipped'
  const live = () => mounted.current && canContinue?.() !== false
  const actions = items.map(connectionPrimaryAction)
  const rows = items.length > 1 || surface === 'skipped'
  const shownStatus = status === undefined ? localStatus : status

  function settle(
    checked: readonly ConnectionRequirement[],
    verdict: ConnectionReadinessVerdict,
    seq: number,
  ) {
    if (verdict.read !== 'ok') return
    const open = new Set([...verdict.pending, ...verdict.unverifiable].map(doneKeyOf))
    for (const req of checked) {
      const key = doneKeyOf(req)
      if (open.has(key)) continue
      confirmedRef.current.set(key, Math.max(confirmedRef.current.get(key) ?? 0, seq))
    }
  }

  function reopen(pending: readonly ConnectionRequirement[], seq: number) {
    let changed = false
    for (const req of pending) {
      const key = doneKeyOf(req)
      const at = completedRef.current.get(key)
      if (at === undefined || at >= seq) continue
      if ((confirmedRef.current.get(key) ?? 0) > seq) continue
      completedRef.current.delete(key)
      changed = true
    }
    if (changed) setCompleted(new Set(completedRef.current.keys()))
  }

  async function verify(trigger: 'completion' | 'recheck', own?: ConnectionRequirement) {
    const seq = ++checkSeq.current
    setLocalStatus('checking')
    const done = new Set<number>()
    const doneAtStart = new Set<string>()
    items.forEach((req, index) => {
      const key = doneKeyOf(req)
      if (!completedRef.current.has(key)) return
      done.add(index)
      doneAtStart.add(key)
    })
    const checked = items
    const verdict = await check(checked, { surface, completed: done })
    if (!live()) return
    settle(checked, verdict, seq)
    reopen(verdict.pending, seq)
    if (seq !== checkSeq.current) return
    if (verdict.ready) {
      for (const key of doneAtStart) {
        if (!completedRef.current.has(key)) completedRef.current.set(key, seq)
      }
      setCompleted(new Set(completedRef.current.keys()))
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
    setLocalStatus(own ? connectionCompletionStatus(own, verdict) : null)
  }

  function requestCheck() {
    setLocalStatus('checking')
    onCheck?.()
  }

  function complete(index: number) {
    const req = items[index]
    if (!live()) return
    completedRef.current.set(doneKeyOf(req), checkSeq.current)
    lastCompleted.current = { index, focus: document.activeElement }
    setCompleted(new Set(completedRef.current.keys()))
    onItemDone?.(req)
    if (!continues) setLocalStatus(null)
    else if (onCheck) requestCheck()
    else void verify('completion', req)
  }

  function connectButton(req: ConnectionRequirement, index: number, emphasized: boolean) {
    const action = actions[index]
    if (!CONNECT_ACTIONS.has(action)) return null
    const label = copy.primary(action, req.resource.name)
    const skill = action === 'apiKey' ? skillTargetOf(req) : null
    if (skill) {
      return (
        <SkillKeyDialogButton
          label={label}
          disabled={disabled}
          emphasized={emphasized}
          canContinue={live}
          continues={continues}
          continuation={!continues ? 'none' : onCheck ? 'onSave' : 'onClose'}
          target={skill}
          agentId={agentId}
          onAttempt={() => setAttempted(true)}
          onStatus={(next) => {
            if (live()) setLocalStatus(next)
          }}
          onCompleted={() => complete(index)}
        />
      )
    }
    if (action === 'binding' || action === 'apiKey') {
      const target = bindingTargetOf(req) ?? providerTargetOf(req)
      if (!target) return null
      return (
        <ConnectionDialogButton
          key={doneKeyOf(req)}
          label={label}
          retryLabel={
            continues && target.resourceType === 'provider' ? copy.secondary('retry') : undefined
          }
          disabled={disabled}
          emphasized={emphasized}
          canContinue={live}
          target={target}
          resolveDefinitionKey={() => definitionKey(req)}
          create={action === 'apiKey'}
          keyId={action === 'apiKey' ? req.connect.credential_id : null}
          agentId={agentId}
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
    continues &&
    !allDone &&
    (attempted || !!onCheck || actions.some((action) => action === 'recheck'))
  const showRetry = continues && !!onRetry && actions.some((action) => action === 'retry')
  const isDone = (req: ConnectionRequirement) => completed.has(doneKeyOf(req))
  const settled = (req: ConnectionRequirement) => !continues && isDone(req)
  const open = items.filter((req) => !isDone(req)).length
  const reportOpen = useEffectEvent((count: number) => onOpenCountChange?.(count))
  useEffect(() => reportOpen(open), [open])
  useEffect(() => {
    const last = lastCompleted.current
    lastCompleted.current = null
    if (!last?.focus || last.focus.isConnected) return
    setTimeout(() => {
      const root = rootRef.current
      const active = document.activeElement
      if (!root || (active && active !== document.body && active.contains(root))) return
      const next =
        root.querySelector<HTMLElement>('li[data-open] button:enabled') ??
        root.querySelector<HTMLElement>(`li[data-row="${last.index}"]`)
      next?.focus()
    })
  }, [completed])
  const single =
    rows || items.length === 0 || settled(items[0]) ? null : connectButton(items[0], 0, true)
  const listKeyWarning = rows && hasApiKeyItem(items)

  return (
    <div ref={rootRef} className="space-y-3">
      {rows && (
        <ul className="space-y-2">
          {items.map((req, index) => (
            <li
              key={connectionRequirementKey(req, index)}
              data-row={index}
              data-open={isDone(req) ? undefined : ''}
              tabIndex={isDone(req) ? -1 : undefined}
              className="flex flex-wrap items-center justify-between gap-2"
            >
              <ConnectionRowText req={req} surface={surface} done={isDone(req)} />
              {!isDone(req) &&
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
          {copy.status(shownStatus, items[0]?.resource.name ?? '', { canCancel: cancelShown })}
        </p>
      )}
      {(single || showRecheck || showRetry || onSkip || cancelShown) && (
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
                if (!live()) return
                if (onCheck) requestCheck()
                else void verify('recheck')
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
          {cancelShown && (
            <button
              type="button"
              disabled={disabled}
              onClick={() => {
                if (live()) onCancel?.()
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

function doneKeyOf(req: ConnectionRequirement): string {
  return `${connectionRequirementKey(req, 0)}:${req.resource.name}`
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
  } else if (done) {
    text = copy.skippedConnectedTitle(req.resource.name)
  } else {
    text = copy.title(connectionReasonCopyKey(req, surface), req.resource.name)
  }
  return <span className="min-w-0 flex-1 basis-40 text-sm break-keep break-words">{text}</span>
}

function createOAuthSlot() {
  let starting = false
  let stopWatching: (() => void) | null = null
  const stop = () => {
    stopWatching?.()
    stopWatching = null
  }
  return {
    stop,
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
    onFailed: () => {
      slot.stop()
      setPhase('idle')
      onStatus('popupClosed')
    },
  })

  async function start() {
    if (disabled || !canContinue() || !slot.begin()) return
    try {
      onAttempt()
      const popup = openOAuthPopup()
      if (!popup) {
        onStatus('popupBlocked')
        return
      }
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

type BindingTarget = NonNullable<ReturnType<typeof bindingTargetOf>> | ProviderConnectionTarget

function ConnectionDialogButton({
  label,
  retryLabel,
  disabled,
  emphasized,
  canContinue,
  onAttempt,
  onStatus,
  onCompleted,
  target,
  resolveDefinitionKey,
  create,
  keyId,
  agentId,
  notice,
}: {
  readonly label: string
  readonly disabled: boolean
  readonly emphasized: boolean
  readonly canContinue: () => boolean
  readonly onAttempt: () => void
  readonly onStatus: (status: ConnectionStatus) => void
  readonly onCompleted: () => void
  readonly retryLabel?: string
  readonly target: BindingTarget
  readonly resolveDefinitionKey: () => Promise<string | null>
  readonly create: boolean
  readonly keyId: string | null
  readonly agentId: string | null | undefined
  readonly notice?: ReactNode
}) {
  const [open, setOpen] = useState(false)
  const [replacing, setReplacing] = useState<string | null>(null)
  const [shownTarget, setShownTarget] = useState<BindingTarget>(target)
  const resolving = useRef(false)
  const sharedCredentialOf = useSharedCredentialOf()

  async function openDialog() {
    if (resolving.current || !canContinue()) return
    onAttempt()
    let next = target
    resolving.current = true
    try {
      if (create && keyId && target.resourceType !== 'provider') {
        const shared = await sharedCredentialOf(target.resourceType, target.resourceId, agentId)
        if (!canContinue()) return
        if (!shared.known) {
          onStatus('keyCheckUnavailable')
          return
        }
        if (shared.credentialId === keyId) {
          setReplacing(keyId)
          onStatus('dialogOpen')
          return
        }
      }
      if (target.resourceType !== 'provider' && !target.definitionKey && target.resourceId) {
        next = { ...target, definitionKey: await resolveDefinitionKey().catch(() => null) }
        if (!canContinue()) return
      }
    } finally {
      resolving.current = false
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
      {open && shownTarget.resourceType === 'provider' ? (
        <DialogShell
          open
          onOpenChange={(next) => {
            if (!next) {
              setOpen(false)
              onStatus('dialogClosed')
            }
          }}
          size="sm"
          height="auto"
        >
          <DialogShell.Header title={label} />
          <DialogShell.Body>
            <AccountPicker
              target={shownTarget}
              retryLabel={retryLabel}
              disabled={disabled}
              canContinue={canContinue}
              onConnected={() => {
                setOpen(false)
                onCompleted()
              }}
            />
          </DialogShell.Body>
        </DialogShell>
      ) : open && shownTarget.resourceType !== 'provider' ? (
        <CredentialBindingDialog
          open
          mode={create ? 'create' : 'choose'}
          createNotice={notice}
          target={shownTarget}
          canContinue={canContinue}
          onOpenChange={(next) => {
            if (next) return
            setOpen(false)
            onStatus('dialogClosed')
          }}
          onConnected={onCompleted}
        />
      ) : null}
      {replacing ? (
        <SharedKeyReplaceDialog
          open
          credentialId={replacing}
          resourceName={target.resourceName}
          notice={notice}
          canContinue={canContinue}
          onOpenChange={(next) => {
            if (next) return
            setReplacing(null)
            onStatus('dialogClosed')
          }}
          onReplaced={onCompleted}
        />
      ) : null}
    </>
  )
}

function anySaved(saves: readonly Promise<boolean>[]): Promise<boolean> {
  return new Promise((resolve) => {
    let left = saves.length
    for (const save of saves) {
      void save.then((saved) => {
        left -= 1
        if (saved || left === 0) resolve(saved)
      })
    }
  })
}

function SkillKeyDialogButton({
  label,
  disabled,
  emphasized,
  canContinue,
  continues,
  continuation,
  target,
  agentId,
  onAttempt,
  onStatus,
  onCompleted,
}: {
  readonly label: string
  readonly disabled: boolean
  readonly emphasized: boolean
  readonly canContinue: () => boolean
  readonly continues: boolean
  readonly continuation: SkillKeyContinuation
  readonly target: SkillConnectionTarget
  readonly agentId: string | null | undefined
  readonly onAttempt: () => void
  readonly onStatus: (status: ConnectionStatus) => void
  readonly onCompleted: () => void
}) {
  const copy = useConnectionCopy()
  const tCommon = useTranslations('common')
  const keysBound = useSkillRunKeysCheck(target.skillId, agentId)
  const [open, setOpen] = useState(false)
  const shown = useRef(false)
  const decisions = useRef(0)
  const deciding = useRef(false)
  const running = useRef(0)
  const completed = useRef(false)
  const saves = useRef<Promise<boolean>[]>([])

  function openDialog() {
    if (!canContinue()) return
    onAttempt()
    decisions.current += 1
    completed.current = false
    shown.current = true
    setOpen(true)
    onStatus('dialogOpen')
  }

  function close() {
    shown.current = false
    setOpen(false)
    void decide()
  }

  function reported(saved: Promise<boolean>) {
    saves.current.push(saved)
    running.current += 1
    void saved.then(() => {
      running.current -= 1
      if (!shown.current && deciding.current) void decide()
    })
    if (!shown.current) void decide()
  }

  async function decide() {
    if (completed.current || !canContinue()) return
    const decision = ++decisions.current
    const current = () => !shown.current && decision === decisions.current && canContinue()
    if (!saves.current.length) {
      onStatus('dialogClosed')
      return
    }
    deciding.current = true
    onStatus('checking')
    const saved = await anySaved(saves.current)
    if (!current()) return
    if (!saved) {
      deciding.current = false
      onStatus('dialogClosed')
      return
    }
    const bound = await keysBound()
    if (!current() || (bound !== true && running.current > 0)) return
    deciding.current = false
    if (bound === false) onStatus('checkFailedSetup')
    else if (bound === null && continues) onStatus('checkUnavailable')
    else {
      completed.current = true
      onCompleted()
    }
  }

  return (
    <>
      <button
        type="button"
        disabled={disabled}
        onClick={openDialog}
        className={cn(buttonBase, emphasized ? primaryButton : secondaryButton)}
      >
        {label}
      </button>
      {open ? (
        <DialogShell
          open
          onOpenChange={(next) => {
            if (!next) close()
          }}
          size="lg"
          height="compact"
          className="pointer-coarse:[&_button]:min-h-11 pointer-coarse:[&_button]:min-w-11"
        >
          <DialogShell.Header
            className="shrink-0 pr-16 [&_h2]:wrap-anywhere [&_h2]:leading-snug"
            title={copy.skillKeyDialogTitle(target.skillName)}
            description={copy.skillKeyDialogBody(continuation)}
          />
          <DialogShell.Body>
            <SkillCredentialBindingsPanel
              skillId={target.skillId}
              allowCreate
              createNotice={copy.apiKeyWarning()}
              usableOnly
              showIntro={false}
              agentId={agentId}
              onBindingSave={reported}
            />
            <p className="text-xs text-muted-foreground break-keep">{copy.apiKeyWarning()}</p>
          </DialogShell.Body>
          <DialogShell.Footer>
            <Button variant="outline" onClick={close}>
              {tCommon('close')}
            </Button>
          </DialogShell.Footer>
        </DialogShell>
      ) : null}
    </>
  )
}
