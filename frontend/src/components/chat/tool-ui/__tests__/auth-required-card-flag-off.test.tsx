import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { NextIntlClientProvider } from 'next-intl'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { HiTLContext, type HiTLContextValue } from '@/lib/chat/hitl-context'
import enMessages from '../../../../../messages/en.json'
import messages from '../../../../../messages/ko.json'
import { AuthRequiredCard, AuthRequiredForm } from '../auth-required-card'

const route = vi.hoisted(() => ({ params: {} as Record<string, string> }))
vi.mock('next/navigation', () => ({ useParams: () => route.params }))
const readiness = vi.hoisted(() => ({ get: vi.fn(), notifyOwner: vi.fn(), summary: vi.fn() }))
const credentials = vi.hoisted(() => ({ list: vi.fn(), listTypes: vi.fn(), startOAuth2: vi.fn() }))
vi.mock('@/lib/api/readiness', () => ({ readinessApi: readiness }))
vi.mock('@/lib/api/credentials', () => ({ credentialsApi: credentials, systemCredentialsApi: {} }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

type Render = (props: { args: Record<string, unknown>; status: { type: string } }) => ReactNode
const renderCard = AuthRequiredCard as unknown as Render
type FormArgs = Parameters<typeof AuthRequiredForm>[0]['args']

const slack = {
  resource_name: 'Slack',
  resource_type: 'mcp_server',
  tool_names: ['post_message'],
  fixable_by: 'me',
  credential_id: 'cred-1',
  connect: { kind: 'oauth' },
}
const notion = {
  resource_name: 'Notion',
  resource_type: 'mcp_server',
  tool_names: ['search'],
  fixable_by: 'me',
  connect: { kind: 'binding' },
}
const jira = { resource_name: 'Jira', tool_names: ['create_issue'], fixable_by: 'owner' }

function cardArgs(items: unknown[], extra: Record<string, unknown> = {}) {
  return {
    reason: 'expired',
    attempt: 1,
    items,
    hitl_action_index: 0,
    hitl_total_actions: 1,
    hitl_interrupt_id: 'int-1',
    ...extra,
  }
}

function renderWith(
  args: Record<string, unknown>,
  hitl: Partial<HiTLContextValue> = {},
  {
    locale = 'ko',
    ui = (current: Record<string, unknown>) =>
      renderCard({ args: current, status: { type: 'requires-action' } }),
  }: { locale?: 'ko' | 'en'; ui?: (args: Record<string, unknown>) => ReactNode } = {},
) {
  const registerDecision = vi.fn().mockResolvedValue(undefined)
  const onResumeDecisions = vi.fn().mockResolvedValue(undefined)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <NextIntlClientProvider locale={locale} messages={locale === 'ko' ? messages : enMessages}>
      <QueryClientProvider client={client}>
        <HiTLContext.Provider value={{ onResumeDecisions, registerDecision, ...hitl }}>
          {ui(args)}
        </HiTLContext.Provider>
      </QueryClientProvider>
    </NextIntlClientProvider>,
  )
  return { registerDecision, onResumeDecisions }
}

function buttonNames() {
  return screen
    .getAllByRole('button')
    .map((button) => button.textContent)
    .sort()
}

beforeEach(() => {
  vi.clearAllMocks()
  route.params = {}
  readiness.get.mockResolvedValue({ overall: 'ready', items: [] })
  credentials.list.mockResolvedValue([])
  credentials.listTypes.mockResolvedValue([])
})

describe('AuthRequiredCard when no item carries a connection requirement (card flag off)', () => {
  it('shows the previous card: its title, reason, items and three decisions', () => {
    renderWith(cardArgs([slack, jira]))
    expect(screen.getByText('연결이 필요합니다')).toBeVisible()
    expect(
      screen.getByText('아래 계정 연결이 만료되었습니다. 다시 연결한 뒤 다시 시도하세요.'),
    ).toBeVisible()
    expect(screen.getByText('Slack')).toBeVisible()
    expect(screen.getByText('Jira')).toBeVisible()
    expect(screen.getByText('이 연결은 소유자만 고칠 수 있어 소유자에게 알렸습니다.')).toBeVisible()
    expect(buttonNames()).toEqual(['Slack 연결하기', '건너뛰기', '다시 시도', '실행 취소'].sort())
    expect(screen.queryByRole('button', { name: '연결 없이 계속' })).toBeNull()
    expect(screen.queryByRole('button', { name: '작업 취소' })).toBeNull()
    expect(screen.queryByRole('heading')).toBeNull()
  })

  it.each([
    ['다시 시도', 'retry'],
    ['건너뛰기', 'skip'],
    ['실행 취소', 'cancel'],
  ])('“%s” sends the %s answer with its attempt, as before', async (label, message) => {
    const { registerDecision } = renderWith(cardArgs([notion], { attempt: 2 }))
    expect(screen.getByText('아직 연결되지 않았어요. 연결한 뒤 다시 시도하세요.')).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: label }))
    await waitFor(() =>
      expect(registerDecision).toHaveBeenCalledWith(
        0,
        { type: 'respond', message, attempt: 2 },
        label,
        'int-1',
      ),
    )
    expect(await screen.findByText('응답을 보냈습니다.')).toBeVisible()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('answers a slot without an action index through the resume, as before', async () => {
    const { onResumeDecisions } = renderWith(
      { reason: 'auth_needed', items: [notion], hitl_interrupt_id: 'int-1' },
      { registerDecision: undefined },
    )
    expect(
      screen.getByText(
        '이 작업을 계속하려면 아래 계정 연결이 필요합니다. 연결한 뒤 다시 시도하세요.',
      ),
    ).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: '건너뛰기' }))
    await waitFor(() =>
      expect(onResumeDecisions).toHaveBeenCalledWith(
        [{ type: 'respond', message: 'skip' }],
        '건너뛰기',
      ),
    )
  })

  it('keeps the previous connect buttons on the chat route', async () => {
    route.params = { agentId: 'agent-1' }
    readiness.get.mockResolvedValue({
      overall: 'needs_connection',
      items: [
        {
          kind: 'mcp_server',
          id: 'srv-notion',
          name: 'Notion',
          required: true,
          result: 'connect_by_me',
          credential: { mode: 'per_user', status: 'missing', definition_key: 'http_bearer' },
        },
      ],
    })
    renderWith(cardArgs([slack, notion], { reason: 'scope_upgrade' }))
    expect(
      screen.getByText('아래 연결에 추가 권한이 필요합니다. 권한을 허용한 뒤 다시 시도하세요.'),
    ).toBeVisible()
    expect(await screen.findByRole('button', { name: '연결하기' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Slack 연결하기' })).toBeEnabled()
    expect(readiness.get).toHaveBeenCalledWith('agent-1')
  })

  it('shows the previous English copy', () => {
    renderWith(cardArgs([notion], { reason: 'auth_needed' }), {}, { locale: 'en' })
    expect(screen.getByText('Connection required')).toBeVisible()
    expect(
      screen.getByText('This step needs the connections below. Connect them, then try again.'),
    ).toBeVisible()
    expect(buttonNames()).toEqual(['Cancel run', 'Skip', 'Try again'])
  })

  it('keeps the previous form without connect controls where connections are not allowed', async () => {
    route.params = { agentId: 'agent-1' }
    const { registerDecision } = renderWith(
      cardArgs([slack, notion]),
      {},
      {
        ui: (args) => <AuthRequiredForm args={args as FormArgs} allowConnections={false} />,
      },
    )
    expect(screen.getByText('연결이 필요합니다')).toBeVisible()
    expect(buttonNames()).toEqual(['건너뛰기', '다시 시도', '실행 취소'].sort())
    await userEvent.click(screen.getByRole('button', { name: '실행 취소' }))
    await waitFor(() =>
      expect(registerDecision).toHaveBeenCalledWith(
        0,
        { type: 'respond', message: 'cancel', attempt: 1 },
        '실행 취소',
        'int-1',
      ),
    )
    expect(readiness.get).not.toHaveBeenCalled()
  })
})

describe('AuthRequiredCard of a run paused before this release (S13, 1-A10b, 1-A26)', () => {
  const stored = {
    resource_name: 'crm_lookup',
    resource_type: 'tool',
    tool_names: ['crm_lookup'],
    fixable_by: 'me',
    connect: { kind: 'binding' },
  }

  it('opens the agent’s connection dialog from the restored card and answers its decisions', async () => {
    route.params = { agentId: 'agent-1' }
    readiness.get.mockResolvedValue({
      overall: 'needs_connection',
      items: [
        {
          kind: 'tool',
          id: 'tool-1',
          name: 'crm_lookup',
          required: true,
          result: 'connect_by_me',
          credential: { mode: 'per_user', status: 'missing', definition_key: 'http_bearer' },
        },
      ],
    })
    const { registerDecision } = renderWith(cardArgs([stored], { reason: 'auth_needed' }), {
      agentId: 'agent-1',
    })
    expect(await screen.findByRole('button', { name: '연결하기' })).toBeEnabled()
    expect(readiness.get).toHaveBeenCalledWith('agent-1')
    expect(buttonNames()).toEqual(['연결하기', '건너뛰기', '다시 시도', '실행 취소'].sort())
    await userEvent.click(screen.getByRole('button', { name: '실행 취소' }))
    await waitFor(() =>
      expect(registerDecision).toHaveBeenCalledWith(
        0,
        { type: 'respond', message: 'cancel', attempt: 1 },
        '실행 취소',
        'int-1',
      ),
    )
  })

  it('links to the settings when the agent has nothing to connect for it', async () => {
    route.params = { agentId: 'agent-1' }
    renderWith(cardArgs([stored], { reason: 'auth_needed' }), { agentId: 'agent-1' })
    expect(await screen.findByRole('link')).toHaveAttribute('href', '/settings/credentials')
    expect(screen.queryByRole('heading')).toBeNull()
  })
})

describe('AuthRequiredCard when an item carries a connection requirement (card flag on)', () => {
  const requirement = wireRequirement(
    { phase: 'in_run' },
    { kind: 'binding', definition_key: 'http_bearer' },
    { id: 'srv-notion', name: 'Notion' },
  )

  it('shows the connection card', () => {
    renderWith(cardArgs([{ ...notion, connection: requirement }]), { agentId: 'agent-1' })
    expect(screen.getByRole('heading', { name: 'Notion 연결이 필요해요' })).toBeVisible()
    expect(buttonNames()).toEqual(['Notion 연결하기', '연결 없이 계속', '작업 취소'].sort())
    expect(screen.queryByText('연결이 필요합니다')).toBeNull()
  })

  it('shows the connection card when only some items carry it', () => {
    renderWith(cardArgs([jira, { ...notion, connection: requirement }]), { agentId: 'agent-1' })
    expect(screen.getByRole('heading', { name: '연결이 필요한 도구가 2개 있어요' })).toBeVisible()
    expect(screen.queryByRole('button', { name: '건너뛰기' })).toBeNull()
  })
})
