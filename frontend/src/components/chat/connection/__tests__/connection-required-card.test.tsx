import { act, fireEvent } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { connectionRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import type { AgentReadiness } from '@/lib/types/readiness'

import { render, screen, userEvent, waitFor, within } from '../../../../../tests/test-utils'
import { McpAppConnectionFallback } from '@/lib/chat/mcp-apps/connection-fallback'

import { ConnectionRequiredCard } from '../connection-required-card'

const readiness = vi.hoisted(() => ({ get: vi.fn(), notifyOwner: vi.fn(), summary: vi.fn() }))
const credentials = vi.hoisted(() => ({
  list: vi.fn(),
  listTypes: vi.fn(),
  create: vi.fn(),
  startOAuth2: vi.fn(),
  get: vi.fn(),
  update: vi.fn(),
}))
const bindings = vi.hoisted(() => ({ bind: vi.fn(), list: vi.fn(), unbind: vi.fn() }))
const tools = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('@/lib/api/tools', () => ({ toolsApi: tools }))
vi.mock('@/lib/api/readiness', () => ({ readinessApi: readiness }))
vi.mock('@/lib/api/credentials', () => ({ credentialsApi: credentials, systemCredentialsApi: {} }))
vi.mock('@/lib/api/credential-bindings', () => ({ credentialBindingsApi: bindings }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const req = connectionRequirement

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

function notConnected(...ids: string[]): AgentReadiness {
  return {
    overall: 'needs_connection',
    items: ids.map((id) => ({
      kind: 'mcp_server',
      id,
      name: 'x',
      required: true,
      result: 'connect_by_me',
    })),
  }
}

const countedReady: AgentReadiness = {
  overall: 'ready',
  items: [
    { kind: 'llm_model', required: true, result: 'ready', count: 1 },
    { kind: 'mcp_server', required: true, result: 'ready', count: 1 },
  ],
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

type Popup = { location: { href: string }; close: () => void; focus: () => void; closed: boolean }
let popup: Popup
let open: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  vi.clearAllMocks()
  popup = { location: { href: 'about:blank' }, close: vi.fn(), focus: vi.fn(), closed: false }
  open = vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window)
  credentials.startOAuth2.mockResolvedValue({
    authorization_url: 'https://auth.example',
    state: 's',
  })
  credentials.list.mockResolvedValue([])
  credentials.listTypes.mockResolvedValue([])
  bindings.bind.mockResolvedValue({ id: 'b-1' })
  readiness.get.mockResolvedValue(ready())
  tools.get.mockResolvedValue({ id: 'tool-1', credential_mode: 'per_user', credential_id: null })
})

afterEach(() => open.mockRestore())

const oauthItem = (overrides = {}, connect = {}, resource = {}) =>
  req({ ...overrides }, { kind: 'oauth', credential_id: 'cred-1', ...connect }, resource)

describe('ConnectionRequiredCard copy', () => {
  it('shows ownerRepairManual, not ownerSetup, when the owner has a credential (1-A20)', () => {
    const owner = req(
      { reason: 'owner_repair', fixable_by: 'owner' },
      { kind: 'notify_owner', owner_has_credential: true, owner_notified: false },
      { id: null, name: 'Slack' },
    )
    render(<ConnectionRequiredCard requirements={[owner]} surface="start" agentId="agent-1" />)
    expect(screen.getByText('Slack 계정 소유자가 다시 연결해야 해요')).toBeInTheDocument()
    expect(screen.getByText(/소유자에게 다시 연결해 달라고 알린 뒤/)).toBeInTheDocument()
    expect(screen.queryByText(/에이전트 소유자가 계정을 연결한 뒤/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '다시 확인' })).toBeInTheDocument()
  })

  it('shows ownerSetup when the owner has not connected yet', () => {
    const owner = req(
      { reason: 'owner_repair', fixable_by: 'owner' },
      { kind: 'notify_owner', owner_has_credential: false },
      { id: null, name: 'Slack' },
    )
    render(<ConnectionRequiredCard requirements={[owner]} surface="start" agentId="agent-1" />)
    expect(screen.getByText('Slack 연결은 에이전트 소유자가 해야 해요')).toBeInTheDocument()
  })

  it('uses the noContinue body and offers no retry where nothing continues', () => {
    const transient = req({ reason: 'transient' }, { kind: 'none' })
    const onRetry = vi.fn()
    render(
      <ConnectionRequiredCard
        requirements={[transient]}
        surface="noContinue"
        agentId="agent-1"
        onRetry={onRetry}
      />,
    )
    expect(screen.getByText('Confluence에 잠시 연결할 수 없어요')).toBeInTheDocument()
    expect(screen.getByText('잠시 뒤에 다시 요청해 주세요.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '다시 시도' })).not.toBeInTheDocument()
  })

  it('shows a status override from the surface', () => {
    render(
      <ConnectionRequiredCard
        requirements={[req()]}
        surface="start"
        agentId="agent-1"
        status="connectedEdited"
      />,
    )
    expect(screen.getByRole('status')).toHaveTextContent(
      '연결됐어요. 고친 내용을 확인하고 보내기를 눌러 주세요.',
    )
  })
})

describe('restored text (start stage)', () => {
  it('keeps the new draft and offers the sent text to copy, with the attachment note (1-A30)', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    render(
      <ConnectionRequiredCard
        requirements={[req()]}
        surface="start"
        agentId="agent-1"
        restored={{
          kind: 'textNotRestored',
          text: '지난주 회의록 요약해 줘',
          hadAttachments: true,
        }}
      />,
    )
    expect(
      screen.getByText(/입력창에 쓰던 글이 있어서 보낸 글은 넣지 않았어요/),
    ).toBeInTheDocument()
    expect(screen.getByText(/첨부 파일은 다시 올려 주세요/)).toBeInTheDocument()
    expect(screen.getByText('지난주 회의록 요약해 줘')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: '보낸 글 복사' }))
    expect(writeText).toHaveBeenCalledWith('지난주 회의록 요약해 줘')
    expect(await screen.findByText('보낸 글을 복사했어요.')).toBeInTheDocument()
  })

  it('says the text went back to the composer', () => {
    render(
      <ConnectionRequiredCard
        requirements={[req()]}
        surface="start"
        agentId="agent-1"
        restored={{ kind: 'restored', hadAttachments: false }}
      />,
    )
    expect(screen.getByText('보낸 내용은 입력창에 다시 넣어 두었어요.')).toBeInTheDocument()
    expect(screen.queryByText(/첨부 파일은/)).not.toBeInTheDocument()
  })
})

describe('OAuth button', () => {
  it('reports a blocked window and lets the user press the button again (1-A6e)', async () => {
    open.mockReturnValueOnce(null)
    render(<ConnectionRequiredCard requirements={[oauthItem()]} surface="start" agentId="a" />)
    const button = screen.getByRole('button', { name: 'Confluence 연결하기' })

    await userEvent.click(button)
    expect(screen.getByRole('status')).toHaveTextContent(
      '로그인 창이 차단됐어요. 브라우저에서 팝업을 허용한 뒤 연결 버튼을 다시 눌러 주세요.',
    )
    expect(credentials.startOAuth2).not.toHaveBeenCalled()

    await userEvent.click(button)
    await waitFor(() => expect(credentials.startOAuth2).toHaveBeenCalledWith('cred-1'))
    expect(screen.getByRole('status')).toHaveTextContent('열린 창에서 연결을 마쳐 주세요.')
  })

  it('reports a closed window and lets the user connect again (1-A6e)', async () => {
    render(
      <ConnectionRequiredCard
        requirements={[oauthItem()]}
        surface="start"
        agentId="a"
        onCancel={vi.fn()}
      />,
    )
    const button = screen.getByRole('button', { name: 'Confluence 연결하기' })
    await userEvent.click(button)
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')

    popup.closed = true
    expect(
      await screen.findByText(
        '로그인 창이 닫혔어요. 다시 연결하거나 작업을 취소할 수 있어요.',
        {},
        { timeout: 3000 },
      ),
    ).toBeInTheDocument()
    expect(button).toBeEnabled()
    expect(screen.getByRole('button', { name: '다시 확인' })).toBeInTheDocument()
  })

  it('lets the user connect again when the sign-in is cancelled', async () => {
    const onAllDone = vi.fn()
    render(
      <ConnectionRequiredCard
        requirements={[oauthItem()]}
        surface="start"
        agentId="a"
        onAllDone={onAllDone}
      />,
    )
    const button = screen.getByRole('button', { name: 'Confluence 연결하기' })
    await userEvent.click(button)
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')

    act(() => {
      window.dispatchEvent(
        new MessageEvent('message', {
          data: { type: 'moldy.oauth.failed', credentialId: 'cred-1', reason: 'access_denied' },
          origin: window.location.origin,
        }),
      )
    })

    expect(await screen.findByText(/다시 연결할 수 있어요/)).toBeInTheDocument()
    expect(button).toBeEnabled()
    expect(onAllDone).not.toHaveBeenCalled()
  })

  it('sends the widened scope when allowing more access (1-A12)', async () => {
    const scope = oauthItem({ reason: 'scope_upgrade', phase: 'in_run' }, { scope: 'read:page' })
    render(<ConnectionRequiredCard requirements={[scope]} surface="inrun" agentId="a" />)
    expect(screen.getByText('Confluence 권한을 더 허용해 주세요')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '권한 허용하기' }))
    await waitFor(() =>
      expect(credentials.startOAuth2).toHaveBeenCalledWith('cred-1', { scope: 'read:page' }),
    )
  })

  it('counts a scope upgrade done on its OAuth completion (decision 3)', async () => {
    const onAllDone = vi.fn()
    const scope = oauthItem({ reason: 'scope_upgrade', phase: 'in_run' }, { scope: 'read:page' })
    render(
      <ConnectionRequiredCard
        requirements={[scope]}
        surface="inrun"
        agentId="a"
        onAllDone={onAllDone}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: '권한 허용하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth('cred-1')
    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
  })

  it('continues once, only after readiness confirms the connection (1-A3)', async () => {
    const onAllDone = vi.fn()
    const onItemDone = vi.fn()
    render(
      <ConnectionRequiredCard
        requirements={[oauthItem({ reason: 'expired' })]}
        surface="start"
        agentId="agent-1"
        onAllDone={onAllDone}
        onItemDone={onItemDone}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: '다시 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')

    readiness.get.mockResolvedValue(notConnected('srv-1'))
    completeOAuth('cred-1')
    expect(
      await screen.findByText(
        '아직 연결되지 않았어요. 연결 창에서 마지막 단계까지 마쳤는지 확인해 주세요.',
      ),
    ).toBeInTheDocument()
    expect(onAllDone).not.toHaveBeenCalled()

    readiness.get.mockResolvedValue(ready('srv-1'))
    await userEvent.click(screen.getByRole('button', { name: '다시 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth('cred-1')
    expect(await screen.findByText('연결됐어요. 이어서 진행할게요.')).toBeInTheDocument()
    expect(onAllDone).toHaveBeenCalledTimes(1)

    await userEvent.click(screen.getByRole('button', { name: '다시 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth('cred-1')
    expect(await screen.findByText('연결됐어요. 이어서 진행할게요.')).toBeInTheDocument()
    expect(onAllDone).toHaveBeenCalledTimes(1)
    expect(onItemDone).toHaveBeenCalledTimes(3)
    expect(readiness.get).toHaveBeenCalledWith('agent-1')
  })
})

describe('several items', () => {
  it('lists every item in one card and continues only after both connect (1-A19)', async () => {
    const onAllDone = vi.fn()
    const binding = req({}, { kind: 'binding' }, { id: 'srv-1', name: 'Confluence' })
    const oauth = oauthItem({ reason: 'expired' }, {}, { id: 'srv-2', name: 'Jira' })
    credentials.list.mockResolvedValue([
      {
        id: 'c-9',
        name: '내 Confluence',
        definition_key: 'mcp_oauth2',
        status: 'active',
        is_system: false,
      },
    ])
    render(
      <ConnectionRequiredCard
        requirements={[oauth, binding]}
        surface="start"
        agentId="agent-1"
        onAllDone={onAllDone}
      />,
    )
    expect(screen.getByText('연결이 필요한 도구가 2개 있어요')).toBeInTheDocument()
    const rows = screen.getAllByRole('listitem')
    expect(rows.map((row) => row.textContent)).toEqual([
      'Confluence 연결이 필요해요Confluence 연결하기',
      'Jira에 다시 연결해 주세요다시 연결하기',
    ])

    readiness.get.mockResolvedValue(ready('srv-2'))
    await userEvent.click(within(rows[1]).getByRole('button', { name: '다시 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth('cred-1')
    await waitFor(() => expect(readiness.get).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.queryByText('연결을 확인하고 있어요.')).toBeNull())
    expect(onAllDone).not.toHaveBeenCalled()

    readiness.get.mockResolvedValue(ready('srv-1', 'srv-2'))
    await userEvent.click(within(rows[0]).getByRole('button', { name: 'Confluence 연결하기' }))
    expect(screen.getByText('연결 대화상자에서 연결을 마쳐 주세요.')).toBeInTheDocument()
    await userEvent.click(await screen.findByRole('button', { name: '내 Confluence 연결' }))
    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
    expect(bindings.bind).toHaveBeenCalledWith('mcp_server', 'srv-1', 'c-9')
  })

  const twoKeys = () => {
    credentials.list.mockResolvedValue([
      {
        id: 'c-9',
        name: '내 계정',
        definition_key: 'mcp_oauth2',
        status: 'active',
        is_system: false,
      },
    ])
    return [
      req({}, { kind: 'binding' }, { id: 'srv-1', name: 'Confluence' }),
      req({}, { kind: 'binding' }, { id: 'srv-2', name: 'Jira' }),
    ]
  }

  it('counts only the items still open and shows a finished item as done, without its button', async () => {
    const onAllDone = vi.fn()
    render(
      <ConnectionRequiredCard
        requirements={twoKeys()}
        surface="start"
        agentId="agent-1"
        onAllDone={onAllDone}
      />,
    )
    const [confluenceRow, jiraRow] = screen.getAllByRole('listitem')

    readiness.get.mockResolvedValue(ready('srv-2'))
    await userEvent.click(within(jiraRow).getByRole('button', { name: 'Jira 연결하기' }))
    await userEvent.click(await screen.findByRole('button', { name: '내 계정 연결' }))
    await waitFor(() => expect(readiness.get).toHaveBeenCalledTimes(1))

    expect(
      await screen.findByRole('heading', { name: '연결이 필요한 도구가 1개 있어요' }),
    ).toBeVisible()
    expect(jiraRow).toHaveTextContent('Jira 연결을 마쳤어요')
    expect(within(jiraRow).queryByRole('button')).toBeNull()
    expect(confluenceRow).toHaveTextContent('Confluence 연결이 필요해요')
    expect(within(confluenceRow).getByRole('button', { name: 'Confluence 연결하기' })).toBeEnabled()
    expect(onAllDone).not.toHaveBeenCalled()

    readiness.get.mockResolvedValue(ready('srv-1', 'srv-2'))
    await userEvent.click(
      within(confluenceRow).getByRole('button', { name: 'Confluence 연결하기' }),
    )
    await userEvent.click(await screen.findByRole('button', { name: '내 계정 연결' }))
    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
    expect(screen.getByRole('heading', { name: '필요한 연결을 모두 마쳤어요' })).toBeVisible()
  })

  it('offers the button again when readiness still misses the item the user just finished', async () => {
    render(<ConnectionRequiredCard requirements={twoKeys()} surface="start" agentId="agent-1" />)
    const [, jiraRow] = screen.getAllByRole('listitem')

    readiness.get.mockResolvedValue(notConnected('srv-1', 'srv-2'))
    await userEvent.click(within(jiraRow).getByRole('button', { name: 'Jira 연결하기' }))
    await userEvent.click(await screen.findByRole('button', { name: '내 계정 연결' }))
    await waitFor(() => expect(readiness.get).toHaveBeenCalledTimes(1))

    expect(
      await screen.findByText('아직 연결되지 않았어요. 연결 설정을 저장했는지 확인해 주세요.'),
    ).toBeVisible()
    expect(screen.getByRole('heading', { name: '연결이 필요한 도구가 2개 있어요' })).toBeVisible()
    expect(jiraRow).toHaveTextContent('Jira 연결이 필요해요')
    expect(within(jiraRow).getByRole('button', { name: 'Jira 연결하기' })).toBeEnabled()
  })

  it('keeps keyboard focus in the card when a finished item loses its button', async () => {
    render(
      <>
        <Dialog>
          <DialogTrigger>다른 창 열기</DialogTrigger>
          <DialogContent>
            <DialogTitle>다른 창</DialogTitle>
            <DialogClose>다른 창 닫기</DialogClose>
          </DialogContent>
        </Dialog>
        <ConnectionRequiredCard requirements={twoKeys()} surface="start" agentId="agent-1" />
      </>,
    )
    await userEvent.click(screen.getByRole('button', { name: '다른 창 열기' }))
    await userEvent.click(await screen.findByRole('button', { name: '다른 창 닫기' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    const [confluenceRow, jiraRow] = screen.getAllByRole('listitem')

    readiness.get.mockResolvedValue(ready('srv-2'))
    await userEvent.click(within(jiraRow).getByRole('button', { name: 'Jira 연결하기' }))
    await userEvent.click(await screen.findByRole('button', { name: '내 계정 연결' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    await waitFor(() => expect(within(jiraRow).queryByRole('button')).toBeNull())
    await waitFor(() =>
      expect(
        within(confluenceRow).getByRole('button', { name: 'Confluence 연결하기' }),
      ).toHaveFocus(),
    )

    readiness.get.mockResolvedValue(ready('srv-1', 'srv-2'))
    await userEvent.keyboard('{Enter}')
    await userEvent.click(await screen.findByRole('button', { name: '내 계정 연결' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    await waitFor(() => expect(within(confluenceRow).queryByRole('button')).toBeNull())
    await waitFor(() => expect(confluenceRow).toHaveFocus())
  })
})

describe('in-run buttons (1-A10b)', () => {
  it('maps skip and cancel, and retries on recheck only when connected', async () => {
    const onSkip = vi.fn()
    const onCancel = vi.fn()
    const onAllDone = vi.fn()
    render(
      <ConnectionRequiredCard
        requirements={[req({ phase: 'in_run' })]}
        surface="inrun"
        agentId="agent-1"
        onSkip={onSkip}
        onCancel={onCancel}
        onAllDone={onAllDone}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: '연결 없이 계속' }))
    expect(onSkip).toHaveBeenCalledTimes(1)
    await userEvent.click(screen.getByRole('button', { name: '작업 취소' }))
    expect(onCancel).toHaveBeenCalledTimes(1)

    await userEvent.click(screen.getByRole('button', { name: 'Confluence 연결하기' }))
    await screen.findByRole('dialog')
    await userEvent.keyboard('{Escape}')
    expect(screen.getByRole('status')).toHaveTextContent(
      '연결 대화상자를 닫았어요. 다시 연결하거나 작업을 취소할 수 있어요.',
    )

    readiness.get.mockResolvedValue(ready())
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    expect(
      await screen.findByText('아직 연결되지 않았어요. 연결 설정을 저장했는지 확인해 주세요.'),
    ).toBeInTheDocument()
    expect(onAllDone).not.toHaveBeenCalled()

    readiness.get.mockResolvedValue(ready('srv-1'))
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
  })
})

describe('items without a resource id (decision 2)', () => {
  it('re-runs through onRecheck instead of matching readiness by name', async () => {
    const onRecheck = vi.fn()
    const onAllDone = vi.fn()
    const owner = req(
      { reason: 'owner_repair', fixable_by: 'owner' },
      { kind: 'notify_owner', owner_has_credential: true },
      { id: null, name: 'Confluence' },
    )
    readiness.get.mockResolvedValue({
      overall: 'ready',
      items: [
        { kind: 'mcp_server', id: 'srv-1', name: 'Confluence', required: true, result: 'ready' },
      ],
    })
    render(
      <ConnectionRequiredCard
        requirements={[owner]}
        surface="start"
        agentId="agent-1"
        onRecheck={onRecheck}
        onAllDone={onAllDone}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    await waitFor(() => expect(onRecheck).toHaveBeenCalledTimes(1))
    expect(onAllDone).not.toHaveBeenCalled()
  })
})

describe('transient', () => {
  it('retries through onRetry', async () => {
    const onRetry = vi.fn()
    render(
      <ConnectionRequiredCard
        requirements={[req({ reason: 'transient' }, { kind: 'none' })]}
        surface="failed"
        agentId="agent-1"
        onRetry={onRetry}
        onCancel={vi.fn()}
      />,
    )
    expect(
      screen.getByText('로그인은 다시 하지 않아도 돼요. 잠시 뒤에 ‘다시 시도’를 눌러 주세요.'),
    ).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '다시 시도' }))
    expect(onRetry).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('status')).toHaveTextContent('다시 시도할게요.')
  })
})

describe('api key (1-A17)', () => {
  it('opens the registration form with the warning, then counts the saved key', async () => {
    const onAllDone = vi.fn()
    credentials.listTypes.mockResolvedValue([
      {
        key: 'jira_api',
        display_name: 'Jira API',
        category: 'api',
        extends: [],
        properties: [
          { name: 'api_key', display_name: 'API Key', kind: 'password', required: true },
        ],
        has_test: false,
        has_oauth: false,
      },
    ])
    credentials.create.mockResolvedValue({ id: 'c-new' })
    const key = req(
      { reason: 'expired' },
      { kind: 'api_key', credential_id: 'c-old', definition_key: 'jira_api' },
      { id: 'tool-1', type: 'tool', name: 'Jira' },
    )
    readiness.get.mockResolvedValue({
      overall: 'ready',
      items: [{ kind: 'tool', id: 'tool-1', name: 'Jira', required: true, result: 'ready' }],
    })
    render(
      <ConnectionRequiredCard
        requirements={[key]}
        surface="start"
        agentId="agent-1"
        onAllDone={onAllDone}
      />,
    )
    expect(screen.getByText('Jira 키를 다시 등록해 주세요')).toBeInTheDocument()
    expect(screen.getByText('키는 채팅에 붙여 넣지 마세요.')).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: '키 등록하기' }))

    expect(
      within(await screen.findByRole('dialog')).getByText('키는 채팅에 붙여 넣지 마세요.'),
    ).toBeInTheDocument()
    expect(screen.queryByText('내 자격증명')).not.toBeInTheDocument()
    fireEvent.change(screen.getByLabelText(/API Key/), { target: { value: 'secret-value' } })
    await userEvent.click(await screen.findByRole('button', { name: '자격증명 저장' }))

    await waitFor(() => expect(bindings.bind).toHaveBeenCalledWith('tool', 'tool-1', 'c-new'))
    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
    expect(credentials.create).toHaveBeenCalledWith(
      expect.objectContaining({ definition_key: 'jira_api', is_shared: false }),
    )
  })
})

describe('shared key of the owner (C05, S10, 1-A17, 2-A10)', () => {
  const version = '2026-12-26T01:02:03.123456'
  const jiraType = {
    key: 'jira_api',
    display_name: 'Jira API',
    category: 'api',
    extends: [],
    properties: [{ name: 'api_key', display_name: 'API Key', kind: 'password', required: true }],
    has_test: false,
    has_oauth: false,
  }
  const sharedKey = () =>
    req(
      { reason: 'expired' },
      { kind: 'api_key', credential_id: 'c-shared', definition_key: 'jira_api' },
      { id: 'tool-1', type: 'tool', name: 'Jira' },
    )

  beforeEach(() => {
    credentials.listTypes.mockResolvedValue([jiraType])
    credentials.get.mockResolvedValue({
      id: 'c-shared',
      name: 'Team Jira',
      updated_at: version,
      definition_key: 'jira_api',
      status: 'disabled',
      is_system: false,
    })
    credentials.update.mockResolvedValue({ id: 'c-shared', status: 'active' })
    tools.get.mockResolvedValue({
      id: 'tool-1',
      credential_mode: 'shared',
      credential_id: 'c-shared',
    })
    readiness.get.mockResolvedValue({
      overall: 'ready',
      items: [{ kind: 'tool', id: 'tool-1', name: 'Jira', required: true, result: 'ready' }],
    })
  })

  it('replaces the shared key in place after a confirmation and continues once', async () => {
    const onAllDone = vi.fn()
    render(
      <ConnectionRequiredCard
        requirements={[sharedKey()]}
        surface="start"
        agentId="agent-1"
        onAllDone={onAllDone}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: '키 등록하기' }))

    const dialog = await screen.findByRole('dialog', { name: 'Jira 공유 키 바꾸기' })
    expect(within(dialog).getByText(/모든 사람이 함께 써요/)).toBeInTheDocument()
    expect(within(dialog).getByText('키는 채팅에 붙여 넣지 마세요.')).toBeInTheDocument()
    fireEvent.change(await within(dialog).findByLabelText(/API Key/), {
      target: { value: 'new-secret' },
    })
    await userEvent.click(within(dialog).getByRole('button', { name: '키 바꾸기' }))
    expect(credentials.update).not.toHaveBeenCalled()
    const confirm = await screen.findByRole('alertdialog', { name: '공유 키를 바꿀까요?' })
    await userEvent.click(within(confirm).getByRole('button', { name: '바꾸기' }))

    await waitFor(() =>
      expect(credentials.update).toHaveBeenCalledWith(
        'c-shared',
        {
          data: { api_key: 'new-secret' },
          merge_data: true,
          status: 'active',
        },
        version,
      ),
    )
    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
    expect(credentials.create).not.toHaveBeenCalled()
    expect(bindings.bind).not.toHaveBeenCalled()
  })

  it('changes nothing and does not continue when the owner backs out of the confirmation', async () => {
    const onAllDone = vi.fn()
    render(
      <ConnectionRequiredCard
        requirements={[sharedKey()]}
        surface="start"
        agentId="agent-1"
        onAllDone={onAllDone}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: '키 등록하기' }))
    const dialog = await screen.findByRole('dialog', { name: 'Jira 공유 키 바꾸기' })
    fireEvent.change(await within(dialog).findByLabelText(/API Key/), {
      target: { value: 'new-secret' },
    })
    await userEvent.click(within(dialog).getByRole('button', { name: '키 바꾸기' }))
    const confirm = await screen.findByRole('alertdialog', { name: '공유 키를 바꿀까요?' })
    await userEvent.click(within(confirm).getByRole('button', { name: '취소' }))

    expect(credentials.update).not.toHaveBeenCalled()
    expect(credentials.create).not.toHaveBeenCalled()
    expect(onAllDone).not.toHaveBeenCalled()
  })

  it('does not continue when the key could not be replaced', async () => {
    credentials.update.mockRejectedValue(new Error('down'))
    const onAllDone = vi.fn()
    render(
      <ConnectionRequiredCard
        requirements={[sharedKey()]}
        surface="start"
        agentId="agent-1"
        onAllDone={onAllDone}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: '키 등록하기' }))
    const dialog = await screen.findByRole('dialog', { name: 'Jira 공유 키 바꾸기' })
    fireEvent.change(await within(dialog).findByLabelText(/API Key/), {
      target: { value: 'new-secret' },
    })
    await userEvent.click(within(dialog).getByRole('button', { name: '키 바꾸기' }))
    const confirm = await screen.findByRole('alertdialog', { name: '공유 키를 바꿀까요?' })
    await userEvent.click(within(confirm).getByRole('button', { name: '바꾸기' }))

    await waitFor(() => expect(credentials.update).toHaveBeenCalledTimes(1))
    expect(onAllDone).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog', { name: 'Jira 공유 키 바꾸기' })).toBeInTheDocument()
  })

  it('keeps registering and connecting a personal key for a per-user tool', async () => {
    tools.get.mockResolvedValue({ id: 'tool-1', credential_mode: 'per_user', credential_id: null })
    credentials.create.mockResolvedValue({ id: 'c-new' })
    const onAllDone = vi.fn()
    render(
      <ConnectionRequiredCard
        requirements={[sharedKey()]}
        surface="start"
        agentId="agent-1"
        onAllDone={onAllDone}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: '키 등록하기' }))
    fireEvent.change(await screen.findByLabelText(/API Key/), { target: { value: 'mine' } })
    await userEvent.click(await screen.findByRole('button', { name: '자격증명 저장' }))

    await waitFor(() => expect(bindings.bind).toHaveBeenCalledWith('tool', 'tool-1', 'c-new'))
    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
    expect(credentials.update).not.toHaveBeenCalled()
  })

  it('leaves a requester of a shared key to its owner', () => {
    const owner = req(
      { reason: 'owner_repair', fixable_by: 'owner' },
      { kind: 'notify_owner', owner_has_credential: true },
      { id: 'tool-1', type: 'tool', name: 'Jira' },
    )
    render(<ConnectionRequiredCard requirements={[owner]} surface="start" agentId="agent-1" />)
    expect(screen.queryByRole('button', { name: '키 등록하기' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '다시 확인' })).toBeInTheDocument()
    expect(tools.get).not.toHaveBeenCalled()
  })
})

describe('skipped card (1-A15)', () => {
  it('lists three skipped tools in one card, with a button only where the user can connect', async () => {
    const onCancel = vi.fn()
    const items = [
      req({ required: false }, { kind: 'binding' }, { id: 'srv-1', name: 'Confluence' }),
      req(
        { required: false, reason: 'transient' },
        { kind: 'none' },
        { id: 'srv-2', name: 'Jira' },
      ),
      req(
        { required: false, reason: 'owner_repair', fixable_by: 'owner' },
        { kind: 'notify_owner' },
        { id: null, name: 'Slack' },
      ),
    ]
    render(
      <ConnectionRequiredCard
        requirements={items}
        surface="skipped"
        agentId="agent-1"
        onCancel={onCancel}
      />,
    )
    expect(screen.getAllByRole('region')).toHaveLength(1)
    expect(screen.getByText('일부 도구 없이 답했어요')).toBeInTheDocument()
    expect(screen.getByText('연결하면 다음 요청부터 함께 쓸게요.')).toBeInTheDocument()
    const rows = screen.getAllByRole('listitem')
    expect(rows).toHaveLength(3)
    expect(rows[1]).toHaveTextContent('Jira: 잠시 연결할 수 없어 빼고 답했어요')
    expect(rows[2]).toHaveTextContent('Slack: 소유자가 다시 연결해야 해요')
    expect(screen.getAllByRole('button')).toHaveLength(1)
    expect(within(rows[0]).getByRole('button', { name: 'Confluence 연결하기' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '작업 취소' })).not.toBeInTheDocument()
  })

  it('marks a skipped tool connected without re-running anything', async () => {
    const onAllDone = vi.fn()
    credentials.list.mockResolvedValue([
      {
        id: 'c-9',
        name: '내 Confluence',
        definition_key: 'mcp_oauth2',
        status: 'active',
        is_system: false,
      },
    ])
    render(
      <ConnectionRequiredCard
        requirements={[req({ required: false })]}
        surface="skipped"
        agentId="agent-1"
        onAllDone={onAllDone}
      />,
    )
    expect(screen.getByText('Confluence 연결 없이 답했어요')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Confluence 연결하기' }))
    await userEvent.click(await screen.findByRole('button', { name: '내 Confluence 연결' }))
    expect(await screen.findByText('다음 요청부터 함께 쓸게요.')).toBeInTheDocument()
    expect(screen.getAllByText('Confluence 연결을 마쳤어요').length).toBeGreaterThan(0)
    expect(onAllDone).not.toHaveBeenCalled()
    expect(readiness.get).not.toHaveBeenCalled()
  })
})

describe('closed window on a card without 작업 취소', () => {
  it('names only connecting again when the sign-in window closes on the skipped card', async () => {
    render(
      <ConnectionRequiredCard
        requirements={[oauthItem({ required: false })]}
        surface="skipped"
        agentId="agent-1"
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: 'Confluence 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    popup.closed = true
    expect(
      await screen.findByText(
        '로그인 창이 닫혔어요. 다시 연결할 수 있어요.',
        {},
        { timeout: 3000 },
      ),
    ).toBeInTheDocument()
    expect(screen.queryByText(/작업을 취소/)).toBeNull()
    expect(screen.queryByRole('button', { name: '작업 취소' })).toBeNull()
  })

  it('names only connecting again when the dialog closes on a card that does not continue', async () => {
    render(
      <ConnectionRequiredCard
        requirements={[req({}, { kind: 'binding' })]}
        surface="noContinue"
        agentId="agent-1"
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: 'Confluence 연결하기' }))
    await screen.findByRole('dialog')
    await userEvent.keyboard('{Escape}')
    expect(screen.getByRole('status')).toHaveTextContent(
      '연결 대화상자를 닫았어요. 다시 연결할 수 있어요.',
    )
    expect(screen.queryByRole('button', { name: '작업 취소' })).toBeNull()
  })

  it('keeps the spec copy where the card offers 작업 취소', async () => {
    render(
      <ConnectionRequiredCard
        requirements={[req({}, { kind: 'binding' })]}
        surface="noContinue"
        agentId="agent-1"
        onCancel={vi.fn()}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: 'Confluence 연결하기' }))
    await screen.findByRole('dialog')
    await userEvent.keyboard('{Escape}')
    expect(screen.getByRole('status')).toHaveTextContent(
      '연결 대화상자를 닫았어요. 다시 연결하거나 작업을 취소할 수 있어요.',
    )
    expect(screen.getByRole('button', { name: '작업 취소' })).toBeInTheDocument()
  })
})

describe('finished connection on a card that does not continue', () => {
  it('says the connection is done, asks for the request again, and stops offering the connect button', async () => {
    render(
      <ConnectionRequiredCard
        requirements={[oauthItem({ phase: 'in_run' })]}
        surface="noContinue"
        agentId={null}
      />,
    )
    expect(screen.getByRole('region', { name: 'Confluence 연결이 필요해요' })).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: 'Confluence 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth('cred-1')

    const done = await screen.findByRole('region', { name: 'Confluence 연결을 마쳤어요' })
    expect(within(done).getByText('다시 요청해 주세요.')).toBeVisible()
    expect(within(done).queryByText(/계정을 연결한 뒤/)).toBeNull()
    expect(within(done).queryByRole('button')).toBeNull()
    expect(within(done).getByRole('status')).toHaveTextContent('다시 요청해 주세요.')
    await waitFor(() => expect(done).toHaveFocus())
    expect(readiness.get).not.toHaveBeenCalled()
  })

  it('says every connection is done once the last item of several finishes, and keeps focus on the card', async () => {
    const jira = oauthItem({}, { credential_id: 'cred-2' }, { id: 'srv-2', name: 'Jira' })
    render(
      <ConnectionRequiredCard
        requirements={[oauthItem(), jira]}
        surface="noContinue"
        agentId="agent-1"
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: 'Confluence 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth('cred-1')
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: 'Confluence 연결하기' })).toBeNull(),
    )
    expect(screen.getByRole('region', { name: '연결이 필요한 도구가 1개 있어요' })).toBeVisible()

    await userEvent.click(screen.getByRole('button', { name: 'Jira 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth('cred-2')

    const done = await screen.findByRole('region', { name: '필요한 연결을 모두 마쳤어요' })
    expect(within(done).getByRole('status')).toHaveTextContent('다시 요청해 주세요.')
    expect(within(done).queryByRole('button')).toBeNull()
    await waitFor(() => expect(done).toHaveFocus())
  })

  it('keeps waiting for a second item that shares the first one’s name', async () => {
    const twin = oauthItem({}, { credential_id: 'cred-2' }, { id: 'srv-2' })
    render(
      <ConnectionRequiredCard
        requirements={[oauthItem(), twin]}
        surface="noContinue"
        agentId="agent-1"
      />,
    )
    const [firstRow] = screen.getAllByRole('listitem')
    await userEvent.click(within(firstRow).getByRole('button', { name: 'Confluence 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth('cred-1')

    await waitFor(() => expect(firstRow).toHaveTextContent('Confluence 연결을 마쳤어요'))
    expect(screen.getByRole('region', { name: '연결이 필요한 도구가 1개 있어요' })).toBeVisible()
    expect(screen.queryByRole('region', { name: '필요한 연결을 모두 마쳤어요' })).toBeNull()
    const [, secondRow] = screen.getAllByRole('listitem')
    expect(within(secondRow).getByRole('button', { name: 'Confluence 연결하기' })).toBeEnabled()
  })

  it('keeps waiting for a second item of the same server that needs another credential', async () => {
    const other = oauthItem({}, { credential_id: 'cred-2' })
    render(
      <ConnectionRequiredCard
        requirements={[oauthItem(), other]}
        surface="noContinue"
        agentId="agent-1"
      />,
    )
    const [firstRow] = screen.getAllByRole('listitem')
    await userEvent.click(within(firstRow).getByRole('button', { name: 'Confluence 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth('cred-1')

    await waitFor(() => expect(firstRow).toHaveTextContent('Confluence 연결을 마쳤어요'))
    expect(screen.queryByRole('region', { name: '필요한 연결을 모두 마쳤어요' })).toBeNull()
    const [, secondRow] = screen.getAllByRole('listitem')
    expect(within(secondRow).getByRole('button', { name: 'Confluence 연결하기' })).toBeEnabled()
  })

  it('asks for a different connection the card is given after the first one finished', async () => {
    const { rerender } = render(
      <ConnectionRequiredCard requirements={[oauthItem()]} surface="noContinue" agentId={null} />,
    )
    await userEvent.click(screen.getByRole('button', { name: 'Confluence 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth('cred-1')
    await screen.findByRole('region', { name: 'Confluence 연결을 마쳤어요' })

    const jira = oauthItem({}, { credential_id: 'cred-2' }, { id: 'srv-2', name: 'Jira' })
    rerender(<ConnectionRequiredCard requirements={[jira]} surface="noContinue" agentId={null} />)
    expect(screen.getByRole('region', { name: 'Jira 연결이 필요해요' })).toBeVisible()
    expect(screen.queryByRole('region', { name: 'Jira 연결을 마쳤어요' })).toBeNull()
  })

  it('offers the connect button again when an MCP app is refused for another server', async () => {
    const { rerender } = render(
      <McpAppConnectionFallback requirements={[oauthItem()]}>
        <p>app</p>
      </McpAppConnectionFallback>,
    )
    await userEvent.click(screen.getByRole('button', { name: 'Confluence 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth('cred-1')
    await screen.findByRole('region', { name: 'Confluence 연결을 마쳤어요' })

    const jira = oauthItem({}, { credential_id: 'cred-2' }, { id: 'srv-2', name: 'Jira' })
    rerender(
      <McpAppConnectionFallback requirements={[jira]}>
        <p>app</p>
      </McpAppConnectionFallback>,
    )
    const card = screen.getByRole('region', { name: 'Jira 연결이 필요해요' })
    expect(within(card).getByRole('button', { name: 'Jira 연결하기' })).toBeEnabled()
  })

  describe('an MCP app refused again (C17)', () => {
    const app = (requirements: readonly ReturnType<typeof oauthItem>[]) => (
      <McpAppConnectionFallback requirements={requirements}>
        <p>app</p>
      </McpAppConnectionFallback>
    )
    async function finishConfluence() {
      await userEvent.click(screen.getByRole('button', { name: 'Confluence 연결하기' }))
      await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
      completeOAuth('cred-1')
      await screen.findByRole('region', { name: 'Confluence 연결을 마쳤어요' })
    }

    it('offers the button again when the same server refuses the same call again', async () => {
      const { rerender } = render(app([oauthItem()]))
      await finishConfluence()
      rerender(app([oauthItem()]))
      const card = screen.getByRole('region', { name: 'Confluence 연결이 필요해요' })
      expect(within(card).getByRole('button', { name: 'Confluence 연결하기' })).toBeEnabled()
    })

    it('keeps an open key dialog and the typed key when the same refusal arrives again', async () => {
      credentials.listTypes.mockResolvedValue([
        {
          key: 'jira_api',
          display_name: 'Jira API',
          category: 'api',
          extends: [],
          properties: [
            { name: 'api_key', display_name: 'API Key', kind: 'password', required: true },
          ],
          has_test: false,
          has_oauth: false,
        },
      ])
      credentials.create.mockResolvedValue({ id: 'c-new' })
      const key = () =>
        req(
          { reason: 'expired' },
          { kind: 'api_key', credential_id: 'c-old', definition_key: 'jira_api' },
          { id: 'tool-1', type: 'tool', name: 'Jira' },
        )
      const { rerender } = render(app([key()]))
      await userEvent.click(screen.getByRole('button', { name: '키 등록하기' }))
      const dialog = await screen.findByRole('dialog')
      fireEvent.change(await within(dialog).findByLabelText(/API Key/), {
        target: { value: 'half-typed' },
      })

      rerender(app([key()]))
      rerender(app([key()]))
      expect(screen.getByRole('dialog')).toBe(dialog)
      expect(within(dialog).getByLabelText(/API Key/)).toHaveValue('half-typed')
      await userEvent.click(within(dialog).getByRole('button', { name: '자격증명 저장' }))
      await waitFor(() => expect(bindings.bind).toHaveBeenCalledWith('tool', 'tool-1', 'c-new'))
      expect(credentials.create).toHaveBeenCalledWith(
        expect.objectContaining({ definition_key: 'jira_api', data: { api_key: 'half-typed' } }),
      )
    })

    it('keeps the finished mark when the same refusal is only drawn again', async () => {
      const refusal = [oauthItem()]
      const { rerender } = render(app(refusal))
      await finishConfluence()
      rerender(app(refusal))
      expect(screen.getByRole('region', { name: 'Confluence 연결을 마쳤어요' })).toBeVisible()
      expect(screen.queryByRole('button', { name: 'Confluence 연결하기' })).toBeNull()
    })

    it('offers the button again for the one item of two that is refused again', async () => {
      const jira = oauthItem({}, { credential_id: 'cred-2' }, { id: 'srv-2', name: 'Jira' })
      const { rerender } = render(app([oauthItem(), jira]))
      const [confluenceRow] = screen.getAllByRole('listitem')
      await userEvent.click(
        within(confluenceRow).getByRole('button', { name: 'Confluence 연결하기' }),
      )
      await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
      completeOAuth('cred-1')
      await waitFor(() => expect(confluenceRow).toHaveTextContent('Confluence 연결을 마쳤어요'))

      rerender(app([oauthItem()]))
      const card = screen.getByRole('region', { name: 'Confluence 연결이 필요해요' })
      expect(within(card).getByRole('button', { name: 'Confluence 연결하기' })).toBeEnabled()
    })

    it('offers the button again on a finished item when both items are refused again', async () => {
      const jira = () => oauthItem({}, { credential_id: 'cred-2' }, { id: 'srv-2', name: 'Jira' })
      const { rerender } = render(app([oauthItem(), jira()]))
      const [confluenceRow] = screen.getAllByRole('listitem')
      await userEvent.click(
        within(confluenceRow).getByRole('button', { name: 'Confluence 연결하기' }),
      )
      await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
      completeOAuth('cred-1')
      await waitFor(() => expect(confluenceRow).toHaveTextContent('Confluence 연결을 마쳤어요'))

      rerender(app([oauthItem(), jira()]))
      const [again] = screen.getAllByRole('listitem')
      expect(again).not.toHaveTextContent('Confluence 연결을 마쳤어요')
      expect(within(again).getByRole('button', { name: 'Confluence 연결하기' })).toBeEnabled()
    })
  })

  it('marks a finished item of several as done and keeps the button of the other', async () => {
    const jira = oauthItem({}, { credential_id: 'cred-2' }, { id: 'srv-2', name: 'Jira' })
    render(
      <ConnectionRequiredCard
        requirements={[oauthItem(), jira]}
        surface="noContinue"
        agentId="agent-1"
      />,
    )
    const [confluenceRow] = screen.getAllByRole('listitem')
    await userEvent.click(
      within(confluenceRow).getByRole('button', { name: 'Confluence 연결하기' }),
    )
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth('cred-1')

    await waitFor(() => expect(confluenceRow).toHaveTextContent('Confluence 연결을 마쳤어요'))
    expect(within(confluenceRow).queryByRole('button')).toBeNull()
    const [, jiraRow] = screen.getAllByRole('listitem')
    expect(within(jiraRow).getByRole('button', { name: 'Jira 연결하기' })).toBeEnabled()
  })
})

describe('long names and touch targets', () => {
  const longName = 'acme_confluence_search_production_index'

  it('keeps a long unbroken name inside the card and its buttons', () => {
    render(
      <ConnectionRequiredCard
        requirements={[oauthItem({}, {}, { name: longName })]}
        surface="start"
        agentId="agent-1"
        onCancel={vi.fn()}
      />,
    )
    const title = screen.getByRole('heading', { name: `${longName} 연결이 필요해요` })
    expect(title).toHaveClass('min-w-0', 'break-keep')
    expect(screen.getByRole('region', { name: `${longName} 연결이 필요해요` })).toHaveClass(
      'wrap-anywhere',
    )
    for (const name of [`${longName} 연결하기`, '작업 취소']) {
      expect(screen.getByRole('button', { name })).toHaveClass(
        'max-w-full',
        'break-keep',
        'pointer-coarse:min-h-11',
      )
    }
  })

  it('lets the button of a row move under its text before Korean words break', () => {
    render(
      <ConnectionRequiredCard
        requirements={[oauthItem(), oauthItem({}, {}, { id: 'srv-2', name: longName })]}
        surface="start"
        agentId="agent-1"
      />,
    )
    for (const row of screen.getAllByRole('listitem')) {
      const [text] = row.children
      expect(text).toHaveClass('min-w-0', 'flex-1', 'basis-40', 'break-keep', 'break-words')
    }
  })

  it('bounds a long sent text that was not restored and keeps its copy button touch-sized', () => {
    const sent = '지난주 회의록 요약해 줘\n'.repeat(40)
    render(
      <ConnectionRequiredCard
        requirements={[req()]}
        surface="start"
        agentId="agent-1"
        restored={{ kind: 'textNotRestored', text: sent, hadAttachments: false }}
      />,
    )
    const text = screen.getByText((_, element) => element?.textContent === sent, {
      selector: 'p',
    })
    expect(text).toHaveClass('max-h-24', 'overflow-auto', 'whitespace-pre-wrap', 'wrap-anywhere')
    expect(screen.getByRole('button', { name: '보낸 글 복사' })).toHaveClass(
      'pointer-coarse:min-h-11',
    )
  })
})

describe('api key warning on the card (copy-5)', () => {
  it('shows the warning once, under the list, when one of several items needs a key', () => {
    const key = req(
      {},
      { kind: 'api_key', definition_key: 'jira_api' },
      { id: 'tool-1', type: 'tool', name: 'Jira' },
    )
    render(<ConnectionRequiredCard requirements={[req(), key]} surface="start" agentId="agent-1" />)
    expect(screen.getAllByText('키는 채팅에 붙여 넣지 마세요.')).toHaveLength(1)
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('does not warn on a card without a key item', () => {
    render(<ConnectionRequiredCard requirements={[req()]} surface="start" agentId="agent-1" />)
    expect(screen.queryByText('키는 채팅에 붙여 넣지 마세요.')).toBeNull()
  })
})

describe('readiness of a viewer without config access (cross-readiness-hidden-ready-items)', () => {
  it('continues once the connected item is only counted as ready', async () => {
    const onAllDone = vi.fn()
    render(
      <ConnectionRequiredCard
        requirements={[oauthItem({ reason: 'expired' })]}
        surface="start"
        agentId="agent-1"
        onAllDone={onAllDone}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: '다시 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    readiness.get.mockResolvedValue(countedReady)
    completeOAuth('cred-1')
    expect(await screen.findByText('연결됐어요. 이어서 진행할게요.')).toBeInTheDocument()
    expect(onAllDone).toHaveBeenCalledTimes(1)
  })
})

describe('recheck that cannot verify (inrun-recheck-unverified-retry)', () => {
  it('does not re-run a scope upgrade whose window was closed without consent', async () => {
    const onRecheck = vi.fn()
    const scope = oauthItem({ reason: 'scope_upgrade', phase: 'in_run' }, { scope: 'read:page' })
    render(
      <ConnectionRequiredCard
        requirements={[scope]}
        surface="inrun"
        agentId="agent-1"
        onRecheck={onRecheck}
        onCancel={vi.fn()}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: '권한 허용하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    popup.closed = true
    await screen.findByText(
      '로그인 창이 닫혔어요. 다시 연결하거나 작업을 취소할 수 있어요.',
      {},
      { timeout: 3000 },
    )
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    expect(
      await screen.findByText(
        '아직 연결되지 않았어요. 연결 창에서 마지막 단계까지 마쳤는지 확인해 주세요.',
      ),
    ).toBeInTheDocument()
    expect(onRecheck).not.toHaveBeenCalled()
  })

  it('says the check is unavailable when readiness cannot be read, without re-running', async () => {
    const onRecheck = vi.fn()
    const onAllDone = vi.fn()
    readiness.get.mockRejectedValue(new Error('503'))
    render(
      <ConnectionRequiredCard
        requirements={[req()]}
        surface="start"
        agentId="agent-1"
        initiallyAttempted
        onRecheck={onRecheck}
        onAllDone={onAllDone}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    expect(
      await screen.findByText(
        '지금은 연결을 확인하지 못했어요. 잠시 뒤에 ‘다시 확인’을 눌러 주세요.',
      ),
    ).toBeInTheDocument()
    expect(onRecheck).not.toHaveBeenCalled()
    expect(onAllDone).not.toHaveBeenCalled()
  })
})

describe('initial status (start-status-override-hides-progress)', () => {
  it('lets popup and check statuses replace the status the card was shown with', async () => {
    open.mockReturnValueOnce(null)
    const check = Promise.withResolvers<AgentReadiness>()
    render(
      <ConnectionRequiredCard
        requirements={[oauthItem()]}
        surface="start"
        agentId="agent-1"
        initialStatus="checkFailedOauth"
        initiallyAttempted
      />,
    )
    expect(screen.getByRole('status')).toHaveTextContent(
      '아직 연결되지 않았어요. 연결 창에서 마지막 단계까지 마쳤는지 확인해 주세요.',
    )
    await userEvent.click(screen.getByRole('button', { name: 'Confluence 연결하기' }))
    expect(screen.getByRole('status')).toHaveTextContent('로그인 창이 차단됐어요.')

    readiness.get.mockReturnValue(check.promise)
    const recheck = screen.getByRole('button', { name: '다시 확인' })
    await userEvent.click(recheck)
    expect(screen.getByRole('status')).toHaveTextContent('연결을 확인하고 있어요.')
    expect(recheck).toBeDisabled()
    await act(async () => check.resolve(ready('srv-1')))
  })
})

describe('re-asked card (copy-1)', () => {
  it('offers "다시 확인" from the start when the card follows an attempt', () => {
    render(
      <ConnectionRequiredCard
        requirements={[oauthItem()]}
        surface="inrun"
        agentId="agent-1"
        initiallyAttempted
      />,
    )
    expect(screen.getByRole('button', { name: '다시 확인' })).toBeInTheDocument()
  })
})

describe('one OAuth window per card (inrun-shared-popup-stale-watcher)', () => {
  it('stops the first item when a second one starts, so its window closing says nothing', async () => {
    const first = oauthItem({ reason: 'expired' }, { credential_id: 'cred-a' }, { id: 'srv-1' })
    const second = oauthItem(
      { reason: 'expired' },
      { credential_id: 'cred-b' },
      { id: 'srv-2', name: 'Jira' },
    )
    render(
      <ConnectionRequiredCard requirements={[first, second]} surface="inrun" agentId="agent-1" />,
    )
    const [rowA, rowB] = screen.getAllByRole('listitem')
    const buttonA = within(rowA).getByRole('button', { name: '다시 연결하기' })
    await userEvent.click(buttonA)
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    expect(buttonA.querySelector('.animate-spin')).not.toBeNull()

    await userEvent.click(within(rowB).getByRole('button', { name: '다시 연결하기' }))
    await waitFor(() => expect(credentials.startOAuth2).toHaveBeenCalledTimes(2))
    expect(buttonA.querySelector('.animate-spin')).toBeNull()

    readiness.get.mockResolvedValue(ready('srv-2'))
    completeOAuth('cred-b')
    await waitFor(() => expect(readiness.get).toHaveBeenCalledTimes(1))
    popup.closed = true
    await act(() => new Promise((resolve) => setTimeout(resolve, 1300)))
    expect(screen.queryByText(/로그인 창이 닫혔어요/)).toBeNull()
  })

  it('keeps the first sign-in when the second item’s window is blocked', async () => {
    const first = oauthItem({ reason: 'expired' }, { credential_id: 'cred-a' }, { id: 'srv-1' })
    const second = oauthItem(
      { reason: 'expired' },
      { credential_id: 'cred-b' },
      { id: 'srv-2', name: 'Jira' },
    )
    const onAllDone = vi.fn()
    render(
      <ConnectionRequiredCard
        requirements={[first, second]}
        surface="inrun"
        agentId="agent-1"
        onAllDone={onAllDone}
      />,
    )
    const [rowA, rowB] = screen.getAllByRole('listitem')
    await userEvent.click(within(rowA).getByRole('button', { name: '다시 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')

    open.mockReturnValueOnce(null)
    await userEvent.click(within(rowB).getByRole('button', { name: '다시 연결하기' }))
    await screen.findByText(/로그인 창이 차단됐어요/)
    expect(credentials.startOAuth2).toHaveBeenCalledTimes(1)

    readiness.get.mockResolvedValue(ready('srv-1'))
    completeOAuth('cred-a')
    await waitFor(() => expect(readiness.get).toHaveBeenCalledTimes(1))
  })

  it('starts one sign-in for a quick double click', async () => {
    render(<ConnectionRequiredCard requirements={[oauthItem()]} surface="start" agentId="a" />)
    const button = screen.getByRole('button', { name: 'Confluence 연결하기' })
    fireEvent.click(button)
    fireEvent.click(button)
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    expect(credentials.startOAuth2).toHaveBeenCalledTimes(1)
    expect(open).toHaveBeenCalledTimes(1)
  })
})

describe('binding definition from readiness (inrun-binding-no-definition-filter)', () => {
  it('lists only credentials of the readiness definition when the item has none', async () => {
    credentials.list.mockResolvedValue([
      {
        id: 'c-1',
        name: '내 Slack',
        definition_key: 'http_bearer',
        status: 'active',
        is_system: false,
      },
      {
        id: 'c-2',
        name: '내 Google',
        definition_key: 'google_oauth',
        status: 'active',
        is_system: false,
      },
    ])
    readiness.get.mockResolvedValue({
      overall: 'needs_connection',
      items: [
        {
          kind: 'mcp_server',
          id: 'srv-slack',
          name: 'Slack',
          required: true,
          result: 'connect_by_me',
          credential: { mode: 'per_user', status: 'missing', definition_key: 'http_bearer' },
        },
      ],
    })
    const slack = req(
      { phase: 'in_run' },
      { kind: 'binding', definition_key: null },
      { id: 'srv-slack', name: 'Slack' },
    )
    render(<ConnectionRequiredCard requirements={[slack]} surface="inrun" agentId="agent-1" />)
    await userEvent.click(screen.getByRole('button', { name: 'Slack 연결하기' }))
    expect(await screen.findByRole('button', { name: '내 Slack 연결' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '내 Google 연결' })).toBeNull()
    expect(screen.getByText('연결 대화상자에서 연결을 마쳐 주세요.')).toBeInTheDocument()
  })
})
