import { createStore, Provider } from 'jotai'
import { chatRightRailAtom } from '@/lib/stores/chat-right-rail'
import { ToolResultPanelContent } from '../../right-rail/tool-result-panel-content'
import { describe, expect, it } from 'vitest'
import { render, screen, userEvent } from '../../../../../tests/test-utils'
import { GenericToolFallback } from '../generic-tool-ui'

describe('chat tool results', () => {
  it.each([
    ['grep', 'Error: filesystem permission denied'],
    ['web_scraper', 'Error: internal tool error'],
    ['inspect_saved_document', '파일명과 버전을 확인하세요. 새 파일을 만들지 마세요.'],
    [
      'revise_saved_document',
      '선택한 곳을 구분할 수 없어 저장하지 않았어요. 문구나 위치를 확인해 주세요.',
    ],
    ['compose_studio_draft', JSON.stringify({ error: '확인하세요' })],
    ['read_studio_reference', { error: '경로를 확인하세요' }],
    ['export_saved_pdf', 'PDF를 저장하지 못했습니다. 최신 버전과 PDF 변환 지원 여부를 확인하세요.'],
  ] as const)('reports failed %s even after a completed tool transport', (toolName, result) => {
    render(
      <GenericToolFallback
        toolName={toolName}
        args={{}}
        result={result}
        status={{ type: 'complete' }}
      />,
    )
    expect(screen.queryByText('완료')).not.toBeInTheDocument()
    expect(screen.getByText('실행 실패')).toBeInTheDocument()
  })
  it('keeps a matching phrase in quoted document content distinct from a failed lookup', () => {
    render(
      <GenericToolFallback
        toolName="inspect_saved_document"
        args={{}}
        result={{ fields: [{ value: '도구 실행에 실패했습니다.' }] }}
        status={{ type: 'complete' }}
      />,
    )
    expect(screen.getByText('완료')).toBeInTheDocument()
  })
  it('labels the tool and does not show a cancelled result as completed', () => {
    render(<GenericToolFallback toolName="grep" args={{}} status={{ type: 'incomplete' }} />)
    expect(screen.getByText('파일에서 찾기')).toBeInTheDocument()
    expect(screen.getByText('취소됨')).toBeInTheDocument()
  })
})

it.each([
  [
    'Error: 페이지를 읽지 못했습니다 (HTTP 404). 이 주소는 근거에서 빼고 제목이나 기관명으로 다시 검색해 확인한 다른 원문을 사용하세요.',
    '페이지를 찾을 수 없음 (404)',
  ],
  ['Error: 페이지를 읽지 못했습니다. HTTP 502', '원문을 읽지 못함 (502)'],
  [
    'Error: 페이지를 읽지 못했습니다 (HTTP 403). 이 주소는 근거에서 빼세요.',
    '원문을 읽지 못함 (403)',
  ],
  ['Error: 페이지를 읽지 못했습니다. 이 주소는 근거에서 빼세요.', '원문을 읽지 못함'],
])('identifies the affected source without claiming the tool succeeded (%s)', (result, label) => {
  render(
    <GenericToolFallback
      toolName="web_scraper"
      args={{}}
      result={result}
      status={{ type: 'complete' }}
    />,
  )
  expect(screen.getByText(label)).toBeInTheDocument()
  expect(screen.queryByText('완료')).not.toBeInTheDocument()
  expect(screen.queryByText('실행 실패')).not.toBeInTheDocument()
})

it('preserves provider and excerpt labels for restored search results', () => {
  render(
    <GenericToolFallback
      toolName="research_search"
      args={{ query: 'report' }}
      result={{ provider: 'searxng', results: [{ title: 'Report', url: 'https://example.org' }] }}
      status={{ type: 'complete' }}
    />,
  )
  expect(screen.getByText('SearXNG · 1건')).toBeVisible()
  expect(screen.getByText(/이 검색에서는 원문을 따로 확인하지 않았습니다/)).toBeVisible()
})
it('explains a blocked search instead of presenting a completed or empty result', () => {
  render(
    <GenericToolFallback
      toolName="research_search"
      args={{ query: 'report' }}
      result="Error: Organization research search providers are not enabled"
      status={{ type: 'complete' }}
    />,
  )
  expect(screen.getByText(/검색이 허용되지 않았습니다/)).toBeVisible()
  expect(screen.queryByText('완료')).not.toBeInTheDocument()
})

it('does not turn an unfinished provider error into a search excerpt', () => {
  render(
    <GenericToolFallback
      toolName="tavily_search"
      args={{}}
      status={{ type: 'incomplete' }}
      result="Error: https://example.org/private"
    />,
  )
  expect(screen.getByText('취소됨')).toBeInTheDocument()
  expect(screen.queryByText(/example.org/)).not.toBeInTheDocument()
})
it('shows a localized retry message on a temporary provider error', () => {
  render(
    <GenericToolFallback
      toolName="research_search"
      args={{}}
      status={{ type: 'complete' }}
      result="Research search is temporarily unavailable. Retry later."
    />,
  )
  expect(screen.getByText('지금은 검색할 수 없습니다. 잠시 후 다시 시도해 주세요.')).toBeVisible()
})

describe('main conversation tool attempts', () => {
  const rejected = { error: 'invalid_main_arguments', started: false, hint: 'Do not repeat' }

  it.each([
    ['moldy_propose_work', '업무 제안', JSON.stringify(rejected)],
    ['moldy_platform_read', '정보 조회', rejected],
    ['moldy_visualize', '표와 차트 만들기', JSON.stringify(rejected)],
  ] as const)(
    'marks a rejected %s as not started in the chat and details',
    async (toolName, name, result) => {
      const store = createStore()
      const user = userEvent.setup()
      const { unmount } = render(
        <Provider store={store}>
          <GenericToolFallback
            toolName={toolName}
            toolCallId="attempt"
            args={{ kind: 'self', local_time: '17:00' }}
            result={result}
            status={{ type: 'complete' }}
          />
        </Provider>,
      )
      expect(screen.getByText(name)).toBeVisible()
      expect(screen.getByText('실행 안 함')).toBeVisible()
      expect(screen.getByText(name)).not.toHaveClass('truncate')
      expect(screen.getByText('실행 안 함')).not.toHaveClass('truncate')
      expect(screen.queryByText('완료')).not.toBeInTheDocument()
      await user.click(screen.getByText(name))
      const explanation =
        toolName === 'moldy_propose_work'
          ? /업무나 일정을 시작하지 않았어요/
          : /입력 형식이 맞지 않아/
      expect(await screen.findByText(explanation)).toBeVisible()
      expect(screen.queryByText(/local_time/)).not.toBeInTheDocument()
      expect(screen.queryByText(/Do not repeat/)).not.toBeInTheDocument()
      await user.click(screen.getByRole('button', { name: '패널에서 열기' }))
      const rail = store.get(chatRightRailAtom)
      if (rail.mode !== 'tool-result') throw new Error('missing tool result')
      unmount()
      render(<ToolResultPanelContent payload={rail.toolResult} />)
      expect(screen.getByText(explanation)).toBeVisible()
      expect(screen.getByText(/local_time/)).toBeVisible()
      expect(screen.getByText(name)).toBeVisible()
      expect(screen.getByText('실행 안 함')).toBeVisible()
      expect(screen.queryByText('완료')).not.toBeInTheDocument()
    },
  )
  it.each([
    ['moldy_propose_work', { started: false, proposal: { kind: 'self' } }],
    ['moldy_propose_work', { ...rejected, started: true }],
    ['moldy_visualize', { data: rejected }],
    ['moldy_platform_read', 'invalid_main_arguments'],
    ['another_tool', JSON.stringify(rejected)],
  ] as const)('keeps unrelated completed results for %s', (toolName, result) => {
    render(
      <GenericToolFallback
        toolName={toolName}
        args={{}}
        result={result}
        status={{ type: 'complete' }}
      />,
    )
    expect(screen.getByText('완료')).toBeVisible()
    expect(screen.queryByText('실행 안 함')).not.toBeInTheDocument()
  })
})

it.each([
  [JSON.stringify({ saved: true, draft_id: crypto.randomUUID() }), true],
  [{ saved: false, code: 'ACCESS_CHANGED' }, false],
  [JSON.stringify({ saved: true, draft_id: '' }), false],
  ['not available', false],
  [undefined, false],
] as const)(
  'requires a confirmed private save and omits raw content from the expandable result',
  async (result, saved) => {
    const store = createStore()
    const user = userEvent.setup()
    render(
      <Provider store={store}>
        <GenericToolFallback
          toolName="moldy_save_private_draft"
          toolCallId="draft"
          args={{ text: 'private draft contents' }}
          result={result}
          status={{ type: 'complete' }}
        />
      </Provider>,
    )
    expect(screen.getByText(saved ? '완료' : '실행 실패')).toBeVisible()
    await user.click(screen.getByText('내 초안에 사본 저장'))
    await screen.findByText(saved ? /저장한 사본을 확인/ : /다시 요청하기 전에/)
    expect(
      screen.queryByText(/private draft contents|draft_id|ACCESS_CHANGED/),
    ).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '패널에서 열기' }))
    const rail = store.get(chatRightRailAtom)
    if (rail.mode !== 'tool-result') throw new Error('missing tool result')
    expect(rail.toolResult.args).toEqual({})
    expect(JSON.stringify(rail.toolResult)).not.toMatch(
      /private draft contents|draft_id|ACCESS_CHANGED/,
    )
  },
)

it.each([
  ['[MCP Tool Error] report: no answer within 60 seconds', '응답 시간 초과'],
  [
    '[MCP Tool Error] report: no answer from the server. This tool is temporarily unavailable.',
    '응답 시간 초과',
  ],
  ['[MCP Tool Error] report: the connection to the server failed', '연결할 수 없음'],
  [
    '[MCP Tool Error] report: the connection to the server was lost before it answered',
    '응답 전에 연결이 끊김',
  ],
  [
    '[MCP Tool Error] report: the connection to the server failed because its address is on a private network',
    '내부망 주소라 연결할 수 없음',
  ],
  [
    '[MCP Tool Error] report: the connection to the server failed because its address is on a private network. This tool is temporarily unavailable.',
    '내부망 주소라 연결할 수 없음',
  ],
  [
    '[MCP Tool Error] report: the connection to the server failed because it redirects to another address',
    '연결할 수 없음',
  ],
  [
    '[MCP Tool Error] report: the connection to the server failed because the MCP gateway refused it',
    '연결할 수 없음',
  ],
  [
    '[MCP Tool Error] report: the connection to the server failed because its address was not found. This tool is temporarily unavailable and the call was not sent.',
    '연결할 수 없음',
  ],
  ['[MCP Tool Error] report: the connection to the server failed because of a typo', '실행 실패'],
  ['[MCP Tool Error] report: sold out: no answer within the day', '실행 실패'],
  ['[MCP Tool Error] report: no answer from the warehouse yet', '실행 실패'],
  ['no answer within 60 seconds', '완료'],
])('tells a slow MCP server from one it could not connect to (%s)', (result, label) => {
  render(
    <GenericToolFallback
      toolName="report"
      args={{}}
      result={result}
      status={{ type: 'complete' }}
    />,
  )
  expect(screen.getByText(label)).toBeInTheDocument()
})
