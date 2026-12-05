'use client'

import { useEffect, useRef, useState } from 'react'
import { FileTextIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { DeleteConfirmDialog } from '@/components/shared/delete-confirm-dialog'
import { Button } from '@/components/ui/button'
import { roomFilesApi } from '@/lib/api/room-files'
import type { RoomFileVersion } from '@/lib/types/room-file'
import { formatDisplayBytes } from '@/lib/utils/display-format'
import { RoomFileDownload } from './room-file-download'
import { useRoomFileSelection } from './room-file-selection'
import { RoomFileMetadata, RoomFileRename } from './room-files-metadata'
import { RoomFilePreview } from './room-files-preview'

interface Actions {
  roomId: string
  candidate?: boolean
  assignmentId?: string
  canEdit?: boolean
  onOpenAssignment?: (id: string) => void
  canOpenAssignment?: (id: string) => boolean
  onChanged: () => void
}

export function RoomFilesList({
  versions,
  ...actions
}: Actions & { versions: readonly RoomFileVersion[] }) {
  const t = useTranslations('roomFiles')
  const heads = new Map<string, number>()
  if (actions.canEdit)
    for (const version of versions) {
      heads.set(version.file_id, Math.max(heads.get(version.file_id) ?? 0, version.version))
    }
  return versions.length > 0 ? (
    <ul className="divide-y divide-border">
      {versions.map((version) => (
        <FileRow
          key={`${version.id}/${version.sha256}`}
          {...actions}
          latest={heads.get(version.file_id) === version.version}
          version={version}
        />
      ))}
    </ul>
  ) : (
    <p className="text-sm text-muted-foreground">
      {t(actions.candidate ? 'noCandidates' : 'empty')}
    </p>
  )
}

function FileRow({
  roomId,
  version,
  candidate = false,
  assignmentId,
  canEdit = false,
  onOpenAssignment,
  canOpenAssignment,
  latest,
  onChanged,
}: Actions & { version: RoomFileVersion; latest: boolean }) {
  const canRevoke = !candidate && version.can_revoke === true
  const t = useTranslations('roomFiles')
  const selection = useRoomFileSelection()
  const review = selection?.review
  const controlledCandidate = Boolean(candidate && assignmentId && selection)
  const [action, setAction] = useState<'preview' | 'withdraw' | null>(null)
  const selected = controlledCandidate
    ? review?.assignmentId === assignmentId && review?.versionId === version.id
    : action === 'preview'
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const requestId = useRef<string | null>(null)
  const active = useRef<AbortController | null>(null)
  useEffect(() => () => active.current?.abort(), [])

  async function withdraw() {
    if (active.current || busy || !canRevoke) return
    const controller = new AbortController()
    active.current = controller
    setFailed(false)
    setBusy(true)
    try {
      requestId.current ??= crypto.randomUUID()
      await roomFilesApi.withdraw(roomId, version.id, requestId.current, controller.signal)
      if (controller.signal.aborted) return
      setAction(null)
      onChanged()
    } catch {
      if (!controller.signal.aborted) {
        setFailed(true)
        onChanged()
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false)
      active.current = null
    }
  }

  return (
    <li data-moldy-file-version-id={version.id} className="py-3 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-center gap-3">
        <FileTextIcon aria-hidden="true" className="size-5 shrink-0 text-muted-foreground" />
        <div className="min-w-0 flex-1">
          <p className="break-all text-sm font-medium">{version.name}</p>
          <p className="text-xs text-muted-foreground">
            {t('metadata', {
              version: version.version,
              size: formatDisplayBytes(version.byte_size),
            })}
          </p>
          {!candidate && (
            <RoomFileMetadata
              version={version}
              onOpenAssignment={
                version.related_assignment_id && canOpenAssignment?.(version.related_assignment_id)
                  ? onOpenAssignment
                  : undefined
              }
            />
          )}
        </div>
        <div className="flex flex-wrap gap-1">
          {canEdit && !candidate && (
            <RoomFileRename
              roomId={roomId}
              version={version}
              latest={latest}
              onChanged={onChanged}
            />
          )}
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => {
              if (candidate && assignmentId && selection) selection.open(assignmentId, version.id)
              else setAction('preview')
            }}
          >
            {t('preview')}
          </Button>
          {!candidate && (
            <RoomFileDownload
              roomId={roomId}
              version={version}
              disabled={busy}
              onPendingChange={setBusy}
              onError={onChanged}
            />
          )}
          {canRevoke && !candidate && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={busy}
              onClick={() => setAction('withdraw')}
            >
              {t('withdraw')}
            </Button>
          )}
        </div>
      </div>
      {selected && (
        <RoomFilePreview
          roomId={roomId}
          version={version}
          candidate={candidate}
          publishRequestId={controlledCandidate ? review?.requestId : undefined}
          onClose={() => {
            if (controlledCandidate) selection?.close()
            else setAction(null)
          }}
          onPublished={candidate ? onChanged : undefined}
        />
      )}
      {action === 'withdraw' && canRevoke && (
        <DeleteConfirmDialog
          open
          title={t('withdrawTitle')}
          description={t('nameVersion', { name: version.name, version: version.version })}
          confirmLabel={t('withdraw')}
          isPending={busy}
          error={failed ? t('withdrawFailed') : null}
          onOpenChange={(open) => {
            if (!open) setAction(null)
          }}
          onConfirm={withdraw}
        />
      )}
    </li>
  )
}
