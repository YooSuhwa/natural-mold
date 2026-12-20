import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '../../../../../tests/test-utils'

type ToolPart = { readonly result?: unknown }
type AuiState = { readonly message?: { readonly parts?: readonly ToolPart[] } }

const mocks = vi.hoisted(() => ({
  state: { message: { parts: [] as readonly ToolPart[] } } as {
    message: { parts: readonly ToolPart[] }
  },
}))

vi.mock('@assistant-ui/react', () => ({
  useAuiState: <T,>(selector: (state: AuiState) => T): T => selector(mocks.state),
}))

const { ToolGroupContainer } = await import('../tool-group-container')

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
