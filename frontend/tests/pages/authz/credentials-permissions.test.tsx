import { render, screen, userEvent, waitFor } from '../../test-utils'
import { ApiError } from '@/lib/api/client'
import { credentialsApi, systemCredentialsApi } from '@/lib/api/credentials'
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

vi.mock('@/lib/hooks/use-credentials', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/hooks/use-credentials')>()),
  useCredential: () => ({ data: state.credential, isLoading: false }),
  useCredentialAuditLogs: () => ({ data: state.auditLogs }),
  useUpdateCredential: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useCredentialTypes: () => ({ data: state.types }),
  useUpdateSystemCredential: () => ({ mutateAsync: vi.fn(), isPending: false }),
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
vi.mock('@/app/settings/system-credentials/account-mail-panel', () => ({
  AccountMailPanel: () => null,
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
afterEach(() => {
  vi.restoreAllMocks()
})

function usageConflict() {
  return new ApiError(409, 'credential_in_use', 'busy', {
    resources: [
      { resource_type: 'skill', resource_id: 'activity-planning', is_default: true },
      { resource_type: 'skill', resource_id: 'activity-planning', is_default: true },
      { resource_type: 'mcp_server', resource_id: 'activity-calendar', is_default: false },
    ],
  })
}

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
    expect(screen.getByLabelText('키 만료일(선택)')).toHaveValue('')
    expect(screen.getByRole('button', { name: '시험' })).toBeVisible()
    expect(screen.getByRole('button', { name: '값 바꾸기' })).toBeVisible()
    expect(screen.getByRole('button', { name: /비활성화/ })).toBeVisible()
    expect(screen.getByRole('button', { name: /삭제/ })).toBeInTheDocument()
    expect(screen.getByRole('button', share)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '다시 인증' })).toBeNull()
  })

  it('개인 키를 사용하는 스킬과 MCP 서버를 각각 한 번씩 안내한다', async () => {
    vi.spyOn(credentialsApi, 'delete').mockRejectedValueOnce(usageConflict())
    const user = userEvent.setup()
    renderDialog(makeCredential())
    await user.click(screen.getByRole('button', { name: '삭제' }))
    await user.click(screen.getByRole('button', { name: '삭제 확인' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('MCP 서버 · activity-calendar')
    expect(screen.getByText('스킬 · activity-planning')).toBeVisible()
  })

  it('다른 구성원이 쓰는 키는 인원 수와 할 일을 안내한다', async () => {
    const conflict = { resources: [], other_member_count: 2 }
    vi.spyOn(credentialsApi, 'delete').mockRejectedValueOnce(
      new ApiError(409, 'credential_in_use', 'busy', conflict),
    )
    const user = userEvent.setup()
    renderDialog(makeCredential())
    await user.click(screen.getByRole('button', { name: '삭제' }))
    await user.click(screen.getByRole('button', { name: '삭제 확인' }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('다른 구성원 2명이 사용 중입니다.')
    expect(alert).toHaveTextContent('사용 권한을 해제하거나')
    expect(alert).not.toHaveTextContent('아래 항목')
  })

  it('manager of a shared credential: the same actions', async () => {
    renderDialog(makeCredential({ user_id: 'user-other' }), managed)
    expect(await screen.findByRole('button', share)).toBeInTheDocument()
    expect(screen.getByLabelText('키 만료일(선택)')).toBeEnabled()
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
    expect(screen.queryByLabelText('키 만료일(선택)')).toBeNull()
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
    expect(screen.queryByLabelText('키 만료일(선택)')).toBeNull()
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
    expect(screen.queryByLabelText('키 만료일(선택)')).toBeNull()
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
    expect(screen.queryByLabelText('키 만료일(선택)')).toBeNull()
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

  it('시스템 키를 삭제할 때 서버가 알려준 사용처를 해당 키 아래에만 표시한다', async () => {
    state.user = { id: 'op', is_super_user: true }
    state.systemList.mockReturnValue({
      data: [makeCredential(), makeCredential({ id: 'cred-2', name: '자료실 키' })],
      isLoading: false,
    })
    vi.spyOn(systemCredentialsApi, 'delete').mockRejectedValueOnce(usageConflict())
    const user = userEvent.setup()
    render(<SystemCredentialsPage />)
    await user.click(screen.getByRole('button', { name: 'Naver key 삭제' }))
    await user.click(screen.getByRole('button', { name: '삭제' }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('스킬 · activity-planning')
    expect(alert).toHaveTextContent('MCP 서버 · activity-calendar')
    expect(screen.getByText('Naver key').closest('li')).toContainElement(alert)
    expect(screen.getByText('자료실 키').closest('li')).not.toContainElement(alert)
  })

  it('lets operators in', () => {
    state.user = { id: 'op', is_super_user: true }
    state.systemList.mockReturnValue({ data: [], isLoading: false })
    render(<SystemCredentialsPage />)
    expect(state.systemList).toHaveBeenCalled()
    expect(state.replace).not.toHaveBeenCalled()
  })
})
