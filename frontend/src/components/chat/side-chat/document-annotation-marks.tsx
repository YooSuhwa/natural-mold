'use client'

import { useLayoutEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { noteKey, type DocumentNote } from '@/lib/chat/context/document-annotations'
import { restoreDocumentRange } from './document-quote'
import styles from './document-annotations.module.css'

type Point = { left: number; top: number }
type Highlight = Point & { width: number; height: number }
type Mark = { key: string; number: number; lines: Highlight[]; pin: Point }

function locate(host: HTMLElement, body: HTMLElement, notes: readonly DocumentNote[]): Mark[] {
  const bounds = host.getBoundingClientRect()
  if (bounds.width < 24 || bounds.height < 24) return []
  const marks: Mark[] = []
  for (const [index, note] of notes.entries()) {
    const range = restoreDocumentRange(body, note)
    if (!range) continue
    const lines: Highlight[] = []
    const rects = Array.from(range.getClientRects())
    for (const rect of rects) {
      const left = Math.max(bounds.left, rect.left)
      const top = Math.max(bounds.top, rect.top)
      const width = Math.min(bounds.right, rect.right) - left
      const height = Math.min(bounds.bottom, rect.bottom) - top
      if (width <= 0 || height <= 0) continue
      lines.push({ left: left - bounds.left, top: top - bounds.top, width, height })
    }
    const last = lines.at(-1)
    if (!last) continue
    const size = 24
    const left = Math.max(0, Math.min(bounds.width - size, last.left + last.width - 2))
    const top = Math.max(0, Math.min(bounds.height - size, last.top - size + 2))
    const pin = { left, top }
    for (
      let attempt = 0;
      attempt < notes.length &&
      marks.some(
        (m) => Math.abs(m.pin.left - pin.left) < size && Math.abs(m.pin.top - pin.top) < size,
      );
      attempt++
    ) {
      pin.left =
        left + size * (attempt + 2) <= bounds.width
          ? left + size * (attempt + 1)
          : Math.max(0, left - size * (attempt + 1))
    }
    marks.push({ key: noteKey(note), number: index + 1, lines, pin })
  }
  return marks
}

function place(el: HTMLElement | null, point: Point | Highlight) {
  if (!el) return
  el.style.setProperty('--note-left', point.left + 'px')
  el.style.setProperty('--note-top', point.top + 'px')
  if ('width' in point) {
    el.style.setProperty('--note-width', point.width + 'px')
    el.style.setProperty('--note-height', point.height + 'px')
  }
}

export function DocumentAnnotationMarks({
  host,
  notes,
  active,
  onSelect,
}: {
  readonly host: HTMLElement
  readonly notes: readonly DocumentNote[]
  readonly active?: string
  readonly onSelect: (key: string, anchor: HTMLElement) => void
}) {
  const t = useTranslations('chat.sideChat')
  const [marks, setMarks] = useState<Mark[]>([])
  useLayoutEffect(() => {
    const body = host.parentElement?.querySelector<HTMLElement>('[data-slot="document-body"]')
    if (!body) return
    let frame = 0
    const draw = () => {
      frame = 0
      setMarks(locate(host, body, notes))
    }
    const schedule = () => {
      if (!frame) frame = requestAnimationFrame(draw)
    }
    const change = new MutationObserver(schedule)
    change.observe(body, {
      childList: true,
      subtree: true,
      characterData: true,
      attributes: true,
      attributeFilter: ['data-zoom', 'data-sheet-name', 'inert', 'style'],
    })
    const source = body.closest('[data-document-source]')
    if (source)
      change.observe(source, {
        attributes: true,
        attributeFilter: ['data-document-source', 'data-document-version', 'data-document-number'],
      })
    const resize = new ResizeObserver(schedule)
    resize.observe(body)
    resize.observe(host)
    host.parentElement?.addEventListener('scroll', schedule, true)
    window.addEventListener('resize', schedule)
    schedule()
    return () => {
      cancelAnimationFrame(frame)
      host.parentElement?.removeEventListener('scroll', schedule, true)
      window.removeEventListener('resize', schedule)
      change.disconnect()
      resize.disconnect()
    }
  }, [host, notes])
  return createPortal(
    marks.map(({ key, number, lines, pin }) => (
      <div key={key} data-document-annotation={number}>
        {lines.map((line, i) => (
          <span
            key={i}
            aria-hidden="true"
            className={styles.mark}
            data-active={active === key}
            ref={(el) => place(el, line)}
          />
        ))}
        <Button
          size="icon-sm"
          variant="ghost"
          type="button"
          className={styles.pin + ' size-6 p-0 text-xs font-semibold'}
          ref={(el) => place(el, pin)}
          aria-label={t('editAnnotation', { number })}
          data-active={active === key}
          onClick={(event) => onSelect(key, event.currentTarget)}
        >
          {number}
        </Button>
      </div>
    )),
    host,
  )
}
