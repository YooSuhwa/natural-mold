import { getDefaultStore } from 'jotai'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '../../../../tests/test-utils'
import { SubagentCard } from '../subagent-card'
import type { AgUiSubagentSnapshot } from '@/lib/ag-ui/chat-history-children'
import { chatSubagentNamesAtom } from '@/lib/stores/chat-subagent-names'

const mocks = vi.hoisted(() => ({
  useSubagentInlinePolicy: vi.fn(),
  useSubagentSnapshot: vi.fn(),
}))

vi.mock('@/components/chat/conversation-context', () => ({
  useChatConversationId: () => 'conversation-1',
}))

vi.mock('@/lib/chat/langgraph-runtime/subagent-runtime', () => ({
  useRequiresProjectedSubagent: () => false,
  useSubagentInlinePolicy: mocks.useSubagentInlinePolicy,
  useSubagentSnapshot: mocks.useSubagentSnapshot,
}))

const researcherSnapshot: AgUiSubagentSnapshot = {
  id: 'tc-task-1',
  name: 'researcher',
  namespace: ['tools:tc-task-1'],
  parentId: null,
  depth: 0,
  status: 'complete',
  taskInput: '시장 자료를 조사해줘',
  output: '조사 완료',
  error: undefined,
  startedAt: new Date('2026-06-13T00:00:00Z'),
  completedAt: new Date('2026-06-13T00:01:00Z'),
  subagentRunId: 'run-1',
  parentMessageId: 'message-1',
  outcome: 'completed',
  transcript: [{ id: 'detail-1', text: '세부 메시지' }],
  tools: [],
}

const runningSnapshot: AgUiSubagentSnapshot = {
  ...researcherSnapshot,
  status: 'running',
  outcome: 'running',
  completedAt: null,
  output: undefined,
}

function renderCard() {
  return render(
    <SubagentCard
      fallback={{ agentName: 'fallback', input: 'fallback input', status: 'loading' }}
      toolCallId="tc-task-1"
    />,
  )
}

describe('SubagentCard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    getDefaultStore().set(chatSubagentNamesAtom, {})
    mocks.useSubagentSnapshot.mockReturnValue(researcherSnapshot)
    mocks.useSubagentInlinePolicy.mockReturnValue({
      defaultExpanded: false,
      canRenderInlineDetails: true,
      overflowedLiveDetails: false,
    })
  })

  it.each([
    ['failed', '맡은 일을 끝내지 못했어요.', 'Subagent failed.'],
    ['cancelled', '작업이 취소됐어요.', 'Subagent cancelled.'],
  ] as const)(
    'tells a %s subagent apart in words, not in a protocol message',
    (outcome, line, raw) => {
      mocks.useSubagentSnapshot.mockReturnValue({
        ...researcherSnapshot,
        status: 'error',
        outcome,
        output: undefined,
        error: raw,
        subagentRunId: 'child-run-1',
        parentMessageId: 'message-1',
        transcript: [{ id: 't-1', text: '공개 자료를 찾는 중입니다.' }],
        tools: [],
      })
      mocks.useSubagentInlinePolicy.mockReturnValue({
        defaultExpanded: true,
        canRenderInlineDetails: true,
        overflowedLiveDetails: false,
      })
      renderCard()

      expect(screen.getAllByText(line)).toHaveLength(1)
      expect(screen.getByText('공개 자료를 찾는 중입니다.')).toBeInTheDocument()
      expect(document.body).not.toHaveTextContent(raw)
    },
  )

  it('keeps scoped root-transcript details unmounted while a completed card is collapsed', () => {
    renderCard()

    expect(screen.getByText('researcher')).toBeInTheDocument()
    expect(screen.queryByText('세부 메시지')).not.toBeInTheDocument()
  })

  it('shows scoped details in default-expanded live cards', () => {
    mocks.useSubagentSnapshot.mockReturnValue(runningSnapshot)
    mocks.useSubagentInlinePolicy.mockReturnValue({
      defaultExpanded: true,
      canRenderInlineDetails: true,
      overflowedLiveDetails: false,
    })

    renderCard()

    expect(screen.getByText('세부 메시지')).toBeInTheDocument()
  })

  it('keeps scoped details out of overflow live cards', () => {
    mocks.useSubagentSnapshot.mockReturnValue(runningSnapshot)
    mocks.useSubagentInlinePolicy.mockReturnValue({
      defaultExpanded: false,
      canRenderInlineDetails: false,
      overflowedLiveDetails: true,
    })

    renderCard()

    expect(screen.getByText('researcher')).toBeInTheDocument()
    expect(screen.queryByText('세부 메시지')).not.toBeInTheDocument()
  })

  it('substitutes the runtime name with the conversation display name when mapped', () => {
    getDefaultStore().set(chatSubagentNamesAtom, {
      'conversation-1': { researcher: '리서치 봇' },
    })

    renderCard()

    expect(screen.getByText('리서치 봇')).toBeInTheDocument()
    expect(screen.queryByText('researcher')).not.toBeInTheDocument()
  })

  it('keeps rail action buttons outside clickable subagent pill buttons', () => {
    mocks.useSubagentSnapshot.mockReturnValue(null)
    mocks.useSubagentInlinePolicy.mockReturnValue({
      defaultExpanded: false,
      canRenderInlineDetails: false,
      overflowedLiveDetails: false,
    })

    renderCard()

    for (const button of screen.getAllByRole('button')) {
      expect(button.querySelector('button')).toBeNull()
    }
  })
})
