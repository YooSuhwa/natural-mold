import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { NextIntlClientProvider } from 'next-intl'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { credentialsApi } from '@/lib/api/credentials'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { HiTLContext, type HiTLContextValue } from '@/lib/chat/hitl-context'
import messages from '../../../../../messages/ko.json'
import { AuthRequiredCard } from '../auth-required-card'

vi.mock('next/navigation', () => ({ useParams: () => ({}) }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/lib/api/credentials', () => ({
  credentialsApi: { startOAuth2: vi.fn(), list: vi.fn(), listTypes: vi.fn() },
  systemCredentialsApi: {},
}))
const readiness = vi.hoisted(() => ({ get: vi.fn(), notifyOwner: vi.fn(), summary: vi.fn() }))
vi.mock('@/lib/api/readiness', () => ({ readinessApi: readiness }))

type Render = (props: { args: Record<string, unknown>; status: { type: string } }) => ReactNode
const renderCard = AuthRequiredCard as unknown as Render

const legacySlack = {
  resource_name: 'Slack',
  tool_names: ['post_message'],
  credential_id: 'cred-1',
  fixable_by: 'me',
  connect: { kind: 'oauth' },
}

function withConnection(connection: Record<string, unknown>, extra: Record<string, unknown> = {}) {
  const resource = connection.resource as { name: string }
  return {
    resource_name: resource.name,
    fixable_by: connection.fixable_by,
    connection,
    ...extra,
  }
}

const expired = wireRequirement(
  { reason: 'expired', phase: 'in_run', tool_names: ['post_message'] },
  { kind: 'oauth', credential_id: 'cred-1' },
  { id: 'srv-slack', name: 'Slack' },
)

const args = {
  reason: 'expired',
  attempt: 2,
  items: [withConnection(expired, legacySlack)],
  hitl_action_index: 0,
  hitl_total_actions: 1,
  hitl_interrupt_id: 'int-1',
}

const scopeUpgrade = wireRequirement(
  { reason: 'scope_upgrade', phase: 'in_run' },
  { kind: 'oauth', credential_id: 'cred-1', scope: 'chat:write' },
  { id: 'srv-slack', name: 'Slack' },
)
const notion = wireRequirement(
  { phase: 'in_run' },
  { kind: 'binding' },
  { id: 'srv-notion', name: 'Notion' },
)

type Popup = { location: { href: string }; close: () => void; focus: () => void; closed: boolean }

function newPopup(): Popup {
  return { location: { href: 'about:blank' }, close: vi.fn(), focus: vi.fn(), closed: false }
}

function completeOAuth(credentialId: string) {
  act(() => {
    window.dispatchEvent(
      new MessageEvent('message', {
        data: { type: 'moldy.oauth.completed', credentialId },
        origin: window.location.origin,
      }),
    )
  })
}

function declineOAuth(credentialId: string) {
  act(() => {
    window.dispatchEvent(
      new MessageEvent('message', {
        data: { type: 'moldy.oauth.failed', credentialId, reason: 'access_denied' },
        origin: window.location.origin,
      }),
    )
  })
}

function renderWith(
  registerDecision: ReturnType<typeof vi.fn>,
  cardArgs: Record<string, unknown> = args,
  agentId: string | undefined = 'agent-1',
  permission: Partial<HiTLContextValue> = {},
) {
  const value: HiTLContextValue = {
    onResumeDecisions: vi.fn(),
    registerDecision: registerDecision as unknown as HiTLContextValue['registerDecision'],
    agentId,
  }
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const tree = (currentArgs: Record<string, unknown>, gate: Partial<HiTLContextValue>) => (
    <NextIntlClientProvider locale="ko" messages={messages}>
      <QueryClientProvider client={queryClient}>
        <HiTLContext.Provider value={{ ...value, ...gate }}>
          {renderCard({ args: currentArgs, status: { type: 'requires-action' } })}
        </HiTLContext.Provider>
      </QueryClientProvider>
    </NextIntlClientProvider>
  )
  const rendered = render(tree(cardArgs, permission))
  return {
    ...rendered,
    update: (nextArgs: Record<string, unknown>, gate: Partial<HiTLContextValue>) =>
      rendered.rerender(tree(nextArgs, gate)),
  }
}

const retryAnswer = (attempt: number) => [
  0,
  { type: 'respond', message: 'retry', attempt },
  '다시 확인',
  'int-1',
]

describe('AuthRequiredCard OAuth connect', () => {
  let open: ReturnType<typeof vi.spyOn>
  let popup: Popup

  beforeEach(() => {
    vi.clearAllMocks()
    popup = newPopup()
    open = vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window)
    vi.mocked(credentialsApi.startOAuth2).mockResolvedValue({
      authorization_url: 'https://auth.example/authorize',
      state: 's',
    })
    readiness.get.mockResolvedValue({ overall: 'ready', items: [] })
    return () => open.mockRestore()
  })

  it('offers the button again when the sign-in is cancelled', async () => {
    const registerDecision = vi.fn().mockResolvedValue(undefined)
    renderWith(registerDecision)
    fireEvent.click(screen.getByRole('button', { name: '다시 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')

    declineOAuth('cred-1')

    expect(await screen.findByRole('button', { name: '다시 연결하기' })).toBeEnabled()
    expect(screen.queryByText('열린 창에서 연결을 마쳐 주세요.')).not.toBeInTheDocument()
    expect(registerDecision).not.toHaveBeenCalled()
  })

  it('opens the login window, then retries with the attempt once it completes', async () => {
    const registerDecision = vi.fn().mockResolvedValue(undefined)
    readiness.get.mockResolvedValue({
      overall: 'ready',
      items: [
        { kind: 'mcp_server', id: 'srv-slack', name: 'Slack', required: true, result: 'ready' },
      ],
    })
    renderWith(registerDecision)
    expect(screen.getByRole('heading', { name: 'Slack에 다시 연결해 주세요' })).toBeVisible()

    fireEvent.click(screen.getByRole('button', { name: '다시 연결하기' }))
    expect(await screen.findByText('열린 창에서 연결을 마쳐 주세요.')).toBeInTheDocument()
    expect(credentialsApi.startOAuth2).toHaveBeenCalledWith('cred-1')
    expect(registerDecision).not.toHaveBeenCalled()

    completeOAuth('cred-1')
    await waitFor(() => expect(registerDecision).toHaveBeenCalledWith(...retryAnswer(2)))
    expect(registerDecision).toHaveBeenCalledTimes(1)
  })

  it('sends the widened scope to the OAuth start and retries once consent completes (1-A12)', async () => {
    const registerDecision = vi.fn().mockResolvedValue(undefined)
    renderWith(registerDecision, {
      ...args,
      reason: 'scope_upgrade',
      attempt: 1,
      items: [withConnection(scopeUpgrade, { connect: { kind: 'oauth', scope: 'chat:write' } })],
    })
    expect(screen.getByRole('heading', { name: 'Slack 권한을 더 허용해 주세요' })).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '권한 허용하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    expect(credentialsApi.startOAuth2).toHaveBeenCalledWith('cred-1', { scope: 'chat:write' })

    completeOAuth('cred-1')
    await waitFor(() => expect(registerDecision).toHaveBeenCalledWith(...retryAnswer(1)))
  })

  it('does not retry a scope upgrade whose window closed without consent (inrun-recheck-unverified-retry)', async () => {
    const registerDecision = vi.fn().mockResolvedValue(undefined)
    renderWith(registerDecision, {
      ...args,
      reason: 'scope_upgrade',
      attempt: 1,
      items: [withConnection(scopeUpgrade, { connect: { kind: 'oauth', scope: 'chat:write' } })],
    })
    readiness.get.mockResolvedValue({
      overall: 'ready',
      items: [
        { kind: 'mcp_server', id: 'srv-slack', name: 'Slack', required: true, result: 'ready' },
      ],
    })
    fireEvent.click(screen.getByRole('button', { name: '권한 허용하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    popup.closed = true
    await screen.findByText(
      '로그인 창이 닫혔어요. 다시 연결하거나 작업을 취소할 수 있어요.',
      undefined,
      { timeout: 3000 },
    )
    fireEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    expect(
      await screen.findByText(
        '아직 연결되지 않았어요. 연결 창에서 마지막 단계까지 마쳤는지 확인해 주세요.',
      ),
    ).toBeInTheDocument()
    expect(registerDecision).not.toHaveBeenCalled()
  })

  it('keeps the previous card for an item without the requirement, which starts the login as before', async () => {
    renderWith(vi.fn().mockResolvedValue(undefined), {
      ...args,
      reason: 'scope_upgrade',
      items: [{ ...legacySlack, connect: { kind: 'oauth', scope: 'read:page' } }],
    })
    expect(screen.getByText('연결이 필요합니다')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: 'Slack 연결하기' }))
    await screen.findByText('팝업에서 연결을 마치면 다시 시도해요')
    expect(credentialsApi.startOAuth2).toHaveBeenCalledWith('cred-1')
  })

  it('says the login window was blocked and lets the button be pressed again (1-A6e)', async () => {
    open.mockReturnValueOnce(null)
    renderWith(vi.fn())
    fireEvent.click(screen.getByRole('button', { name: '다시 연결하기' }))
    expect(
      await screen.findByText(
        '로그인 창이 차단됐어요. 브라우저에서 팝업을 허용한 뒤 연결 버튼을 다시 눌러 주세요.',
      ),
    ).toBeInTheDocument()
    expect(credentialsApi.startOAuth2).not.toHaveBeenCalled()

    const button = screen.getByRole('button', { name: '다시 연결하기' })
    expect(button).toBeEnabled()
    fireEvent.click(button)
    expect(await screen.findByText('열린 창에서 연결을 마쳐 주세요.')).toBeInTheDocument()
    expect(credentialsApi.startOAuth2).toHaveBeenCalledTimes(1)
  })

  it('says the login window was closed and lets the button be pressed again (1-A6e)', async () => {
    const registerDecision = vi.fn()
    renderWith(registerDecision)
    fireEvent.click(screen.getByRole('button', { name: '다시 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    popup.closed = true
    expect(
      await screen.findByText(
        '로그인 창이 닫혔어요. 다시 연결하거나 작업을 취소할 수 있어요.',
        undefined,
        { timeout: 3000 },
      ),
    ).toBeInTheDocument()
    expect(registerDecision).not.toHaveBeenCalled()

    popup = newPopup()
    open.mockReturnValue(popup as unknown as Window)
    const button = screen.getByRole('button', { name: '다시 연결하기' })
    expect(button).toBeEnabled()
    fireEvent.click(button)
    expect(await screen.findByText('열린 창에서 연결을 마쳐 주세요.')).toBeInTheDocument()
    expect(credentialsApi.startOAuth2).toHaveBeenCalledTimes(2)
  })

  it('ignores the completion of another credential', async () => {
    const registerDecision = vi.fn().mockResolvedValue(undefined)
    renderWith(registerDecision)
    fireEvent.click(screen.getByRole('button', { name: '다시 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth('cred-other')
    expect(registerDecision).not.toHaveBeenCalled()
  })

  it.each([{ canRespond: false }, { canRespond: true, canRespondTo: () => false }])(
    'blocks OAuth, credential binding and decisions until the exact slot is ready',
    (gate) => {
      const register = vi.fn()
      const mixed = { ...args, items: [legacySlack, withConnection(notion)] }
      renderWith(register, mixed, 'agent-main', gate)
      for (const name of ['다시 연결하기', 'Notion 연결하기', '연결 없이 계속', '작업 취소']) {
        const button = screen.getByRole('button', { name })
        expect(button).toBeDisabled()
        fireEvent.click(button)
      }
      expect(screen.queryByRole('dialog')).toBeNull()
      expect(open).not.toHaveBeenCalled()
      expect(credentialsApi.startOAuth2).not.toHaveBeenCalled()
      expect(register).not.toHaveBeenCalled()
    },
  )

  it('ignores an already open OAuth popup when the checkpoint rotates', async () => {
    const register = vi.fn()
    const { update } = renderWith(register, args, 'agent-main', {
      canRespond: true,
      approvalGeneration: 'before',
    })
    fireEvent.click(screen.getByRole('button', { name: '다시 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    update(args, { canRespond: false, approvalGeneration: null })
    update(args, { canRespond: true, approvalGeneration: 'after' })
    expect(screen.getByRole('button', { name: '다시 연결하기' })).toBeEnabled()
    expect(screen.queryByText('열린 창에서 연결을 마쳐 주세요.')).toBeNull()
    completeOAuth('cred-1')
    expect(register).not.toHaveBeenCalled()
  })

  it('rechecks a displayed slot before opening OAuth or sending a decision', () => {
    let admitted = true
    const register = vi.fn()
    renderWith(register, args, undefined, { canRespond: true, canRespondTo: () => admitted })
    const button = screen.getByRole('button', { name: '다시 연결하기' })
    expect(button).toBeEnabled()
    admitted = false
    fireEvent.click(button)
    fireEvent.click(screen.getByRole('button', { name: '연결 없이 계속' }))
    fireEvent.click(screen.getByRole('button', { name: '작업 취소' }))
    expect(open).not.toHaveBeenCalled()
    expect(credentialsApi.startOAuth2).not.toHaveBeenCalled()
    expect(register).not.toHaveBeenCalled()
  })

  it('does not navigate a popup when authorization starts after the request was replaced', async () => {
    const authorization =
      Promise.withResolvers<Awaited<ReturnType<typeof credentialsApi.startOAuth2>>>()
    vi.mocked(credentialsApi.startOAuth2).mockReturnValue(authorization.promise)
    const register = vi.fn()
    const { update } = renderWith(register, args, undefined, {
      canRespond: true,
      approvalGeneration: 'first',
    })
    fireEvent.click(screen.getByRole('button', { name: '다시 연결하기' }))
    await waitFor(() => expect(credentialsApi.startOAuth2).toHaveBeenCalledOnce())
    update(args, { canRespond: true, approvalGeneration: 'next' })
    await act(async () =>
      authorization.resolve({ state: 'old', authorization_url: 'https://auth.example/authorize' }),
    )
    expect(popup.location.href).toBe('about:blank')
    expect(popup.focus).not.toHaveBeenCalled()
    expect(screen.queryByText('열린 창에서 연결을 마쳐 주세요.')).toBeNull()
    expect(register).not.toHaveBeenCalled()
  })

  it('keeps an accepted answer visible until another checkpoint uses this slot', async () => {
    const { update } = renderWith(vi.fn().mockResolvedValue(undefined), args, undefined, {
      canRespond: true,
      approvalGeneration: 'first',
    })
    fireEvent.click(screen.getByRole('button', { name: '작업 취소' }))
    await screen.findByText('응답을 보냈어요.')
    update(args, { canRespond: false, approvalGeneration: null })
    expect(screen.getByText('응답을 보냈어요.')).toBeInTheDocument()
    update(args, { canRespond: true, approvalGeneration: 'next' })
    expect(screen.getByRole('button', { name: '작업 취소' })).toBeEnabled()
  })
})
