'use client'

import { useId, useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { BoxIcon, Loader2Icon, PaletteIcon, RefreshCwIcon } from 'lucide-react'
import {
  defaultAppearance,
  expressions,
  type Appearance,
  type AppearanceRecord,
  type Expression,
} from '@moldy/moldy-character/appearance'
import { AgentAppearancePreview } from '@/components/agent/agent-appearance-preview'
import { AgentAvatar } from '@/components/agent/agent-avatar'
import { AppearanceEditorPanel, sameAppearance } from '@/components/agent/appearance-editor-panel'
import { DeleteConfirmDialog } from '@/components/shared/delete-confirm-dialog'
import { Button } from '@/components/ui/button'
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

const SELECT_CLASS = 'h-9 w-full rounded-md border border-input bg-background px-3 text-sm'

type SaveMessage = 'conflict' | 'invalid' | 'saveFailed' | null

interface AgentAppearancePanelProps {
  agentId: string
  name: string
  image: AgentAppearanceImage
  active: boolean
}

export function AgentAppearancePanel({ agentId, name, image, active }: AgentAppearancePanelProps) {
  const t = useTranslations('agent.settings.appearance')
  const ta = useTranslations('agent.settings.avatar')
  const headingId = useId()
  const appearanceQuery = useAgentAppearance(agentId)
  const record = appearanceQuery.data
  const saveAppearance = useSaveAgentAppearance(agentId)
  const { busy, notice, webgl, captureVersion, autoPaused, sync } = useAgentAvatarSync(
    agentId,
    image,
    record,
  )
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState<Appearance | null | undefined>(undefined)
  const [expression, setExpression] = useState<Expression>('neutral')
  const [message, setMessage] = useState<SaveMessage>(null)
  const [convert, setConvert] = useState<'ask' | 'changed' | null>(null)

  const canEdit = record?.can_edit === true
  const imageProtected = protectedAgentImage(image)
  const saved = record?.appearance ?? null
  const current = draft === undefined ? saved : draft
  const look = current ?? defaultAppearance(agentId)
  const dirty = draft !== undefined && !sameAppearance(draft, saved)
  const working = saveAppearance.isPending || busy !== null
  const outOfSync =
    notice === 'pending' ||
    notice === 'timeout' ||
    notice === 'stopped' ||
    autoPaused ||
    (!!record && captureVersion !== null && avatarRecaptureNeeded(image, record, captureVersion))
  const showRegenerate = canEdit && webgl !== false && !imageProtected && outOfSync
  const syncPending =
    notice === 'pending' ||
    notice === 'timeout' ||
    notice === 'stopped' ||
    notice === 'noWebgl' ||
    autoPaused

  function edit(next: Appearance | null) {
    setMessage(null)
    setDraft(next)
  }

  async function handleSave() {
    if (!record || !dirty || working) return
    setMessage(null)
    let stored: AppearanceRecord
    try {
      stored = await saveAppearance.mutateAsync({
        expectedVersion: record.version,
        appearance: draft ?? null,
      })
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        setMessage('conflict')
        void appearanceQuery.refetch()
      } else if (error instanceof ApiError && [400, 422].includes(error.status)) {
        setMessage('invalid')
      } else {
        setMessage('saveFailed')
      }
      return
    }
    setDraft(undefined)
    toast.success(t('saved'))
    if (!imageProtected) await sync(stored, { lookSaved: true })
  }

  async function handleRegenerate() {
    if (!record || working) return
    if ((await sync(record)) === 'uploaded') toast.success(ta('regenerated'))
  }

  async function handleConvert() {
    const imageEtag = record?.image_etag
    if (!record || !imageEtag || working) return
    setConvert(null)
    const outcome = await sync(record, { imageEtag, replaceGenerated: true })
    if (outcome === 'conflict') setConvert('changed')
    else if (outcome === 'uploaded') toast.success(ta('regenerated'))
  }

  const saveLabel = saveAppearance.isPending
    ? t('saving')
    : busy === 'capturing'
      ? t('capturing')
      : busy === 'uploading'
        ? t('uploading')
        : t('save')

  return (
    <div role="region" className="moldy-card flex flex-col gap-4 p-6" aria-labelledby={headingId}>
      <h3 id={headingId} className="text-sm font-semibold">
        {t('title')}
      </h3>
      <div className="flex flex-col items-center gap-3">
        <div className="relative">
          <AgentAvatar imageUrl={image.image_url} name={name} size="xl" />
        </div>
        {syncPending ? (
          <div role="status" className="flex flex-col items-center gap-1 text-center">
            <p className="text-sm font-medium">{ta('syncPending')}</p>
            {notice === 'timeout' || notice === 'stopped' || notice === 'noWebgl' ? (
              <p className="text-xs text-muted-foreground">
                {ta(notice === 'stopped' && !image.image_url ? 'stoppedWithoutImage' : notice)}
              </p>
            ) : null}
            {autoPaused ? (
              <p className="text-xs text-muted-foreground">{ta('autoPaused')}</p>
            ) : null}
          </div>
        ) : notice === 'kept' ? (
          <p role="status" className="text-center text-xs text-muted-foreground">
            {ta('kept')}
          </p>
        ) : null}
        {imageProtected ? (
          <p className="text-center text-xs text-muted-foreground">{ta('protected')}</p>
        ) : null}
        <div className="flex flex-wrap justify-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            aria-expanded={editing}
            disabled={!canEdit}
            onClick={() => setEditing((open) => !open)}
          >
            <PaletteIcon className="size-4" />
            {editing ? t('closeEditor') : t('edit')}
          </Button>
          {showRegenerate ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={working}
              aria-busy={busy !== null && !editing}
              onClick={() => void handleRegenerate()}
            >
              {busy !== null && !saveAppearance.isPending ? (
                <Loader2Icon className="size-4 animate-spin" />
              ) : (
                <RefreshCwIcon className="size-4" />
              )}
              {busy !== null ? ta('regenerating') : ta('regenerate')}
            </Button>
          ) : null}
          {canEdit && imageProtected && webgl !== false ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={working}
              onClick={() => setConvert('ask')}
            >
              <BoxIcon className="size-4" />
              {ta('convert')}
            </Button>
          ) : null}
        </div>
      </div>

      {editing && canEdit ? (
        <form
          className="flex flex-col gap-4 border-t border-border/60 pt-4"
          onSubmit={(event) => {
            event.preventDefault()
            void handleSave()
          }}
        >
          {active ? (
            <AgentAppearancePreview
              agentId={agentId}
              appearance={look}
              expression={expression}
              label={t('preview', { name })}
              unavailableLabel={t('noPreview')}
            />
          ) : null}
          <label className="flex flex-col gap-1 text-xs font-medium">
            {t('expression')}
            <select
              className={SELECT_CLASS}
              value={expression}
              onChange={(event) => setExpression(event.target.value as Expression)}
            >
              {expressions.map((id) => (
                <option key={id} value={id}>
                  {t(`options.${id}`)}
                </option>
              ))}
            </select>
          </label>
          <AppearanceEditorPanel appearance={look} onChange={edit} disabled={working} />
          {message ? (
            <p role="alert" className="text-xs text-destructive">
              {t(message)}
            </p>
          ) : null}
          <p className="text-xs text-muted-foreground">{t('scope')}</p>
          <div className="flex justify-end gap-2">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={working}
              onClick={() => {
                setDraft(undefined)
                setMessage(null)
                setEditing(false)
              }}
            >
              {t('cancel')}
            </Button>
            <Button type="submit" size="sm" disabled={!dirty || working} aria-busy={working}>
              {working ? <Loader2Icon className="size-4 animate-spin" /> : null}
              {saveLabel}
            </Button>
          </div>
        </form>
      ) : null}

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
