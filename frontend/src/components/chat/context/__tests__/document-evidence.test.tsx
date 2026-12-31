import { expect, it, vi } from 'vitest'
import { render, screen, userEvent } from '../../../../../tests/test-utils'
import { DocumentStatusNotice } from '../document-status-notice'
import type { ComponentProps } from 'react'
import { EvidenceConversation, MessageEvidence } from '../document-evidence'

const withoutSources: Record<string, object> = {
  'cites-nothing-known': { items: [], unverified_citation: true },
  'cites-nothing': { items: [], unverified_citation: false },
}

vi.mock('@/lib/hooks/use-document-status', () => ({
  useDocumentEvidence: (_: string, messageId: string) => ({
    data: withoutSources[messageId] ?? {
      items: [
        { citation_id: 'old', omitted_reason: 'budget' },
        { citation_id: 'older', omitted_reason: 'budget' },
        { citation_id: 'gone', omitted_reason: 'unavailable' },
        {
          citation_id: 'file',
          label: '공고.docx',
          version_number: 1,
          url: '/api/uploads/1',
          ocr: [
            { page: 1, figure: 2, row: 5, x: 10, y: 22, w: 58, h: 4, confidence: 70 },
            { page: 1, figure: 2, row: 6, x: 11, y: 28, w: 45, h: 4, confidence: 94 },
          ],
        },
      ],
    },
  }),
}))

it('shows OCR positions next to the authorized source and flags uncertain lines', async () => {
  const user = userEvent.setup()
  render(
    <EvidenceConversation.Provider value="thread">
      <MessageEvidence messageId="answer" />
    </EvidenceConversation.Provider>,
  )
  await user.click(screen.getByText('답변에 사용한 문서'))
  await user.click(await screen.findByText('OCR 인식 위치와 신뢰도'))
  expect(screen.getByText(/그림 2 · 5번째 줄 · 위에서 22% · 신뢰도 70%/)).toBeVisible()
  expect(screen.getByRole('list').querySelector('[aria-hidden="true"] > span')).toHaveStyle({
    left: '10%',
    top: '22%',
    width: '58%',
    height: '4%',
  })
  expect(screen.getAllByText('확인 필요')).toHaveLength(1)
  expect(screen.getByText('분량 제한으로 일부 자료가 빠졌어요.')).toBeVisible()
  expect(screen.getByText('사용할 수 없는 자료')).toBeVisible()
  expect(screen.getByRole('link')).toHaveTextContent('공고.docx v1')
})

it.each([
  ['cites-nothing-known', '답변에 확인되지 않은 문서 인용이 있어요.'],
  ['cites-nothing', '이 답변에 기록된 문서 근거가 없어요.'],
])('tells about an answer without sources: %s', async (messageId, told) => {
  const user = userEvent.setup()
  render(
    <EvidenceConversation.Provider value="thread">
      <MessageEvidence messageId={messageId} />
    </EvidenceConversation.Provider>,
  )
  await user.click(screen.getByText('답변에 사용한 문서'))
  const panel = (await screen.findByText(told)).closest('details')
  expect(panel).toHaveTextContent('답변에 사용한 문서' + told)
})

function documentStatus(
  ready: boolean,
  warnings = false,
): Omit<ComponentProps<typeof DocumentStatusNotice>, 'active'> {
  return {
    jobs: {
      data: {
        items: [
          {
            filename: '예약표.xlsx',
            status: ready ? 'ready' : 'parsing',
            missing_pages: warnings ? [3] : [],
          },
        ],
      },
    },
    evidence: {
      data: {
        items: [
          {
            citation_id: 'workbook',
            label: '예약표.xlsx',
            url: '/api/sources/old',
            version_number: 1,
          },
          ...(warnings ? [{ citation_id: 'omitted', omitted_reason: 'budget' }] : []),
        ],
      },
    },
  }
}

it('leaves the prior version on its answer and keeps the composer clear after processing', () => {
  const view = render(<DocumentStatusNotice {...documentStatus(false)} active />)
  expect(screen.getByRole('status')).toHaveTextContent('예약표.xlsx')
  expect(screen.queryByRole('link')).toBeNull()
  view.rerender(<DocumentStatusNotice {...documentStatus(true)} active={false} />)
  expect(screen.queryByRole('status')).toBeNull()
  expect(screen.queryByText(/예약표.xlsx v1/)).toBeNull()
})

it('keeps skipped pages and source warnings visible next to the composer', () => {
  const item = documentStatus(true, true)
  render(<DocumentStatusNotice {...item} active={false} />)
  expect(screen.getByRole('status')).toHaveTextContent('3')
  expect(screen.getByText('분량 제한으로 일부 자료가 빠졌어요.')).toBeVisible()
  expect(screen.queryByText(/예약표.xlsx v1/)).toBeNull()
})

it('labels the answer that used a partial version instead of suggesting an old edit target', () => {
  const item = documentStatus(true)
  const source = item.evidence.data?.items[0]
  if (!source) throw Error('missing source')
  source.partial = true
  render(<DocumentStatusNotice {...item} active={false} />)
  expect(screen.getByRole('status')).toHaveTextContent('직전 답변 기준')
  expect(screen.getByRole('link')).toHaveTextContent('예약표.xlsx v1 일부 내용만 읽었어요')
})
