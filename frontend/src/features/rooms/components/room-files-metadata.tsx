'use client'

import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { useLocale, useTranslations } from 'next-intl'

import { useRoomParticipantLabel } from '@/components/chat/room/room-author-label'
import { DialogShell } from '@/components/shared/dialog-shell'
import { FormFieldShell } from '@/components/shared/form-field-shell'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ApiError } from '@/lib/api/errors'
import { roomFilesApi } from '@/lib/api/room-files'
import { isRoomFileName, type RoomFileVersion } from '@/lib/types/room-file'
import { formatDisplayDateTime } from '@/lib/utils/display-format'

export function RoomFileMetadata({
  version,
  onOpenAssignment,
}: {
  version: RoomFileVersion
  onOpenAssignment?: (id: string) => void
}) {
  const t = useTranslations('roomFiles.details')
  const label = useRoomParticipantLabel()
  const locale = useLocale()
  const assignment = version.related_assignment_id
  return (
    <div className="mt-1 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-muted-foreground">
      {version.source_kind && <span>{t(version.source_kind)}</span>}
      {version.author && <span>{t('by', { name: label(version.author) })}</span>}
      <time dateTime={version.created_at}>
        {formatDisplayDateTime(version.created_at, { locale })}
      </time>
      {assignment && onOpenAssignment && (
        <button
          type="button"
          className="text-primary-strong-text underline underline-offset-4"
          onClick={() => onOpenAssignment(assignment)}
        >
          {t('assignment')}
        </button>
      )}
    </div>
  )
}

export function RoomFileRename({
  roomId,
  version,
  latest,
  onChanged,
}: {
  roomId: string
  version: RoomFileVersion
  latest: boolean
  onChanged: () => void
}) {
  const t = useTranslations('roomFiles.rename')
  const formId = useId()
  const [draft, setDraft] = useState<string | null>(null)
  const [error, setError] = useState<'conflict' | 'blocked' | 'failed' | 'unavailable' | null>(null)
  const [busy, setBusy] = useState(false)
  const active = useRef<AbortController | null>(null)
  const intent = useRef<{ name: string; id: string } | null>(null)
  useEffect(() => () => active.current?.abort(), [])

  function close() {
    active.current?.abort()
    active.current = null
    intent.current = null
    setDraft(null)
    setBusy(false)
    setError(null)
  }

  const name = draft?.normalize('NFC') ?? ''
  const extension = version.media_type === 'text/markdown' ? '.md' : '.txt'
  const valid = isRoomFileName(name) && name.toLowerCase().endsWith(extension)
  const canSave =
    valid &&
    name !== version.name &&
    !busy &&
    error !== 'conflict' &&
    error !== 'unavailable' &&
    (latest || error === 'failed')
  async function save(event: FormEvent) {
    event.preventDefault()
    if (!canSave || active.current) return
    const controller = new AbortController()
    active.current = controller
    if (intent.current?.name !== name) intent.current = { name, id: crypto.randomUUID() }
    setBusy(true)
    setError(null)
    try {
      await roomFilesApi.rename(roomId, version, name, intent.current.id, controller.signal)
      if (controller.signal.aborted) return
      close()
      onChanged()
    } catch (reason) {
      if (controller.signal.aborted) return
      if (reason instanceof ApiError && [403, 404, 409].includes(reason.status)) {
        intent.current = null
        setError(reason.status === 409 ? 'conflict' : 'unavailable')
        onChanged()
      } else if (reason instanceof ApiError && [415, 422].includes(reason.status)) {
        intent.current = null
        setError('blocked')
      } else setError('failed')
    } finally {
      if (active.current === controller) {
        active.current = null
        setBusy(false)
      }
    }
  }

  return (
    <>
      {latest && (
        <Button type="button" variant="ghost" size="sm" onClick={() => setDraft(version.name)}>
          {t('title')}
        </Button>
      )}
      {draft !== null && (
        <DialogShell
          open
          onOpenChange={(open) => {
            if (!open) close()
          }}
          height="compact"
          size="sm"
        >
          <DialogShell.Header
            title={t('title')}
            description={t('version', { version: version.version })}
          />
          <DialogShell.Body>
            <form id={formId} onSubmit={save}>
              <FormFieldShell id={`${formId}-name`} label={t('label')}>
                <Input
                  id={`${formId}-name`}
                  value={draft}
                  disabled={busy}
                  onChange={(event) => {
                    setDraft(event.target.value)
                    intent.current = null
                    setError(null)
                  }}
                />
              </FormFieldShell>
              {error && (
                <p role="alert" className="mt-2 text-sm text-destructive">
                  {t(error)}
                </p>
              )}
              {!error && ((name && !valid) || !latest) && (
                <p className="mt-2 text-sm text-muted-foreground">
                  {t(!latest ? 'conflict' : 'invalid', { extension })}
                </p>
              )}
            </form>
          </DialogShell.Body>
          <DialogShell.Footer>
            <Button type="button" variant="outline" onClick={close}>
              {t('cancel')}
            </Button>
            <Button form={formId} type="submit" disabled={!canSave}>
              {t('save')}
            </Button>
          </DialogShell.Footer>
        </DialogShell>
      )}
    </>
  )
}
