'use client'
import lookCard from '@/components/agent/dress-up/look-card.module.css'

import { useEffect, useMemo, useRef, useState } from 'react'
import type { ToolCallMessagePartProps } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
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
  sameAppearance,
  type Appearance,
} from '@moldy/moldy-character/appearance'
import { DressUpDialog } from '@/components/agent/dress-up/lazy-dialog'
import { LiveMoldy } from '@/components/agent/dress-up/live-moldy'
import { LookCard } from '@/components/agent/dress-up/look-card'
import { usePortrait } from '@/components/agent/dress-up/picture'
import { useVisible } from '@/components/agent/dress-up/use-visible'
import { WornItems } from '@/components/agent/dress-up/worn-items'
import { Button } from '@/components/ui/button'
import { captureAvatar, supportsWebGL, within } from '@/lib/agents/avatar-capture'
import type { DressUpPart } from '@/lib/agents/dress-up/outfit'
import { useBuilderAvatarUpload } from '@/lib/hooks/use-builder-avatar'
import { cn } from '@/lib/utils'
import {
  useAvatarDecision,
  type AvatarChoice,
  type AvatarProblem,
  type AvatarProposalArgs,
} from './avatar-proposal-decision'
import { MintActionButton, OutlineActionButton } from './builder-form-controls'
import {
  BuilderBody,
  BuilderHeaderIcon,
  BuilderMuted,
  BuilderPhaseLabel,
  BuilderTitle,
} from './builder-primitives'
import { PhaseCard, PhaseCardFooter, PhaseCardHeader } from './phase-card'

export const AVATAR_SAVE_LIMIT_MS = 10_000
const NIL_ID = '00000000-0000-0000-0000-000000000000'
const RESULTS = ['confirm', 'skip', 'another', 'cancelled'] as const

interface Outcome {
  choice: (typeof RESULTS)[number] | null
  look: Appearance | null
}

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

function readOutcome(result: unknown, seed: string): Outcome {
  let value = result
  if (typeof value === 'string') {
    try {
      value = JSON.parse(value)
    } catch {
      value = null
    }
  }
  const { choice, appearance } =
    value && typeof value === 'object'
      ? (value as { choice?: unknown; appearance?: unknown })
      : { choice: null, appearance: null }
  return {
    choice: RESULTS.find((known) => known === choice) ?? null,
    look: readAppearance(appearance, seed),
  }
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

interface AvatarResultProps {
  phase: number
  choice: Outcome['choice']
  look: Appearance
  fresh?: boolean
}

function AvatarResult({ phase, choice, look, fresh = false }: AvatarResultProps) {
  const t = useTranslations('chat.avatarProposal')
  const host = useRef<HTMLDivElement>(null)
  const visible = useVisible(host)
  const dressed = choice !== 'cancelled'
  const photo = usePortrait(look, visible && dressed)
  return (
    <PhaseCard header={<AvatarHeader phase={phase} live={false} />}>
      <BuilderBody loose>
        <div ref={host} className={lookCard.result} data-fresh={fresh ? '' : undefined}>
          {dressed && photo !== null ? (
            <span className={lookCard.face}>
              {photo ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img src={photo} alt={t('photoAlt')} />
              ) : null}
            </span>
          ) : null}
          <div>
            {choice ? <p>{t(`result.${choice}`)}</p> : null}
            {dressed && choice !== 'another' ? (
              <WornItems look={look} small wanted={visible} />
            ) : null}
          </div>
        </div>
      </BuilderBody>
    </PhaseCard>
  )
}

interface AvatarQuestionProps {
  args: AvatarProposalArgs
  phase: number
  seed: string
  proposed: Appearance
  reason: string | null
  outcome: Outcome | null
}

function AvatarQuestion({ args, phase, seed, proposed, reason, outcome }: AvatarQuestionProps) {
  const t = useTranslations('chat.avatarProposal')
  const td = useTranslations('agent.dressUp')
  const sessionId = args.session_id ?? ''
  const cardId = args.card_id ?? ''
  const host = useRef<HTMLDivElement>(null)
  const { ready, waiting, canAnswer, answer } = useAvatarDecision(args)
  const upload = useBuilderAvatarUpload(sessionId)
  const basic = useMemo(() => defaultAppearance(seed), [seed])
  const [dressed, setDressed] = useState<Appearance | null>(null)
  const [part, setPart] = useState<DressUpPart | null>(null)
  const [saving, setSaving] = useState(false)
  const [sent, setSent] = useState<Outcome | null>(null)
  const [problem, setProblem] = useState<AvatarProblem | null>(null)
  const [available, setAvailable] = useState(supportsWebGL)
  const look = dressed ?? proposed
  const locked = !ready || saving
  const title = td('title', { name: args.agent_name?.trim() || t('agent') })
  const unsettled = problem ? null : outcome
  const settled = outcome?.choice ? outcome : waiting ? sent : unsettled
  const asking = settled === null

  useEffect(() => {
    if (sent && document.activeElement === document.body)
      host.current?.focus({ preventScroll: true })
  }, [sent, asking])

  async function send(choice: AvatarChoice, chosen: Appearance, extra?: Record<string, unknown>) {
    setSaving(false)
    setProblem(null)
    setSent({ choice, look: chosen })
    setProblem(await answer({ choice, card_id: cardId, ...extra }, t(choice)))
  }
  async function savePhoto(chosen: Appearance) {
    if (!sessionId || !cardId || !supportsWebGL()) return null
    const { image, captureVersion } = await captureAvatar(seed, chosen)
    return upload.mutateAsync({ cardId, appearance: chosen, captureVersion, image })
  }
  function takePhoto(chosen: Appearance) {
    setSaving(true)
    setProblem(null)
    return within(savePhoto(chosen), AVATAR_SAVE_LIMIT_MS)
  }
  function confirm(chosen: Appearance, photo: Awaited<ReturnType<typeof takePhoto>>) {
    return send('confirm', chosen, {
      appearance: chosen,
      upload_id: photo?.upload_id ?? null,
      capture_version: photo?.capture_version ?? null,
    })
  }
  async function confirmShown() {
    await confirm(look, await takePhoto(look))
  }
  async function confirmDressed(chosen: Appearance, cheer: () => Promise<void>) {
    if (!canAnswer()) return t(outcome ? 'stale' : 'failed')
    const [photo] = await Promise.all([takePhoto(chosen), cheer()])
    setDressed(chosen)
    void confirm(chosen, photo)
    return null
  }

  return (
    <div ref={host} tabIndex={-1} className={cn('my-3', lookCard.host)}>
      {settled ? (
        <AvatarResult
          phase={phase}
          choice={settled.choice}
          look={settled.look ?? proposed}
          fresh={sent !== null}
        />
      ) : (
        <PhaseCard
          header={<AvatarHeader phase={phase} live />}
          footer={
            <PhaseCardFooter className={lookCard.frame}>
              <div className={lookCard.answer}>
                <p className={lookCard.note}>{t('skipHint')}</p>
                <div>
                  <OutlineActionButton
                    onClick={() => void send('skip', basic)}
                    disabled={locked}
                    label={t('skip')}
                    icon={<SkipForwardIcon className="size-3" strokeWidth={2.5} />}
                  />
                  <MintActionButton
                    onClick={() => void confirmShown()}
                    disabled={locked}
                    label={saving ? t('saving') : t('confirm')}
                    icon={
                      saving ? (
                        <Loader2Icon className="size-3 animate-spin" />
                      ) : (
                        <CheckIcon className="size-3" strokeWidth={3} />
                      )
                    }
                  />
                </div>
              </div>
            </PhaseCardFooter>
          }
        >
          <BuilderBody loose>
            <LookCard
              picture={
                <button
                  type="button"
                  className={lookCard.open}
                  aria-label={title}
                  disabled={locked}
                  onClick={() => setPart('shape')}
                >
                  <LiveMoldy
                    agentId={seed}
                    look={look}
                    entrance={sent ? 'greet' : 'arrive'}
                    available={available}
                    paused={part !== null}
                    onUnavailable={() => setAvailable(false)}
                  />
                </button>
              }
            >
              {reason && sameAppearance(look, proposed) ? (
                <p className={lookCard.reason}>
                  <span className="sr-only">{t('reason')}: </span>
                  {reason}
                </p>
              ) : null}
              <WornItems look={look} disabled={locked} onPick={setPart} />
              {available ? null : <p className={lookCard.note}>{t('noWebgl')}</p>}
              <div className={lookCard.actions}>
                <Button
                  type="button"
                  variant="outline"
                  size="lg"
                  disabled={locked}
                  onClick={() => setPart('shape')}
                >
                  <PaletteIcon aria-hidden />
                  {t('dressUp')}
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="lg"
                  disabled={locked}
                  onClick={() => void send('another', proposed)}
                >
                  <RefreshCwIcon aria-hidden />
                  {t('another')}
                </Button>
              </div>
            </LookCard>
            {problem ? (
              <p role="alert" className={lookCard.problem}>
                {t(problem === 'stale' && ready ? 'failed' : problem)}
              </p>
            ) : null}
          </BuilderBody>
        </PhaseCard>
      )}
      <DressUpDialog
        at={part}
        onClose={() => setPart(null)}
        finalFocus={() => (settled ? host.current : null) ?? true}
        agentId={seed}
        look={look}
        basic={basic}
        saveUnchanged
        words={{
          title,
          save: t('confirm'),
          note: t('photoNote'),
          closeTitle: t('closeTitle'),
          closeDescription: t('closeDescription'),
        }}
        onSave={confirmDressed}
      />
    </div>
  )
}

function AvatarCard({ args, outcome }: { args: AvatarProposalArgs; outcome: Outcome | null }) {
  const seed = args.session_id || NIL_ID
  const phase = args.phase ?? 6
  const proposal = JSON.stringify(args.appearance ?? null)
  const read = useMemo(() => readAppearance(JSON.parse(proposal), seed), [proposal, seed])
  const proposed = useMemo(() => read ?? defaultAppearance(seed), [read, seed])
  const [asked, setAsked] = useState(outcome === null)
  if (outcome === null && !asked) setAsked(true)
  if (asked)
    return (
      <AvatarQuestion
        args={args}
        phase={phase}
        seed={seed}
        proposed={proposed}
        reason={read && typeof args.reason === 'string' ? args.reason : null}
        outcome={outcome}
      />
    )
  return (
    <div className="my-3">
      <AvatarResult
        phase={phase}
        choice={outcome?.choice ?? null}
        look={outcome?.look ?? proposed}
      />
    </div>
  )
}

export function AvatarProposalToolUI({
  args,
  status,
  result,
  toolCallId,
}: ToolCallMessagePartProps<AvatarProposalArgs, unknown>) {
  const outcome = useMemo(
    () =>
      status.type === 'complete' || result !== undefined
        ? readOutcome(result, args.session_id || NIL_ID)
        : null,
    [status.type, result, args.session_id],
  )
  return <AvatarCard key={`${toolCallId}/${args.card_id}`} args={args} outcome={outcome} />
}
