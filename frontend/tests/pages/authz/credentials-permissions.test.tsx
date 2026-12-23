import { render, screen, waitFor } from '../../test-utils'
import { CredentialDetailDialog } from '@/components/credential/credential-detail-dialog'
import SystemCredentialsPage from '@/app/settings/system-credentials/page'
import type { Credential } from '@/lib/types/credential'

const state = vi.hoisted(() => ({
  credential: null as unknown,
  types: undefined as { key: string; has_oauth: boolean }[] | undefined,
  auditLogs: [] as unknown[],
  permissions: [] as { id: string; my_permissions: string[] }[],
  user: { id: 'user-me', is_super_user: false } as { id: string; is_super_user: boolean },
  replace: vi.fn(),
  systemList: vi.fn(),
}))

vi.mock('@/lib/hooks/use-credentials', () => ({
  useCredential: () => ({ data: state.credential, isLoading: false }),
  useCredentialAuditLogs: () => ({ data: state.auditLogs }),
  useDeleteCredential: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useUpdateCredential: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useCredentialTypes: () => ({ data: state.types }),
  useDeleteSystemCredential: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSystemCredentials: () => state.systemList(),
}))
vi.mock('@/lib/hooks/use-credential-test', () => ({
  useStartOAuth2: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))
vi.mock('@/components/credential/credential-test-button', () => ({
  CredentialTestButton: () => <button type="button">시험</button>,
}))
vi.mock('@/components/credential/credential-create-modal', () => ({
  CredentialCreateModal: () => null,
}))
vi.mock('@/app/settings/_components/settings-shell', () => ({
  SettingsShell: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
}))
vi.mock('next/navigation', () => ({ useRouter: () => ({ replace: state.replace, push: vi.fn() }) }))
vi.mock('@/lib/auth/session', () => ({
  useSession: () => ({ data: state.user, isPending: false }),
}))
vi.mock('@/lib/api/resource-permissions', () => ({
  RESOURCE_PERMISSION_BATCH: 100,
  resourcePermissionsApi: { list: vi.fn(async () => ({ items: state.permissions })) },
}))

function makeCredential(overrides: Partial<Credential> = {}): Credential {
  return {
    id: 'cred-1',
    user_id: 'user-me',
    definition_key: 'naver_search',
    name: 'Naver key',
    field_keys: ['client_id'],
    is_shared: false,
    status: 'active',
    ...overrides,
  } as Credential
}

const types = [
  { key: 'naver_search', has_oauth: false },
  { key: 'ktx_account', has_oauth: false },
  { key: 'mcp_oauth2', has_oauth: true },
]
const share = { name: 'Naver key 공유 설정 열기' }
const managed = ['can_use', 'can_edit', 'can_share', 'can_delete']

function renderDialog(credential: Credential, permissions?: string[]) {
  state.credential = credential
  state.permissions = permissions ? [{ id: credential.id, my_permissions: permissions }] : []
  render(<CredentialDetailDialog credentialId={credential.id} open onOpenChange={vi.fn()} />)
}

describe('credential detail by permission (plan 13.9 자격 증명)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    state.auditLogs = []
    state.types = types
  })

  it('owner: test, values, status, delete and share', () => {
    renderDialog(makeCredential())
    expect(screen.getByRole('button', { name: '시험' })).toBeVisible()
    expect(screen.getByRole('button', { name: '값 바꾸기' })).toBeVisible()
    expect(screen.getByRole('button', { name: /비활성화/ })).toBeVisible()
    expect(screen.getByRole('button', { name: /삭제/ })).toBeInTheDocument()
    expect(screen.getByRole('button', share)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '다시 인증' })).toBeNull()
  })

  it('manager of a shared credential: the same actions', async () => {
    renderDialog(makeCredential({ user_id: 'user-other' }), managed)
    expect(await screen.findByRole('button', share)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '시험' })).toBeVisible()
    expect(screen.getByRole('button', { name: '값 바꾸기' })).toBeVisible()
    expect(screen.getByRole('button', { name: /비활성화/ })).toBeVisible()
    expect(screen.getByRole('button', { name: /삭제/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '다시 인증' })).toBeNull()
  })

  it('owner of a personal account that is not OAuth: values, no re-auth', () => {
    renderDialog(makeCredential({ personal: true, definition_key: 'ktx_account' }))
    expect(screen.getByRole('button', { name: '값 바꾸기' })).toBeVisible()
    expect(screen.queryByRole('button', { name: '다시 인증' })).toBeNull()
  })

  it('owner of an OAuth account: re-auth, no values', () => {
    renderDialog(makeCredential({ personal: true, definition_key: 'mcp_oauth2' }))
    expect(screen.getByRole('button', { name: '다시 인증' })).toBeVisible()
    expect(screen.queryByRole('button', { name: '값 바꾸기' })).toBeNull()
  })

  it('owner of a type no longer offered: neither values nor re-auth', () => {
    renderDialog(makeCredential({ definition_key: 'a_type_no_longer_offered' }))
    expect(screen.getByRole('button', { name: /비활성화/ })).toBeVisible()
    expect(screen.queryByRole('button', { name: '값 바꾸기' })).toBeNull()
    expect(screen.queryByRole('button', { name: '다시 인증' })).toBeNull()
  })

  it('owner of an OAuth account: re-auth even when the types did not load', () => {
    state.types = undefined
    renderDialog(makeCredential({ personal: true, definition_key: 'mcp_oauth2' }))
    expect(screen.getByRole('button', { name: '다시 인증' })).toBeVisible()
  })

  it('manager: no re-auth even when the types did not load', async () => {
    state.types = undefined
    renderDialog(makeCredential({ user_id: 'user-other' }), managed)
    expect(await screen.findByRole('button', { name: /비활성화/ })).toBeVisible()
    expect(screen.queryByRole('button', { name: '다시 인증' })).toBeNull()
  })

  it('manager left from sharing a personal account: metadata only', async () => {
    renderDialog(makeCredential({ user_id: 'user-other', personal: true }), managed)
    expect(await screen.findByRole('button', { name: /삭제/ })).toBeInTheDocument()
    expect(screen.getByText(/정보만 볼 수 있어요/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '시험' })).toBeNull()
    expect(screen.queryByRole('button', { name: '값 바꾸기' })).toBeNull()
    expect(screen.queryByText('최근 감사 로그')).toBeNull()
  })

  it('says who can read an error the server withheld', () => {
    const log = { action: 'invoke', source: 'runtime', created_at: '2026-12-23T00:00:00' }
    state.auditLogs = [
      { ...log, id: 'log-1', error: '<redacted>' },
      { ...log, id: 'log-2', error: 'HTTP 401' },
    ]
    renderDialog(makeCredential())
    expect(screen.getByText('runtime · 오류 내용은 소유자만 볼 수 있어요')).toBeInTheDocument()
    expect(screen.getByText('runtime · HTTP 401')).toBeInTheDocument()
  })

  it('consumer of a shared credential: metadata only', async () => {
    renderDialog(makeCredential({ user_id: 'user-other' }), ['can_use'])
    expect(await screen.findByText(/정보만 볼 수 있어요/)).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByRole('button', { name: /비활성화/ })).toBeNull())
    expect(screen.queryByRole('button', { name: '값 바꾸기' })).toBeNull()
    expect(screen.queryByRole('button', { name: /삭제/ })).toBeNull()
    expect(screen.queryByRole('button', share)).toBeNull()
  })

  it('no permission (row left out by the server): metadata only', () => {
    renderDialog(makeCredential({ user_id: 'user-other' }))
    expect(screen.getByText(/정보만 볼 수 있어요/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /삭제/ })).toBeNull()
  })
})

describe('system credentials stay operator-only', () => {
  beforeEach(() => vi.clearAllMocks())

  it('sends members away without loading system rows', () => {
    state.user = { id: 'user-me', is_super_user: false }
    render(<SystemCredentialsPage />)
    expect(state.replace).toHaveBeenCalledWith('/')
    expect(state.systemList).not.toHaveBeenCalled()
  })

  it('lets operators in', () => {
    state.user = { id: 'op', is_super_user: true }
    state.systemList.mockReturnValue({ data: [], isLoading: false })
    render(<SystemCredentialsPage />)
    expect(state.systemList).toHaveBeenCalled()
    expect(state.replace).not.toHaveBeenCalled()
  })
})
