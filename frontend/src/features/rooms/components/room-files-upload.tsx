'use client'

import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { UploadIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { FormFieldShell } from '@/components/shared/form-field-shell'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { ApiError } from '@/lib/api/errors'
import { roomFilesApi } from '@/lib/api/room-files'
import { currentOrgScope, signalForOrgScope } from '@/lib/org-scope/org-scope-signal'
import { isRoomFileName, ROOM_FILE_MAX_BYTES, type RoomFileVersion } from '@/lib/types/room-file'

interface RoomFilesUploadProps {
  roomId: string
  versions: readonly RoomFileVersion[]
  onChanged: () => void
}

function uploadError(error: unknown) {
  if (error instanceof ApiError) {
    switch (error.status) {
      case 403:
      case 404:
        return 'unavailable'
      case 409:
        return 'conflict'
      case 413:
        return 'tooLarge'
      case 415:
        return 'unsupported'
      case 422:
        return 'blocked'
    }
  }
  return 'failed'
}

export function RoomFilesUpload(props: RoomFilesUploadProps) {
  return <UploadForm key={`${props.roomId}:${currentOrgScope().generation}`} {...props} />
}

function UploadForm({ roomId, versions, onChanged }: RoomFilesUploadProps) {
  const t = useTranslations('roomFiles.upload')
  const formId = useId()
  const fileInput = useRef<HTMLInputElement>(null)
  const [orgScope] = useState(currentOrgScope)
  const [previous, setPrevious] = useState<RoomFileVersion>()
  const [file, setFile] = useState<File>()
  const [feedback, setFeedback] = useState<ReturnType<typeof uploadError> | 'registered'>()
  const [busy, setBusy] = useState(false)
  const requestId = useRef<string | undefined>(undefined)
  const active = useRef<AbortController | null>(null)
  useEffect(() => () => active.current?.abort(), [])

  const heads = new Map<string, RoomFileVersion>()
  for (const version of versions) {
    if (version.version > (heads.get(version.file_id)?.version ?? 0))
      heads.set(version.file_id, version)
  }
  const currentHead = previous && heads.get(previous.file_id)
  const changedHead = previous && previous.id !== currentHead?.id
  // A lost response might itself have advanced the head. Its retry must carry the exact
  // client ID and the original expected version until the service returns its receipt.
  const needsSelection = feedback === 'conflict' || (changedHead && !busy && feedback !== 'failed')
  const options = [
    { value: 'new', label: t('newFile') },
    ...Array.from(heads.values(), (version) => ({
      value: version.file_id,
      label: t('targetVersion', { name: version.name, version: version.version }),
    })),
  ]

  function selectTarget(version?: RoomFileVersion) {
    requestId.current = undefined
    setPrevious(version)
    setFeedback(undefined)
  }

  function clearFile() {
    requestId.current = undefined
    setFile(undefined)
    if (fileInput.current) fileInput.current.value = ''
  }

  async function register(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (active.current || !file || needsSelection || (previous && !currentHead)) return
    const controller = new AbortController()
    const signal = signalForOrgScope(orgScope, '/api/rooms', controller.signal) ?? controller.signal
    if (signal.aborted) return
    active.current = controller
    setBusy(true)
    setFeedback(undefined)
    requestId.current ??= crypto.randomUUID()
    try {
      await roomFilesApi.register(roomId, file, requestId.current, previous, signal)
    } catch (error) {
      if (!signal.aborted) {
        const reason = uploadError(error)
        setFeedback(reason)
        if (reason === 'unavailable') clearFile()
        if (reason === 'unavailable' || reason === 'conflict') onChanged()
      }
      return
    } finally {
      active.current = null
      if (!signal.aborted) setBusy(false)
    }
    if (signal.aborted) return
    clearFile()
    setPrevious(undefined)
    setFeedback('registered')
    onChanged()
  }

  return (
    <form aria-label={t('title')} onSubmit={register} className="grid gap-3 border-t pt-4">
      <h3 className="text-sm font-medium">{t('title')}</h3>
      <div className="grid items-end gap-3 sm:grid-cols-2">
        <FormFieldShell id={`${formId}-target`} label={t('target')}>
          <Select<string>
            items={options}
            value={currentHead?.file_id ?? 'new'}
            disabled={busy}
            onValueChange={(value) => selectTarget(value ? heads.get(value) : undefined)}
          >
            <SelectTrigger id={`${formId}-target`} className="w-full">
              <SelectValue>
                {previous && currentHead
                  ? t('targetVersion', { name: currentHead.name, version: previous.version })
                  : t('newFile')}
              </SelectValue>
            </SelectTrigger>
            <SelectContent>
              {options.map((option) => (
                <SelectItem key={option.value} value={option.value}>
                  {option.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </FormFieldShell>
        <FormFieldShell id={`${formId}-file`} label={t('file')} description={t('formats')}>
          <Input
            ref={fileInput}
            type="file"
            id={`${formId}-file`}
            aria-describedby={`${formId}-file-description`}
            accept=".txt,.md"
            disabled={busy}
            onChange={(event) => {
              const selected = event.currentTarget.files?.[0]
              if (
                selected &&
                (!isRoomFileName(selected.name) || selected.size > ROOM_FILE_MAX_BYTES)
              ) {
                clearFile()
                setFeedback(selected.size > ROOM_FILE_MAX_BYTES ? 'tooLarge' : 'unsupported')
                return
              }
              requestId.current = undefined
              setFile(selected)
              setFeedback(undefined)
            }}
          />
        </FormFieldShell>
      </div>
      {needsSelection ? (
        <div className="flex flex-wrap items-center gap-2">
          <p role="status" className="text-sm text-muted-foreground">
            {t('conflict')}
          </p>
          <Button
            variant="outline"
            size="sm"
            type="button"
            onClick={() => selectTarget(currentHead)}
          >
            {currentHead ? t('useLatest') : t('newFile')}
          </Button>
        </div>
      ) : feedback ? (
        <p role={feedback === 'registered' ? 'status' : 'alert'} className="text-sm">
          {t(feedback)}
        </p>
      ) : null}
      <Button
        type="submit"
        size="sm"
        variant="outline"
        className="justify-self-start"
        disabled={busy || !file || Boolean(needsSelection) || Boolean(previous && !currentHead)}
      >
        <UploadIcon aria-hidden="true" />
        {t(busy ? 'busy' : feedback === 'failed' ? 'retry' : previous ? 'addVersion' : 'submit')}
      </Button>
    </form>
  )
}
