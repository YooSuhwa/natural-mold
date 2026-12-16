import {
  AssistantRuntimeProvider,
  MessageProvider,
  fromThreadMessageLike,
  useLocalRuntime,
} from '@assistant-ui/react'
import { describe, expect, it, vi } from 'vitest'

import { connectionRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import type { ConnectionRequirement } from '@/lib/chat/connection-requirement'
import { AssistantThreadDynamicContext } from '@/components/chat/assistant-thread-context'
import { ASSISTANT_THREAD_MESSAGE_COMPONENTS } from '@/components/chat/assistant-thread-message-renderers'

import { render, screen, userEvent, within } from '../../../../tests/test-utils'

vi.mock('@/lib/api/readiness', () => ({
  readinessApi: { get: vi.fn(), notifyOwner: vi.fn(), summary: vi.fn() },
}))
vi.mock('@/lib/api/credentials', () => ({
  credentialsApi: { list: vi.fn(), listTypes: vi.fn(), create: vi.fn(), startOAuth2: vi.fn() },
  systemCredentialsApi: {},
}))

const { AssistantMessage } = ASSISTANT_THREAD_MESSAGE_COMPONENTS

function Message({
  id,
  custom,
  content = [],
  readOnly = false,
}: {
  readonly id: string
  readonly custom: Record<string, unknown>
  readonly content?: { type: 'text'; text: string }[]
  readonly readOnly?: boolean
}) {
  const runtime = useLocalRuntime({ run: async () => ({ content: [] }) })
  const failed = custom.terminalNotice === 'failed'
  const message = fromThreadMessageLike(
    { id, role: 'assistant', content, metadata: { custom } },
    id,
    failed ? { type: 'incomplete', reason: 'error' } : { type: 'complete', reason: 'stop' },
  )
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <AssistantThreadDynamicContext.Provider
        value={{
          activities: [],
          agentImagePublicAsset: false,
          isBuilder: false,
          showMessageTimestamp: false,
          readOnlyConversation: readOnly,
        }}
      >
        <MessageProvider message={message} index={0}>
          <AssistantMessage />
        </MessageProvider>
      </AssistantThreadDynamicContext.Provider>
    </AssistantRuntimeProvider>
  )
}

const expired = connectionRequirement(
  { reason: 'expired', phase: 'launch' },
  { kind: 'oauth', credential_id: 'cred-1' },
)

function skippedTools(): ConnectionRequirement[] {
  return [
    connectionRequirement(
      { required: false },
      { kind: 'binding' },
      { id: 'srv-n', name: 'Notion' },
    ),
    connectionRequirement(
      { required: false, reason: 'transient' },
      { kind: 'none' },
      { id: 'srv-a', name: 'Asana' },
    ),
    connectionRequirement(
      { required: false, reason: 'owner_repair', fixable_by: 'owner' },
      { kind: 'notify_owner' },
      { id: null, name: 'Slack' },
    ),
  ]
}

describe('failed bubble with a connection (spec 1-5)', () => {
  it('draws the connection card instead of the plain failure text', async () => {
    render(
      <Message
        id="moldy-failed-run-1"
        custom={{ terminalNotice: 'failed', connection: [expired] }}
      />,
    )
    const card = await screen.findByRole('region', { name: 'Confluence에 다시 연결해 주세요' })
    expect(within(card).getByText('Confluence 계정을 연결한 뒤 다시 요청해 주세요.')).toBeVisible()
    expect(screen.queryByText(/요청을 처리하지 못했어요/)).not.toBeInTheDocument()
  })

  it('goes back to the plain failed bubble on 작업 취소', async () => {
    render(
      <Message
        id="moldy-failed-run-4"
        custom={{ terminalNotice: 'failed', connection: [expired] }}
      />,
    )
    const card = await screen.findByRole('region', { name: 'Confluence에 다시 연결해 주세요' })
    await userEvent.click(within(card).getByRole('button', { name: '작업 취소' }))
    expect(screen.queryByRole('region')).not.toBeInTheDocument()
    expect(screen.getByText('요청을 처리하지 못했어요. 다시 시도해 주세요.')).toBeVisible()
  })

  it('keeps the plain failed bubble without a connection field (1-A18)', () => {
    render(<Message id="moldy-failed-run-2" custom={{ terminalNotice: 'failed' }} />)
    expect(screen.queryByRole('region')).not.toBeInTheDocument()
    expect(screen.getByText('요청을 처리하지 못했어요. 다시 시도해 주세요.')).toBeVisible()
    expect(screen.getByRole('button', { name: '다시 시도' })).toBeInTheDocument()
  })

  it('keeps the plain failed bubble in a read-only conversation', () => {
    render(
      <Message
        id="moldy-failed-run-3"
        custom={{ terminalNotice: 'failed', connection: [expired] }}
        readOnly
      />,
    )
    expect(screen.queryByRole('region')).not.toBeInTheDocument()
    expect(screen.getByText('요청을 처리하지 못했어요. 다시 시도해 주세요.')).toBeVisible()
  })
})

describe('skipped card under an answer (spec 1-1)', () => {
  it('lists three skipped tools in one card with a button only on the connectable row (1-A15)', () => {
    render(
      <Message
        id="answer-1"
        content={[{ type: 'text', text: '정리했어요.' }]}
        custom={{ connectionSkipped: skippedTools() }}
      />,
    )
    expect(screen.getByText('정리했어요.')).toBeInTheDocument()
    const cards = screen.getAllByRole('region')
    expect(cards).toHaveLength(1)
    const [card] = cards
    expect(within(card).getByText('일부 도구 없이 답했어요')).toBeVisible()
    const rows = within(card).getAllByRole('listitem')
    expect(rows).toHaveLength(3)
    expect(within(card).getAllByRole('button')).toHaveLength(1)
    expect(within(card).getByRole('button', { name: 'Notion 연결하기' })).toBeVisible()
    expect(within(card).getByText(/Asana: 잠시 연결할 수 없어 빼고 답했어요/)).toBeVisible()
    expect(within(card).getByText(/Slack: 소유자가 다시 연결해야 해요/)).toBeVisible()
    expect(within(card).queryByRole('button', { name: '작업 취소' })).not.toBeInTheDocument()
  })

  it('shows the tool a subagent was refused for under the parent answer (5-A2)', () => {
    const refused = connectionRequirement(
      { required: false, reason: 'expired', phase: 'in_run', tool_names: ['slack_post'] },
      { kind: 'oauth', credential_id: 'cred-1' },
      { id: 'srv-s', name: 'Slack' },
    )
    render(
      <Message
        id="answer-4"
        content={[{ type: 'text', text: '찾은 내용만 정리했어요.' }]}
        custom={{ connectionSkipped: [refused] }}
      />,
    )
    const card = screen.getByRole('region', { name: 'Slack 연결 없이 답했어요' })
    expect(within(card).getByText('연결하면 다음 요청부터 이 도구도 함께 쓸게요.')).toBeVisible()
    expect(within(card).queryByRole('button', { name: '작업 취소' })).not.toBeInTheDocument()
    expect(within(card).queryByRole('button', { name: '다시 시도' })).not.toBeInTheDocument()
  })

  it('shows no skipped card for an answer without skipped tools, or read-only', () => {
    const { unmount } = render(
      <Message id="answer-2" content={[{ type: 'text', text: '정리했어요.' }]} custom={{}} />,
    )
    expect(screen.queryByRole('region')).not.toBeInTheDocument()
    unmount()
    render(
      <Message
        id="answer-3"
        content={[{ type: 'text', text: '정리했어요.' }]}
        custom={{ connectionSkipped: skippedTools() }}
        readOnly
      />,
    )
    expect(screen.queryByRole('region')).not.toBeInTheDocument()
  })
})
