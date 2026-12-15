'use client'

import { useState } from 'react'
import { MessageSquareTextIcon, PencilIcon, Trash2Icon, XIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { IconButton } from '@/components/shared/icon-button'
import { Textarea } from '@/components/ui/textarea'
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from '@/components/ui/popover'
import {
  noteKey,
  type DocumentNote,
  type DocumentSelection,
} from '@/lib/chat/context/document-annotations'
import { DocumentAnnotationMarks } from './document-annotation-marks'
import styles from './document-annotations.module.css'

export function AnnotationExcerpt({
  name,
  version,
  selection,
}: {
  readonly name: string
  readonly version: number
  readonly selection: DocumentSelection
}) {
  const t = useTranslations('chat.sideChat')
  const location = selection.page
    ? t('documentPage', { page: selection.page })
    : selection.sheet
      ? selection.sheet + '!' + selection.cells
      : null
  return (
    <div className="min-w-0 flex-1 space-y-1">
      <div className="flex min-w-0 flex-wrap gap-x-1 text-xs text-muted-foreground">
        <span className="min-w-0 truncate">{name}</span>
        <span className="break-all">
          v{version}
          {location ? ' · ' + location : ''}
        </span>
      </div>
      <blockquote className="max-h-32 overflow-auto whitespace-pre-wrap break-words text-sm leading-relaxed">
        {selection.quote}
      </blockquote>
      {selection.comment && (
        <p className="max-h-32 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-muted px-2.5 py-2 text-sm">
          {selection.comment}
        </p>
      )}
    </div>
  )
}

type Panel = 'list' | { key: string; anchor?: HTMLElement } | null
type Props = {
  readonly notes: readonly DocumentNote[]
  readonly onChange: (next: readonly DocumentNote[]) => boolean
  readonly host?: HTMLElement | null
}

export function DocumentAnnotationChip({ notes, onChange, host }: Props) {
  const t = useTranslations('chat.sideChat')
  const [panel, setPanel] = useState<Panel>(null)
  const [comment, setComment] = useState('')
  const [hover, setHover] = useState<string>()
  const editing = panel && panel !== 'list' ? panel : null
  const edit = (key: string, anchor?: HTMLElement) => {
    const note = notes.find((n) => noteKey(n) === key)
    if (!note) return
    setComment(note.selection.comment ?? '')
    setPanel({ key, anchor })
  }
  const remove = (note: DocumentNote) => {
    if (!onChange(notes.filter((n) => n !== note))) return
    setPanel(notes.length > 1 && !editing?.anchor ? 'list' : null)
    setHover(undefined)
  }
  const label = t('annotationCount', { count: notes.length })
  const finish = () => setPanel(editing?.anchor ? null : 'list')
  const save = () => {
    const next = notes.map((note) =>
      noteKey(note) !== editing?.key
        ? note
        : {
            ...note,
            selection: { ...note.selection, comment: comment.trim() || undefined },
          },
    )
    if (!onChange(next)) return toast.error(t('annotationLimit'))
    finish()
  }
  return (
    <div
      className="flex min-w-0 flex-wrap items-center gap-1.5 px-1 pb-1.5"
      data-testid="document-annotations"
    >
      {host && (
        <DocumentAnnotationMarks
          host={host}
          notes={notes}
          active={editing?.key ?? hover}
          onSelect={edit}
        />
      )}
      <Popover
        open={!!panel}
        onOpenChange={(open) => {
          setPanel(open ? 'list' : null)
          setHover(undefined)
        }}
      >
        <div className="inline-flex min-w-0 items-center rounded-lg border border-border bg-background">
          <PopoverTrigger className="inline-flex min-h-8 items-center gap-1.5 rounded-lg px-2.5 text-sm font-medium hover:bg-accent">
            <MessageSquareTextIcon className="size-4 text-muted-foreground" aria-hidden="true" />
            {label}
          </PopoverTrigger>
          <IconButton
            label={t('clearAnnotations')}
            size="icon-sm"
            className="text-muted-foreground"
            onClick={() => onChange([])}
          >
            <XIcon className="size-3.5" />
          </IconButton>
        </div>
        <PopoverContent
          anchor={editing?.anchor}
          side="top"
          align={editing?.anchor ? 'center' : 'start'}
          className={styles.panel + ' w-96 p-1'}
        >
          <PopoverTitle className="sr-only">{label}</PopoverTitle>
          <ol className="divide-y divide-border">
            {notes.map((note, index) => {
              const key = noteKey(note)
              if (editing && key !== editing.key) return null
              const number = index + 1
              const name = note.reference.label ?? t('quotedExcerpt')
              return (
                <li key={key} className="space-y-3 p-3">
                  <div className="flex min-w-0 items-start gap-2">
                    <span className="text-sm tabular-nums text-muted-foreground">{number}.</span>
                    <AnnotationExcerpt
                      name={name}
                      version={note.versionNumber}
                      selection={
                        editing ? { ...note.selection, comment: undefined } : note.selection
                      }
                    />
                    {!editing && (
                      <div className="flex shrink-0 text-muted-foreground">
                        <IconButton
                          size="icon-sm"
                          onMouseEnter={() => setHover(key)}
                          onMouseLeave={() => setHover(undefined)}
                          onFocus={() => setHover(key)}
                          onBlur={() => setHover(undefined)}
                          label={t('editAnnotation', { number })}
                          onClick={() => edit(key)}
                        >
                          <PencilIcon className="size-3.5" />
                        </IconButton>
                        <IconButton
                          size="icon-sm"
                          onMouseEnter={() => setHover(key)}
                          onMouseLeave={() => setHover(undefined)}
                          onFocus={() => setHover(key)}
                          onBlur={() => setHover(undefined)}
                          label={t('removeQuote', { number })}
                          onClick={() => remove(note)}
                        >
                          <Trash2Icon className="size-3.5" />
                        </IconButton>
                      </div>
                    )}
                  </div>
                  {editing && (
                    <>
                      <Textarea
                        autoFocus
                        aria-label={t('comment')}
                        placeholder={t('annotationComment')}
                        value={comment}
                        onChange={(event) => setComment(event.target.value)}
                        maxLength={2000}
                        className="min-h-16 text-sm"
                        onKeyDown={(event) => {
                          if (
                            event.key === 'Enter' &&
                            !event.nativeEvent.isComposing &&
                            (event.ctrlKey || event.metaKey)
                          ) {
                            event.preventDefault()
                            save()
                          }
                          if (event.key !== 'Escape') event.stopPropagation()
                        }}
                      />
                      <div className="flex items-center justify-end gap-1.5">
                        <IconButton
                          label={t('removeQuote', { number })}
                          className="mr-auto"
                          size="icon-sm"
                          onClick={() => remove(note)}
                        >
                          <Trash2Icon className="size-4" />
                        </IconButton>
                        <Button type="button" variant="ghost" size="sm" onClick={finish}>
                          {t('cancelAnnotation')}
                        </Button>
                        <Button type="button" variant="outline" size="sm" onClick={save}>
                          {t('saveAnnotation')}
                        </Button>
                      </div>
                    </>
                  )}
                </li>
              )
            })}
          </ol>
        </PopoverContent>
      </Popover>
    </div>
  )
}
