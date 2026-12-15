import { expect, it, vi } from 'vitest'

import { ApiError } from '@/lib/api/client'
import { render, screen, userEvent } from '../../../../../tests/test-utils'
import { getAttachmentTextPreview } from '@/lib/chat/attachment-preview'
import { HangulAttachmentPreview } from '../hangul-attachment-preview'

vi.mock('@/lib/chat/attachment-preview', () => ({
  getAttachmentTextPreview: vi.fn(async () => ({
    text: '검토자 서명 <b>가람</b>',
    mime_type: 'application/x-hwp',
    truncated: false,
    size_bytes: 64,
  })),
}))

it('loads nested table text on demand and shows markup as literal text', async () => {
  const user = userEvent.setup()
  render(<HangulAttachmentPreview id="upload-1">원본 화면</HangulAttachmentPreview>)
  expect(getAttachmentTextPreview).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '추출한 글 보기' }))
  expect(await screen.findByText('검토자 서명 <b>가람</b>')).toBeVisible()
  expect(getAttachmentTextPreview).toHaveBeenCalledWith('upload-1', expect.any(AbortSignal))
  await user.click(screen.getByRole('button', { name: '문서 보기' }))
  expect(screen.getByText('원본 화면')).toBeVisible()
})

it.each([401, 403, 404, 410, 503])(
  'keeps the layout toggle only for extraction failure (%i)',
  async (status) => {
    const user = userEvent.setup()
    vi.mocked(getAttachmentTextPreview).mockRejectedValueOnce(
      new ApiError(status, 'NOT_FOUND', 'inaccessible'),
    )
    render(<HangulAttachmentPreview id="file">원본 화면</HangulAttachmentPreview>)
    await user.click(screen.getByRole('button', { name: '추출한 글 보기' }))
    await screen.findByRole('alert')
    const toggle = screen.queryByRole('button', { name: '문서 보기' })
    if (status === 503) {
      expect(toggle).toBeVisible()
      await user.click(screen.getByRole('button', { name: '문서 보기' }))
      expect(screen.getByText('원본 화면')).toBeVisible()
    } else {
      expect(toggle).toBeNull()
      expect(screen.queryByText('원본 화면')).toBeNull()
    }
  },
)

it('ignores late extraction when the active upload changes', async () => {
  const user = userEvent.setup()
  const delayed = Promise.withResolvers<Awaited<ReturnType<typeof getAttachmentTextPreview>>>()
  vi.mocked(getAttachmentTextPreview).mockReturnValueOnce(delayed.promise)
  const view = render(<HangulAttachmentPreview id="first">첫 문서</HangulAttachmentPreview>)
  await user.click(screen.getByRole('button', { name: '추출한 글 보기' }))
  view.rerender(<HangulAttachmentPreview id="second">두 번째 문서</HangulAttachmentPreview>)
  delayed.resolve({
    text: '이전 추출문',
    mime_type: 'application/x-hwp',
    truncated: false,
    size_bytes: 20,
  })
  expect(await screen.findByText('두 번째 문서')).toBeVisible()
  expect(screen.queryByText('이전 추출문')).toBeNull()
})
