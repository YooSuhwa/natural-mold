import Markdown from 'react-markdown'
import { expect, it, vi, beforeEach } from 'vitest'
import { render, screen, userEvent } from '../../../../../tests/test-utils'
import { CitationMessage, DocumentCitation } from '../document-citation'
import { EvidenceConversation } from '../document-evidence'
import { remarkDocumentCitations } from '../remark-document-citations'

const useEvidence = vi.hoisted(() => vi.fn())
vi.mock('@/lib/hooks/use-document-status', () => ({ useDocumentEvidence: useEvidence }))
beforeEach(() => {
  useEvidence.mockReset()
  useEvidence.mockReturnValue({
    data: {
      items: [
        {
          citation_id: 'a',
          label: '분석표.xlsx',
          url: '/api/artifacts/a/download?version_id=v3',
          marker: '[doc1]',
          version_number: 3,
          cited: true,
        },
        {
          citation_id: 'b',
          label: '보고서.hwpx',
          url: '/api/uploads/b#page=2',
          marker: '[doc2:p2]',
          locator: 2,
          cited: true,
        },
        {
          citation_id: 'c',
          label: '미확인.xlsx',
          marker: '[doc3]',
          url: '/api/uploads/c',
          cited: false,
        },
      ],
    },
  })
})
function show(text: string, message: string | undefined) {
  return render(
    <EvidenceConversation value="thread">
      <CitationMessage value={message}>
        <Markdown remarkPlugins={[remarkDocumentCitations]} components={{ sup: DocumentCitation }}>
          {text}
        </Markdown>
      </CitationMessage>
    </EvidenceConversation>,
  )
}
it('loads just the cited version on demand without exposing other sources', async () => {
  const user = userEvent.setup()
  show('답은 **1,860회**입니다. [doc1] [doc2:p2]', 'answer')
  expect(useEvidence).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '문서 1' }))
  const link = await screen.findByRole('link', { name: /분석표/ })
  expect(link).toHaveTextContent('분석표.xlsx v3')
  expect(link.getAttribute('href')).toContain('/api/artifacts/a/download?version_id=v3')
  expect(screen.queryByText(/보고서/)).not.toBeInTheDocument()
  expect(useEvidence).toHaveBeenCalledWith('thread', 'answer', true)
  await user.keyboard('{Escape}')
  await user.click(screen.getByRole('button', { name: '문서 2 · 2쪽' }))
  const report = await screen.findByRole<HTMLAnchorElement>('link', { name: /보고서/ })
  const source = new URL(report.href)
  expect(source.pathname).toBe('/api/uploads/b')
  expect(source.hash).toBe('#page=2')
})
it.each(['[doc2:p8]', '[doc3]', '[doc9]'])(
  'does not infer an evidence link for %s',
  async (marker) => {
    const user = userEvent.setup()
    show(marker, 'answer')
    await user.click(screen.getByRole('button'))
    expect(await screen.findByRole('alert')).toHaveTextContent('이 인용의 원문을 확인할 수 없어요.')
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  },
)
it('keeps uncommitted answers inert and leaves inline code and links intact', () => {
  show('확인 [doc1] / `[doc2]` / [[doc3]](https://example.org) / [doc4', undefined)
  expect(screen.getByText('문서 1')).toBeVisible()
  expect(screen.queryByRole('button')).toBeNull()
  expect(screen.getByText('[doc2]').tagName).toEqual('CODE')
  expect(screen.getByRole('link')).toHaveTextContent('[doc3]')
  expect(screen.getByText(/\[doc4/)).toBeInTheDocument()
  expect(useEvidence).not.toHaveBeenCalled()
})
