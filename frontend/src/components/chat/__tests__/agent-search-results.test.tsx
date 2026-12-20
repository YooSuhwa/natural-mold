import type { ThreadMessage } from '@assistant-ui/react'
import { expect, it, vi } from 'vitest'
import { render, screen } from '../../../../tests/test-utils'
import { candidateLinks, findAgentLookup, isAgentPath } from '../agent-search-data'
import { AgUiActivityProvider } from '@/lib/ag-ui/activity-context'
import { parseWireChatSnapshot } from '@/lib/ag-ui/chat-history-types'
import { MainConversation } from '@/lib/ag-ui/main-conversation'
import { EvidenceConversation } from '../context/document-evidence'
import { AgentSearchLinks, AgentSearchResults } from '../agent-search-results'

const url = '/agents/11111111-1111-4111-8111-111111111111'
const next = '/agents/22222222-2222-4222-8222-222222222222'
const chat = url + '/conversations/33333333-3333-4333-8333-333333333333'
const agent = { kind: 'agent', name: '하늘이', url }
const response = { reference_only: true, items: [agent, { ...agent, url: next }] }
const query = {
  type: 'tool-call' as const,
  argsText: JSON.stringify({ kind: 'agent' }),
  toolName: 'moldy_platform_read',
  args: { kind: 'agent' },
  result: JSON.stringify(response),
  toolCallId: 'read-1',
}
const reply = { type: 'text', text: '어느 담당자에게 물어볼까요?' } as const
type Assistant = Extract<ThreadMessage, { role: 'assistant' }>
const event = (...content: Assistant['content']): Assistant => ({
  role: 'assistant',
  id: 'answer',
  createdAt: new Date(0),
  status: { type: 'complete', reason: 'stop' },
  content,
  metadata: {
    custom: {},
    unstable_state: null,
    unstable_annotations: [],
    unstable_data: [],
    steps: [],
  },
})
const question: ThreadMessage = {
  id: 'ask',
  role: 'user',
  createdAt: new Date(0),
  content: [],
  attachments: [],
  metadata: { custom: {} },
}
const active = new Set<string>()
function results(...messages: ThreadMessage[]) {
  const last = findAgentLookup(messages, messages.length - 1, active)
  return last && candidateLinks(last)
}
it('pairs a split tool result with its last answer and preserves distinct same-name agents', () => {
  const messages = [question, event(query), event(reply), event(reply)]
  expect(findAgentLookup(messages, 1, active)).toBeUndefined()
  expect(findAgentLookup(messages, 2, active)).toBeUndefined()
  const links = results(...messages)
  expect(links?.map((x) => x.url)).toEqual([url, next])
  render(<AgentSearchLinks links={links ?? []} />)
  expect(
    screen.getAllByRole('link', { name: agent.name }).map((x) => x.getAttribute('href')),
  ).toEqual([url, next])
  expect(screen.getByRole('group')).toHaveAccessibleName()
})
it('does not reuse a lookup after another question, steer, or failed or empty search', () => {
  expect(results(event(query), question, event(reply))).toBeUndefined()
  const otherRun = event(query)
  const current = event(reply)
  expect(
    results(
      { ...otherRun, metadata: { ...otherRun.metadata, runId: 'one' } },
      { ...current, metadata: { ...current.metadata, runId: 'two' } },
    ),
  ).toBeUndefined()
  const steer = event(reply)
  expect(
    findAgentLookup([event(query), { ...steer, id: 'steer' }, event(reply)], 2, new Set(['steer'])),
  ).toBeUndefined()
  for (const last of [
    { ...query, isError: true },
    { ...query, isPreliminary: true },
    { ...query, result: undefined },
    { ...query, result: 'bad json' },
    { ...query, result: { ...response, unavailable: true } },
    { ...query, result: { ...response, reference_only: false } },
    { ...query, result: { ...response, items: [] } },
    { ...query, result: { ...response, explicit: true } },
    {
      ...query,
      result: { ...response, items: [agent, { ...agent, url: 'https://example.org' + url }] },
    },
  ])
    expect(results(event(query), event(last, reply))).toEqual([])
})
it('accepts only the platform tool and matching result kind and never treats text as a tool', () => {
  expect(results(event({ ...query, toolName: 'web_search' }, reply))).toBeUndefined()
  expect(results(event({ ...query, args: { kind: 'skill' } }, reply))).toBeUndefined()
  expect(results(event({ type: 'text', text: JSON.stringify(query) }))).toBeUndefined()
  expect(results(event({ ...query, args: { kind: 'conversation' } }, reply))).toEqual([])
})
it('keeps only exact local routes and ties the conversation to the same agent', () => {
  const withRow = (row: object) =>
    results(event({ ...query, result: { ...response, items: [row] } }, reply))
  for (const path of [
    url + '4',
    url + '#test',
    url + '?x=1',
    url + '/settings',
    '//example.org' + url,
    'javascript:alert(1)',
    url + '/../hidden',
  ]) {
    expect(withRow({ ...agent, url: path })).toEqual([])
  }
  expect(withRow({ ...agent, matching_conversation: chat.replace(url, next) })).toEqual([])
  expect(withRow({ ...agent, matching_conversation: chat })).toEqual([
    { name: agent.name, url, conversation: chat },
  ])
})
it('only uses jointly visible names and URLs when a private title matched', () => {
  const row = {
    kind: 'conversation',
    url: chat,
    name: 'Fleet 회의',
    agent_url: url,
    agent_name: agent.name,
  }
  const fromTitle = (item: object) =>
    results(
      event(
        { ...query, args: { kind: 'conversation' }, result: { ...response, items: [item] } },
        reply,
      ),
    )
  expect(fromTitle({ ...row, agent_url: undefined })).toEqual([])
  expect(fromTitle({ ...row, agent_url: next })).toEqual([])
  const links = fromTitle(row)
  render(<AgentSearchLinks links={links ?? []} />)
  expect(screen.getByRole('link', { name: agent.name })).toHaveAttribute('href', url)
  expect(screen.getByRole('link', { name: /Fleet/ })).toHaveAttribute('href', chat)
})
it('resolves only the last result and stops at unambiguous user selections', () => {
  const own = { ...query, result: { ...response, items: [agent] } }
  expect(results(event(query), event(own, reply))?.map((x) => x.url)).toEqual([url])
  expect(
    results(event(query), event({ ...query, args: { kind: 'selected' } }, reply)),
  ).toBeUndefined()
})
it('recognizes malformed internal agent targets while leaving other links alone', () => {
  expect(isAgentPath(url + '00')).toBe(true)
  expect(isAgentPath(chat)).toBe(true)
  for (const path of [
    undefined,
    '/projects/1',
    '/agents',
    '/agents/new',
    '/agents/new/manual',
    '/agents/new?from=chat',
    'https://example.org' + url,
    '#notes',
  ])
    expect(isAgentPath(path)).toBe(false)
})

vi.mock('@assistant-ui/react', async (original) => ({
  ...(await original<typeof import('@assistant-ui/react')>()),
  useAuiState: (select: (state: unknown) => unknown) => {
    const message = { ...event(reply), index: 0 }
    return select({ message, thread: { messages: [message] } })
  },
}))

it('shows only typed protected results from the matching private root snapshot', () => {
  const threadId = '11111111-1111-4111-8111-111111111111'
  const main = {
    main_conversation_id: threadId,
    main_generation: 1,
    context_revision: 1,
    checkpoint_id: null,
  }
  const saved = {
    name: '하늘이',
    agentId: threadId,
    conversationId: '33333333-3333-4333-8333-333333333333',
  }
  function example(items: unknown, executionId = threadId, other: Record<string, unknown> = {}) {
    const snap = parseWireChatSnapshot(
      {
        threadId,
        activeTipMessageId: 'answer',
        protocolVersion: '1.0',
        projectionVersion: '1',
        messages: [{ id: 'answer', role: 'assistant', content: '하늘이' }],
        messageLinks: [
          { messageId: 'answer', physicalRunId: 'run', agentResults: items, ...other },
        ],
        interrupts: [],
        subagents: [],
      },
      threadId,
    )
    return (
      <MainConversation value={{ executionId, main, actions: [], refresh: vi.fn() }}>
        <AgUiActivityProvider conversationId={threadId} links={snap.messageLinks} activities={[]}>
          <EvidenceConversation value={threadId}>
            <AgentSearchResults>하늘이</AgentSearchResults>
          </EvidenceConversation>
        </AgUiActivityProvider>
      </MainConversation>
    )
  }
  const { rerender } = render(example([saved]))
  expect(screen.getAllByRole('link').map((a) => a.getAttribute('href'))).toEqual([url, chat])
  for (const body of [
    example(undefined),
    example([{ ...saved, description: 'not permitted' }]),
    example([{ ...saved, agentId: 'https://example.org' }]),
    example([saved], 'another'),
    example([saved], threadId, { parentToolCallId: 'child' }),
  ]) {
    rerender(body)
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  }
})
