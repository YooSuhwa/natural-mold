'use client'
import lookCard from '@/components/agent/dress-up/look-card.module.css'

import { useId, useMemo, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { BoxIcon, Loader2Icon, PaletteIcon, RefreshCwIcon } from 'lucide-react'
import {
  defaultAppearance,
  sameAppearance,
  type Appearance,
  type AppearanceRecord,
} from '@moldy/moldy-character/appearance'
import { AgentAvatar } from '@/components/agent/agent-avatar'
import { DressUpDialog } from '@/components/agent/dress-up/lazy-dialog'
import { LookCard } from '@/components/agent/dress-up/look-card'
import { useVisible } from '@/components/agent/dress-up/use-visible'
import { WornItems } from '@/components/agent/dress-up/worn-items'
import { DeleteConfirmDialog } from '@/components/shared/delete-confirm-dialog'
import { Button } from '@/components/ui/button'
import { within } from '@/lib/agents/avatar-capture'
import type { DressUpPart } from '@/lib/agents/dress-up/outfit'
import { ApiError } from '@/lib/api/client'
import { useAgentAppearance, useSaveAgentAppearance } from '@/lib/hooks/use-agents'
import type { Agent } from '@/lib/types'
import {
  avatarRecaptureNeeded,
  protectedAgentImage,
  useAgentAvatarSync,
} from '../../_hooks/use-agent-avatar-sync'

export type AgentAppearanceImage = Pick<
  Agent,
  'image_url' | 'image_source' | 'image_appearance_version' | 'image_capture_version'
>

const PHOTO_WAIT_MS = 3_000

interface AgentAppearancePanelProps {
  agentId: string
  name: string
  image: AgentAppearanceImage
}

export function AgentAppearancePanel({ agentId, name, image }: AgentAppearancePanelProps) {
  const t = useTranslations('agent.settings.appearance')
  const ta = useTranslations('agent.settings.avatar')
  const td = useTranslations('agent.dressUp')
  const headingId = useId()
  const host = useRef<HTMLDivElement>(null)
  const visible = useVisible(host)
  const appearanceQuery = useAgentAppearance(agentId)
  const record = appearanceQuery.data
  const saveAppearance = useSaveAgentAppearance(agentId)
  const { busy, notice, webgl, captureVersion, autoPaused, sync } = useAgentAvatarSync(
    agentId,
    image,
    record,
  )
  const [part, setPart] = useState<DressUpPart | null>(null)
  const [convert, setConvert] = useState<'ask' | 'changed' | null>(null)
  const [firstImage] = useState(image.image_url)

  const canEdit = record?.can_edit === true
  const imageProtected = protectedAgentImage(image)
  const basic = useMemo(() => defaultAppearance(agentId), [agentId])
  const look = record?.appearance ?? basic
  const title = td('title', { name })
  const syncPending =
    notice === 'pending' ||
    notice === 'timeout' ||
    notice === 'stopped' ||
    notice === 'noWebgl' ||
    autoPaused
  const outOfSync =
    (syncPending && notice !== 'noWebgl') ||
    (!!record && captureVersion !== null && avatarRecaptureNeeded(image, record, captureVersion))
  const showRegenerate = canEdit && webgl !== false && !imageProtected && outOfSync

  async function save(next: Appearance, cheer: () => Promise<void>) {
    if (!record) return t('saveFailed')
    let stored: AppearanceRecord
    try {
      stored = await saveAppearance.mutateAsync({
        expectedVersion: record.version,
        appearance: sameAppearance(next, basic) ? null : next,
      })
    } catch (error) {
      const status = error instanceof ApiError ? error.status : null
      if (status !== 409) return t(status === 400 || status === 422 ? 'invalid' : 'saveFailed')
      await appearanceQuery.refetch()
      return t('conflict')
    }
    const photo = imageProtected ? Promise.resolve() : sync(stored, { lookSaved: true })
    await Promise.all([within<unknown>(photo, PHOTO_WAIT_MS), cheer()])
    toast.success(t('saved'))
    return null
  }

  async function handleRegenerate() {
    if (!record || busy) return
    if ((await sync(record)) === 'uploaded') toast.success(ta('regenerated'))
  }

  async function handleConvert() {
    const imageEtag = record?.image_etag
    if (!record || !imageEtag || busy) return
    setConvert(null)
    const outcome = await sync(record, { imageEtag, replaceGenerated: true })
    if (outcome === 'conflict') setConvert('changed')
    else if (outcome === 'uploaded') toast.success(ta('regenerated'))
  }

  return (
    <div
      ref={host}
      role="region"
      className="moldy-card flex flex-col gap-4 p-6"
      aria-labelledby={headingId}
    >
      <h3 id={headingId} className="text-sm font-semibold">
        {t('title')}
      </h3>
      <LookCard
        picture={
          <button
            type="button"
            className={lookCard.photo}
            data-fresh={image.image_url === firstImage ? undefined : ''}
            aria-label={title}
            disabled={!canEdit}
            onClick={() => setPart('shape')}
          >
            <AgentAvatar key={image.image_url} imageUrl={image.image_url} name={name} size="xl" />
          </button>
        }
      >
        {record ? (
          <WornItems look={look} wanted={visible} onPick={canEdit ? setPart : undefined} />
        ) : null}
        <p className={lookCard.note}>{imageProtected ? ta('protected') : t('scope')}</p>
        {syncPending ? (
          <div role="status" className={lookCard.note}>
            <p className={lookCard.strong}>{ta('syncPending')}</p>
            {notice === 'timeout' || notice === 'stopped' || notice === 'noWebgl' ? (
              <p>{ta(notice === 'stopped' && !image.image_url ? 'stoppedWithoutImage' : notice)}</p>
            ) : null}
            {autoPaused ? <p>{ta('autoPaused')}</p> : null}
          </div>
        ) : notice === 'kept' ? (
          <p role="status" className={lookCard.note}>
            {ta('kept')}
          </p>
        ) : null}
        <div className={lookCard.actions}>
          <Button
            type="button"
            variant="outline"
            size="lg"
            disabled={!canEdit}
            onClick={() => setPart('shape')}
          >
            <PaletteIcon aria-hidden />
            {t('dressUp')}
          </Button>
          {showRegenerate ? (
            <Button
              type="button"
              variant="ghost"
              size="lg"
              disabled={busy !== null}
              aria-busy={busy !== null}
              onClick={() => void handleRegenerate()}
            >
              {busy !== null ? (
                <Loader2Icon className="animate-spin" aria-hidden />
              ) : (
                <RefreshCwIcon aria-hidden />
              )}
              {busy !== null ? ta('regenerating') : ta('regenerate')}
            </Button>
          ) : null}
          {canEdit && imageProtected && webgl !== false ? (
            <Button
              type="button"
              variant="ghost"
              size="lg"
              disabled={busy !== null}
              onClick={() => setConvert('ask')}
            >
              <BoxIcon aria-hidden />
              {ta('convert')}
            </Button>
          ) : null}
        </div>
      </LookCard>

      <DressUpDialog
        at={part}
        onClose={() => setPart(null)}
        agentId={agentId}
        look={look}
        basic={basic}
        photoFollows={!imageProtected}
        words={{
          title,
          save: t('save'),
          note: imageProtected ? t('protectedNote') : t('photoNote'),
          closeTitle: t('closeTitle'),
          closeDescription: t('closeDescription'),
        }}
        onSave={save}
      />
      <DeleteConfirmDialog
        destructive={false}
        open={convert !== null && imageProtected}
        onOpenChange={(open) => {
          if (!open) setConvert(null)
        }}
        title={ta('convertDialog.title')}
        description={
          convert === 'changed' ? ta('convertDialog.changed') : ta('convertDialog.description')
        }
        confirmLabel={ta('convertDialog.confirm')}
        isPending={appearanceQuery.isFetching}
        onConfirm={() => void handleConvert()}
      />
    </div>
  )
}
