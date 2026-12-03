'use client'

import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { useTranslations } from 'next-intl'
import { PencilIcon } from 'lucide-react'

import {
  submitRoomMetadata,
  type RoomMetadataInput,
} from '@/components/chat/presets/room-metadata-command'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { ApiError } from '@/lib/api/errors'
import { currentOrgScope, signalForOrgScope } from '@/lib/org-scope/org-scope-signal'
import type { RoomDetail } from '@/lib/types/room'

type Field = RoomMetadataInput['field']
type Notice = 'saved' | 'conflict' | 'denied' | 'blocked' | 'retry'
type Draft = { text: string; version: number; requestId?: string }
const limits = { name: 200, purpose: 2_000, instructions: 16_000 }

interface FieldProps {
  room: RoomDetail
  field: Field
  onRefresh: () => Promise<void>
}

export function RoomMetadataField({ room, field, onRefresh }: FieldProps) {
  const t = useTranslations('roomMetadata')
  const version = field === 'instructions' ? room.instruction_version : room.metadata_version
  const value = room[field]
  // The content version stays fixed when only publication policy changes.
  // Remount the form and abort its request before displaying the new projection.
  const [projection, setProjection] = useState({ value, version, generation: 0 })
  if (projection.value !== value || projection.version !== version) {
    const policyChanged = projection.version === version && projection.value !== value
    setProjection({ value, version, generation: projection.generation + Number(policyChanged) })
  }
  const editable =
    room.textCommandsAvailable === true &&
    !room.archived_at &&
    room.permissions.includes('can_edit_room') &&
    typeof version === 'number'
  if (!editable) {
    return (
      <SettingsSectionCard title={t(`fields.${field}`)}>
        <p className="whitespace-pre-wrap break-words text-sm">{value || t(`empty.${field}`)}</p>
      </SettingsSectionCard>
    )
  }
  return (
    <EditableRoomField
      key={`${room.id}:${field}:${projection.generation}`}
      roomId={room.id}
      field={field}
      value={value ?? ''}
      version={version}
      onRefresh={onRefresh}
    />
  )
}

function EditableRoomField({
  roomId,
  field,
  value,
  version,
  onRefresh,
}: {
  roomId: string
  field: Field
  value: string
  version: number
  onRefresh: () => Promise<void>
}) {
  const t = useTranslations('roomMetadata')
  const [draft, setDraft] = useState<Draft | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<Notice | null>(null)
  const pending = useRef<AbortController | null>(null)
  const id = useId()
  useEffect(() => () => pending.current?.abort(), [])
  const stale = !!draft && !draft.requestId && version !== draft.version
  const conflict = stale || notice === 'conflict'
  const feedback = conflict ? 'conflict' : notice

  function begin() {
    setDraft({ text: value, version })
    setNotice(null)
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!draft || pending.current || conflict || !draft.text.trim()) return
    const requestId = draft.requestId ?? crypto.randomUUID()
    const control = new AbortController()
    pending.current = control
    const signal =
      signalForOrgScope(currentOrgScope(), '/api/rooms', control.signal) ?? control.signal
    setDraft({ ...draft, requestId })
    setBusy(true)
    setNotice(null)
    try {
      await submitRoomMetadata(
        roomId,
        { field, text: draft.text, expectedVersion: draft.version },
        requestId,
        signal,
      )
      signal.throwIfAborted()
      setDraft(null)
      setNotice('saved')
      await onRefresh()
    } catch (error) {
      if (signal.aborted) return
      const status = error instanceof ApiError ? error.status : undefined
      if (status === 401 || status === 403 || status === 404) {
        setDraft(null)
        setNotice('denied')
        await onRefresh()
      } else if (status === 409) {
        setNotice('conflict')
        await onRefresh()
      } else {
        // The original command ID must survive a lost receipt or unavailable detector.
        setNotice(status === 422 ? 'blocked' : 'retry')
      }
    } finally {
      pending.current = null
      if (!signal.aborted) setBusy(false)
    }
  }

  const fieldLabel = t(`fields.${field}`)
  const fieldProps = draft && {
    id,
    value: draft.text,
    disabled: busy,
    required: true,
    onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => {
      const characters = Array.from(event.target.value)
      // Match the server's Unicode code-point limits, including two-unit emoji.
      setDraft({ text: characters.slice(0, limits[field]).join(''), version: draft.version })
      if (notice !== 'conflict') setNotice(null)
    },
  }
  return (
    <SettingsSectionCard
      title={fieldLabel}
      actions={
        !draft && (
          <Button
            size="sm"
            variant="ghost"
            aria-label={t('edit', { field: fieldLabel })}
            onClick={begin}
          >
            <PencilIcon aria-hidden="true" />
            {t('editAction')}
          </Button>
        )
      }
    >
      {draft && fieldProps ? (
        <form className="space-y-3" onSubmit={save}>
          <label htmlFor={id} className="sr-only">
            {fieldLabel}
          </label>
          {field === 'name' ? <Input {...fieldProps} /> : <Textarea {...fieldProps} rows={4} />}
          <div className="flex flex-wrap gap-2">
            {conflict ? (
              <Button type="button" size="sm" variant="outline" disabled={busy} onClick={begin}>
                {t('reload')}
              </Button>
            ) : (
              <Button type="submit" size="sm" disabled={busy || !draft.text.trim()}>
                {t('save')}
              </Button>
            )}
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={busy}
              onClick={() => {
                setDraft(null)
                setNotice(null)
              }}
            >
              {t('cancel')}
            </Button>
          </div>
        </form>
      ) : (
        <p className="whitespace-pre-wrap break-words text-sm">{value || t(`empty.${field}`)}</p>
      )}
      {feedback && (
        <p role="status" className="mt-2 text-sm text-muted-foreground">
          {t(`notice.${feedback}`)}
        </p>
      )}
    </SettingsSectionCard>
  )
}
