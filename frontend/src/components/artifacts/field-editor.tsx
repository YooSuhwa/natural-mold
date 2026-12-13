'use client'

import { createContext, useContext, useState, type ReactNode } from 'react'
import Image from 'next/image'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { DialogShell } from '@/components/shared/dialog-shell'
import { ApiError } from '@/lib/api/client'
import {
  useOpenFields,
  useFieldDraft,
  type Props,
  type Active,
} from '@/lib/hooks/use-document-fields'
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
  const host = useContext(FieldsContext)
  const [local, setLocal] = useState<Active | null>(null)
  const { action, flags } = useOpenFields({ artifact, target, upload })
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
  const {
    action,
    key,
    changes,
    setChanges,
    review,
    picture,
    invalidPicture,
    pickPicture,
    discard,
    setDiscard,
    edited,
    busy,
  } = useFieldDraft({ draft, target, onSaved, title, reset })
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
