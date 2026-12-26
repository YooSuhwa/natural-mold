import { McpToolTable } from '@/app/mcp-servers/_components/mcp-tool-table'
import { ManagedToolTier } from '@/features/tool-approval/components/managed-tool-tier'
import { mcpApi } from '@/lib/api/mcp'
import { toolsApi } from '@/lib/api/tools'
import { render, screen, userEvent, waitFor, within } from '../../test-utils'

const target = {
  base_tier: 1,
  effective_tier: 2,
  tier_editable: true,
  tierVersion: '"v1"',
  tool_fingerprint: 'b'.repeat(64),
}

afterEach(() => vi.restoreAllMocks())

it('shows both tiers and allows a tool editor to raise the tier only', async () => {
  const save = vi.spyOn(toolsApi, 'setTier').mockResolvedValue({ effective_tier: 3 })
  const { rerender } = render(<ManagedToolTier target={target} toolId="one" canEdit={false} />)
  expect(screen.getByText('기본 1등급 · 적용 2등급')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '등급 올리기' })).toBeNull()
  rerender(<ManagedToolTier target={target} toolId="one" canEdit />)
  const field = screen.getByLabelText('위험 등급 지정')
  expect(within(field).queryByRole('option', { name: '1등급' })).toBeNull()
  await userEvent.selectOptions(field, '3')
  await userEvent.click(screen.getByRole('button', { name: '등급 올리기' }))
  await waitFor(() =>
    expect(save).toHaveBeenCalledWith(
      'one',
      {
        risk_tier: 3,
        tool_fingerprint: target.tool_fingerprint,
      },
      target.tierVersion,
    ),
  )
})

it('binds MCP tier changes to the chosen server and tool', async () => {
  const save = vi.spyOn(mcpApi, 'setToolTier').mockResolvedValue({ effective_tier: 3 })
  const tools = [{ ...target, name: 'sync', id: 'one', server_id: 'server', description: null }]
  render(<McpToolTable tools={tools} onApprovalDefault={vi.fn()} />)
  await userEvent.selectOptions(screen.getByLabelText('위험 등급 지정'), '3')
  await userEvent.click(screen.getByRole('button', { name: '등급 올리기' }))
  await waitFor(() =>
    expect(save).toHaveBeenCalledWith(
      'server',
      'one',
      {
        risk_tier: 3,
        tool_fingerprint: target.tool_fingerprint,
      },
      target.tierVersion,
    ),
  )
})

it('does not offer a shared tool or the highest tier for editing', () => {
  const { rerender } = render(
    <ManagedToolTier target={{ ...target, tier_editable: false }} toolId="one" canEdit />,
  )
  expect(screen.queryByLabelText('위험 등급 지정')).toBeNull()
  rerender(<ManagedToolTier target={{ ...target, effective_tier: 3 }} toolId="one" canEdit />)
  expect(screen.queryByLabelText('위험 등급 지정')).toBeNull()
})

it('blocks unversioned changes and drops a pending selection when the review changes', async () => {
  const { rerender } = render(
    <ManagedToolTier target={{ ...target, tierVersion: null }} toolId="one" canEdit />,
  )
  expect(screen.getByRole('alert')).toHaveTextContent('다시 불러온 뒤')
  expect(screen.queryByRole('button', { name: '등급 올리기' })).toBeNull()
  rerender(<ManagedToolTier target={target} toolId="one" canEdit />)
  await userEvent.selectOptions(screen.getByLabelText('위험 등급 지정'), '3')
  expect(screen.getByRole('button', { name: '등급 올리기' })).toBeEnabled()
  rerender(<ManagedToolTier target={{ ...target, tierVersion: '"v2"' }} toolId="one" canEdit />)
  expect(screen.getByLabelText('위험 등급 지정')).toHaveValue('2')
  expect(screen.getByRole('button', { name: '등급 올리기' })).toBeDisabled()
})
