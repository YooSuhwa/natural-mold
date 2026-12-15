import type { ResourceContextReference } from '@/lib/chat/context/resource-context'

export type DocumentQuote = {
  reference: Extract<ResourceContextReference, { kind: 'artifact' }>
  source: HTMLElement
  rect: DOMRect
  excerpt: string
}

export function readDocumentQuote(
  root: HTMLElement,
  selection: Selection | null,
  conversationId?: string | null,
  pageLabel?: (page: string) => string,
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
    body.closest('[aria-busy="true"]')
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
  if (!id || !version_id || !label || !documentNumber) return null
  const location = ['v' + documentNumber]
  const page = start.closest<HTMLElement>('[data-hangul-page],[data-pdf-page]')
  if (page !== end.closest('[data-hangul-page],[data-pdf-page]')) return null
  const number = page?.dataset.hangulPage ?? page?.dataset.pdfPage
  if (number) location.push(pageLabel?.(number) ?? number)
  const sheet = start.closest<HTMLElement>('[data-sheet-name]')
  const quote = selection.toString().trim().replace(/\s+/g, ' ')
  if (!quote || quote.length > 2000) return null
  if (sheet) {
    const a = start.closest<HTMLElement>('[data-cell]')?.dataset.cell
    const b = end.closest<HTMLElement>('[data-cell]')?.dataset.cell
    if (!a || !b || !sheet.contains(end)) return null
    location.push(sheet.dataset.sheetName + '!' + a + (a === b ? '' : ':' + b))
  }
  const excerpt = '> ' + location.join(' · ').replace(/\s+/g, ' ') + ' · ' + JSON.stringify(quote)
  return {
    reference: { kind: 'artifact', id, version_id, label },
    source,
    rect: range.getBoundingClientRect(),
    excerpt,
  }
}
