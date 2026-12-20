'use client'
import buildStyle from '@/components/chat/builder.module.css'

import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { ToolCallMessagePartProps } from '@assistant-ui/react'
import { useLocale, useTranslations } from 'next-intl'
import {
  CheckIcon,
  Loader2Icon,
  PaletteIcon,
  RefreshCwIcon,
  SkipForwardIcon,
  UserRoundIcon,
} from 'lucide-react'
import {
  defaultAppearance,
  parseAppearanceRecord,
  type Appearance,
} from '@moldy/moldy-character/appearance'
import { itemsFor, type Slot } from '@moldy/moldy-character/catalog'
import { AgentAppearancePreview } from '@/components/agent/agent-appearance-preview'
import {
  APPEARANCE_SLOTS,
  AppearanceEditorPanel,
  sameAppearance,
} from '@/components/agent/appearance-editor-panel'
import { Button } from '@/components/ui/button'
import { captureAvatar, supportsWebGL } from '@/lib/agents/avatar-capture'
import { ApiError } from '@/lib/api/client'
import { toRespond } from '@/lib/chat/decision-mappers'
import { useHiTL, type HiTLContextValue } from '@/lib/chat/hitl-context'
import { canRespondToAction, useApprovalGeneration } from '@/lib/chat/hitl-readiness'
import { useBuilderAvatarUpload } from '@/lib/hooks/use-builder-avatar'
import { MintActionButton, OutlineActionButton } from './builder-form-controls'
import {
  BuilderActionRow,
  BuilderBody,
  BuilderHeaderIcon,
  BuilderMuted,
  BuilderPhaseLabel,
  BuilderTitle,
} from './builder-primitives'
import { PhaseCard, PhaseCardFooter, PhaseCardHeader } from './phase-card'

export const AVATAR_SAVE_LIMIT_MS = 10_000
export const AVATAR_EQUIP_STEP_MS = 250
const EQUIP_ORDER = ['tint', 'top', 'head', 'face', 'neck', 'hand'] as const
const BARE_TINT = '#d9dde2'
const ITEM_SLOTS = APPEARANCE_SLOTS.filter((slot): slot is Slot => slot !== 'shape')

interface AvatarProposalArgs {
  phase?: number
  session_id?: string
  card_id?: string
  proposal_revision?: number
  appearance?: unknown
  reason?: string | null
  hitl_interrupt_id?: string
  hitl_action_index?: number
}

type CardStatus = 'running' | 'complete' | 'incomplete' | 'requires-action'
type Problem = 'stale' | 'invalid' | 'failed'
type Choice = 'confirm' | 'edit' | 'another' | 'skip'

interface Shot {
  key: string
  image: Blob
  url: string
  captureVersion: number
}

const NIL_ID = '00000000-0000-0000-0000-000000000000'

function readAppearance(value: unknown, seed: string): Appearance | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  try {
    return parseAppearanceRecord(
      { agent_id: seed, version: 0, can_edit: false, appearance: value },
      seed,
    ).appearance
  } catch {
    return null
  }
}

function lookKey(look: Appearance) {
  return JSON.stringify([look.tint.toLowerCase(), ...APPEARANCE_SLOTS.map((slot) => look[slot])])
}

function staged(look: Appearance, step: number): Appearance {
  const shown: Appearance = {
    ...look,
    tint: step >= 1 ? look.tint : BARE_TINT,
    top: 'none',
    head: 'none',
    face: 'none',
    neck: 'none',
    hand: 'none',
  }
  for (const slot of EQUIP_ORDER.slice(1, step)) Object.assign(shown, { [slot]: look[slot] })
  return shown
}

function prefersReducedMotion() {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  )
}

function within<T>(work: Promise<T>, limit: number): Promise<T | null> {
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(null), limit)
    work.then(
      (value) => {
        clearTimeout(timer)
        resolve(value)
      },
      () => {
        clearTimeout(timer)
        resolve(null)
      },
    )
  })
}

function problemOf(error: unknown): Problem {
  if (error instanceof ApiError && error.status === 409) return 'stale'
  if (error instanceof ApiError && error.status === 422) return 'invalid'
  return 'failed'
}

function readResult(result: unknown): { choice?: unknown; appearance?: unknown } {
  let value = result
  if (typeof value === 'string') {
    try {
      value = JSON.parse(value)
    } catch {
      return {}
    }
  }
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as { choice?: unknown; appearance?: unknown })
    : {}
}

function useAvatarDecision(complete: boolean, target: AvatarProposalArgs) {
  const hitl = useHiTL()
  const [submitted, setSubmitted] = useState(false)
  const sending = useRef(false)
  const activeContext = useRef<HiTLContextValue | null>(null)
  const scoped = hitl?.canRespond !== undefined || Boolean(hitl?.canRespondTo)
  const ready =
    !complete && canRespondToAction(hitl, target) && (!scoped || Boolean(hitl?.registerDecision))

  useLayoutEffect(() => {
    activeContext.current = ready ? hitl : null
    return () => {
      activeContext.current = null
    }
  }, [hitl, ready])

  const canAct = () =>
    ready && activeContext.current === hitl && !sending.current && canRespondToAction(hitl, target)

  async function submit(
    payload: Record<string, unknown>,
    display: string,
  ): Promise<Problem | null> {
    if (!hitl || !canAct()) return null
    const decision = toRespond(JSON.stringify(payload))
    let send: () => Promise<void>
    if (scoped) {
      const { registerDecision } = hitl
      const { hitl_action_index: index, hitl_interrupt_id: id } = target
      if (!registerDecision || index === undefined || !id) return null
      send = () => registerDecision(index, decision, display, id)
    } else {
      send = () => hitl.onResumeDecisions([decision], display)
    }
    sending.current = true
    setSubmitted(true)
    try {
      await send()
      return null
    } catch (error) {
      sending.current = false
      setSubmitted(false)
      return activeContext.current === hitl ? problemOf(error) : null
    }
  }

  return { finished: submitted || complete, disabled: submitted || !ready, ready, canAct, submit }
}

function useDecisionKey(toolCallId: string, args: AvatarProposalArgs) {
  const hitl = useHiTL()
  const generation = useApprovalGeneration(hitl)
  return JSON.stringify([
    toolCallId,
    args.card_id,
    args.proposal_revision,
    args.hitl_interrupt_id,
    args.hitl_action_index,
    hitl?.canRespond !== undefined || hitl?.canRespondTo ? generation : null,
  ])
}

function OutfitSummary({ look }: { look: Appearance }) {
  const t = useTranslations('chat.avatarProposal')
  const locale = useLocale()
  const names = ITEM_SLOTS.flatMap((slot) => {
    if (look[slot] === 'none') return []
    const item = itemsFor(slot, { includeHidden: true }).find((entry) => entry.id === look[slot])
    return item ? [locale.startsWith('en') ? item.en : item.ko] : []
  })
  return (
    <p className={`text-xs ${buildStyle.colorMuted}`}>
      <span className="sr-only">{t('items')}: </span>
      {names.length ? names.join(' · ') : t('noItem')}
    </p>
  )
}

function AvatarHeader({ phase, live }: { phase: number; live: boolean }) {
  const t = useTranslations('chat.avatarProposal')
  const tb = useTranslations('chat.builderApproval')
  return (
    <PhaseCardHeader>
      <BuilderHeaderIcon>
        <UserRoundIcon className="size-3" />
      </BuilderHeaderIcon>
      <BuilderTitle>{t('title')}</BuilderTitle>
      {live && <BuilderMuted>· {t('reviewRequired')}</BuilderMuted>}
      <div className="flex-1" />
      <BuilderPhaseLabel>{tb('phaseNumber', { phase })}</BuilderPhaseLabel>
    </PhaseCardHeader>
  )
}

function CompletedAvatar({
  args,
  result,
  seed,
}: {
  args: AvatarProposalArgs
  result: unknown
  seed: string
}) {
  const t = useTranslations('chat.avatarProposal')
  const outcome = readResult(result)
  const look =
    readAppearance(outcome.appearance, seed) ??
    readAppearance(args.appearance, seed) ??
    defaultAppearance(seed)
  const label =
    outcome.choice === 'confirm' ||
    outcome.choice === 'skip' ||
    outcome.choice === 'another' ||
    outcome.choice === 'cancelled'
      ? t(`result.${outcome.choice}`)
      : null
  return (
    <div className="my-3">
      <PhaseCard header={<AvatarHeader phase={args.phase ?? 6} live={false} />}>
        <BuilderBody loose className="flex flex-col gap-2">
          {label ? <p className={`text-xs font-medium ${buildStyle.colorInk}`}>{label}</p> : null}
          {outcome.choice === 'cancelled' ? null : <OutfitSummary look={look} />}
        </BuilderBody>
      </PhaseCard>
    </div>
  )
}

function AvatarProposal({ args }: { args: AvatarProposalArgs }) {
  const t = useTranslations('chat.avatarProposal')
  const sessionId = typeof args.session_id === 'string' ? args.session_id : ''
  const seed = sessionId || NIL_ID
  const cardId = typeof args.card_id === 'string' ? args.card_id : ''
  const revision =
    typeof args.proposal_revision === 'number' && args.proposal_revision >= 1
      ? args.proposal_revision
      : 1
  const proposedJson = JSON.stringify(args.appearance ?? null)
  const proposed = useMemo(
    () => readAppearance(JSON.parse(proposedJson) as unknown, seed),
    [proposedJson, seed],
  )
  const look = useMemo(() => proposed ?? defaultAppearance(seed), [proposed, seed])
  const key = lookKey(look)
  const decision = useAvatarDecision(false, args)
  const upload = useBuilderAvatarUpload(sessionId)
  const [webgl] = useState<boolean | null>(() =>
    typeof document === 'undefined' ? null : supportsWebGL(),
  )
  const [animate] = useState(() => revision === 1 && !prefersReducedMotion())
  const [step, setStep] = useState<number>(animate ? 0 : EQUIP_ORDER.length)
  const [shot, setShot] = useState<Shot | null>(null)
  const [preparing, setPreparing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState<Appearance>(look)
  const [problem, setProblem] = useState<Problem | null>(null)
  const pendingShot = useRef<{ key: string; work: Promise<Shot> } | null>(null)
  const mounted = useRef(true)

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  useEffect(() => {
    return () => {
      if (shot) URL.revokeObjectURL(shot.url)
    }
  }, [shot])

  const shoot = useCallback(
    (target: Appearance): Promise<Shot> => {
      const targetKey = lookKey(target)
      if (pendingShot.current?.key === targetKey) return pendingShot.current.work
      const work = captureAvatar(seed, target).then(({ image, captureVersion }) => {
        const next = { key: targetKey, image, captureVersion, url: URL.createObjectURL(image) }
        if (!mounted.current) URL.revokeObjectURL(next.url)
        return next
      })
      pendingShot.current = { key: targetKey, work }
      work.catch(() => {
        if (pendingShot.current?.work === work) pendingShot.current = null
      })
      return work
    },
    [seed],
  )

  useEffect(() => {
    if (webgl !== true || !decision.ready) return
    let cancelled = false
    const total = EQUIP_ORDER.length
    const timers = animate
      ? EQUIP_ORDER.map((_, index) =>
          setTimeout(() => setStep(index + 1), (index + 1) * AVATAR_EQUIP_STEP_MS),
        )
      : []
    const begin = setTimeout(
      () => {
        setPreparing(true)
        shoot(look)
          .then((next) => {
            if (!cancelled) setShot(next)
          })
          .catch(() => undefined)
          .finally(() => {
            if (!cancelled) setPreparing(false)
          })
      },
      animate ? total * AVATAR_EQUIP_STEP_MS : 0,
    )
    return () => {
      cancelled = true
      timers.forEach(clearTimeout)
      clearTimeout(begin)
    }
  }, [webgl, decision.ready, look, animate, shoot])

  async function uploadCurrent() {
    if (!sessionId || !cardId || webgl !== true) return null
    const current = shot?.key === key ? shot : await shoot(look)
    return upload.mutateAsync({
      cardId,
      proposalRevision: revision,
      appearance: look,
      captureVersion: current.captureVersion,
      image: current.image,
    })
  }

  async function send(choice: Choice, extra: Record<string, unknown>, display: string) {
    setProblem(null)
    const failure = await decision.submit(
      { choice, card_id: cardId, proposal_revision: revision, ...extra },
      display,
    )
    if (failure) setProblem(failure)
  }

  async function handleConfirm() {
    if (!decision.canAct() || saving) return
    setProblem(null)
    setSaving(true)
    const stored = await within(uploadCurrent(), AVATAR_SAVE_LIMIT_MS)
    setSaving(false)
    await send(
      'confirm',
      {
        appearance: look,
        upload_id: stored?.upload_id ?? null,
        capture_version: stored?.capture_version ?? null,
      },
      t('confirm'),
    )
  }

  const busy = saving || decision.disabled
  const unapplied = editing && !decision.finished && !sameAppearance(draft, look)
  const unappliedId = useId()
  const editorOpen = editing && !decision.finished
  const shown = unapplied ? draft : look
  const showImage = !unapplied && shot !== null && shot.key === key
  const reason = revision === 1 && typeof args.reason === 'string' ? args.reason : null

  return (
    <div className="my-3">
      <PhaseCard
        header={<AvatarHeader phase={args.phase ?? 6} live={!decision.finished} />}
        footer={
          decision.finished ? null : (
            <PhaseCardFooter>
              <BuilderActionRow className="flex-wrap justify-end">
                <OutlineActionButton
                  onClick={() => void send('skip', {}, t('skip'))}
                  disabled={busy}
                  label={t('skip')}
                  icon={<SkipForwardIcon className="size-3" strokeWidth={2.5} />}
                />
                <OutlineActionButton
                  onClick={() => {
                    if (!decision.canAct()) return
                    setDraft(look)
                    setEditing((open) => !open)
                  }}
                  disabled={busy}
                  expanded={editing}
                  label={editing ? t('closeEditor') : t('edit')}
                  icon={<PaletteIcon className="size-3" strokeWidth={2.5} />}
                />
                <MintActionButton
                  onClick={() => void handleConfirm()}
                  disabled={busy || unapplied}
                  describedBy={unapplied ? unappliedId : undefined}
                  label={saving ? t('saving') : t('confirm')}
                  icon={
                    saving ? (
                      <Loader2Icon className="size-3 animate-spin" />
                    ) : (
                      <CheckIcon className="size-3" strokeWidth={3} />
                    )
                  }
                />
              </BuilderActionRow>
            </PhaseCardFooter>
          )
        }
      >
        <BuilderBody loose className="flex flex-col gap-3">
          <div className="avatar-proposal-frame">
            <div className="avatar-proposal-layout" data-editing={editorOpen ? 'true' : 'false'}>
              <div className="flex flex-col items-center gap-2 text-center">
                <div className="avatar-proposal-stage" data-state={showImage ? 'image' : 'stage'}>
                  {showImage ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img src={shot.url} alt={t('imageAlt')} className="avatar-proposal-image" />
                  ) : webgl === true && decision.ready ? (
                    <AgentAppearancePreview
                      agentId={seed}
                      appearance={unapplied ? draft : staged(look, step)}
                      expression="happy"
                      label={t('previewLabel')}
                      unavailableLabel={t('noWebgl')}
                    />
                  ) : (
                    <div className="avatar-proposal-placeholder" aria-hidden>
                      <UserRoundIcon className="size-8" />
                    </div>
                  )}
                </div>
                {editorOpen ? null : (
                  <>
                    {reason ? (
                      <p className={`max-w-md text-xs leading-relaxed ${buildStyle.colorInk2}`}>
                        <span className="sr-only">{t('reason')}: </span>
                        {reason}
                      </p>
                    ) : null}
                    <OutfitSummary look={shown} />
                  </>
                )}
                {webgl === false ? (
                  <p className={`max-w-md text-xs leading-relaxed ${buildStyle.colorMuted}`}>
                    {t('noWebgl')}
                  </p>
                ) : null}
              </div>
              {editorOpen ? (
                <form
                  className="avatar-proposal-editor flex min-w-0 flex-col gap-3"
                  onSubmit={(event) => {
                    event.preventDefault()
                    if (sameAppearance(draft, look)) return
                    void send('edit', { appearance: draft }, t('apply'))
                  }}
                >
                  <AppearanceEditorPanel
                    appearance={draft}
                    onChange={(next) => setDraft(next ?? defaultAppearance(seed))}
                    disabled={busy}
                    resetLabel={t('resetToDefault')}
                    actionsFirst
                    actions={
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => void send('another', {}, t('another'))}
                      >
                        <RefreshCwIcon className="size-4" />
                        {t('another')}
                      </Button>
                    }
                  />
                  <div className="flex flex-wrap items-center justify-end gap-2">
                    {unapplied ? (
                      <p
                        id={unappliedId}
                        aria-live="polite"
                        className={`text-xs ${buildStyle.colorMuted}`}
                      >
                        {t('unapplied')}
                      </p>
                    ) : null}
                    <Button type="submit" size="sm" disabled={busy || sameAppearance(draft, look)}>
                      {t('apply')}
                    </Button>
                  </div>
                </form>
              ) : null}
            </div>
          </div>
          {preparing || saving ? (
            <p
              role="status"
              className={`flex items-center gap-1.5 text-xs ${buildStyle.colorMuted}`}
            >
              <Loader2Icon className="size-3 animate-spin" />
              {saving ? t('saving') : t('preparing')}
            </p>
          ) : null}
          {decision.finished ? null : (
            <p className={`text-xs ${buildStyle.colorMuted}`}>{t('skipHint')}</p>
          )}
          {problem ? (
            <p role="alert" className="text-xs text-destructive">
              {t(problem)}
            </p>
          ) : null}
        </BuilderBody>
      </PhaseCard>
    </div>
  )
}

export function AvatarProposalToolUI({
  args,
  status,
  result,
  toolCallId,
}: ToolCallMessagePartProps<AvatarProposalArgs, unknown>) {
  const key = useDecisionKey(toolCallId, args)
  const seed = typeof args.session_id === 'string' && args.session_id ? args.session_id : NIL_ID
  const cardStatus: CardStatus = status.type
  if (cardStatus === 'complete' || result !== undefined)
    return <CompletedAvatar args={args} result={result} seed={seed} />
  return <AvatarProposal key={key} args={args} />
}
