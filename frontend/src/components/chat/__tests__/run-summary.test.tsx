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
  it('shows the model used even when the answer required no tools', () => {
    render(
      <RunSummaryPanel
        summary={summary({
          modelName: 'registered-mini',
          activities: [],
          rootToolCalls: 0,
          descendantToolCalls: 0,
          rootSubagentCalls: 0,
          descendantSubagentCalls: 0,
        })}
      />,
    )
    expect(screen.getByText(/registered-mini/)).toBeInTheDocument()
  })

  it('shows a concise run summary and expands the full ordered history', async () => {
    const user = userEvent.setup()
    render(<RunSummaryPanel summary={summary()} />)

    expect(screen.getByText('2.4초')).toBeInTheDocument()
    expect(screen.getByText('도구 총 5')).toBeInTheDocument()
    expect(screen.getByText('하위 에이전트 총 3')).toBeInTheDocument()
    expect(screen.queryByText('search')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '활동 보기' }))

    expect(screen.getByText('메인 도구').nextElementSibling).toHaveTextContent('2')
    expect(screen.getByText('하위 도구').nextElementSibling).toHaveTextContent('3')
    expect(screen.getByText('직접 위임한 호출').nextElementSibling).toHaveTextContent('1')
    expect(screen.getByText('하위 에이전트의 재위임 호출').nextElementSibling).toHaveTextContent(
      '2',
    )

    const rows = screen.getAllByRole('listitem')
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent('도구 실행')
    expect(rows[0]).not.toHaveTextContent('search')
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

  it('hides missing historical metrics', () => {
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

    expect(screen.queryByTestId('run-summary')).toBeNull()
  })

  it('omits a routine completed reply with no tool or delegation', () => {
    render(
      <RunSummaryPanel
        summary={summary({
          rootToolCalls: 0,
          descendantToolCalls: 0,
          rootSubagentCalls: 0,
          descendantSubagentCalls: 0,
          activities: [],
        })}
      />,
    )
    expect(screen.queryByTestId('run-summary')).toBeNull()
  })

  it('discloses when the persisted activity history was truncated', async () => {
    const user = userEvent.setup()
    render(<RunSummaryPanel summary={summary({ activityTruncated: true })} />)

    await user.click(screen.getByRole('button', { name: '활동 보기' }))

    expect(screen.getByText('이전 활동 일부가 생략되었습니다.')).toBeInTheDocument()
  })
})

it('uses readable activity labels for saved runs, including previously recorded calls', async () => {
  const user = userEvent.setup()
  const raw = [
    ['model_usage', null],
    ['tool_call', 'read_file'],
    ['tool_call', 'research_search'],
    ['tool_call', 'web_scraper'],
    ['tool_call', 'grep'],
    ['tool_call', 'private-extension-id'],
    ['subagent_call', '편집 담당'],
  ] as const
  const activities = raw.map(([kind, name], index) => ({
    key: String(index),
    kind,
    namespace: [],
    callId: 'c' + index,
    name,
    elapsedMs: index * 500,
  }))
  render(<RunSummaryPanel summary={summary({ activities })} />)
  await user.click(screen.getByRole('button', { name: '활동 보기' }))
  const rows = screen.getAllByRole('listitem')
  expect(rows.map((row) => row.firstElementChild?.textContent)).toEqual([
    '모델 응답',
    '파일 읽기',
    '자료 검색',
    '웹 페이지 읽기',
    '파일에서 찾기',
    '도구 실행',
    '편집 담당',
  ])
  expect(rows[3]).toHaveTextContent('실행 후 1.5초')
})
