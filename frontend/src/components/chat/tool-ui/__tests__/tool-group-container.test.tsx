import { fireEvent } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '../../../../../tests/test-utils'

type ToolPart = {
  readonly result?: unknown
  readonly toolCallId?: string
  readonly providerMetadata?: { readonly agui: { readonly messageMetadata: unknown } }
}
type AuiState = { readonly message?: { readonly parts?: readonly ToolPart[] } }

const mocks = vi.hoisted(() => ({
  state: { message: { parts: [] as readonly ToolPart[] } } as {
    message: {
      id?: string
      metadata?: { custom: { agui?: { messageId: string } } }
      parts: readonly ToolPart[]
    }
  },
}))

vi.mock('@assistant-ui/react', () => ({
  useAuiState: <T,>(selector: (state: AuiState) => T): T => selector(mocks.state),
}))

const { ToolMessageScope, ToolExpansionScope } = await import('../tool-expansion')
const { ToolGroupContainer } = await import('../tool-group-container')

const { GenericToolFallback } = await import('../generic-tool-ui')
const { SearchRender } = await import('../search-tool-ui')

function tavilyResult(urls: readonly string[]): unknown {
  return { results: urls.map((url, i) => ({ title: `r${i}`, url })) }
}

function setParts(parts: readonly ToolPart[]) {
  mocks.state.message.parts = parts
}

describe('ToolGroupContainer', () => {
  beforeEach(() => {
    setParts([])
  })

  it('알려진 도구명은 i18n 라벨로 표시하고 개수 라벨을 함께 보여준다', () => {
    render(
      <ToolGroupContainer toolName="tavily_search" count={10} running={false} indices={[]}>
        <div data-testid="child">leaf</div>
      </ToolGroupContainer>,
    )
    expect(screen.getByText('웹 검색')).toBeInTheDocument()
    expect(screen.getByText('10회')).toBeInTheDocument()
  })

  it('등록되지 않은 도구는 일반 이름으로 표시한다', () => {
    render(
      <ToolGroupContainer toolName="some_custom_tool" count={3} running={false} indices={[]}>
        <div>leaf</div>
      </ToolGroupContainer>,
    )
    expect(screen.getByText('도구 실행')).toBeInTheDocument()
    expect(screen.queryByText('some_custom_tool')).toBeNull()
    expect(screen.getByText('3회')).toBeInTheDocument()
  })

  it('running=true면 기본 펼침이라 children이 보인다', () => {
    render(
      <ToolGroupContainer toolName="read_file" count={2} running={true} indices={[0, 1]}>
        <div data-testid="leaf">파일 내용</div>
      </ToolGroupContainer>,
    )
    expect(screen.getByText('파일 읽기')).toBeInTheDocument()
    expect(screen.getByTestId('leaf')).toBeInTheDocument()
  })

  it('running=false(done)면 기본 접힘이라 children이 숨겨진다', () => {
    render(
      <ToolGroupContainer toolName="read_file" count={2} running={false} indices={[0, 1]}>
        <div data-testid="leaf">파일 내용</div>
      </ToolGroupContainer>,
    )
    expect(screen.getByText('파일 읽기')).toBeInTheDocument()
    expect(screen.queryByTestId('leaf')).not.toBeInTheDocument()
  })

  describe('검색 그룹 출처 집계 (LITE)', () => {
    it('여러 도메인 결과를 합쳐 고유 도메인 배지 + "출처 N개"를 보여준다', () => {
      setParts([
        { result: tavilyResult(['https://s.com/a', 'https://r.com/b', 'https://v.com/c']) },
        { result: tavilyResult(['https://n.com/d', 'https://s.com/e', 'https://r.com/f']) },
        { result: tavilyResult(['https://v.com/g', 'https://n.com/h', 'https://s.com/i']) },
      ])
      render(
        <ToolGroupContainer toolName="tavily_search" count={3} running={false} indices={[0, 1, 2]}>
          <div>leaf</div>
        </ToolGroupContainer>,
      )
      expect(screen.getByText('출처 9개')).toBeInTheDocument()
      expect(screen.getByText('S')).toBeInTheDocument()
      expect(screen.getByText('R')).toBeInTheDocument()
      expect(screen.getByText('V')).toBeInTheDocument()
      expect(screen.getByText('3회')).toBeInTheDocument()
    })

    it('research_search 묶음의 출처는 원문 도메인에서 집계한다', () => {
      setParts([
        {
          result: JSON.stringify({
            provider: 'searxng',
            results: [{ url: 'https://first.example/1' }],
          }),
        },
        { result: { provider: 'tavily', results: [{ url: 'https://second.example/2' }] } },
      ])
      render(
        <ToolGroupContainer toolName="research_search" count={2} running={false} indices={[0, 1]}>
          <div>leaf</div>
        </ToolGroupContainer>,
      )
      expect(screen.getByText('웹 검색')).toBeInTheDocument()
      expect(screen.getByText('출처 2개')).toBeInTheDocument()
      expect(screen.getByText('F')).toBeInTheDocument()
      expect(screen.getByText('S')).toBeInTheDocument()
    })

    it('URL 중복은 dedup되어 출처 수가 정확하다', () => {
      setParts([
        { result: tavilyResult(['https://a.com/1', 'https://b.com/2']) },
        { result: tavilyResult(['https://a.com/1', 'https://b.com/2']) },
      ])
      render(
        <ToolGroupContainer toolName="web_search" count={2} running={false} indices={[0, 1]}>
          <div>leaf</div>
        </ToolGroupContainer>,
      )
      expect(screen.getByText('출처 2개')).toBeInTheDocument()
    })

    it('running=true(진행 중)면 출처 행을 띄우지 않는다', () => {
      setParts([{ result: tavilyResult(['https://a.com/1']) }])
      render(
        <ToolGroupContainer toolName="tavily_search" count={2} running={true} indices={[0, 1]}>
          <div>leaf</div>
        </ToolGroupContainer>,
      )
      expect(screen.queryByText(/출처/)).not.toBeInTheDocument()
    })

    it('비-검색 그룹(read_file)은 출처 행을 띄우지 않는다', () => {
      setParts([
        { result: tavilyResult(['https://a.com/1', 'https://b.com/2']) },
        { result: tavilyResult(['https://c.com/3']) },
      ])
      render(
        <ToolGroupContainer toolName="read_file" count={2} running={false} indices={[0, 1]}>
          <div>leaf</div>
        </ToolGroupContainer>,
      )
      expect(screen.getByText('파일 읽기')).toBeInTheDocument()
      expect(screen.queryByText(/출처/)).not.toBeInTheDocument()
      expect(screen.queryByText('A')).not.toBeInTheDocument()
    })
  })
})

it('counts the calls that were refused among the ones that ran', () => {
  const refused = { moldy: { isError: true, writeFailure: 'not_started' } }
  setParts([
    { result: '2026-12-30' },
    { result: '실행하지 않았습니다.', providerMetadata: { agui: { messageMetadata: refused } } },
  ])
  render(
    <ToolGroupContainer toolName="current_datetime" count={2} running={false} indices={[0, 1]}>
      <div>leaf</div>
    </ToolGroupContainer>,
  )
  expect(screen.getByText('2회 중 1회 실행 안 함')).toBeInTheDocument()
})

it('counts only rejected requests in this group without marking the whole group complete', () => {
  const skipped = { result: JSON.stringify({ error: 'invalid_main_arguments', started: false }) }
  setParts([skipped, { result: { started: false } }, skipped])
  render(
    <ToolGroupContainer toolName="moldy_platform_read" count={2} running={false} indices={[1, 2]}>
      <span />
    </ToolGroupContainer>,
  )
  expect(screen.getByText('2회 중 1회 실행 안 함')).not.toHaveClass('truncate')
})

describe('tool group state during snapshot replacement', () => {
  function renderGroup(
    mount: string,
    messageId: string,
    firstCall = 'call-1',
    running = false,
    conversation = 'thread-1',
    wireId?: string,
  ) {
    mocks.state.message = {
      id: messageId,
      metadata: { custom: wireId ? { agui: { messageId: wireId } } : {} },
      parts: [{ toolCallId: firstCall }, { toolCallId: 'call-2' }],
    }
    return (
      <ToolExpansionScope key={conversation}>
        <ToolMessageScope>
          <ToolGroupContainer
            key={mount}
            toolName="tavily_search"
            count={2}
            running={running}
            indices={[0, 1]}
          >
            <span>search details</span>
          </ToolGroupContainer>
        </ToolMessageScope>
      </ToolExpansionScope>
    )
  }

  it('keeps the group open when the wire message replaces its streaming placeholder', () => {
    const view = render(renderGroup('stream', 'temporary', 'call-1', false, 'thread-1', 'stored'))
    fireEvent.click(screen.getByRole('button', { name: '펼치기' }))
    expect(screen.getByText('search details')).toBeVisible()
    view.rerender(renderGroup('snapshot', 'stored'))
    expect(screen.getByText('search details')).toBeVisible()
    expect(screen.getByRole('button', { name: '접기' })).toHaveAttribute('aria-expanded', 'true')
    fireEvent.click(screen.getByRole('button', { name: '접기' }))
    view.rerender(renderGroup('refetched', 'stored'))
    expect(screen.queryByText('search details')).toBeNull()
  })

  it('preserves a manual collapse and does not store automatic streaming defaults', () => {
    const view = render(renderGroup('running', 'answer', 'call-1', true))
    fireEvent.click(screen.getByRole('button', { name: '접기' }))
    view.rerender(renderGroup('resumed', 'answer', 'call-1', true))
    expect(screen.queryByText('search details')).toBeNull()
    view.rerender(renderGroup('another', 'answer', 'call-3', true))
    expect(screen.getByText('search details')).toBeVisible()
    view.rerender(renderGroup('done', 'answer', 'call-3'))
    expect(screen.queryByText('search details')).toBeNull()
  })

  it('isolates other groups, later messages, and switched conversations', () => {
    const view = render(renderGroup('first', 'answer'))
    fireEvent.click(screen.getByText('2회'))
    view.rerender(renderGroup('second', 'answer', 'call-3'))
    expect(screen.queryByText('search details')).toBeNull()
    view.rerender(renderGroup('third', 'answer-2'))
    expect(screen.queryByText('search details')).toBeNull()
    view.rerender(renderGroup('first-again', 'answer'))
    expect(screen.getByText('search details')).toBeVisible()
    view.rerender(renderGroup('fourth', 'answer', 'call-1', false, 'thread-2'))
    expect(screen.queryByText('search details')).toBeNull()
  })
  it('remembers only the selected search inside a restored group', () => {
    const searches = (mount: string) => (
      <ToolExpansionScope>
        <ToolMessageScope>
          <ToolGroupContainer
            key={mount}
            toolName="tavily_search"
            count={2}
            running={false}
            indices={[0, 1]}
          >
            {['first', 'second'].map((name) => (
              <SearchRender
                key={name}
                toolCallId={name}
                args={{ query: name }}
                result={{
                  answer: name + ' answer',
                  results: [{ title: name + ' title', url: 'https://docs.example/' + name }],
                }}
                status={{ type: 'complete' }}
              />
            ))}
          </ToolGroupContainer>
        </ToolMessageScope>
      </ToolExpansionScope>
    )
    mocks.state.message = {
      id: 'response',
      parts: [{ toolCallId: 'first' }, { toolCallId: 'second' }],
    }
    const view = render(searches('stream'))
    fireEvent.click(screen.getByText('2회'))
    expect(screen.queryByText('first answer')).toBeNull()
    fireEvent.click(screen.getByText('"first"'))
    expect(screen.getByText('first answer')).toBeVisible()
    view.rerender(searches('snapshot'))
    expect(screen.getByText('first answer')).toBeVisible()
    expect(screen.queryByText('second answer')).toBeNull()
    fireEvent.click(screen.getByText('"first"'))
    view.rerender(searches('refresh'))
    expect(screen.queryByText('first answer')).toBeNull()
    expect(screen.getByText('"first"')).toBeVisible()
  })

  it('keeps a single skipped action open without applying the choice to other calls', () => {
    const action = (mount: string, callId: string) => (
      <ToolExpansionScope>
        <ToolMessageScope>
          <GenericToolFallback
            key={mount}
            toolName="moldy_propose_work"
            toolCallId={callId}
            args={{}}
            result={{ error: 'invalid_main_arguments', started: false }}
            status={{ type: 'complete' }}
          />
        </ToolMessageScope>
      </ToolExpansionScope>
    )
    mocks.state.message = { id: 'reply', parts: [] }
    const view = render(action('stream', 'attempt-1'))
    fireEvent.click(screen.getByText('실행 안 함'))
    view.rerender(action('history', 'attempt-1'))
    expect(screen.getByText(/업무나 일정을 시작하지 않았어요/)).toBeVisible()
    view.rerender(action('new', 'attempt-2'))
    expect(screen.queryByText(/업무나 일정을 시작하지 않았어요/)).toBeNull()
  })

  it('keeps a standalone result closed after the user collapses it', () => {
    const result = (mount: string) => (
      <ToolExpansionScope>
        <ToolMessageScope>
          <SearchRender
            key={mount}
            toolCallId="search"
            args={{ query: 'docs' }}
            result={{
              answer: 'docs answer',
              results: [{ title: 'source', url: 'https://docs.example/' }],
            }}
            status={{ type: 'complete' }}
          />
        </ToolMessageScope>
      </ToolExpansionScope>
    )
    mocks.state.message = { id: 'reply', parts: [] }
    const view = render(result('stream'))
    expect(screen.getByText('docs answer')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '접기' }))
    view.rerender(result('snapshot'))
    expect(screen.queryByText('docs answer')).toBeNull()
  })
})
