import { NextIntlClientProvider } from 'next-intl'
import { toast } from 'sonner'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { McpProbeRequest } from '@/lib/types/mcp'

import enMessages from '../../../../../messages/en.json'
import { render, screen, waitFor } from '../../../../../tests/test-utils'
import { useMcpWizardProbeController } from '../mcp-wizard-probe-controller'
import { McpWizardProbeSection } from '../mcp-wizard-probe-section'

const mcp = vi.hoisted(() => ({ probe: vi.fn() }))
vi.mock('@/lib/api/mcp', () => ({ mcpApi: mcp }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const payload: McpProbeRequest = {
  transport: 'streamable_http',
  url: 'https://mcp.example.com/mcp',
  credential_id: 'cred-1',
}
const STORED_TRANSIENT = '일시적으로 연결할 수 없음'
const transient = {
  success: false,
  server_info: {},
  tools: [],
  error: STORED_TRANSIENT,
  status: 'transient',
}

function ToolsTab() {
  const probe = useMcpWizardProbeController({
    tab: 'tools',
    basicsValid: true,
    probePayload: payload,
  })
  return (
    <McpWizardProbeSection
      probeState={probe.probeState}
      tools={probe.discoveredTools}
      onRetry={() => void probe.runProbe()}
    />
  )
}

describe('MCP wizard connection test when the server is only briefly unreachable', () => {
  beforeEach(() => {
    mcp.probe.mockReset()
    vi.mocked(toast.error).mockReset()
  })

  it('says to try again in a moment instead of showing the stored fragment', async () => {
    mcp.probe.mockResolvedValue(transient)
    render(<ToolsTab />)

    const sentence = '잠시 연결할 수 없어요. 잠시 뒤에 다시 시도해 주세요.'
    expect(await screen.findByText(sentence)).toBeInTheDocument()
    expect(screen.queryByText(STORED_TRANSIENT)).not.toBeInTheDocument()
    expect(toast.error).toHaveBeenCalledWith(sentence)
    expect(screen.getByRole('button', { name: '다시 시도' })).toBeInTheDocument()
  })

  it('shows no Korean in the English wizard', async () => {
    mcp.probe.mockResolvedValue(transient)
    render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <ToolsTab />
      </NextIntlClientProvider>,
    )

    const sentence = 'Couldn’t connect right now. Try again in a moment.'
    expect(await screen.findByText(sentence)).toBeInTheDocument()
    expect(screen.queryByText(STORED_TRANSIENT)).not.toBeInTheDocument()
    expect(toast.error).toHaveBeenCalledWith(sentence)
  })

  it('keeps the server’s message for other failures', async () => {
    mcp.probe.mockResolvedValue({
      ...transient,
      error: 'token refresh was refused',
      status: 'auth_needed',
    })
    render(<ToolsTab />)

    expect(await screen.findByText('token refresh was refused')).toBeInTheDocument()
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('token refresh was refused'))
  })
})
