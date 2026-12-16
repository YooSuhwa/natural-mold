import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { NextIntlClientProvider } from 'next-intl'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { HiTLContext, type HiTLContextValue } from '@/lib/chat/hitl-context'
import type { AgentReadiness } from '@/lib/types/readiness'
import enMessages from '../../../../../messages/en.json'
import messages from '../../../../../messages/ko.json'
import { AuthRequiredCard, AuthRequiredForm } from '../auth-required-card'

const route = vi.hoisted(() => ({ params: {} as Record<string, string> }))
vi.mock('next/navigation', () => ({ useParams: () => route.params }))
const readiness = vi.hoisted(() => ({ get: vi.fn(), notifyOwner: vi.fn(), summary: vi.fn() }))
const credentials = vi.hoisted(() => ({
  list: vi.fn(),
  listTypes: vi.fn(),
  create: vi.fn(),
  startOAuth2: vi.fn(),
}))
const bindings = vi.hoisted(() => ({ bind: vi.fn(), list: vi.fn(), unbind: vi.fn() }))
vi.mock('@/lib/api/readiness', () => ({ readinessApi: readiness }))
vi.mock('@/lib/api/credentials', () => ({ credentialsApi: credentials, systemCredentialsApi: {} }))
vi.mock('@/lib/api/credential-bindings', () => ({ credentialBindingsApi: bindings }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

type Render = (props: { args: Record<string, unknown>; status: { type: string } }) => ReactNode
const renderCard = AuthRequiredCard as unknown as Render
type FormArgs = Parameters<typeof AuthRequiredForm>[0]['args']

function ready(...ids: string[]): AgentReadiness {
  return {
    overall: 'ready',
    items: ids.map((id) => ({
      kind: 'mcp_server',
      id,
      name: 'x',
      required: true,
      result: 'ready',
    })),
  }
}

const slack = wireRequirement(
  { phase: 'in_run' },
  { kind: 'binding', definition_key: 'http_bearer' },
  { id: 'srv-slack', name: 'Slack' },
)

function item(connection: Record<string, unknown>, extra: Record<string, unknown> = {}) {
  const resource = connection.resource as { name: string; type: string }
  return {
    resource_name: resource.name,
    resource_type: resource.type,
    fixable_by: connection.fixable_by,
    connection,
    ...extra,
  }
}

function cardArgs(items: unknown[], extra: Record<string, unknown> = {}) {
  return {
    reason: 'auth_needed',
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
  ui: (args: Record<string, unknown>) => ReactNode = (current) =>
    renderCard({ args: current, status: { type: 'requires-action' } }),
) {
  const registerDecision = vi.fn().mockResolvedValue(undefined)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <NextIntlClientProvider locale="ko" messages={messages}>
      <QueryClientProvider client={client}>
        <HiTLContext.Provider
          value={{ onResumeDecisions: vi.fn(), registerDecision, agentId: 'agent-1', ...hitl }}
        >
          {ui(args)}
        </HiTLContext.Provider>
      </QueryClientProvider>
    </NextIntlClientProvider>,
  )
  return {
    registerDecision: (hitl.registerDecision as typeof registerDecision) ?? registerDecision,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  route.params = {}
  readiness.get.mockResolvedValue(ready())
  credentials.list.mockResolvedValue([])
  credentials.listTypes.mockResolvedValue([])
  bindings.bind.mockResolvedValue({ id: 'b-1' })
})

describe('AuthRequiredCard copy', () => {
  it('shows the reason copy of the item and the renamed decisions', () => {
    renderWith(cardArgs([item(slack)]))
    expect(screen.getByRole('heading', { name: 'Slack 연결이 필요해요' })).toBeInTheDocument()
    expect(
      screen.getByText(
        '요청을 처리하려면 Slack 계정을 연결해 주세요. 연결을 마치면 이어서 진행할게요.',
      ),
    ).toBeInTheDocument()
    expect(
      screen
        .getAllByRole('button')
        .map((button) => button.textContent)
        .sort(),
    ).toEqual(['Slack 연결하기', '연결 없이 계속', '작업 취소'].sort())
    expect(screen.queryByText('건너뛰기')).toBeNull()
    expect(screen.queryByText('실행 취소')).toBeNull()
  })

  it('lists several items under one title, required first and then by name', () => {
    const notion = wireRequirement(
      { phase: 'in_run' },
      { kind: 'binding' },
      { id: 'srv-notion', name: 'Notion' },
    )
    const optional = wireRequirement(
      { phase: 'in_run', required: false },
      { kind: 'binding' },
      { id: 'srv-a', name: 'Asana' },
    )
    renderWith(cardArgs([item(slack), item(optional), item(notion)]))
    expect(screen.getByRole('heading', { name: '연결이 필요한 도구가 3개 있어요' })).toBeVisible()
    expect(screen.getAllByRole('listitem').map((row) => row.textContent)).toEqual([
      'Notion 연결이 필요해요Notion 연결하기',
      'Slack 연결이 필요해요Slack 연결하기',
      'Asana 계정을 연결하면 더 정확하게 답할 수 있어요Asana 연결하기',
    ])
  })

  it('shows ownerRepairManual, not ownerSetup, for an owner who has a credential (1-A20)', async () => {
    const owner = wireRequirement(
      { reason: 'owner_repair', fixable_by: 'owner', phase: 'in_run' },
      { kind: 'notify_owner', owner_notified: false, owner_has_credential: true },
      { id: null, name: 'Jira' },
    )
    const { registerDecision } = renderWith(cardArgs([item(owner)]))
    expect(
      screen.getByText(
        '함께 쓰는 계정이라 소유자만 다시 연결할 수 있어요. 소유자에게 다시 연결해 달라고 알린 뒤 ‘다시 확인’을 눌러 주세요.',
      ),
    ).toBeInTheDocument()
    expect(screen.queryByText('Jira 연결은 에이전트 소유자가 해야 해요')).toBeNull()
    expect(screen.queryByRole('button', { name: /연결하기/ })).toBeNull()

    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    await waitFor(() =>
      expect(registerDecision).toHaveBeenCalledWith(
        0,
        { type: 'respond', message: 'retry', attempt: 1 },
        '다시 확인',
        'int-1',
      ),
    )
    expect(readiness.get).toHaveBeenCalledTimes(1)
  })

  it('says a re-asked card is still not connected and offers “다시 확인” (copy-1)', async () => {
    const oauth = wireRequirement(
      { reason: 'expired', phase: 'in_run' },
      { kind: 'oauth', credential_id: 'cred-1' },
      { id: 'srv-slack', name: 'Slack' },
    )
    const { registerDecision } = renderWith(cardArgs([item(oauth)], { attempt: 2 }))
    expect(screen.getByRole('status')).toHaveTextContent(
      '아직 연결되지 않았어요. 연결 창에서 마지막 단계까지 마쳤는지 확인해 주세요.',
    )
    readiness.get.mockResolvedValue(ready('srv-slack'))
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    await waitFor(() =>
      expect(registerDecision).toHaveBeenCalledWith(
        0,
        { type: 'respond', message: 'retry', attempt: 2 },
        '다시 확인',
        'int-1',
      ),
    )
  })

  it('uses the binding check-failed copy for a re-asked binding card', () => {
    renderWith(cardArgs([item(slack)], { attempt: 2 }))
    expect(screen.getByRole('status')).toHaveTextContent(
      '아직 연결되지 않았어요. 연결 설정을 저장했는지 확인해 주세요.',
    )
    expect(screen.getByRole('button', { name: '다시 확인' })).toBeInTheDocument()
  })

  it('warns not to paste a key before the registration dialog opens (copy-5)', () => {
    const key = wireRequirement(
      { reason: 'expired', phase: 'in_run' },
      { kind: 'api_key', definition_key: 'jira_api' },
      { id: 'tool-1', type: 'tool', name: 'Jira' },
    )
    renderWith(cardArgs([item(key)]))
    expect(screen.getByText('키는 채팅에 붙여 넣지 마세요.')).toBeVisible()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('keeps the previous card, with skip and cancel, for a payload without a readable item', async () => {
    const { registerDecision } = renderWith(cardArgs([{ tool_names: 'x' }]))
    expect(screen.getByText('연결이 필요합니다')).toBeVisible()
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
})

describe('AuthRequiredCard names', () => {
  const jira = wireRequirement(
    { phase: 'in_run' },
    { kind: 'binding', definition_key: 'http_bearer' },
    { id: 'srv-jira', name: 'Jira' },
  )

  it.each([
    ['en', enMessages, 'Continue without connecting', 'Continuing without Jira and Slack.'],
    ['ko', messages, '연결 없이 계속', 'Jira, Slack 없이 이어서 답할게요.'],
  ])(
    'lists every tool it leaves out as a list of the language (%s)',
    async (locale, catalog, label, after) => {
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      const registerDecision = vi.fn().mockResolvedValue(undefined)
      render(
        <NextIntlClientProvider locale={locale} messages={catalog}>
          <QueryClientProvider client={client}>
            <HiTLContext.Provider
              value={{ onResumeDecisions: vi.fn(), registerDecision, agentId: 'agent-1' }}
            >
              {renderCard({
                args: cardArgs([item(slack), item(jira)]),
                status: { type: 'requires-action' },
              })}
            </HiTLContext.Provider>
          </QueryClientProvider>
        </NextIntlClientProvider>,
      )
      await userEvent.click(screen.getByRole('button', { name: label }))
      expect(await screen.findByRole('status')).toHaveTextContent(after)
    },
  )

  it('keeps a long tool name inside the card on a narrow screen', () => {
    const long = wireRequirement(
      { phase: 'in_run' },
      { kind: 'binding', definition_key: 'http_bearer' },
      { id: 'srv-long', name: 'company_knowledge_base_search_production' },
    )
    renderWith(cardArgs([item(long)]))
    const title = screen.getByRole('heading', {
      name: 'company_knowledge_base_search_production 연결이 필요해요',
    })
    expect(title).toHaveClass('min-w-0')
    expect(screen.getByRole('region', { name: title.textContent ?? '' })).toHaveClass(
      'wrap-anywhere',
    )
    const connect = screen.getByRole('button', {
      name: 'company_knowledge_base_search_production 연결하기',
    })
    expect(connect).toHaveClass('max-w-full', 'break-keep', 'pointer-coarse:min-h-11')
  })
})

describe('AuthRequiredCard decisions (1-A10b)', () => {
  it.each([
    ['연결 없이 계속', 'skip', 'Slack 없이 이어서 답할게요.'],
    ['작업 취소', 'cancel', '응답을 보냈어요.'],
  ])('“%s” sends the %s decision with its attempt', async (label, message, after) => {
    const { registerDecision } = renderWith(cardArgs([item(slack)], { attempt: 2 }))
    await userEvent.click(screen.getByRole('button', { name: label }))
    await waitFor(() =>
      expect(registerDecision).toHaveBeenCalledWith(
        0,
        { type: 'respond', message, attempt: 2 },
        label,
        'int-1',
      ),
    )
    expect(await screen.findByText(after)).toBeInTheDocument()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('“다시 확인” sends retry only once readiness has the item by its id', async () => {
    const popup = {
      location: { href: 'about:blank' },
      close: vi.fn(),
      focus: vi.fn(),
      closed: false,
    }
    const open = vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window)
    try {
      credentials.startOAuth2.mockResolvedValue({
        authorization_url: 'https://a.example',
        state: 's',
      })
      const expired = wireRequirement(
        { reason: 'expired', phase: 'in_run' },
        { kind: 'oauth', credential_id: 'cred-1' },
        { id: 'srv-slack', name: 'Slack' },
      )
      const { registerDecision } = renderWith(cardArgs([item(expired)]))
      await userEvent.click(screen.getByRole('button', { name: '다시 연결하기' }))
      await screen.findByText('열린 창에서 연결을 마쳐 주세요.')

      readiness.get.mockResolvedValue({
        overall: 'ready',
        items: [
          { kind: 'mcp_server', id: 'srv-other', name: 'Slack', required: true, result: 'ready' },
        ],
      })
      await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
      expect(
        await screen.findByText(
          '아직 연결되지 않았어요. 연결 창에서 마지막 단계까지 마쳤는지 확인해 주세요.',
        ),
      ).toBeInTheDocument()
      expect(registerDecision).not.toHaveBeenCalled()

      readiness.get.mockResolvedValue(ready('srv-slack'))
      await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
      await waitFor(() =>
        expect(registerDecision).toHaveBeenCalledWith(
          0,
          { type: 'respond', message: 'retry', attempt: 1 },
          '다시 확인',
          'int-1',
        ),
      )
      expect(registerDecision).toHaveBeenCalledTimes(1)
    } finally {
      open.mockRestore()
    }
  })

  it('connects a binding item for its own resource id and then retries', async () => {
    credentials.list.mockResolvedValue([
      {
        id: 'c-9',
        name: '내 Slack',
        definition_key: 'http_bearer',
        status: 'active',
        is_system: false,
      },
    ])
    const { registerDecision } = renderWith(cardArgs([item(slack)]))
    readiness.get.mockResolvedValue(ready('srv-slack'))
    await userEvent.click(screen.getByRole('button', { name: 'Slack 연결하기' }))
    expect(screen.getByText('연결 대화상자에서 연결을 마쳐 주세요.')).toBeInTheDocument()
    await userEvent.click(await screen.findByRole('button', { name: '내 Slack 연결' }))
    await waitFor(() =>
      expect(registerDecision).toHaveBeenCalledWith(
        0,
        { type: 'respond', message: 'retry', attempt: 1 },
        '다시 확인',
        'int-1',
      ),
    )
    expect(bindings.bind).toHaveBeenCalledWith('mcp_server', 'srv-slack', 'c-9')
  })

  it('checks an optional item the model called before it continues (3-4, 1-6)', async () => {
    credentials.list.mockResolvedValue([
      {
        id: 'c-9',
        name: '내 Wiki',
        definition_key: 'http_bearer',
        status: 'active',
        is_system: false,
      },
    ])
    const wiki = wireRequirement(
      { phase: 'in_run', required: false },
      { kind: 'binding', definition_key: 'http_bearer' },
      { id: 'srv-wiki', name: 'Wiki' },
    )
    readiness.get.mockResolvedValue({
      overall: 'needs_connection',
      items: [
        {
          kind: 'mcp_server',
          id: 'srv-wiki',
          name: 'Wiki',
          required: false,
          result: 'connect_by_me',
        },
      ],
    })
    const { registerDecision } = renderWith(cardArgs([item(wiki)]))
    expect(
      screen.getByRole('heading', { name: 'Wiki 계정을 연결하면 더 정확하게 답할 수 있어요' }),
    ).toBeVisible()

    await userEvent.click(screen.getByRole('button', { name: 'Wiki 연결하기' }))
    await userEvent.click(await screen.findByRole('button', { name: '내 Wiki 연결' }))
    expect(
      await screen.findByText('아직 연결되지 않았어요. 연결 설정을 저장했는지 확인해 주세요.'),
    ).toBeInTheDocument()
    expect(bindings.bind).toHaveBeenCalledWith('mcp_server', 'srv-wiki', 'c-9')

    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    expect(
      await screen.findByText('아직 연결되지 않았어요. 연결 설정을 저장했는지 확인해 주세요.'),
    ).toBeInTheDocument()
    expect(registerDecision).not.toHaveBeenCalled()

    readiness.get.mockResolvedValue(ready('srv-wiki'))
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    await waitFor(() =>
      expect(registerDecision).toHaveBeenCalledWith(
        0,
        { type: 'respond', message: 'retry', attempt: 1 },
        '다시 확인',
        'int-1',
      ),
    )
    expect(registerDecision).toHaveBeenCalledTimes(1)
  })

  it('retries only after every item of the viewer with an id is connected (decision 4)', async () => {
    const popup = {
      location: { href: 'about:blank' },
      close: vi.fn(),
      focus: vi.fn(),
      closed: false,
    }
    const open = vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window)
    try {
      credentials.startOAuth2.mockResolvedValue({
        authorization_url: 'https://a.example',
        state: 's',
      })
      credentials.list.mockResolvedValue([
        {
          id: 'c-9',
          name: '내 Slack',
          definition_key: 'http_bearer',
          status: 'active',
          is_system: false,
        },
      ])
      const jira = wireRequirement(
        { reason: 'expired', phase: 'in_run' },
        { kind: 'oauth', credential_id: 'cred-jira' },
        { id: 'srv-jira', name: 'Jira' },
      )
      const { registerDecision } = renderWith(cardArgs([item(slack), item(jira)]))
      const [jiraRow, slackRow] = screen.getAllByRole('listitem')

      readiness.get.mockResolvedValue(ready('srv-jira'))
      await userEvent.click(within(jiraRow).getByRole('button', { name: '다시 연결하기' }))
      await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
      act(() => {
        window.dispatchEvent(
          new MessageEvent('message', {
            data: { type: 'moldy.oauth.completed', credentialId: 'cred-jira' },
            origin: window.location.origin,
          }),
        )
      })
      await waitFor(() => expect(readiness.get).toHaveBeenCalledTimes(1))
      await waitFor(() => expect(screen.queryByText('연결을 확인하고 있어요.')).toBeNull())
      expect(registerDecision).not.toHaveBeenCalled()

      readiness.get.mockResolvedValue(ready('srv-jira', 'srv-slack'))
      await userEvent.click(within(slackRow).getByRole('button', { name: 'Slack 연결하기' }))
      await userEvent.click(await screen.findByRole('button', { name: '내 Slack 연결' }))
      await waitFor(() => expect(registerDecision).toHaveBeenCalledTimes(1))
      expect(registerDecision.mock.calls[0]?.[1]).toEqual({
        type: 'respond',
        message: 'retry',
        attempt: 1,
      })
    } finally {
      open.mockRestore()
    }
  })

  it('counts only the items still open and shows a finished item as done, without its button', async () => {
    credentials.list.mockResolvedValue([
      {
        id: 'c-9',
        name: '내 Slack',
        definition_key: 'http_bearer',
        status: 'active',
        is_system: false,
      },
    ])
    const notion = wireRequirement(
      { phase: 'in_run' },
      { kind: 'binding', definition_key: 'http_bearer' },
      { id: 'srv-notion', name: 'Notion' },
    )
    const { registerDecision } = renderWith(cardArgs([item(slack), item(notion)]))
    const [notionRow, slackRow] = screen.getAllByRole('listitem')

    readiness.get.mockResolvedValue(ready('srv-slack'))
    await userEvent.click(within(slackRow).getByRole('button', { name: 'Slack 연결하기' }))
    await userEvent.click(await screen.findByRole('button', { name: '내 Slack 연결' }))
    await waitFor(() => expect(readiness.get).toHaveBeenCalledTimes(1))

    expect(
      await screen.findByRole('heading', { name: '연결이 필요한 도구가 1개 있어요' }),
    ).toBeVisible()
    expect(slackRow).toHaveTextContent('Slack 연결을 마쳤어요')
    expect(within(slackRow).queryByRole('button')).toBeNull()
    expect(within(notionRow).getByRole('button', { name: 'Notion 연결하기' })).toBeEnabled()
    expect(registerDecision).not.toHaveBeenCalled()
  })

  it('titles an answered card with every item, the same live and after a reload', async () => {
    credentials.list.mockResolvedValue([
      {
        id: 'c-9',
        name: '내 계정',
        definition_key: 'http_bearer',
        status: 'active',
        is_system: false,
      },
    ])
    const notion = wireRequirement(
      { phase: 'in_run' },
      { kind: 'binding', definition_key: 'http_bearer' },
      { id: 'srv-notion', name: 'Notion' },
    )
    const args = cardArgs([item(slack), item(notion)])
    const { registerDecision } = renderWith(args)
    const [notionRow, slackRow] = screen.getAllByRole('listitem')

    readiness.get.mockResolvedValue(ready('srv-slack'))
    await userEvent.click(within(slackRow).getByRole('button', { name: 'Slack 연결하기' }))
    await userEvent.click(await screen.findByRole('button', { name: '내 계정 연결' }))
    await screen.findByRole('heading', { name: '연결이 필요한 도구가 1개 있어요' })
    readiness.get.mockResolvedValue(ready('srv-slack', 'srv-notion'))
    await userEvent.click(within(notionRow).getByRole('button', { name: 'Notion 연결하기' }))
    await userEvent.click(await screen.findByRole('button', { name: '내 계정 연결' }))
    await waitFor(() => expect(registerDecision).toHaveBeenCalledOnce())
    expect(await screen.findByText(/응답을 보냈어요/)).toBeVisible()
    expect(screen.getByRole('heading', { name: '연결이 필요한 도구가 2개 있어요' })).toBeVisible()

    cleanup()
    renderWith(args, {}, (current) => renderCard({ args: current, status: { type: 'complete' } }))
    expect(screen.getByRole('heading', { name: '연결이 필요한 도구가 2개 있어요' })).toBeVisible()
  })

  it('shows the failure and keeps the buttons when the resume fails', async () => {
    const registerDecision = vi.fn().mockRejectedValue(new Error('down'))
    renderWith(cardArgs([item(slack)]), { registerDecision })
    await userEvent.click(screen.getByRole('button', { name: '작업 취소' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      '응답을 보내지 못했어요. 다시 시도해 주세요.',
    )
    expect(screen.getByRole('button', { name: '작업 취소' })).toBeEnabled()
  })
})

describe('AuthRequiredCard after a failed answer', () => {
  it('keeps “다시 확인” after a failed retry of a connected item (cross-inrun-no-recheck-after-remount)', async () => {
    credentials.list.mockResolvedValue([
      {
        id: 'c-9',
        name: '내 Slack',
        definition_key: 'http_bearer',
        status: 'active',
        is_system: false,
      },
    ])
    const registerDecision = vi
      .fn()
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValue(undefined)
    renderWith(cardArgs([item(slack)]), { registerDecision })
    readiness.get.mockResolvedValue(ready('srv-slack'))
    await userEvent.click(screen.getByRole('button', { name: 'Slack 연결하기' }))
    await userEvent.click(await screen.findByRole('button', { name: '내 Slack 연결' }))
    expect(await screen.findByRole('alert')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    await waitFor(() => expect(registerDecision).toHaveBeenCalledTimes(2))
    expect(registerDecision.mock.calls[1]?.[1]).toEqual({
      type: 'respond',
      message: 'retry',
      attempt: 1,
    })
    expect(bindings.bind).toHaveBeenCalledTimes(1)
  })

  it('does not send retry when readiness cannot be read (inrun-recheck-unverified-retry)', async () => {
    readiness.get.mockRejectedValue(new Error('503'))
    const { registerDecision } = renderWith(cardArgs([item(slack)], { attempt: 2 }))
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    expect(
      await screen.findByText(
        '지금은 연결을 확인하지 못했어요. 잠시 뒤에 ‘다시 확인’을 눌러 주세요.',
      ),
    ).toBeInTheDocument()
    expect(registerDecision).not.toHaveBeenCalled()
  })

  it('lets the card continue again once the resume failed', async () => {
    const owner = wireRequirement(
      { reason: 'owner_repair', fixable_by: 'owner', phase: 'in_run' },
      { kind: 'notify_owner', owner_notified: true },
      { id: null, name: 'Jira' },
    )
    const registerDecision = vi
      .fn()
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValue(undefined)
    renderWith(cardArgs([item(owner)]), { registerDecision })
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    await waitFor(() => expect(registerDecision).toHaveBeenCalledTimes(2))
    expect(await screen.findByText('응답을 보냈어요.')).toBeInTheDocument()
  })
})

describe('AuthRequiredForm without connections', () => {
  it('offers only recheck, skip and cancel, and lets the server decide', async () => {
    const oauth = wireRequirement(
      { reason: 'expired', phase: 'in_run' },
      { kind: 'oauth', credential_id: 'cred-1' },
      { id: 'srv-slack', name: 'Slack' },
    )
    const { registerDecision } = renderWith(cardArgs([item(oauth), item(slack)]), {}, (args) => (
      <AuthRequiredForm args={args as FormArgs} allowConnections={false} />
    ))
    const rows = screen.getAllByRole('listitem')
    expect(rows).toHaveLength(2)
    expect(within(rows[0]).queryByRole('button')).toBeNull()
    expect(
      screen
        .getAllByRole('button')
        .map((button) => button.textContent)
        .sort(),
    ).toEqual(['다시 확인', '연결 없이 계속', '작업 취소'].sort())
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    await waitFor(() =>
      expect(registerDecision).toHaveBeenCalledWith(
        0,
        { type: 'respond', message: 'retry', attempt: 1 },
        '다시 확인',
        'int-1',
      ),
    )
    expect(readiness.get).not.toHaveBeenCalled()
  })
})
