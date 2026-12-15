import { readDocumentQuote, restoreDocumentRange } from './document-quote'
import { describe, expect, it } from 'vitest'
import { readQuoteSelection } from './quote-selection'
import {
  resourceContextReferencesSchema,
  addResourceContextReference,
} from '@/lib/chat/context/resource-context'

const id = '11111111-1111-4111-8111-111111111111'

function selectedText() {
  const root = document.createElement('div')
  const thread = document.createElement('div')
  thread.dataset.chatSelectionThread = id
  thread.dataset.chatSelectionTitle = '원문 대화'
  const message = document.createElement('div')
  message.dataset.moldyMessageId = 'message-1'
  message.dataset.moldyMessageRole = 'assistant'
  const text = document.createElement('p')
  text.dataset.chatQuoteText = ''
  text.textContent = '선택한 문장'
  const tool = document.createElement('button')
  tool.textContent = '도구'
  message.append(text, tool)
  thread.append(message)
  root.append(thread)
  document.body.replaceChildren(root)
  const paragraph = root.querySelector('p')
  if (!paragraph) throw new Error('Missing fixture paragraph')
  const range = document.createRange()
  range.selectNodeContents(paragraph)
  Object.defineProperty(range, 'getBoundingClientRect', {
    value: () => new DOMRect(20, 40, 120, 20),
  })
  const selection = window.getSelection()
  selection?.removeAllRanges()
  selection?.addRange(range)
  return { root, paragraph, selection }
}

describe('selected message provenance', () => {
  it('captures source conversation, message and excerpt without changing the message', () => {
    const { root, selection } = selectedText()
    const quote = readQuoteSelection(root, selection)
    expect(quote?.reference).toEqual({
      kind: 'conversation',
      id,
      message_id: 'message-1',
      message_role: 'assistant',
      quote: '선택한 문장',
      label: '원문 대화',
    })
    expect(root.textContent).toBe('선택한 문장도구')
  })
  it('excludes unrelated roots, in-progress text, and cross-element selections', () => {
    const { root, paragraph, selection } = selectedText()
    expect(readQuoteSelection(document.createElement('div'), selection)).toBeNull()
    paragraph.dataset.chatStreaming = 'true'
    expect(readQuoteSelection(root, selection)).toBeNull()
    delete paragraph.dataset.chatStreaming
    const range = selection?.getRangeAt(0)
    const button = root.querySelector('button')
    if (!range || !button) throw new Error('Missing fixture selection')
    range.setEndAfter(button)
    expect(readQuoteSelection(root, selection)).toBeNull()
  })
  it('validates quote contracts and keeps different excerpts from the same message', () => {
    const one = { kind: 'conversation', id, message_id: 'message-1', quote: '첫 문장' } as const
    expect(resourceContextReferencesSchema.safeParse([one]).success).toBe(true)
    expect(resourceContextReferencesSchema.safeParse([{ ...one, quote: undefined }]).success).toBe(
      false,
    )
    expect(addResourceContextReference([one], one).kind).toBe('duplicate')
    expect(addResourceContextReference([one], { ...one, quote: '다른 문장' }).kind).toBe('added')
  })
})

describe('document selections', () => {
  it('identifies the version, worksheet and cell and rejects other conversations and pending views', () => {
    const { root, paragraph, selection } = selectedText()
    const source = paragraph.parentElement
    if (!source) throw Error('missing source')
    Object.assign(root.dataset, {
      documentChat: id,
      documentSource: id,
      documentVersion: id,
      documentNumber: '4',
      documentName: '예약.xlsx',
    })
    source.dataset.slot = 'document-body'
    paragraph.dataset.sheetName = '실적'
    paragraph.dataset.cell = 'C8'
    const quote = readDocumentQuote(root, selection, id)
    expect(quote?.annotation).toMatchObject({
      versionNumber: 4,
      selection: { sheet: '실적', cells: 'C8', quote: '선택한 문장' },
    })
    expect(quote?.reference).toEqual({ kind: 'artifact', id, version_id: id, label: '예약.xlsx' })
    expect(readDocumentQuote(root, selection, 'other')).toBeNull()
    source.setAttribute('aria-busy', 'true')
    expect(readDocumentQuote(root, selection, id)).toBeNull()
    source.removeAttribute('aria-busy')
    delete paragraph.dataset.cell
    expect(readDocumentQuote(root, selection, id)).toBeNull()
  })
  it('uses the displayed page and limits the size of quoted material', () => {
    const { root, paragraph, selection } = selectedText()
    Object.assign(root.dataset, {
      documentChat: id,
      documentSource: id,
      documentVersion: id,
      documentNumber: '3',
      documentName: '계획.hwpx',
    })
    const body = paragraph.parentElement
    if (!body) throw Error('missing body')
    body.dataset.slot = 'document-body'
    paragraph.dataset.hangulPage = '3'
    const first = readDocumentQuote(root, selection, id)
    expect(first?.annotation).toMatchObject({ versionNumber: 3, selection: { page: 3 } })
    if (!first) throw Error('missing annotation')
    paragraph.append('선택한 문장')
    const next = document.createRange()
    if (!paragraph.lastChild) throw Error('missing next selection')
    next.selectNodeContents(paragraph.lastChild)
    Object.defineProperty(next, 'getBoundingClientRect', { value: () => new DOMRect() })
    selection?.removeAllRanges()
    selection?.addRange(next)
    const second = readDocumentQuote(root, selection, id)
    expect(second?.annotation.selection.start).toBeGreaterThan(first.annotation.selection.start)
    if (!second) throw Error('second annotation missing')
    paragraph.normalize()
    expect(restoreDocumentRange(body, second.annotation)?.startOffset).toBe('선택한 문장'.length)
    root.dataset.documentVersion = crypto.randomUUID()
    expect(restoreDocumentRange(body, first.annotation)).toBeNull()
    root.dataset.documentVersion = id
    paragraph.textContent = '가'.repeat(2001)
    selection?.selectAllChildren(paragraph)
    expect(readDocumentQuote(root, selection, id)).toBeNull()
  })
})

it('limits an Excel annotation to cells containing selected text at browser range boundaries', () => {
  const { root, paragraph, selection } = selectedText()
  const body = paragraph.parentElement
  if (!body || !selection) throw Error('missing worksheet')
  Object.assign(root.dataset, {
    documentChat: id,
    documentSource: id,
    documentVersion: id,
    documentNumber: '1',
    documentName: '예약.xlsx',
  })
  body.dataset.slot = 'document-body'
  paragraph.dataset.sheetName = '실적'
  function makeCell(address: string, value: string) {
    const node = document.createElement('span')
    node.dataset.cell = address
    const text = document.createTextNode(value)
    node.append(text)
    return { node, text }
  }
  const prev = makeCell('C6', '120')
  const selected = makeCell('D6', '108')
  const next = makeCell('E6', '89,000')
  paragraph.replaceChildren(prev.node, selected.node, next.node)
  const range = selection.getRangeAt(0)
  range.setStart(prev.text, 3)
  range.setEnd(next.text, 0)
  const quote = readDocumentQuote(root, selection, id)
  expect(quote?.annotation.selection).toEqual({
    sheet: '실적',
    cells: 'D6',
    start: 0,
    end: 3,
    quote: '108',
  })
  if (!quote) throw Error('missing annotation')
  expect(restoreDocumentRange(body, quote.annotation)?.toString()).toBe('108')
  range.setStart(selected.text, 0)
  range.setEnd(next.text, 6)
  expect(readDocumentQuote(root, selection, id)?.annotation.selection).toMatchObject({
    cells: 'D6:E6',
    start: 0,
    end: 6,
  })
})

it('keeps split Hangul styling contiguous without joining other rows or columns', () => {
  const { root, paragraph, selection } = selectedText()
  Object.assign(root.dataset, {
    documentChat: id,
    documentSource: id,
    documentVersion: id,
    documentNumber: '2',
    documentName: '계획.hwpx',
  })
  const body = paragraph.parentElement
  if (!body || !selection) throw Error('missing body')
  body.dataset.slot = 'document-body'
  paragraph.dataset.hangulPage = '3'
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  const nodes = ['표 Ⅱ-', '1', '과 같은 순서'].map((text, i) => {
    const run = document.createElementNS(svg.namespaceURI, 'text')
    run.textContent = text
    run.getBoundingClientRect = () => new DOMRect(20 * i, 25, 20, 14)
    svg.append(run)
    return run
  })
  paragraph.replaceChildren(svg)
  const range = document.createRange()
  const start = nodes[0].firstChild
  const end = nodes[2].firstChild
  if (!start || !end) throw Error('missing SVG text')
  range.setStart(start, 2)
  range.setEnd(end, 4)
  Object.defineProperty(range, 'getBoundingClientRect', {
    value: () => new DOMRect(10, 25, 45, 14),
  })
  selection.removeAllRanges()
  selection.addRange(range)
  const rendered = Object.create(selection, {
    rangeCount: { value: 1 },
    isCollapsed: { value: false },
    getRangeAt: { value: () => range },
    toString: { value: () => 'Ⅱ-\n1\n과 같은' },
  }) as Selection
  const read = () => readDocumentQuote(root, rendered, id)?.annotation.selection.quote
  expect(read()).toBe('Ⅱ-1과 같은')
  nodes[2].getBoundingClientRect = () => new DOMRect(130, 25, 20, 14)
  expect(read()).toBe('Ⅱ- 1 과 같은')
  nodes[2].getBoundingClientRect = () => new DOMRect(40, 45, 20, 14)
  expect(read()).toBe('Ⅱ- 1 과 같은')
})
