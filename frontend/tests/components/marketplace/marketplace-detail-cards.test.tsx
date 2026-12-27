import { MarketplaceDetailCards } from '@/app/marketplace/[item-id]/_components/marketplace-detail-cards'
import type { ExecutionProfile, MarketplaceItem } from '@/lib/types/marketplace'
import { render, screen, within } from '../../test-utils'

function show(tool_dependencies: ExecutionProfile['tool_dependencies']) {
  const item = { resource_type: 'skill', execution_profile: { tool_dependencies } }
  render(<MarketplaceDetailCards item={item as MarketplaceItem} versions={[]} />)
}

describe('마켓플레이스 상세의 실행 프로필', () => {
  it('선언한 도구를 이름과 이유로 보여 준다', () => {
    show([
      'research_search',
      { key: 'inventory', definition_key: 'http_request', reason: '재고를 조회해요' },
    ])
    const tools = screen.getByRole('list', { name: '사용하는 도구' })
    expect(
      within(tools)
        .getAllByRole('listitem')
        .map((row) => row.textContent),
    ).toEqual([
      '자료 검색조사에 필요한 웹 자료를 찾아요.',
      'inventory (HTTP 요청 보내기)재고를 조회해요',
    ])
  })

  it('에이전트가 같은 종류의 도구를 여럿 써도 한 번만 보여 준다', () => {
    show(['http_request', 'http_request'])
    expect(screen.getAllByText('HTTP 요청 보내기')).toHaveLength(1)
  })

  it('선언한 도구가 없으면 없다고 알린다', () => {
    show([])
    expect(screen.getByText('없음')).toBeInTheDocument()
  })
})
