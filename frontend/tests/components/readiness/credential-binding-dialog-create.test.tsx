import { CredentialBindingDialog } from '@/components/readiness/credential-binding-dialog'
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

const target = {
  resourceType: 'tool' as const,
  resourceId: 'tool-1',
  resourceName: 'Jira',
  definitionKey: 'jira_api',
}

const keyType = {
  key: 'jira_api',
  display_name: 'Jira API',
  category: 'api',
  extends: [],
  properties: [{ name: 'api_key', display_name: 'API Key', kind: 'password', required: true }],
  has_test: false,
  has_oauth: false,
}

describe('CredentialBindingDialog create mode', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    credentials.list.mockResolvedValue([])
    credentials.listTypes.mockResolvedValue([keyType])
    credentials.create.mockResolvedValue({ id: 'c-new' })
    bindings.bind.mockResolvedValue({ id: 'b-1' })
  })

  it('opens the registration form with the notice and binds the saved key', async () => {
    const onOpenChange = vi.fn()
    const onConnected = vi.fn()
    render(
      <CredentialBindingDialog
        open
        mode="create"
        createNotice="키는 채팅에 붙여 넣지 마세요."
        onOpenChange={onOpenChange}
        target={target}
        onConnected={onConnected}
      />,
    )
    expect(await screen.findByRole('note')).toHaveTextContent('키는 채팅에 붙여 넣지 마세요.')
    expect(screen.queryByText('내 자격증명')).not.toBeInTheDocument()

    await userEvent.type(screen.getByLabelText(/API Key/), 'secret-value')
    await userEvent.click(screen.getByRole('button', { name: '자격증명 저장' }))

    await waitFor(() => expect(onConnected).toHaveBeenCalledTimes(1))
    expect(bindings.bind).toHaveBeenCalledWith('tool', 'tool-1', 'c-new')
    // The form's own close after saving does not end the flow before the binding.
    expect(onOpenChange).toHaveBeenCalledTimes(1)
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })

  it('closes when the user cancels the form', async () => {
    const onOpenChange = vi.fn()
    render(
      <CredentialBindingDialog open mode="create" onOpenChange={onOpenChange} target={target} />,
    )
    await screen.findByLabelText(/API Key/)
    await userEvent.click(screen.getByRole('button', { name: '취소' }))
    expect(onOpenChange).toHaveBeenCalledWith(false)
    expect(credentials.create).not.toHaveBeenCalled()
  })

  it('closes when binding the saved key fails', async () => {
    bindings.bind.mockRejectedValue(new Error('nope'))
    const onOpenChange = vi.fn()
    const onConnected = vi.fn()
    render(
      <CredentialBindingDialog
        open
        mode="create"
        onOpenChange={onOpenChange}
        target={target}
        onConnected={onConnected}
      />,
    )
    await userEvent.type(await screen.findByLabelText(/API Key/), 'secret-value')
    await userEvent.click(screen.getByRole('button', { name: '자격증명 저장' }))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    expect(onConnected).not.toHaveBeenCalled()
  })
})
