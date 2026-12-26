import { expect, it, vi } from 'vitest'
import { agentAccessOf, AgentAccessProvider } from '@/components/agent/agent-access-context'
import { render, screen } from '../../../../../../../tests/test-utils'
import { ToolsMiddlewaresGrid } from './tools-middlewares-grid'

vi.mock('@/lib/hooks/use-attachable-tools', () => ({
  useAttachableTools: () => ({ data: [{ id: 'weather', name: '오늘 날씨' }] }),
}))
vi.mock('@/lib/hooks/use-mcp-servers', () => ({
  useAllMcpTools: () => ({ data: [{ id: 'city', name: 'lookup' }] }),
}))
vi.mock('@/lib/hooks/use-skills', () => ({ useSkills: () => ({ data: [] }) }))
vi.mock('@/lib/hooks/use-middlewares', () => ({ useMiddlewares: () => ({ data: [] }) }))
vi.mock('../dialogs/tools-skills-dialog', () => ({ ToolsSkillsDialog: () => null }))
vi.mock('../dialogs/add-middleware-modal', () => ({ MiddlewaresDialog: () => null }))

it('목록에서 표시 이름이 바뀌어도 에이전트에 저장한 호출 이름을 보여 준다', () => {
  const access = agentAccessOf({
    tools: [{ id: 'weather', name: '날씨', call_name: 'forecast' }],
    mcp_tools: [
      { id: 'city', name: 'lookup', server_id: 'a', call_name: 'lookup_city' },
      { id: 'area', name: 'lookup', server_id: 'b', call_name: 'lookup_area' },
    ],
    shared_link_ids: ['area'],
  })
  render(
    <AgentAccessProvider access={access}>
      <ToolsMiddlewaresGrid
        selectedToolIds={new Set(['weather'])}
        onToggleTool={vi.fn()}
        selectedMcpToolIds={new Set(['city', 'area'])}
        onToggleMcpTool={vi.fn()}
        selectedSkillIds={new Set()}
        onToggleSkill={vi.fn()}
        selectedMiddlewareTypes={new Set()}
        onToggleMiddleware={vi.fn()}
      />
    </AgentAccessProvider>,
  )
  expect(screen.getByText('오늘 날씨')).toBeInTheDocument()
  for (const name of ['forecast', 'lookup_city', 'lookup_area']) {
    expect(screen.getByText(`호출 이름 ${name}`)).toBeInTheDocument()
  }
})
