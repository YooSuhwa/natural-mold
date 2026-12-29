import {
  AssistantRuntimeProvider,
  type ThreadMessageLike,
  useExternalStoreRuntime,
} from '@assistant-ui/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { render, screen } from '../../../../tests/test-utils'
import { AssistantThread } from '../assistant-thread'
import { MoldySharedTranscript } from '../moldy-shared-transcript'

const messages: ThreadMessageLike[] = []

function NewChat() {
  const runtime = useExternalStoreRuntime<ThreadMessageLike>({
    messages,
    isRunning: false,
    onNew: async () => {},
    convertMessage: (message) => message,
  })
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <AssistantThread composer={<textarea aria-label="Message" />} />
    </AssistantRuntimeProvider>
  )
}

function SharedChat() {
  return (
    <MoldySharedTranscript
      agent={{ name: '리서치', description: null, image_url: null }}
      messages={[]}
      traces={[]}
    />
  )
}

afterEach(() => {
  vi.unstubAllEnvs()
})

describe.each([
  ['새 대화', NewChat],
  ['공유한 대화', SharedChat],
] as const)('AI 답변 안내 %s', (_name, Chat) => {
  it('기본으로 답변이 AI가 만든 것임을 알리고 문의 링크는 노출하지 않는다', () => {
    vi.stubEnv('NEXT_PUBLIC_MOLDY_SUPPORT_URL', undefined)
    render(<Chat />)
    expect(
      screen.getByText('AI가 답변을 작성합니다. 중요한 내용은 다시 확인해 주세요.'),
    ).toBeVisible()
    expect(screen.queryByRole('link', { name: '문의하기' })).not.toBeInTheDocument()
  })

  it.each([
    'https://help.example.test/ask',
    'http://localhost:9000/help',
    'mailto:help@example.test',
  ])('설정한 문의 링크가 열리는 주소를 확인한다 (%s)', (url) => {
    vi.stubEnv('NEXT_PUBLIC_MOLDY_SUPPORT_URL', url)
    render(<Chat />)
    const link = screen.getByRole('link', { name: '문의하기' })
    expect(link).toHaveAttribute('href', url)
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  })

  it.each(['', '  ', '/help', 'https://', 'mailto:', 'ftp://example.test/help'])(
    '문의할 수 없는 주소는 표시하지 않는다 (%s)',
    (url) => {
      vi.stubEnv('NEXT_PUBLIC_MOLDY_SUPPORT_URL', url)
      render(<Chat />)
      expect(screen.queryByRole('link', { name: '문의하기' })).not.toBeInTheDocument()
    },
  )
})
