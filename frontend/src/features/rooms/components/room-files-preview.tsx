'use client'

import { useEffect, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { DialogShell } from '@/components/shared/dialog-shell'
import { Button } from '@/components/ui/button'
import { ApiError } from '@/lib/api/errors'
import { roomFilesApi } from '@/lib/api/room-files'
import { useRoomFileVersions } from '@/lib/hooks/use-room-files'
import type { RoomFileVersion } from '@/lib/types/room-file'
import { RoomFileDownload } from './room-file-download'

interface PreviewProps {
  roomId: string
  version: RoomFileVersion
  candidate?: boolean
  publishRequestId?: string
  onClose: () => void
  onPublished?: () => void
}

export function RoomFilePreview(props: PreviewProps) {
  // Version and digest identify the exact bytes approved in this preview. A replacement
  // never inherits either the previous text or the previous publication request ID.
  return (
    <VerifiedPreview
      key={`${props.roomId}/${props.version.id}/${props.version.sha256}`}
      {...props}
    />
  )
}

function VerifiedPreview({
  roomId,
  version,
  candidate = false,
  publishRequestId,
  onClose,
  onPublished,
}: PreviewProps) {
  const t = useTranslations('roomFiles')
  const [content, setContent] = useState<string | null>(null)
  const [readFailed, setReadFailed] = useState(false)
  const [unavailable, setUnavailable] = useState(false)
  const [generation, setGeneration] = useState(0)
  const [publishing, setPublishing] = useState(false)
  const [publishFailed, setPublishFailed] = useState(false)
  const requestId = useRef<string | null>(null)
  const publishController = useRef<AbortController | null>(null)

  function checkAccess(error: unknown) {
    if (error instanceof ApiError && [401, 403, 404, 410].includes(error.status)) {
      setContent(null)
      setUnavailable(true)
    }
  }

  useEffect(() => {
    const controller = new AbortController()
    void roomFilesApi.preview(roomId, version, candidate, controller.signal).then(
      (body) => {
        if (!controller.signal.aborted) setContent(body)
      },
      (error: unknown) => {
        if (!controller.signal.aborted) {
          checkAccess(error)
          setContent(null)
          setReadFailed(true)
        }
      },
    )
    return () => {
      controller.abort()
      publishController.current?.abort()
    }
  }, [roomId, version, candidate, generation])

  async function publish() {
    if (content === null || !candidate || !onPublished || publishController.current) return
    const controller = new AbortController()
    publishController.current = controller
    requestId.current ??= publishRequestId ?? crypto.randomUUID()
    setPublishing(true)
    setPublishFailed(false)
    try {
      await roomFilesApi.publish(roomId, version, requestId.current, controller.signal)
      if (!controller.signal.aborted) {
        onPublished()
        onClose()
      }
    } catch (error) {
      if (controller.signal.aborted) return
      if (error instanceof ApiError && [401, 403, 404, 409, 422].includes(error.status)) {
        setContent(null)
        setReadFailed(true)
        requestId.current = null
      }
      setPublishFailed(true)
    } finally {
      if (!controller.signal.aborted) setPublishing(false)
      publishController.current = null
    }
  }

  if (unavailable) return <MissingFilePreview onClose={onClose} loading={false} />

  return (
    <DialogShell
      open
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      size="md"
      height="fixed"
    >
      <DialogShell.Header
        title={t('preview')}
        description={t('nameVersion', { name: version.name, version: version.version })}
      />
      <DialogShell.Body>
        {content !== null ? (
          <pre
            data-moldy-preview-version-id={version.id}
            className="whitespace-pre-wrap break-words font-mono text-sm"
          >
            {content}
          </pre>
        ) : readFailed ? (
          <div className="space-y-3">
            <p role="alert" className="text-sm text-muted-foreground">
              {t('previewFailed')}
            </p>
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => {
                setReadFailed(false)
                setGeneration((value) => value + 1)
              }}
            >
              {t('retry')}
            </Button>
          </div>
        ) : (
          <p role="status" className="text-sm text-muted-foreground">
            {t('loading')}
          </p>
        )}
        {publishFailed && content !== null && (
          <p role="alert" className="text-sm text-destructive">
            {t('publishFailed')}
          </p>
        )}
      </DialogShell.Body>
      {!candidate && content !== null && (
        <DialogShell.Footer>
          <RoomFileDownload roomId={roomId} version={version} onError={checkAccess} />
        </DialogShell.Footer>
      )}
      {candidate && onPublished && (
        <DialogShell.Footer>
          <Button
            type="button"
            disabled={content === null || publishing}
            onClick={() => void publish()}
          >
            {t('publish')}
          </Button>
        </DialogShell.Footer>
      )}
    </DialogShell>
  )
}

export function RoomSharedFilePreview({
  roomId,
  versionId,
  onClose,
  resetGeneration = 0,
}: {
  roomId: string
  versionId: string | null
  onClose: () => void
  resetGeneration?: number
}) {
  const list = useRoomFileVersions(roomId, Boolean(versionId), resetGeneration)
  const version = list.data?.items.find((item) => item.id === versionId)
  return version ? (
    <RoomFilePreview key={resetGeneration} roomId={roomId} version={version} onClose={onClose} />
  ) : (
    <MissingFilePreview onClose={onClose} loading={Boolean(versionId) && list.isPending} />
  )
}

function MissingFilePreview({ onClose, loading }: { onClose: () => void; loading: boolean }) {
  const t = useTranslations('roomFiles')
  return (
    <DialogShell
      open
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      height="auto"
    >
      <DialogShell.Header title={t('preview')} />
      <DialogShell.Body>
        <p role="status" className="text-sm text-muted-foreground">
          {t(loading ? 'loading' : 'unavailable')}
        </p>
      </DialogShell.Body>
    </DialogShell>
  )
}
