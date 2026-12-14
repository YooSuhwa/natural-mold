import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/lib/api/errors'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'

import { render, screen, userEvent } from '../../../../../tests/test-utils'
import { ToolRunPanel } from '../tool-run-panel'

const tools = vi.hoisted(() => ({ run: vi.fn() }))
vi.mock('@/lib/api/tools', () => ({ toolsApi: tools }))
vi.mock('@/lib/api/readiness', () => ({
  readinessApi: { get: vi.fn(), notifyOwner: vi.fn(), summary: vi.fn() },
}))
vi.mock('@/lib/api/credentials', () => ({
  credentialsApi: { list: vi.fn(), listTypes: vi.fn(), create: vi.fn(), startOAuth2: vi.fn() },
  systemCredentialsApi: {},
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const refused = {
  success: false,
  error: 'credential_binding_required: 이 도구에 내 계정을 먼저 연결해 주세요',
  duration_ms: 0,
}

describe('direct tool test without the caller’s connection (stage 5)', () => {
  beforeEach(() => {
    tools.run.mockReset()
  })

  it('shows the noContinue connection card and never runs the tool again', async () => {
    tools.run.mockResolvedValue({
      ...refused,
      connection: {
        requirements: [
          wireRequirement({ phase: 'in_run' }, {}, { type: 'tool', id: 'tool-1', name: 'Search' }),
        ],
      },
    })
    render(<ToolRunPanel toolId="tool-1" />)
    await userEvent.click(screen.getByRole('button', { name: '실행' }))

    const card = await screen.findByRole('region', { name: 'Search 연결이 필요해요' })
    expect(card).toHaveTextContent('Search 계정을 연결한 뒤 다시 요청해 주세요.')
    expect(card).not.toHaveTextContent('이어서 진행할게요')
    expect(screen.queryByRole('button', { name: '다시 시도' })).not.toBeInTheDocument()
    expect(tools.run).toHaveBeenCalledTimes(1)
  })

  it('shows the noContinue card when the run is refused before it starts', async () => {
    tools.run.mockRejectedValue(
      new ApiError(503, 'CREDENTIAL_TEMPORARILY_UNAVAILABLE', 'try again later', {
        code: 'CREDENTIAL_TEMPORARILY_UNAVAILABLE',
        message: 'try again later',
        connection: {
          requirements: [
            wireRequirement(
              { phase: 'admission', reason: 'transient' },
              { kind: 'none', definition_key: null },
              { type: 'tool', id: 'tool-1', name: 'Search' },
            ),
          ],
        },
      }),
    )
    render(<ToolRunPanel toolId="tool-1" />)
    await userEvent.click(screen.getByRole('button', { name: '실행' }))

    const card = await screen.findByRole('region', { name: 'Search에 잠시 연결할 수 없어요' })
    expect(card).toHaveTextContent('잠시 뒤에 다시 요청해 주세요.')
    expect(screen.queryByRole('button', { name: '다시 시도' })).not.toBeInTheDocument()
    expect(tools.run).toHaveBeenCalledTimes(1)
  })

  it('keeps today’s result without a connection field', async () => {
    tools.run.mockResolvedValue(refused)
    render(<ToolRunPanel toolId="tool-1" />)
    await userEvent.click(screen.getByRole('button', { name: '실행' }))

    expect(await screen.findByText(/credential_binding_required/)).toBeInTheDocument()
    expect(screen.queryByRole('region')).not.toBeInTheDocument()
  })
})
