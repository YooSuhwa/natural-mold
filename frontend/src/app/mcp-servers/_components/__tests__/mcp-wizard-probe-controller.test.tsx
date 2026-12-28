import { NextIntlClientProvider } from 'next-intl'
import { toast } from 'sonner'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/lib/api/client'
import type { McpProbeRequest } from '@/lib/types/mcp'

import enMessages from '../../../../../messages/en.json'
import { render, screen, userEvent, waitFor } from '../../../../../tests/test-utils'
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

function ToolsTabFor({ probePayload }: { readonly probePayload: McpProbeRequest }) {
  const probe = useMcpWizardProbeController({ tab: 'tools', basicsValid: true, probePayload })
  return (
    <McpWizardProbeSection
      probeState={probe.probeState}
      tools={probe.discoveredTools}
      onRetry={() => void probe.runProbe()}
    />
  )
}

function answerAfter<T>(ms: number, value: T): Promise<T> {
  return new Promise((resolve) => setTimeout(() => resolve(value), ms))
}

const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))
const connected = {
  success: true,
  server_info: {},
  tools: [{ name: 'documents', description: 'Company documents', input_schema: {} }],
  error: null,
  status: 'connected',
}

describe('MCP wizard connection test stops after a failure until something changes (C20)', () => {
  const sentence = '잠시 연결할 수 없어요. 잠시 뒤에 다시 시도해 주세요.'

  beforeEach(() => {
    mcp.probe.mockReset()
    vi.mocked(toast.error).mockReset()
  })

  it('sends one request for one visit while the server stays unreachable', async () => {
    mcp.probe.mockImplementation(() => answerAfter(25, transient))
    render(<ToolsTabFor probePayload={payload} />)

    expect(await screen.findByText(sentence)).toBeInTheDocument()
    await pause(400)
    expect(mcp.probe).toHaveBeenCalledTimes(1)
    expect(toast.error).toHaveBeenCalledTimes(1)
  })

  it('tries again once per retry press and stops once the server answers', async () => {
    mcp.probe.mockImplementation(() => answerAfter(25, transient))
    const user = userEvent.setup()
    render(<ToolsTabFor probePayload={payload} />)
    expect(await screen.findByText(sentence)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '다시 시도' }))
    await waitFor(() => expect(mcp.probe).toHaveBeenCalledTimes(2))
    expect(await screen.findByRole('button', { name: '다시 시도' })).toBeEnabled()
    await pause(300)
    expect(mcp.probe).toHaveBeenCalledTimes(2)

    mcp.probe.mockImplementation(() => answerAfter(25, connected))
    await user.click(screen.getByRole('button', { name: '다시 시도' }))
    expect(await screen.findByText('documents')).toBeInTheDocument()
    await pause(300)
    expect(mcp.probe).toHaveBeenCalledTimes(3)
  })

  it('checks again once when the settings change', async () => {
    mcp.probe.mockImplementation(() => answerAfter(25, transient))
    const { rerender } = render(<ToolsTabFor probePayload={payload} />)
    expect(await screen.findByText(sentence)).toBeInTheDocument()

    const changed: McpProbeRequest = { ...payload, url: 'https://mcp.example.com/v2/mcp' }
    rerender(<ToolsTabFor probePayload={changed} />)
    await waitFor(() => expect(mcp.probe).toHaveBeenCalledTimes(2))
    expect(mcp.probe).toHaveBeenLastCalledWith(changed)
    await pause(300)
    expect(mcp.probe).toHaveBeenCalledTimes(2)
  })

  it('sends one request for a 503 from the server, then one more per retry press', async () => {
    const unavailable = new ApiError(503, 'unavailable', 'Service unavailable')
    mcp.probe.mockImplementation(
      () => new Promise((_, reject) => setTimeout(() => reject(unavailable), 25)),
    )
    const user = userEvent.setup()
    render(<ToolsTabFor probePayload={payload} />)

    expect(await screen.findByText('Service unavailable')).toBeInTheDocument()
    await pause(400)
    expect(mcp.probe).toHaveBeenCalledTimes(1)

    await user.click(screen.getByRole('button', { name: '다시 시도' }))
    await waitFor(() => expect(mcp.probe).toHaveBeenCalledTimes(2))
    expect(await screen.findByRole('button', { name: '다시 시도' })).toBeEnabled()
    await pause(300)
    expect(mcp.probe).toHaveBeenCalledTimes(2)
  })

  it('sends nothing more after the wizard closes', async () => {
    mcp.probe.mockImplementation(() => answerAfter(25, transient))
    const { unmount } = render(<ToolsTabFor probePayload={payload} />)
    await waitFor(() => expect(mcp.probe).toHaveBeenCalledTimes(1))

    unmount()
    await pause(300)
    expect(mcp.probe).toHaveBeenCalledTimes(1)
  })
})

describe('MCP wizard connection test with a credential the user turned off', () => {
  const STORED_UNUSABLE = '이 자격증명은 비활성 또는 만료 상태라 사용할 수 없어요.'
  const turnedOff = { ...transient, error: STORED_UNUSABLE, status: 'unusable' }

  beforeEach(() => {
    mcp.probe.mockReset()
    vi.mocked(toast.error).mockReset()
  })

  it('points to the Credentials page', async () => {
    mcp.probe.mockResolvedValue(turnedOff)
    render(<ToolsTab />)

    const sentence =
      '비활성 또는 만료 상태인 자격증명이에요. 자격증명 화면에서 상태를 확인해 주세요.'
    expect(await screen.findByText(sentence)).toBeInTheDocument()
    expect(screen.queryByText(STORED_UNUSABLE)).not.toBeInTheDocument()
    expect(toast.error).toHaveBeenCalledWith(sentence)
  })

  it('shows no Korean in the English wizard', async () => {
    mcp.probe.mockResolvedValue(turnedOff)
    render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <ToolsTab />
      </NextIntlClientProvider>,
    )

    const sentence =
      'This credential is inactive or expired. Check its status on the Credentials page.'
    expect(await screen.findByText(sentence)).toBeInTheDocument()
    expect(screen.queryByText(STORED_UNUSABLE)).not.toBeInTheDocument()
    expect(toast.error).toHaveBeenCalledWith(sentence)
  })
})

describe('MCP wizard connection test when the gateway did not connect to the server', () => {
  const SAID = 'the connection to the server failed because its address is on a private network'
  const refused = { ...transient, error: SAID, status: 'private_address' }

  beforeEach(() => {
    mcp.probe.mockReset()
    vi.mocked(toast.error).mockReset()
  })

  it('says that the address is private and whom to ask, once', async () => {
    mcp.probe.mockImplementation(() => answerAfter(25, refused))
    render(<ToolsTab />)

    const sentence =
      '내부망 주소를 쓰는 서버라 연결하지 않았어요. 사내 서버라면 운영자에게 이 서버의 호스트를 허용해 달라고 요청해 주세요.'
    expect(await screen.findByText(sentence)).toBeInTheDocument()
    expect(screen.queryByText(SAID)).not.toBeInTheDocument()
    await pause(300)
    expect(toast.error).toHaveBeenCalledTimes(1)
    expect(mcp.probe).toHaveBeenCalledTimes(1)
  })

  it('shows no Korean in the English wizard', async () => {
    mcp.probe.mockResolvedValue(refused)
    render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <ToolsTab />
      </NextIntlClientProvider>,
    )

    expect(
      await screen.findByText(
        'This server is at a private network address, so Moldy did not connect to it. If it is a company server, ask the operator to allow its host.',
      ),
    ).toBeInTheDocument()
  })
})
