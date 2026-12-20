import { expect, it, vi } from 'vitest'
import { render, screen } from '../../../../tests/test-utils'
import { AgUiActivityProvider } from '@/lib/ag-ui/activity-context'
import { parseWireChatSnapshot } from '@/lib/ag-ui/chat-history-types'
import { buildAgUiChatRepository } from '@/lib/ag-ui/chat-projection'
import { MainConversation } from '@/lib/ag-ui/main-conversation'
import { ChatConversationContext } from '../conversation-context'
import { ASSISTANT_THREAD_MESSAGE_COMPONENTS } from '../assistant-thread-message-renderers'

const cid = '11111111-1111-4111-8111-111111111111'
const input = '22222222-2222-5222-8222-222222222222'
const content = '자료별 내용과 문서 설명을 요약해 주세요.'
const labels = [
  { kind: 'file', label: 'springnotes.txt' },
  { kind: 'artifact', label: '노을정원서가.docx', version: 1 },
  { kind: 'conversation', label: '수국 관찰 달력' },
  { kind: 'skill', label: 'docx-document' },
]
const main = {
  main_conversation_id: cid,
  main_generation: 1,
  context_revision: 1,
  checkpoint_id: null,
}
let current: unknown
vi.mock('@assistant-ui/react', async (original) => ({
  ...(await original<typeof import('@assistant-ui/react')>()),
  useAuiState: (select: (state: unknown) => unknown) => select({ message: current }),
  MessagePrimitive: { Content: () => content },
}))
vi.mock('../assistant-thread-context', () => ({
  useAssistantThreadDynamicContext: () => ({ enableBranchActions: false }),
}))
vi.mock('../assistant-message-actions', () => ({
  MessageMetaRow: () => null,
  CopyButton: () => null,
}))
vi.mock('../message-attachments', () => ({
  UserMessageAttachments: () => <span>summernotes.txt</span>,
}))
vi.mock('@/components/auth/UserAvatar', () => ({ UserAvatar: () => null }))

function transcript(refs: unknown, executionId = cid) {
  const { UserMessage } = ASSISTANT_THREAD_MESSAGE_COMPONENTS
  const snapshot = parseWireChatSnapshot(
    {
      threadId: cid,
      activeTipMessageId: input,
      protocolVersion: '1.0',
      projectionVersion: '1',
      messages: [input, 'other'].map((id) => ({ id, role: 'user', content })),
      messageLinks: [
        {
          messageId: 'other',
          physicalRunId: 'older',
          referenceLabels: [{ kind: 'file', label: 'unrelated.txt' }],
        },
        {
          messageId: input,
          parentMessageId: 'other',
          uiMessageId: input,
          physicalRunId: 'run',
          referenceLabels: refs,
        },
      ],
      interrupts: [],
      subagents: [],
    },
    cid,
  )
  const { messageLinks } = snapshot
  const { messages } = buildAgUiChatRepository(snapshot, [])
  expect(messages).toHaveLength(2)
  current = messages.find((row) => row.message.id === input)?.message
  expect(current).toBeDefined()
  return (
    <MainConversation value={{ executionId, main, actions: [], refresh: vi.fn() }}>
      <AgUiActivityProvider conversationId={cid} links={messageLinks} activities={[]}>
        <ChatConversationContext value={cid}>
          <UserMessage />
        </ChatConversationContext>
      </AgUiActivityProvider>
    </MainConversation>
  )
}

it('restores the four server labels and original attachment only for this wire input', () => {
  const { rerender } = render(transcript(labels))
  const owner = screen.getByText(content).closest('[data-moldy-message-role="user"]')
  expect(owner).toHaveTextContent('summernotes.txt')
  for (const item of labels) expect(owner).toHaveTextContent(item.label)
  expect(owner).toHaveTextContent('v1')
  expect(owner).not.toHaveTextContent('unrelated.txt')
  rerender(transcript(undefined))
  for (const item of labels) expect(owner).not.toHaveTextContent(item.label)
  expect(owner).toHaveTextContent('summernotes.txt')
  rerender(transcript(labels, 'another'))
  expect(owner).not.toHaveTextContent('springnotes.txt')
  rerender(transcript([{ ...labels[0], text: 'private transcript' }]))
  expect(owner).not.toHaveTextContent('springnotes.txt')
})
