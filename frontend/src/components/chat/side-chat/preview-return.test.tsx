import { fireEvent } from '@testing-library/react'
import { DocumentPreviewShell } from '../artifacts/providers/document-preview-shell'
import { expect, it, vi } from 'vitest'
import { render, screen, userEvent } from '../../../../tests/test-utils'
import { DocumentEditorHost } from '@/components/artifacts/document-panel'
import {
  PreviewPageScope,
  usePreviewPage,
  usePreviewZoom,
  usePreviewSheet,
} from '@/lib/hooks/use-preview-page'
import { ConversationDetailRail } from './side-chat-panel'

const session = vi.hoisted(() => ({ open: false, book: 'train' }))
vi.mock('./side-chat-context', () => ({ useSideChat: () => session }))
vi.mock('@/components/chat/moldy-chat', () => ({ MoldyChat: () => null }))
vi.mock('@/components/chat/right-rail/chat-right-rail', () => ({
  ChatRightRail: () => (
    <DocumentEditorHost>
      <PreviewPageScope key={session.book} documentKey={session.book}>
        <section aria-label="미리보기" data-slot="chat-right-rail-scroll">
          <DocumentPreviewShell title="예약표">
            <div data-slot="sheet-scroll" role="region" aria-label="시트">
              <Location />
            </div>
          </DocumentPreviewShell>
        </section>
      </PreviewPageScope>
    </DocumentEditorHost>
  ),
}))

function Location() {
  const [page, setPage] = usePreviewPage()
  const [zoom, setZoom] = usePreviewZoom()
  const [sheet, setSheet] = usePreviewSheet()
  return (
    <button
      onClick={() => {
        setPage(2)
        setZoom(75)
        setSheet('예약')
      }}
    >
      {[page, zoom, sheet ?? '첫 시트'].join(' ')}
    </button>
  )
}

it('restores the document location after a side question only for the same conversation and file', async () => {
  const user = userEvent.setup()
  const view = (id: string) => <ConversationDetailRail conversationId={id} />
  const ui = render(view('main'))
  const location = () => screen.getByRole('button', { name: /첫 시트|예약$/ })
  const rail = () => screen.getByRole('region', { name: '미리보기' })
  const sheet = () => screen.getByRole('region', { name: '시트' })
  await user.click(location())
  expect(location()).toHaveTextContent('2 75 예약')
  fireEvent.scroll(rail(), { target: { scrollTop: 73 } })
  fireEvent.scroll(sheet(), { target: { scrollLeft: 180 } })
  session.open = true
  ui.rerender(view('main'))
  expect(screen.queryByRole('button')).toBeNull()
  session.open = false
  ui.rerender(view('main'))
  expect(location()).toHaveTextContent('2 75 예약')
  expect(rail().scrollTop).toBe(73)
  expect(sheet().scrollLeft).toBe(180)
  ui.rerender(view('other'))
  expect(rail().scrollTop).toBe(0)
  expect(sheet().scrollLeft).toBe(0)
  expect(location()).toHaveTextContent('0 100 첫 시트')
  await user.click(location())
  session.book = 'plan'
  ui.rerender(view('other'))
  expect(location()).toHaveTextContent('0 100 첫 시트')
})
