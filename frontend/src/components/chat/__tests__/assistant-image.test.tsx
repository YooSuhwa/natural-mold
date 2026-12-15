import { beforeEach, expect, it, vi } from 'vitest'
import { render, screen } from '../../../../tests/test-utils'
import { AssistantImage } from '../assistant-image'

const { attachments, renderImage } = vi.hoisted(() => ({
  attachments: vi.fn(),
  renderImage: vi.fn<(props: { src: string; alt: string }) => null>(() => null),
}))
vi.mock('../assistant-message-artifacts', () => ({ useMessageArtifacts: attachments }))
vi.mock('../chat-image', () => ({ ChatImage: renderImage }))

const folder = '/api/conversations/main'
const preview = folder + '/artifacts/generated/content?version_id=initial'
const picture = {
  id: 'generated',
  conversation_id: 'main',
  source_tool_name: 'execute_in_skill',
  version_id: 'initial',
  version_number: 1,
  display_name: 'image-1797311016357889000.png',
  artifact_kind: 'image',
  status: 'ready',
  preview_url: preview,
}
const masked = folder + '/files/image-1797%5BRRN_MASKED%5D00.png'
beforeEach(() => {
  vi.clearAllMocks()
  attachments.mockReturnValue([picture])
})

it.each([masked, decodeURIComponent(masked)])(
  'renders only the versioned file attached to this reply for %s',
  (src) => {
    render(<AssistantImage src={src} alt="야간열차" />)
    expect(renderImage.mock.calls[0]?.[0]).toEqual({ src: preview, alt: '야간열차' })
  },
)

it.each([
  [],
  [picture, picture],
  [{ ...picture, conversation_id: 'other' }],
  [{ ...picture, version_number: 2 }],
  [{ ...picture, display_name: 'image-1234567890123456789.png' }],
  [{ ...picture, status: 'deleted' }],
  [{ ...picture, source_tool_name: 'write_file' }],
  [{ ...picture, preview_url: 'https://example.net/other' }],
])('never requests a masked URL or guesses among other files (%#)', (...files) => {
  attachments.mockReturnValue(files)
  render(<AssistantImage src={masked} alt="다른 그림" />)
  expect(renderImage).not.toHaveBeenCalled()
  expect(screen.getByText('이미지를 불러오지 못했어요')).toBeVisible()
})

it('leaves ordinary links untouched', () => {
  const src = folder + '/files/image-cbajwrethuuwvwxszjaq.png'
  render(<AssistantImage src={src} alt="야간열차" />)
  expect(renderImage.mock.calls[0]?.[0]).toEqual({ src, alt: '야간열차' })
  expect(attachments).not.toHaveBeenCalled()
})
