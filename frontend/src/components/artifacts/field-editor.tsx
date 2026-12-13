'use client'

import { createContext, useContext, useRef, useState, type ReactNode } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import Image from 'next/image'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { DialogShell } from '@/components/shared/dialog-shell'
import { useDocumentCapabilities } from '@/lib/chat/use-document-uploads'
import { apiFetch, ApiError } from '@/lib/api/client'
import { editorFor } from '@/lib/api/document-editing'
import { readDocumentBytes } from '@/lib/api/document-source'
import { sha256 } from '@/lib/api/document-session'
import {
  artifactKeys,
  finishRevision,
  listArtifactVersions,
  type RevisionProposal,
} from '@/lib/api/artifacts'
import { conversationKeys } from '@/lib/hooks/use-conversations'
import type { ArtifactSummary } from '@/lib/types'

type Field = {
  index: number
  value: string
} & (
  | {
      kind: 'picture'
      slide: number
      shape: number
      width: number
      height: number
      thumbnail: string
    }
  | { kind: 'pdf'; page: number }
  | { kind: 'cell'; table: number; row: number; column: number }
  | { kind: 'word' | 'slide'; run: number; slide: number }
  | { kind: 'number'; sheet: string; address: string }
)
type Draft = { id: string; version_id: string; sha256: string; fields: Field[] }
type Props = {
  artifact: ArtifactSummary
  target: string
  upload?: boolean
  onSaved?: (id: string, version: string, number: number) => void
}

type Active = Pick<Props, 'target' | 'onSaved'> & { draft: Draft; title: string }
const FieldsContext = createContext<((next: Active) => void) | null>(null)

export function FieldEditorHost({ children }: { children: ReactNode }) {
  const [current, setCurrent] = useState<Active | null>(null)
  return (
    <FieldsContext.Provider value={setCurrent}>
      {children}
      {current && <FieldsDialog {...current} reset={() => setCurrent(null)} />}
    </FieldsContext.Provider>
  )
}

export function FieldEditor({ artifact, target, upload, onSaved }: Props) {
  const t = useTranslations('chat.documentRevision')
  const flags = editorFor(useDocumentCapabilities(true).data, artifact.extension ?? '')
  const cache = useQueryClient()
  const copyKey = useRef<string | null>(null)
  const host = useContext(FieldsContext)
  const [local, setLocal] = useState<Active | null>(null)
  async function open() {
    let selected = artifact
    const signal = new AbortController().signal
    if (upload) {
      const bytes = await readDocumentBytes(artifact, true, signal)
      copyKey.current ??= crypto.randomUUID()
      const copy = await apiFetch<{ artifact_id: string }>('/api/documents/working-copies', {
        method: 'POST',
        body: JSON.stringify({
          source_attachment_id: artifact.id,
          target_conversation_id: target,
          expected_sha256: await sha256(bytes),
          intent: 'resume',
          request_id: copyKey.current,
        }),
      })
      selected = (await listArtifactVersions(copy.artifact_id, signal)).current
      void cache.invalidateQueries({ queryKey: artifactKeys.all })
    }
    const result = await apiFetch<Omit<Draft, 'id'>>(
      `/api/artifacts/${selected.id}/edit-fields?version_id=${selected.version_id}`,
    )
    if (result.sha256 !== selected.sha256 || result.version_id !== selected.version_id)
      throw Error('Version mismatch')
    return { ...result, id: selected.id }
  }
  const action = useMutation({ mutationFn: open })
  if (
    !flags?.operations.includes('field_edit') ||
    artifact.size_bytes > flags.max_bytes ||
    (!upload && artifact.conversation_id !== target)
  )
    return null
  const error =
    action.error instanceof ApiError && action.error.message === 'PDF_NO_TEXT'
      ? t('pdfNoText')
      : t('openFailed')
  return (
    <>
      <Button
        size="sm"
        variant="outline"
        disabled={action.isPending}
        onClick={() =>
          action.mutate(undefined, {
            onSuccess: (draft) =>
              (host ?? setLocal)({ draft, target, onSaved, title: artifact.display_name }),
          })
        }
      >
        {upload ? t('editCopy') : t('editFields')}
      </Button>
      {action.isError && <p role="alert">{error}</p>}
      {local && <FieldsDialog {...local} reset={() => setLocal(null)} />}
    </>
  )
}

function FieldsDialog({ draft, target, onSaved, title, reset }: Active & { reset: () => void }) {
  const t = useTranslations('chat.documentRevision')
  const cache = useQueryClient()
  const key = useRef<string | null>(null)
  const [changes, setChanges] = useState<Record<number, string>>({})
  const [review, setReview] = useState<RevisionProposal | null>(null)
  const [picture, setPicture] = useState<{ index: number; png: string } | null>(null)
  const [invalidPicture, setInvalidPicture] = useState(false)
  const [reading, setReading] = useState(false)
  async function pickPicture(field: Extract<Field, { kind: 'picture' }>, file?: File) {
    key.current = null
    setPicture(null)
    setInvalidPicture(false)
    setChanges((prev) => ({ ...prev, [field.index]: field.value }))
    if (!file) return
    setReading(true)
    try {
      if (file.type !== 'image/png' || file.size > 512 * 1024) throw Error()
      const bytes = await file.arrayBuffer()
      const view = new DataView(bytes)
      if (
        view.getUint32(0) !== 0x89504e47 ||
        view.getUint32(4) !== 0x0d0a1a0a ||
        view.getUint32(16) !== field.width ||
        view.getUint32(20) !== field.height
      )
        throw Error()
      const digest = await sha256(bytes)
      if (digest === field.value) throw Error()
      const raw = new Uint8Array(bytes)
      let encoded = ''
      for (let i = 0; i < raw.length; i += 8192)
        encoded += String.fromCharCode(...raw.subarray(i, i + 8192))
      const png = btoa(encoded)
      setPicture({ index: field.index, png })
      setChanges((prev) => ({ ...prev, [field.index]: digest }))
    } catch {
      setInvalidPicture(true)
    } finally {
      setReading(false)
    }
  }
  const [discard, setDiscard] = useState(false)
  const edited = draft.fields.filter((f) => f.index in changes && f.value !== changes[f.index])
  const action = useMutation({
    mutationFn: async (op: 'review' | 'commit' | 'cancel') => {
      if (op === 'review') {
        key.current ??= crypto.randomUUID()
        const row = await apiFetch<RevisionProposal>(`/api/artifacts/${draft.id}/field-proposals`, {
          method: 'POST',
          body: JSON.stringify({
            base_version_id: draft.version_id,
            base_sha256: draft.sha256,
            request_id: key.current,
            changes: edited.map((f) => ({
              index: f.index,
              before: f.value,
              png: picture?.index === f.index ? picture.png : undefined,
              after: changes[f.index],
            })),
          }),
        })
        if (row.request_id !== key.current || row.base_version_id !== draft.version_id)
          throw Error('Incorrect review')
        setReview(row)
      } else if (review) {
        const result = await finishRevision(draft.id, review, op === 'commit')
        if (result) {
          await Promise.all([
            cache.invalidateQueries({ queryKey: artifactKeys.all }),
            cache.invalidateQueries({ queryKey: conversationKeys.files(target) }),
          ])
          onSaved?.(result.artifact_id, result.version_id, result.version_number)
          reset()
        } else {
          key.current = null
          setReview(null)
        }
      }
    },
  })
  const busy = action.isPending || reading
  function close() {
    if (busy) return
    if (review) action.mutate('cancel')
    else if (edited.length && !discard) setDiscard(true)
    else if (discard) setDiscard(false)
    else reset()
  }
  const error =
    action.error instanceof ApiError && action.error.status === 409
      ? t('conflict')
      : t('saveFailed')
  return (
    <DialogShell
      open
      onOpenChange={(value) => {
        if (!value) close()
      }}
      size="lg"
    >
      <DialogShell.Header
        title={title}
        description={discard ? t('dirty') : review ? t('review') : t('fieldHelp')}
      />
      <DialogShell.Body className="space-y-3">
        {!discard &&
          (review ? edited : draft.fields).map((f) => (
            <label key={f.index} className="grid gap-1 text-sm">
              <span className="text-muted-foreground">
                {f.kind === 'picture'
                  ? t('pictureLabel', {
                      slide: f.slide,
                      shape: f.shape,
                      width: f.width,
                      height: f.height,
                    })
                  : f.kind === 'pdf'
                    ? t('pageLine', { page: f.page, content: f.value })
                    : f.kind === 'number'
                      ? t('numericAddress', { sheet: f.sheet, address: f.address })
                      : f.kind === 'word'
                        ? t('wordAddress', { run: f.run })
                        : f.kind === 'slide'
                          ? t('slideAddress', { slide: f.slide, run: f.run })
                          : f.kind === 'cell'
                            ? t('cellAddress', { table: f.table, row: f.row, column: f.column })
                            : null}
              </span>
              {f.kind === 'picture' ? (
                <span className="flex flex-wrap items-center gap-2">
                  <Image
                    unoptimized
                    src={'data:image/png;base64,' + f.thumbnail}
                    alt={t('originalPicture')}
                    width={120}
                    height={80}
                    className="h-20 object-contain"
                  />
                  {picture?.index === f.index && (
                    <Image
                      unoptimized
                      src={'data:image/png;base64,' + picture.png}
                      width={120}
                      height={80}
                      alt={t('newPicture')}
                      className="h-20 object-contain"
                    />
                  )}
                  {!review && (
                    <Input
                      type="file"
                      aria-label={t('replacePng', { slide: f.slide, shape: f.shape })}
                      accept="image/png"
                      disabled={busy || (!!picture && picture.index !== f.index)}
                      onChange={(e) => {
                        void pickPicture(f, e.target.files?.[0])
                        e.target.value = ''
                      }}
                    />
                  )}
                </span>
              ) : f.kind === 'pdf' ? (
                review ? (
                  <strong>{t('highlight')}</strong>
                ) : (
                  <input
                    aria-label={t('pageLine', { page: f.page, content: f.value })}
                    type="checkbox"
                    disabled={busy}
                    checked={changes[f.index] === 'highlight'}
                    onChange={(e) => {
                      key.current = null
                      setChanges({
                        ...changes,
                        [f.index]: e.target.checked ? 'highlight' : f.value,
                      })
                    }}
                  />
                )
              ) : review ? (
                <span className="break-words">
                  <del>{f.value || t('emptyCell')}</del> →{' '}
                  <strong>{changes[f.index] || t('emptyCell')}</strong>
                </span>
              ) : (
                <Input
                  disabled={busy}
                  maxLength={f.kind === 'cell' ? 45 : f.kind === 'slide' ? f.value.length : 1000}
                  value={changes[f.index] ?? f.value}
                  onChange={(e) => {
                    key.current = null
                    setChanges({ ...changes, [f.index]: e.target.value })
                  }}
                />
              )}
            </label>
          ))}
        {invalidPicture && <p role="alert">{t('pictureMismatch')}</p>}
        {action.isError && <p role="alert">{error}</p>}
      </DialogShell.Body>
      <DialogShell.Footer>
        <Button variant="outline" disabled={busy} onClick={close}>
          {discard ? t('keepEditing') : t('cancel')}
        </Button>
        {discard ? (
          <Button variant="destructive" onClick={reset}>
            {t('discard')}
          </Button>
        ) : (
          <Button
            disabled={busy || !edited.length || edited.length > 20}
            onClick={() => action.mutate(review ? 'commit' : 'review')}
          >
            {review ? t('confirm') : t('review')}
          </Button>
        )}
      </DialogShell.Footer>
    </DialogShell>
  )
}
