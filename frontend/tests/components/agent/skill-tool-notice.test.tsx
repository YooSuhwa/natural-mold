import { useState } from 'react'

import { SkillToolNotice } from '@/components/agent/skill-tool-notice'
import type { ReadinessItem } from '@/lib/types/readiness'
import { render, screen, userEvent } from '../../test-utils'

const readiness = vi.hoisted(() => ({ get: vi.fn(), notifyOwner: vi.fn(), summary: vi.fn() }))
vi.mock('@/lib/api/readiness', () => ({ readinessApi: readiness }))

const gap: ReadinessItem = {
  kind: 'skill_tool',
  agent_id: 'agent-1',
  id: 'skill-1',
  name: 'Deep Research',
  required: false,
  result: 'unavailable',
  missing_tools: ['research_search'],
  action: { type: 'link_tool' },
  candidates: [{ kind: 'tool', id: 'search', name: '회사 검색' }],
}

function toggled(ids: ReadonlySet<string>, id: string) {
  const next = new Set(ids)
  if (!next.delete(id)) next.add(id)
  return next
}

function Settings() {
  const [tools, setTools] = useState<ReadonlySet<string>>(new Set(['web']))
  const [mcp, setMcp] = useState<ReadonlySet<string>>(new Set())
  return (
    <>
      <SkillToolNotice
        agentId="agent-1"
        selectedSkillIds={new Set(['skill-1'])}
        selectedToolIds={tools}
        onToggleTool={(id) => setTools((ids) => toggled(ids, id))}
        selectedMcpToolIds={mcp}
        onToggleMcpTool={(id) => setMcp((ids) => toggled(ids, id))}
      />
      <output>{[...tools, ...mcp].join(',')}</output>
    </>
  )
}

describe('에이전트 설정의 스킬 도구 안내', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    readiness.get.mockResolvedValue({ overall: 'limited', items: [gap] })
  })

  it('빠진 도구를 알리고 누르면 저장 전 설정에 더한다', async () => {
    render(<Settings />)
    expect(
      await screen.findByText('이 스킬에 필요한 도구가 연결되지 않았어요: 자료 검색'),
    ).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '회사 검색 연결' }))
    expect(screen.getByRole('status')).toHaveTextContent('web,search')
    expect(
      screen.getByText('회사 검색 연결을 추가했어요. 저장하면 이 스킬이 쓸 수 있어요'),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '회사 검색 연결' })).not.toBeInTheDocument()
  })

  it('설정에서 뺀 스킬이나 하위 에이전트의 스킬은 알리지 않는다', async () => {
    readiness.get.mockResolvedValue({
      overall: 'limited',
      items: [
        { ...gap, id: 'removed', name: '뺀 스킬' },
        { ...gap, agent_id: 'helper', name: '하위 에이전트의 스킬' },
        gap,
      ],
    })
    render(<Settings />)
    expect(await screen.findByText('Deep Research')).toBeInTheDocument()
    expect(screen.queryByText('뺀 스킬')).not.toBeInTheDocument()
    expect(screen.queryByText('하위 에이전트의 스킬')).not.toBeInTheDocument()
  })
})
