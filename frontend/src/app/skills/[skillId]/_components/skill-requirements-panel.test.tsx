import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SkillDeclaredTool, SkillRequirement, SkillRequirements } from '@/lib/types/skill'
import { render, screen, userEvent } from '../../../../../tests/test-utils'
import { SkillRequirementsPanel } from './skill-requirements-panel'

const { mutate, state } = vi.hoisted(() => ({
  mutate: vi.fn(),
  state: { view: undefined as SkillRequirements | undefined },
}))
vi.mock('@/lib/hooks/use-attachable-tools', () => ({
  useAttachableTools: () => ({
    data: [
      { id: 'stock', name: '재고 조회' },
      { id: 'weather', name: '오늘 날씨' },
    ],
  }),
}))
vi.mock('@/lib/hooks/use-mcp-servers', () => ({
  useAllMcpTools: () => ({
    data: [{ id: 'calendar', name: 'calendar-tool', server_name: '일정', enabled: true }],
  }),
}))
vi.mock('@/lib/hooks/use-skills', () => ({
  useSkillRequirements: () => ({
    query: { data: state.view, isLoading: false },
    save: { mutate, isPending: false },
  }),
}))

function row(logical_key: string, target_id: string): SkillRequirement {
  return {
    logical_key,
    kind: 'tool',
    target_id,
    required: true,
    exposure: 'skill',
    operations: ['read', 'write', 'send', 'delete'],
  }
}

const inventory: SkillDeclaredTool = {
  key: 'inventory',
  definition_key: 'http_request',
  mcp: null,
  required: true,
  reason: '재고를 확인합니다',
  candidates: [row('inventory', 'stock')],
}
const search: SkillDeclaredTool = {
  key: 'research_search',
  definition_key: 'research_search',
  mcp: null,
  required: true,
  reason: null,
  candidates: [],
}
const connect = 'inventory (HTTP 요청 보내기): 연결할 도구 선택'

function open(view: Partial<SkillRequirements>) {
  state.view = {
    revision_id: 'revision',
    etag: '"revision"',
    affected_links: 1,
    requirements: [],
    unresolved: {},
    declared: [inventory],
    ...view,
  }
  render(<SkillRequirementsPanel id="skill" />)
}

async function choose(trigger: string, option: string) {
  await userEvent.click(screen.getByRole('combobox', { name: trigger }))
  await userEvent.click(await screen.findByRole('option', { name: option }))
}

async function saved() {
  await userEvent.click(screen.getByRole('button', { name: '요구사항 저장' }))
  return mutate.mock.calls[0][0].rows
}

describe('스킬이 선언한 도구', () => {
  beforeEach(() => mutate.mockClear())

  it('아직 연결하지 않은 도구를 이름과 이유로 보여 주고 선언한 이름으로 저장한다', async () => {
    open({})
    expect(screen.getByText('inventory (HTTP 요청 보내기)')).toBeInTheDocument()
    expect(screen.getByText('재고를 확인합니다 · 필수')).toBeInTheDocument()
    await choose(connect, '재고 조회')
    expect(screen.queryByText('연결 필요')).not.toBeInTheDocument()
    expect(await saved()).toEqual([row('inventory', 'stock')])
  })

  it('임의 이름으로 저장했던 연결을 선언한 이름으로 바꾼다', async () => {
    const stray = row('tool.7001bb8000000000000000000000abcd', 'stock')
    open({ requirements: [stray], unresolved: { [stray.logical_key]: 'inspection_required' } })
    await choose(connect, '재고 조회')
    expect(await saved()).toEqual([row('inventory', 'stock')])
  })

  it('연결을 제외하면 그 선언을 다시 연결할 수 있다', async () => {
    open({ requirements: [row('inventory', 'stock')] })
    expect(screen.queryByText('연결 필요')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '제외' }))
    await choose(connect, '재고 조회')
    expect(screen.getByText('재고 조회')).toBeInTheDocument()
  })

  it('선언에 맞는 도구는 이름 없는 추가 목록에 나오지 않는다', async () => {
    open({})
    await userEvent.click(screen.getByRole('combobox', { name: '도구 추가' }))
    expect(await screen.findByRole('option', { name: '오늘 날씨' })).toBeInTheDocument()
    expect(screen.getByRole('option', { name: '일정 · calendar-tool' })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: '재고 조회' })).not.toBeInTheDocument()
  })

  it('접근할 수 없게 된 도구를 새 도구로 바꾸면 바로 저장할 수 있다', async () => {
    open({ unresolved: { inventory: 'unavailable' } })
    expect(screen.getByRole('alert')).toBeInTheDocument()
    await choose(connect, '재고 조회')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(await saved()).toEqual([row('inventory', 'stock')])
  })

  it('맞는 도구가 없으면 도구를 추가할 곳으로 안내한다', () => {
    open({ declared: [search] })
    expect(screen.getByText('자료 검색')).toBeInTheDocument()
    expect(screen.getByText(/맞는 도구가 없어요/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '도구 추가하기' })).toHaveAttribute('href', '/tools')
  })
})
