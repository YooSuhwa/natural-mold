import { toast } from 'sonner'

import { CredentialBindingDialog } from '@/components/readiness/credential-binding-dialog'
import { ApiError } from '@/lib/api/client'
import { render, screen, userEvent, waitFor } from '../../test-utils'

const bindings = vi.hoisted(() => ({ bind: vi.fn(), list: vi.fn(), unbind: vi.fn() }))
const credentials = vi.hoisted(() => ({
  list: vi.fn(),
  listTypes: vi.fn(),
  create: vi.fn(),
  startOAuth2: vi.fn(),
}))
vi.mock('@/lib/api/credential-bindings', () => ({ credentialBindingsApi: bindings }))
vi.mock('@/lib/api/credentials', () => ({ credentialsApi: credentials, systemCredentialsApi: {} }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const keyTarget = {
  resourceType: 'tool' as const,
  resourceId: 'tool-1',
  resourceName: 'Jira',
  definitionKey: 'jira_api',
}

const oauthTarget = {
  resourceType: 'mcp_server' as const,
  resourceId: 'srv-1',
  resourceName: 'Slack',
  definitionKey: 'mcp_oauth2',
}

const types = [
  {
    key: 'jira_api',
    display_name: 'Jira API',
    category: 'api',
    extends: [],
    properties: [],
    has_test: false,
    has_oauth: false,
  },
  {
    key: 'mcp_oauth2',
    display_name: 'MCP OAuth',
    category: 'oauth',
    extends: [],
    properties: [],
    has_test: false,
    has_oauth: true,
  },
]

function key(id: string, status: string, definition = 'jira_api') {
  return { id, name: `Key ${id}`, definition_key: definition, status, is_system: false }
}

function renderDialog(target = keyTarget) {
  const onConnected = vi.fn()
  render(
    <CredentialBindingDialog
      open
      onOpenChange={vi.fn()}
      target={target}
      onConnected={onConnected}
    />,
  )
  return { onConnected }
}

describe('CredentialBindingDialog usable keys (C16)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    credentials.listTypes.mockResolvedValue(types)
    bindings.bind.mockResolvedValue({ id: 'b-1' })
  })

  it('offers only keys the run can use', async () => {
    credentials.list.mockResolvedValue([
      key('on', 'active'),
      key('off', 'disabled'),
      key('old', 'expired'),
      key('sign', 'auth_needed'),
    ])
    renderDialog()

    expect(await screen.findByRole('button', { name: 'Key on 연결' })).toBeEnabled()
    for (const name of ['Key off 연결', 'Key old 연결', 'Key sign 연결']) {
      expect(screen.getByRole('button', { name })).toBeDisabled()
    }
    expect(screen.getAllByText(/지금 쓸 수 없는 자격증명이에요/)).toHaveLength(3)
  })

  it('points each unusable key to an action the Credentials screen offers for it', async () => {
    credentials.list.mockResolvedValue([
      key('off', 'disabled'),
      key('old', 'expired'),
      key('sign', 'auth_needed'),
    ])
    renderDialog()

    expect(await screen.findByRole('button', { name: 'Key off 연결' })).toHaveAccessibleDescription(
      /다시 켜거나 새로 연결해 주세요/,
    )
    for (const name of ['Key old 연결', 'Key sign 연결']) {
      const button = screen.getByRole('button', { name })
      expect(button).toHaveAccessibleDescription(/새로 연결해 주세요/)
      expect(button).not.toHaveAccessibleDescription(/다시 켜/)
    }
  })

  it('does not tell the user to turn on a key the server refused for another reason', async () => {
    credentials.list.mockResolvedValueOnce([key('k', 'active')])
    credentials.list.mockResolvedValue([key('k', 'expired')])
    bindings.bind.mockRejectedValue(
      new ApiError(409, 'credential_unusable', 'unusable', { status: 'expired' }),
    )
    const { onConnected } = renderDialog()

    await userEvent.click(await screen.findByRole('button', { name: 'Key k 연결' }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
    const message = vi.mocked(toast.error).mock.calls[0][0]
    expect(message).toMatch(/새로 연결해 주세요/)
    expect(message).not.toMatch(/다시 켜/)
    expect(onConnected).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Key k 연결' })).toBeDisabled())
  })

  it('keeps an OAuth credential that needs signing in selectable, but not a turned-off one', async () => {
    credentials.list.mockResolvedValue([
      key('sign', 'auth_needed', 'mcp_oauth2'),
      key('off', 'disabled', 'mcp_oauth2'),
    ])
    renderDialog(oauthTarget)

    await waitFor(() => expect(screen.getByRole('button', { name: 'Key sign 연결' })).toBeEnabled())
    expect(screen.getByRole('button', { name: 'Key off 연결' })).toBeDisabled()
  })

  it('does not report a connection when the key was turned off after the list opened', async () => {
    credentials.list.mockResolvedValueOnce([key('k', 'active')])
    credentials.list.mockResolvedValue([key('k', 'disabled')])
    bindings.bind.mockRejectedValue(
      new ApiError(409, 'credential_unusable', 'unusable', { status: 'disabled' }),
    )
    const { onConnected } = renderDialog()

    await userEvent.click(await screen.findByRole('button', { name: 'Key k 연결' }))

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        '이 자격증명은 지금 쓸 수 없어요. 자격증명 화면에서 다시 켜거나 새로 연결해 주세요.',
      ),
    )
    expect(onConnected).not.toHaveBeenCalled()
    expect(toast.success).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Key k 연결' })).toBeDisabled())
  })
})

describe('CredentialBindingDialog key list states (C11)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    credentials.listTypes.mockResolvedValue(types)
  })

  it('says access is denied on 403 without offering a retry or a new key', async () => {
    credentials.list.mockRejectedValue(new ApiError(403, 'forbidden', 'no', null))
    renderDialog()

    expect(await screen.findByRole('alert')).toHaveTextContent('자격증명 목록을 볼 권한이 없어요')
    expect(screen.queryByText('연결할 수 있는 내 자격증명이 없어요')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '다시 시도' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /새로 연결/ })).not.toBeInTheDocument()
  })

  it('offers a retry after a load failure and shows the keys once it loads', async () => {
    credentials.list.mockRejectedValueOnce(new ApiError(500, 'INTERNAL', 'down', null))
    credentials.list.mockResolvedValue([key('k', 'active')])
    renderDialog()

    expect(await screen.findByRole('alert')).toHaveTextContent('자격증명 목록을 불러오지 못했어요')
    expect(screen.queryByText('연결할 수 있는 내 자격증명이 없어요')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /새로 연결/ })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: '다시 시도' }))

    expect(await screen.findByRole('button', { name: 'Key k 연결' })).toBeEnabled()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /새로 연결/ })).toBeInTheDocument()
  })

  it('does not call the list empty while it loads', async () => {
    const pending = Promise.withResolvers<unknown[]>()
    credentials.list.mockReturnValue(pending.promise)
    renderDialog()

    expect(await screen.findByText('자격증명을 불러오는 중이에요')).toBeInTheDocument()
    expect(screen.queryByText('연결할 수 있는 내 자격증명이 없어요')).not.toBeInTheDocument()
    pending.resolve([])
    expect(await screen.findByText('연결할 수 있는 내 자격증명이 없어요')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /새로 연결/ })).toBeInTheDocument()
  })
})
