import { expect, it, vi } from 'vitest'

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
  expect(getAttachmentTextPreview).toHaveBeenCalledWith('upload-1')
  await user.click(screen.getByRole('button', { name: '문서 보기' }))
  expect(screen.getByText('원본 화면')).toBeVisible()
})
