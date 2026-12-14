'use client'

import { createContext, useContext, useState, type ReactNode } from 'react'
import Image from 'next/image'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { DialogShell } from '@/components/shared/dialog-shell'
import { ApiError } from '@/lib/api/client'
import {
  useOpenFields,
  useFieldDraft,
  type Props,
  type Active,
  type Field,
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
  const [query, setQuery] = useState('')
  const description = (f: Field) => {
    switch (f.kind) {
      case 'picture':
        return t('pictureLabel', {
          slide: f.slide,
          shape: f.shape,
          width: f.width,
          height: f.height,
        })
      case 'paragraph':
        return t(`reportText.${f.role}`, { page: f.page })
      case 'pdf':
        return t('pageLine', { page: f.page, content: f.value })
      case 'total':
        return t('totalRow', { sheet: f.sheet })
      case 'alignment':
        return [
          t('changeAlignment', { location: t('pageTable', { page: f.page, table: f.table }) }),
          f.label,
        ]
          .filter(Boolean)
          .join(' · ')
      case 'number':
        return [t('numericAddress', { sheet: f.sheet, address: f.address }), f.label]
          .filter(Boolean)
          .join(' · ')
      case 'word':
        return t('wordAddress', { run: f.run })
      case 'slide':
        return f.role === 'title'
          ? t('slideHeading', { slide: f.slide })
          : t('slideAddress', { slide: f.slide, run: f.run })
      case 'cell':
        return f.page
          ? t('pageCell', { page: f.page, table: f.table, row: f.row, column: f.column })
          : t('cellAddress', { table: f.table, row: f.row, column: f.column })
    }
  }
  const label = (f: Field, choice: string) => {
    if (f.kind === 'total') return t(choice === 'on' ? 'showTotal' : 'hideTotal')
    if (f.kind === 'alignment')
      return t(
        choice === 'CENTER' ? 'justifyCenter' : choice === 'RIGHT' ? 'justifyRight' : 'justifyLeft',
      )
    return choice || t('emptyCell')
  }
  const {
    action,
    key: requestKeyRef,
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
  const words = query.toLowerCase().trim().split(/\s+/).filter(Boolean)
  const visible = review
    ? edited
    : draft.fields.filter((f) => {
        if (!words.length) return true
        const text = (description(f) + ' ' + label(f, f.value)).toLowerCase().replace(/\s/g, '')
        return words.every((word) => text.includes(word))
      })
  function invalid(f: Field) {
    const value = changes[f.index]
    if (value === undefined || value === f.value) return
    if (f.kind === 'number' && f.label && !/^(0|[1-9][0-9]{0,5})$/.test(value))
      return t('invalidCellValue')
    if (f.kind === 'paragraph') {
      if (!value.trim() || value.trim() !== value || /[\r\n\t]/.test(value))
        return t('invalidReportText')
      if (Array.from(value).length > f.limit) return t('fieldTextLimit', { count: f.limit })
      return
    }
    const count = f.kind === 'cell' ? 45 : f.kind === 'slide' ? Array.from(f.value).length : 1000
    if (Array.from(value).length > count) return t('fieldTextLimit', { count })
  }
  function setValue(index: number, value: string) {
    requestKeyRef.current = null
    setChanges((prev) => ({ ...prev, [index]: value }))
  }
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
        {!discard && !review && draft.fields.length > 8 && (
          <div className="sticky top-0 z-10 space-y-1 bg-background pb-2">
            <Input
              type="search"
              value={query}
              placeholder={t('findField')}
              aria-label={t('findField')}
              onChange={(e) => setQuery(e.target.value)}
            />
            <p role="status" className="text-xs text-muted-foreground">
              {visible.length
                ? t('fieldCount', { total: draft.fields.length, shown: visible.length })
                : t('noMatchingFields')}
            </p>
          </div>
        )}
        {!discard &&
          visible.map((f) => {
            const address = description(f)
            const warning = invalid(f)
            if (!review && (f.kind === 'alignment' || f.kind === 'total')) {
              const values = f.kind === 'total' ? ['off', 'on'] : f.options
              return (
                <fieldset disabled={busy} key={f.index} className="grid gap-2">
                  <legend className="pb-2 text-sm font-medium">{address}</legend>
                  <div className="flex flex-wrap gap-1">
                    {values.map((value) => {
                      const selected = (changes[f.index] ?? f.value) === value
                      return (
                        <Button
                          type="button"
                          key={value}
                          size="sm"
                          aria-pressed={selected}
                          variant={selected ? 'default' : 'outline'}
                          onClick={() => setValue(f.index, value)}
                        >
                          {label(f, value)}
                        </Button>
                      )
                    })}
                  </div>
                </fieldset>
              )
            }
            return (
              <label key={f.index} className="grid gap-1 text-sm">
                <span className="text-muted-foreground">{address}</span>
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
                        requestKeyRef.current = null
                        setChanges({
                          ...changes,
                          [f.index]: e.target.checked ? 'highlight' : f.value,
                        })
                      }}
                    />
                  )
                ) : review ? (
                  <span className="break-words">
                    <del>{label(f, f.value)}</del> → <strong>{label(f, changes[f.index])}</strong>
                  </span>
                ) : f.kind === 'paragraph' ? (
                  <Textarea
                    aria-label={address}
                    value={changes[f.index] ?? f.value}
                    aria-invalid={Boolean(warning)}
                    disabled={busy}
                    onChange={(e) => setValue(f.index, e.target.value)}
                  />
                ) : (
                  <Input
                    disabled={busy}
                    value={changes[f.index] ?? f.value}
                    inputMode={f.kind === 'number' && f.label ? 'numeric' : undefined}
                    aria-invalid={Boolean(warning)}
                    onChange={(e) => setValue(f.index, e.target.value)}
                  />
                )}
                {warning && (
                  <span role="alert" className="text-xs text-destructive">
                    {warning}
                  </span>
                )}
              </label>
            )
          })}
        {invalidPicture && <p role="alert">{t('pictureMismatch')}</p>}
        {action.isError && <p role="alert">{error}</p>}
      </DialogShell.Body>
      <DialogShell.Footer>
        {!discard && edited.length > 0 && (
          <span className="mr-auto text-sm text-muted-foreground" aria-live="polite">
            {edited.length > 20 ? t('moreThanLimit') : t('reviewCount', { count: edited.length })}
          </span>
        )}
        <Button variant="outline" disabled={busy} onClick={close}>
          {discard ? t('keepEditing') : t('cancel')}
        </Button>
        {discard ? (
          <Button variant="destructive" onClick={reset}>
            {t('discard')}
          </Button>
        ) : (
          <Button
            disabled={busy || !edited.length || edited.length > 20 || edited.some(invalid)}
            onClick={() => action.mutate(review ? 'commit' : 'review')}
          >
            {review ? t('confirm') : t('review')}
          </Button>
        )}
      </DialogShell.Footer>
    </DialogShell>
  )
}
