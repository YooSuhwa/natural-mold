import { expect, it, vi } from 'vitest'
import { render, screen, userEvent } from '../../../../../tests/test-utils'
import { EvidenceConversation, MessageEvidence } from '../document-evidence'

vi.mock('@/lib/hooks/use-document-status', () => ({
  useDocumentEvidence: () => ({
    data: {
      items: [
        { citation_id: 'old', omitted_reason: 'budget' },
        { citation_id: 'older', omitted_reason: 'budget' },
        { citation_id: 'gone', omitted_reason: 'unavailable' },
        {
          citation_id: 'file',
          label: '공고.docx',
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
  expect(screen.getAllByRole('link')).toHaveLength(1)
})
