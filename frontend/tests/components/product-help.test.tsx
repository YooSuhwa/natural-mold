import { ProductHelp } from '@/components/shared/product-help'
import { render, screen, userEvent } from '../test-utils'

const canCreate = vi.hoisted(() => vi.fn())
vi.mock('@/lib/hooks/use-resource-permissions', () => ({ useCapability: canCreate }))

it.each([true, false])('shows the agent creation guide only when allowed (%s)', async (allowed) => {
  canCreate.mockReturnValue(allowed)
  render(<ProductHelp icon />)
  await userEvent.click(screen.getByRole('button', { name: '몰디 도움말' }))
  await screen.findByRole('link', { name: '스킬 찾아보기' })
  expect(Boolean(screen.queryByRole('link', { name: '에이전트 만들기' }))).toBe(allowed)
  expect(Boolean(screen.queryByText(/맡길 일을 설명하거나/))).toBe(allowed)
})
