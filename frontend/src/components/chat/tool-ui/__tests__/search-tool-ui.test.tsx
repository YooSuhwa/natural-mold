import { UnconfirmedEffectContext } from '../../context/unconfirmed-effect'
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import enMessages from '../../../../../messages/en.json'
import { SearchRender } from '../search-tool-ui'

vi.mock('next-intl', () => ({
  useLocale: () => 'ko-KR',
  useTranslations: () => (key: string, params?: Record<string, unknown>) =>
    key === 'failure.temporary'
      ? enMessages.chat.toolCall.search.failure.temporary
      : params
        ? `${key}(${Object.values(params).join('/')})`
        : key,
}))

const DONE = { type: 'complete' } as const

describe('SearchRender', () => {
  it('Tavily answer를 요약 박스로 렌더한다', () => {
    render(
      <SearchRender
        args={{ query: '에이전트 실행 환경' }}
        result={{
          answer: '에이전트 실행 환경는 이런 것이다.',
          results: [{ title: '문서', url: 'https://docs.example' }],
        }}
        status={DONE}
      />,
    )
    const box = document.querySelector('[data-moldy-search-answer]')
    expect(box).not.toBeNull()
    expect(screen.getByText('에이전트 실행 환경는 이런 것이다.')).toBeInTheDocument()
    expect(screen.getByText('문서')).toBeInTheDocument()
  })

  it('Naver items shape를 카드로 렌더한다 (description → 스니펫)', () => {
    render(
      <SearchRender
        args={{ query: '맛집' }}
        result={JSON.stringify({
          http_status: 200,
          total: 2,
          items: [
            { title: '블로그 A', link: 'https://a.example', description: '요약 A' },
            { title: '블로그 B', link: 'https://b.example', description: '요약 B' },
          ],
        })}
        status={DONE}
      />,
    )
    expect(screen.getByText('블로그 A')).toBeInTheDocument()
    expect(screen.getByText('요약 A')).toBeInTheDocument()
    expect(screen.getByText('count(2)')).toBeInTheDocument()
  })

  it('쇼핑 결과는 썸네일과 가격을 렌더한다', () => {
    render(
      <SearchRender
        args={{ query: '키보드' }}
        result={{
          items: [
            {
              title: '기계식 키보드',
              link: 'https://shop.example/1',
              image: 'https://img.example/kb.jpg',
              lprice: '12900',
              mallName: '몰',
            },
          ],
        }}
        status={DONE}
      />,
    )
    const thumbnail = document.querySelector('[data-moldy-search-thumbnail]')
    expect(thumbnail).not.toBeNull()
    expect(thumbnail).toHaveAttribute('src', 'https://img.example/kb.jpg')
    expect(document.querySelector('[data-moldy-search-price]')).not.toBeNull()
    expect(screen.getByText('price(12,900)')).toBeInTheDocument()
    expect(screen.getByText('몰')).toBeInTheDocument()
  })

  it('shows the search failure without counting it as a result', () => {
    const error = 'Research search is temporarily unavailable. Retry later.'
    render(
      <SearchRender
        toolName="research_search"
        args={{ query: 'query' }}
        result={error}
        isError
        status={DONE}
      />,
    )
    expect(screen.getByText(error)).toBeInTheDocument()
    expect(screen.queryByText('count(1)')).not.toBeInTheDocument()
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })

  it('running 상태에서는 결과/answer를 렌더하지 않는다', () => {
    render(
      <SearchRender
        args={{ query: 'q' }}
        result={{ answer: '미리 온 answer', results: [] }}
        status={{ type: 'running' }}
      />,
    )
    expect(screen.queryByText('미리 온 answer')).not.toBeInTheDocument()
    expect(screen.getByText('running')).toBeInTheDocument()
  })
})

it('distinguishes direct provider excerpts from a fetched document', () => {
  render(
    <SearchRender
      toolName="tavily_search"
      args={{ query: 'q' }}
      result={JSON.stringify({ results: [{ title: 'Source', url: 'https://example.org' }] })}
      status={DONE}
    />,
  )
  expect(screen.getByText('countByProvider(Tavily/1)')).toBeInTheDocument()
  expect(screen.getByText('excerpts')).toBeInTheDocument()
})

it.each([
  ['search_connection_changed', 'failure.changed'],
  ['price_required', 'failure.company'],
  ['provider_disabled', 'failure.policy'],
  ['Use the approved organization search connection.', 'failure.connection'],
  ['search_access_revoked', 'failure.policy'],
  ['capability_unsupported', 'failure.period'],
  ['execution_path_unsupported', 'failure.unsupported'],
  ['search_already_dispatched', 'failure.unconfirmed'],
  ['search_outcome_unknown', 'failure.unconfirmed'],
  ['Error: https://example.org/private', 'failure.unknown'],
])('shows a safe action when search stops (%s)', (message, key) => {
  render(
    <SearchRender toolName="tavily_search" args={{ query: 'q' }} result={message} status={DONE} />,
  )
  expect(screen.getByText(key)).toBeInTheDocument()
  expect(screen.queryByText(message)).not.toBeInTheDocument()
  expect(screen.queryByText('excerpts')).not.toBeInTheDocument()
})

it.each([
  ['research_search', 'Research search could not be completed. Retry later.'],
  ['tavily_search', 'Research search could not be completed. Retry later.'],
  ['research_search', 'Search provider refused the request (HTTP 400).'],
])(
  'uses the run outcome instead of suggesting another %s request when delivery is uncertain',
  (toolName, error) => {
    render(
      <UnconfirmedEffectContext.Provider value={true}>
        <SearchRender toolName={toolName} args={{ query: 'q' }} result={error} status={DONE} />
      </UnconfirmedEffectContext.Provider>,
    )
    expect(screen.getByText('failure.unconfirmed')).toBeVisible()
    expect(screen.queryByText(/retry later/i)).toBeNull()
  },
)

it.each([
  ['research_search', true],
  ['tavily_search', true],
  ['research_search', false],
])(
  'warns about a second charge for %s only when its run could not confirm it (%s)',
  (toolName, unconfirmed) => {
    render(
      <UnconfirmedEffectContext.Provider value={unconfirmed}>
        <SearchRender toolName={toolName} args={{ query: 'q' }} status={DONE} />
      </UnconfirmedEffectContext.Provider>,
    )
    expect(screen.getByText('unconfirmed')).toBeVisible()
    expect(screen.queryAllByText('failure.unconfirmed')).toHaveLength(unconfirmed ? 1 : 0)
  },
)
