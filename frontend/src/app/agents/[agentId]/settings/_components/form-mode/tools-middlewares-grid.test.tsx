import { NextIntlClientProvider } from 'next-intl'
import { expect, it, vi } from 'vitest'
import { agentAccessOf, AgentAccessProvider } from '@/components/agent/agent-access-context'
import en from '../../../../../../../messages/en.json'
import ko from '../../../../../../../messages/ko.json'
import { render, screen, userEvent } from '../../../../../../../tests/test-utils'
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

it('이름과 같은 호출 이름은 같은 이름의 도구가 또 있을 때만 보여 준다', () => {
  const access = agentAccessOf({
    tools: [{ id: 'weather', name: '오늘 날씨', call_name: 'http_1a2b3c4d' }],
    mcp_tools: [
      { id: 'city', name: 'lookup', server_id: 'a', call_name: 'lookup' },
      { id: 'area', name: 'lookup', server_id: 'b', call_name: 'lookup_area' },
      { id: 'stock', name: 'stock', server_id: 'b', call_name: 'stock' },
    ],
  })
  render(
    <AgentAccessProvider access={access}>
      <ToolsMiddlewaresGrid
        selectedToolIds={new Set(['weather'])}
        onToggleTool={vi.fn()}
        selectedMcpToolIds={new Set(['city', 'area', 'stock'])}
        onToggleMcpTool={vi.fn()}
        selectedSkillIds={new Set()}
        onToggleSkill={vi.fn()}
        selectedMiddlewareTypes={new Set()}
        onToggleMiddleware={vi.fn()}
      />
    </AgentAccessProvider>,
  )
  expect(screen.getByText('stock')).toBeInTheDocument()
  expect(screen.getAllByText(/^호출 이름 /).map((line) => line.textContent)).toEqual([
    '호출 이름 http_1a2b3c4d',
    '호출 이름 lookup',
    '호출 이름 lookup_area',
  ])
})

it('일반 도구와 MCP 도구를 독립적으로 고정하고 편집할 수 없으면 고정 버튼을 숨긴다', async () => {
  const user = userEvent.setup()
  const toggle = vi.fn()
  const grid = (canEdit: boolean) => (
    <AgentAccessProvider access={{ ...agentAccessOf({}), canEdit }}>
      <ToolsMiddlewaresGrid
        pins={{ tool: new Set(['weather']), mcp: new Set(), toggle }}
        selectedToolIds={new Set(['weather'])}
        onToggleTool={vi.fn()}
        selectedMcpToolIds={new Set(['city'])}
        onToggleMcpTool={vi.fn()}
        selectedSkillIds={new Set()}
        onToggleSkill={vi.fn()}
        selectedMiddlewareTypes={new Set()}
        onToggleMiddleware={vi.fn()}
      />
    </AgentAccessProvider>
  )
  const { rerender } = render(grid(true))
  const weather = screen.getByRole('button', { name: '오늘 날씨 도구를 에이전트에 항상 표시' })
  const lookup = screen.getByRole('button', { name: 'lookup 도구를 에이전트에 항상 표시' })
  expect(weather).toHaveAttribute('aria-pressed', 'true')
  expect(lookup).toHaveAttribute('aria-pressed', 'false')
  await user.click(weather)
  expect(toggle).toHaveBeenCalledWith('tool', 'weather')
  await user.click(lookup)
  expect(toggle).toHaveBeenCalledWith('mcp', 'city')
  rerender(grid(false))
  expect(screen.queryByRole('button', { name: /항상 표시/ })).not.toBeInTheDocument()
})

it.each([
  { locale: 'ko', messages: ko, label: (name: string) => `${name} 도구를 에이전트에 항상 표시` },
  { locale: 'en', messages: en, label: (name: string) => `Always show ${name} to the agent` },
])(
  '같은 이름의 MCP 도구를 호출 이름으로 구별해 고정한다 ($locale)',
  async ({ locale, messages, label }) => {
    const toggle = vi.fn()
    const access = agentAccessOf({
      mcp_tools: [
        { id: 'city', name: 'lookup', server_id: 'a', call_name: 'lookup_city' },
        { id: 'area', name: 'lookup', server_id: 'b', call_name: 'lookup_area' },
      ],
    })
    render(
      <NextIntlClientProvider locale={locale} messages={messages}>
        <AgentAccessProvider access={{ ...access, canEdit: true }}>
          <ToolsMiddlewaresGrid
            pins={{ tool: new Set(), mcp: new Set(['city']), toggle }}
            selectedToolIds={new Set()}
            onToggleTool={vi.fn()}
            selectedMcpToolIds={new Set(['city', 'area'])}
            onToggleMcpTool={vi.fn()}
            selectedSkillIds={new Set()}
            onToggleSkill={vi.fn()}
            selectedMiddlewareTypes={new Set()}
            onToggleMiddleware={vi.fn()}
          />
        </AgentAccessProvider>
      </NextIntlClientProvider>,
    )

    const city = screen.getByRole('button', { name: label('lookup_city') })
    const area = screen.getByRole('button', { name: label('lookup_area') })
    expect(city).toHaveAttribute('aria-pressed', 'true')
    expect(area).toHaveAttribute('aria-pressed', 'false')
    await userEvent.setup().click(area)
    expect(toggle).toHaveBeenCalledWith('mcp', 'area')
  },
)

it('기존 stdio 연결은 실행할 수 없다고 표시하고 제거만 허용한다', async () => {
  const remove = vi.fn()
  const access = agentAccessOf({
    mcp_tools: [{ id: 'legacy', name: 'old_tool', server_id: 'local', unsupported_stdio: true }],
  })
  render(
    <AgentAccessProvider access={{ ...access, canEdit: true }}>
      <ToolsMiddlewaresGrid
        pins={{ tool: new Set(), mcp: new Set(), toggle: vi.fn() }}
        selectedToolIds={new Set()}
        onToggleTool={vi.fn()}
        selectedMcpToolIds={new Set(['legacy'])}
        onToggleMcpTool={remove}
        selectedSkillIds={new Set()}
        onToggleSkill={vi.fn()}
        selectedMiddlewareTypes={new Set()}
        onToggleMiddleware={vi.fn()}
      />
    </AgentAccessProvider>,
  )
  expect(screen.getByText(/stdio 서버는 지원하지 않습니다/)).toBeVisible()
  expect(screen.queryByRole('button', { name: /항상 표시/ })).not.toBeInTheDocument()
  await userEvent.setup().click(screen.getByRole('button', { name: /old_tool/ }))
  expect(remove).toHaveBeenCalledWith('legacy')
})
