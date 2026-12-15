import type { DocumentNote } from '@/lib/chat/context/document-annotations'

export type DocumentQuote = {
  reference: DocumentNote['reference']
  annotation: DocumentNote
  source: HTMLElement
  rect: DOMRect
}

const PAGE = '[data-hangul-page],[data-pdf-page]'
const cell = (el: Element) => el.closest<HTMLElement>('[data-cell]')
const pageIndex = (el: HTMLElement) => el.dataset.hangulPage ?? el.dataset.pdfPage

function offset(range: Range, root: Element, fromStart: boolean) {
  const prefix = range.cloneRange()
  prefix.selectNodeContents(root)
  if (fromStart) prefix.setEnd(range.startContainer, range.startOffset)
  else prefix.setEnd(range.endContainer, range.endOffset)
  return prefix.toString().length
}

function sheetBounds(sheet: Element, range: Range, first: HTMLElement, last: HTMLElement) {
  const start = offset(range, first, true)
  const end = offset(range, last, false)
  if (first === last) return { first, last, start, end }

  const cells = Array.from(sheet.querySelectorAll<HTMLElement>('[data-cell]'))
  const selected = cells.slice(cells.indexOf(first), cells.indexOf(last) + 1).filter((node) => {
    const text = node.textContent ?? ''
    return text.slice(node === first ? start : 0, node === last ? end : undefined).trim()
  })
  const a = selected[0]
  const b = selected.at(-1)
  if (!a || !b) return null
  return {
    first: a,
    last: b,
    start: a === first ? start : 0,
    end: b === last ? end : (b.textContent?.length ?? 0),
  }
}

function selectedQuote(selection: Selection, range: Range, page: HTMLElement | null) {
  const rendered = selection.toString()
  if (!page?.dataset.hangulPage || !rendered.includes('\n')) return rendered
  // Chromium inserts breaks between adjacent SVG runs even inside a styled word.
  const raw = range.toString()
  if (raw.replace(/\s/g, '') !== rendered.replace(/\s/g, '')) return rendered
  let previous: DOMRect | undefined
  for (const run of page.querySelectorAll('svg text')) {
    if (!range.intersectsNode(run)) continue
    const rect = run.getBoundingClientRect()
    if (!rect.height || !rect.width) return rendered
    if (previous) {
      const tolerance = Math.min(rect.height, previous.height) / 4
      if (
        Math.abs(rect.bottom - previous.bottom) > tolerance ||
        Math.abs(rect.left - previous.right) > tolerance
      )
        return rendered
    }
    previous = rect
  }
  return previous ? raw : rendered
}

export function readDocumentQuote(
  root: HTMLElement,
  selection: Selection | null,
  conversationId?: string | null,
): DocumentQuote | null {
  if (!conversationId || !selection || selection.isCollapsed || selection.rangeCount !== 1)
    return null
  const range = selection.getRangeAt(0)
  const el = (node: Node) => (node instanceof Element ? node : node.parentElement)
  const start = el(range.startContainer)
  const end = el(range.endContainer)
  const body = start?.closest<HTMLElement>('[data-slot="document-body"]')
  if (
    !body ||
    !end ||
    !start ||
    !body.contains(end) ||
    !root.contains(body) ||
    body.closest('[aria-busy="true"],[inert]')
  )
    return null
  const source = body.closest<HTMLElement>('[data-document-source]')
  if (!source || source.dataset.documentChat !== conversationId) return null
  const {
    documentSource: id,
    documentVersion: version_id,
    documentName: label,
    documentNumber,
  } = source.dataset
  const versionNumber = Number(documentNumber)
  if (!id || !version_id || !label || !Number.isSafeInteger(versionNumber) || versionNumber < 1)
    return null
  const page = start.closest<HTMLElement>(PAGE)
  if (page !== end.closest(PAGE)) return null
  const sheet = start.closest<HTMLElement>('[data-sheet-name]')
  if (sheet !== end.closest('[data-sheet-name]')) return null
  const first = sheet ? cell(start) : (page ?? body)
  const last = sheet ? cell(end) : (page ?? body)
  if (!first || !last) return null
  const quote = selectedQuote(selection, range, page).trim().replace(/\s+/g, ' ')
  if (!quote || quote.length > 2000) return null
  const bounds = sheet
    ? sheetBounds(sheet, range, first, last)
    : { first, last, start: offset(range, first, true), end: offset(range, last, false) }
  if (!bounds) return null
  const a = bounds.first.dataset.cell
  const b = bounds.last.dataset.cell
  if (sheet && (!a || !b || !sheet.dataset.sheetName)) return null
  const reference = { kind: 'artifact' as const, id, version_id, label }
  const annotation: DocumentNote = {
    sourceId: conversationId,
    reference,
    versionNumber,
    selection: {
      quote,
      start: bounds.start,
      end: bounds.end,
      ...(page ? { page: Number(pageIndex(page)) } : {}),
      ...(sheet ? { sheet: sheet.dataset.sheetName, cells: a === b ? a : a + ':' + b } : {}),
    },
  }
  return { reference, source, rect: range.getBoundingClientRect(), annotation }
}

function endpoint(root: Element, remaining: number, start: boolean): [Node, number] | null {
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  let node = walk.nextNode()
  while (node) {
    const length = node.nodeValue?.length ?? 0
    if (remaining < length || (!start && remaining === length)) return [node, remaining]
    remaining -= length
    node = walk.nextNode()
  }
  return null
}

export function restoreDocumentRange(body: HTMLElement, note: DocumentNote): Range | null {
  const source = body.closest<HTMLElement>('[data-document-source]')?.dataset
  if (
    !source ||
    source.documentChat !== note.sourceId ||
    source.documentSource !== note.reference.id ||
    source.documentVersion !== note.reference.version_id ||
    Number(source.documentNumber) !== note.versionNumber ||
    body.closest('[aria-busy="true"],[inert]')
  )
    return null
  const s = note.selection
  const page = s.page
    ? body.querySelector<HTMLElement>(
        '[data-hangul-page="' + s.page + '"],[data-pdf-page="' + s.page + '"]',
      )
    : body
  const sheet = s.sheet ? body.querySelector<HTMLElement>('[data-sheet-name]') : null
  if (!page || (s.sheet && sheet?.dataset.sheetName !== s.sheet)) return null
  const [a, b = a] = s.cells?.split(':') ?? []
  const first = sheet ? sheet.querySelector('[data-cell="' + a + '"]') : page
  const last = sheet ? sheet.querySelector('[data-cell="' + b + '"]') : page
  if (!first || !last) return null
  const start = endpoint(first, s.start, true)
  const end = endpoint(last, s.end, false)
  if (!start || !end) return null
  const range = document.createRange()
  range.setStart(...start)
  range.setEnd(...end)
  const compact = (str: string) => str.replace(/\s+/g, '')
  return !range.collapsed && compact(range.toString()) === compact(s.quote) ? range : null
}
