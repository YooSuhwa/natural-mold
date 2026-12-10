import { afterEach, describe, expect, it, vi } from 'vitest'
import userEvent from '@testing-library/user-event'
import { render as renderWithoutProviders } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import { render, screen } from '../../../../tests/test-utils'
import { ChatConversationContext } from '../conversation-context'
import { RunSummaryPanel } from '../run-summary'
import type { RunSummary } from '@/lib/chat/run-summary-model'
import englishMessages from '../../../../messages/en.json'

function summary(overrides: Partial<RunSummary> = {}): RunSummary {
  return {
    runId: 'run-1',
    status: 'completed',
    elapsedMs: 2_400,
    startedAtMs: null,
    isLive: false,
    rootToolCalls: 2,
    descendantToolCalls: 3,
    rootSubagentCalls: 1,
    descendantSubagentCalls: 2,
    activities: [
      {
        key: 'first',
        kind: 'tool',
        namespace: [],
        callId: 'call-1',
        name: 'search',
        elapsedMs: 400,
      },
      {
        key: 'second',
        kind: 'subagent',
        namespace: ['researcher'],
        callId: 'call-2',
        name: 'researcher',
        elapsedMs: 900,
      },
    ],
    activityTruncated: false,
    ...overrides,
  }
}

describe('RunSummaryPanel', () => {
  it('shows a concise run summary and expands the full ordered history', async () => {
    const user = userEvent.setup()
    render(<RunSummaryPanel summary={summary()} />)

    expect(screen.getByText('2.4초')).toBeInTheDocument()
    expect(screen.getByText('도구 총 5')).toBeInTheDocument()
    expect(screen.getByText('서브 에이전트 총 3')).toBeInTheDocument()
    expect(screen.queryByText('search')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '활동 보기' }))

    expect(screen.getByText('메인 도구').nextElementSibling).toHaveTextContent('2')
    expect(screen.getByText('하위 도구').nextElementSibling).toHaveTextContent('3')
    expect(screen.getByText('메인 서브 에이전트').nextElementSibling).toHaveTextContent('1')
    expect(screen.getByText('하위 서브 에이전트').nextElementSibling).toHaveTextContent('2')

    const rows = screen.getAllByRole('listitem')
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent('search')
    expect(rows[1]).toHaveTextContent('researcher')
  })

  it('shows an authorized refusal retry without opening the activity history', () => {
    render(<RunSummaryPanel summary={summary({ refusalRetried: true })} />)
    expect(screen.getByText('다른 모델로 다시 시도함')).toBeInTheDocument()
  })

  afterEach(() => vi.unstubAllGlobals())

  it('reads only the root response of the selected failed run when opening its history', async () => {
    const page = (events: object[], cursor: string, hasMore: boolean) =>
      Response.json({ frames: events.map((event) => ({ event })), cursor, hasMore })
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(
        page(
          [
            { type: 'TEXT_MESSAGE_START', messageId: 'root', role: 'assistant' },
            { type: 'TEXT_MESSAGE_CONTENT', messageId: 'root', delta: '안녕' },
            { type: 'CUSTOM', value: { text: 'private reasoning' } },
          ],
          'first',
          true,
        ),
      )
      .mockResolvedValueOnce(
        page(
          [
            {
              type: 'TEXT_MESSAGE_CONTENT',
              messageId: 'root',
              delta: 'child',
              subagentRunId: 'child-1',
            },
            { type: 'TOOL_CALL_RESULT', content: 'tool payload' },
            { type: 'TEXT_MESSAGE_CONTENT', messageId: 'root', delta: '하세요' },
          ],
          'last',
          false,
        ),
      )
    vi.stubGlobal('fetch', fetch)
    render(
      <ChatConversationContext.Provider value="conversation-1">
        <RunSummaryPanel
          summary={summary({ status: 'failed', recoveryError: 'recovery_output_started' })}
        />
      </ChatConversationContext.Provider>,
    )
    expect(fetch).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: '활동 보기' }))
    expect(await screen.findByText('안녕하세요')).toBeInTheDocument()
    expect(screen.queryByText(/private reasoning|child|tool payload/)).not.toBeInTheDocument()
    const url = '/conversations/conversation-1/ag-ui/events?physicalRunId=run-1'
    expect(fetch).toHaveBeenCalledTimes(2)
    expect(fetch).toHaveBeenNthCalledWith(
      1,
      expect.stringContaining(url),
      expect.objectContaining({ method: 'GET', credentials: 'include' }),
    )
    expect(fetch).toHaveBeenNthCalledWith(
      2,
      expect.stringContaining(url + '&after=first'),
      expect.objectContaining({ method: 'GET', credentials: 'include' }),
    )
  })

  it('formats elapsed time with the active English locale', () => {
    const result = renderWithoutProviders(
      <NextIntlClientProvider locale="en" messages={englishMessages}>
        <RunSummaryPanel summary={summary({ elapsedMs: 65_000 })} />
      </NextIntlClientProvider>,
    )

    expect(result.getByText('1m 5s')).toBeInTheDocument()
  })

  it.each([
    [59_999, '60초'],
    [60_000, '1분 0초'],
    [119_600, '2분 0초'],
  ])('renders %dms as %s at the minute boundary', (elapsedMs, expected) => {
    render(<RunSummaryPanel summary={summary({ elapsedMs })} />)

    expect(screen.getByText(expected)).toBeInTheDocument()
  })

  it('labels missing historical metrics honestly instead of displaying zeros', async () => {
    const user = userEvent.setup()
    render(
      <RunSummaryPanel
        summary={summary({
          elapsedMs: null,
          rootToolCalls: null,
          descendantToolCalls: null,
          rootSubagentCalls: null,
          descendantSubagentCalls: null,
          activities: [],
        })}
      />,
    )

    expect(screen.getByText('시간 정보 없음')).toBeInTheDocument()
    expect(screen.getByText('도구 총 –')).toBeInTheDocument()
    expect(screen.getByText('서브 에이전트 총 –')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '활동 보기' }))
    expect(screen.getByText('메인 도구').nextElementSibling).toHaveTextContent('–')
    expect(screen.getByText('하위 도구').nextElementSibling).toHaveTextContent('–')
    expect(screen.getByText('메인 서브 에이전트').nextElementSibling).toHaveTextContent('–')
    expect(screen.getByText('하위 서브 에이전트').nextElementSibling).toHaveTextContent('–')
  })

  it('discloses when the persisted activity history was truncated', async () => {
    const user = userEvent.setup()
    render(<RunSummaryPanel summary={summary({ activityTruncated: true })} />)

    await user.click(screen.getByRole('button', { name: '활동 보기' }))

    expect(screen.getByText('이전 활동 일부가 생략되었습니다.')).toBeInTheDocument()
  })
})
