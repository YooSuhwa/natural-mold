import { render, screen, userEvent, waitFor } from '../test-utils'
import { toast } from 'sonner'
import { AgentMemorySettingsSection } from '@/app/agents/[agentId]/settings/_components/right-panel/agent-memory-settings-section'
import { ApiError } from '@/lib/api/client'
import type { AgentMemorySettings } from '@/lib/types'

const memory = vi.hoisted(() => ({
  data: null as Partial<AgentMemorySettings> | null,
  mutateAsync: vi.fn(),
}))

vi.mock('@/lib/hooks/use-memory', () => ({
  useAgentMemorySettings: () => ({ data: memory.data, isLoading: false }),
  useUpdateAgentMemorySettings: () => ({ mutateAsync: memory.mutateAsync, isPending: false }),
}))

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const BASE: AgentMemorySettings = {
  memory_policy_override: 'inherit',
  memory_scopes_override: 'inherit',
  trigger_memory_policy_override: 'inherit',
  company_records_ceiling: 'auto',
}

const BLOCKED = '회사 기억 정책에서 허용하지 않는 항목은 고를 수 없습니다.'
const NOT_APPLIED = '회사 정책이 바뀌어 지금은 적용되지 않습니다. 허용된 항목으로 바꿔 주세요.'

async function openWritePolicy() {
  await userEvent.click(screen.getByTestId('agent-memory-write-policy-trigger'))
  await screen.findByTestId('agent-memory-write-policy-option-inherit')
}

/** The popup ignores pointers until it has finished opening. */
async function clickOption(testId: string) {
  const option = await screen.findByTestId(testId)
  await waitFor(() => expect(option.closest('[style*="pointer-events: none"]')).toBeNull())
  await userEvent.click(option)
}

function isDisabled(value: string): boolean {
  const option = screen.getByTestId(`agent-memory-write-policy-option-${value}`)
  return option.hasAttribute('data-disabled') || option.getAttribute('aria-disabled') === 'true'
}

describe('AgentMemorySettingsSection company ceiling', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    memory.data = { ...BASE }
    memory.mutateAsync.mockResolvedValue({})
  })

  it.each([
    ['auto', []],
    ['approve', ['auto']],
    ['off', ['ask', 'auto']],
  ] as const)('ceiling %s disables %j', async (ceiling, disabled) => {
    memory.data = { ...BASE, company_records_ceiling: ceiling }
    render(<AgentMemorySettingsSection agentId="agent-1" />)
    await openWritePolicy()
    for (const value of ['inherit', 'off', 'ask', 'auto']) {
      expect(isDisabled(value)).toBe((disabled as readonly string[]).includes(value))
    }
    const note = screen.queryByTestId('agent-memory-write-policy-ceiling-note')
    if (disabled.length === 0) {
      expect(note).not.toBeInTheDocument()
    } else {
      expect(note).toHaveTextContent(BLOCKED)
    }
  })

  it('treats a missing ceiling as auto', async () => {
    memory.data = {
      memory_policy_override: 'inherit',
      memory_scopes_override: 'inherit',
      trigger_memory_policy_override: 'inherit',
    }
    render(<AgentMemorySettingsSection agentId="agent-1" />)
    await openWritePolicy()
    expect(isDisabled('auto')).toBe(false)
    expect(isDisabled('ask')).toBe(false)
    expect(screen.queryByTestId('agent-memory-write-policy-ceiling-note')).not.toBeInTheDocument()
  })

  it('keeps a stored wider value selected and marks it', () => {
    memory.data = { ...BASE, memory_policy_override: 'auto', company_records_ceiling: 'approve' }
    render(<AgentMemorySettingsSection agentId="agent-1" />)
    const trigger = screen.getByTestId('agent-memory-write-policy-trigger')
    expect(trigger).toHaveTextContent('자동 저장')
    const note = screen.getByTestId('agent-memory-write-policy-ceiling-note')
    expect(note).toHaveTextContent(NOT_APPLIED)
    expect(trigger).toHaveAttribute('aria-describedby', note.id)
  })

  it('sends only changed fields so an untouched wider override is not resent', async () => {
    memory.data = { ...BASE, memory_policy_override: 'auto', company_records_ceiling: 'approve' }
    render(<AgentMemorySettingsSection agentId="agent-1" />)
    await userEvent.click(screen.getByTestId('agent-memory-scope-policy-trigger'))
    await clickOption('agent-memory-scope-policy-option-agent_only')
    await userEvent.click(screen.getByTestId('agent-memory-settings-save'))
    await waitFor(() =>
      expect(memory.mutateAsync).toHaveBeenCalledWith({ memory_scopes_override: 'agent_only' }),
    )
  })

  it('maps AGENT_MEMORY_OVERRIDE_EXCEEDS_COMPANY to the company policy message', async () => {
    memory.mutateAsync.mockRejectedValue(
      new ApiError(
        422,
        'AGENT_MEMORY_OVERRIDE_EXCEEDS_COMPANY',
        '회사 기억 정책보다 넓게 저장할 수 없습니다',
      ),
    )
    render(<AgentMemorySettingsSection agentId="agent-1" />)
    await openWritePolicy()
    await clickOption('agent-memory-write-policy-option-auto')
    await userEvent.click(screen.getByTestId('agent-memory-settings-save'))
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('회사 기억 정책에서 허용하지 않는 저장 방식입니다.'),
    )
    expect(memory.mutateAsync).toHaveBeenCalledWith({ memory_policy_override: 'auto' })
  })
})
