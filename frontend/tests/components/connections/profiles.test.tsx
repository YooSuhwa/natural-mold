import { act } from 'react'
import * as browser from '@/lib/browser/window-open'
import { toast } from 'sonner'
import { ConnectionActions } from '@/components/chat/connection/connection-actions'
import { parseConnectionRequirement } from '@/lib/chat/connection-requirement'
import CredentialsPage from '@/app/settings/credentials/page'
import { CredentialBindingDialog } from '@/components/readiness/credential-binding-dialog'
import { ApiError } from '@/lib/api/client'
import { connectionsApi } from '@/lib/api/connections'
import { credentialBindingsApi } from '@/lib/api/credential-bindings'
import { credentialsApi } from '@/lib/api/credentials'
import type { Connection } from '@/lib/types/connections'
import { render, screen, userEvent, waitFor } from '../../test-utils'

const active = vi.hoisted(() => ({ org: 'org-one' }))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'owner' } }) }))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: { id: active.org } }),
}))
vi.mock('@/components/credential/credential-detail-dialog', () => ({
  CredentialDetailDialog: () => null,
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }))

const tool = {
  resource_type: 'tool' as const,
  resource_id: 'tool-one',
  resource_name: '메모 정리',
  is_default: true,
}
const version = '"list"'
const first: Connection = {
  version,
  id: 'first',
  provider_key: 'moldy',
  definition_key: 'notes',
  label: '계정 하나',
  account_hint: '첫 번째 공간',
  is_default: false,
  status: 'active',
  used_by: [tool],
}
const second: Connection = {
  ...first,
  id: 'second',
  label: '계정 둘',
  account_hint: null,
  used_by: [{ ...tool, is_default: false }],
}
const external: Connection = {
  ...first,
  provider_key: 'new-hub',
  id: 'third',
  label: '외부 계정',
  account_hint: null,
  used_by: [],
}
const target = {
  resourceType: 'tool' as const,
  resourceId: 'tool-one',
  resourceName: '메모 정리',
  definitionKey: 'notes',
}
const service = {
  provider_key: 'new-hub',
  name: '새 공급자',
  display_name: '메모',
  definition_key: 'notes',
}
const catalog = { enabled: true, items: [service] }
const binding = {
  id: 'bound',
  resource_type: 'tool' as const,
  resource_id: 'tool-one',
  credential_id: 'linked',
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.spyOn(credentialsApi, 'list').mockResolvedValue([])
  vi.spyOn(credentialsApi, 'listTypes').mockResolvedValue([
    {
      key: 'notes',
      display_name: '메모',
      has_test: false,
      has_oauth: false,
      category: 'productivity',
      extends: [],
      properties: [],
    },
  ])
  vi.spyOn(connectionsApi, 'catalog').mockResolvedValue(catalog)
  vi.spyOn(connectionsApi, 'list').mockResolvedValue({ items: [first, second, external], version })
  vi.spyOn(credentialBindingsApi, 'bindProfile').mockResolvedValue(binding)
})

afterEach(() => {
  active.org = 'org-one'
  vi.restoreAllMocks()
})

async function manage() {
  const user = userEvent.setup()
  const tree = render(<CredentialsPage />)
  await user.click(await screen.findByRole('button', { name: '연결 계정 관리' }))
  await screen.findByRole('dialog', { name: '연결 계정 관리' })
  return { user, tree }
}

async function disconnectOnly(account: Connection, outcome: boolean | 'unsupported') {
  vi.mocked(connectionsApi.list).mockResolvedValue({
    items: [{ ...account, used_by: [] }],
    version,
  })
  vi.spyOn(connectionsApi, 'remove').mockResolvedValue({ revoked_upstream: outcome })
  const { user } = await manage()
  await user.click(await screen.findByRole('button', { name: account.label + ' 연결 해제' }))
  await user.click(screen.getByRole('button', { name: '계정 연결 해제' }))
}

it('회사 계정에 영향을 주지 않고 선택한 도구의 기본 계정만 바꾼다', async () => {
  const { user } = await manage()
  expect(await screen.findByText(first.label)).toBeVisible()
  expect(screen.getByText('첫 번째 공간')).toBeVisible()
  expect(screen.getByText('새 공급자 · 메모')).toBeVisible()
  await user.click(screen.getByRole('button', { name: '메모 정리 기본 계정으로 계정 둘 선택' }))
  await waitFor(() =>
    expect(credentialBindingsApi.bindProfile).toHaveBeenCalledWith(
      'tool',
      'tool-one',
      'second',
      true,
      version,
    ),
  )
})

it('외부 서비스는 프로필에서 직접 기본 계정을 지정한다', async () => {
  const update = vi
    .spyOn(connectionsApi, 'update')
    .mockResolvedValue({ ...external, is_default: true })
  const { user } = await manage()
  await user.click(await screen.findByRole('button', { name: '기본 계정으로 외부 계정 지정' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith('third', { is_default: true }, version))
  expect(credentialBindingsApi.bindProfile).not.toHaveBeenCalled()
})

it('계정 이름을 바꿀 때 빈 이름을 허용하지 않는다', async () => {
  const update = vi
    .spyOn(connectionsApi, 'update')
    .mockResolvedValue({ ...second, label: '협업용' })
  const { user } = await manage()
  await user.click(await screen.findByRole('button', { name: '계정 둘 이름 변경' }))
  const input = screen.getByRole('textbox', { name: '계정 이름' })
  await user.clear(input)
  expect(screen.getByRole('button', { name: '이름 저장' })).toBeDisabled()
  await user.type(input, '협업용')
  await user.click(screen.getByRole('button', { name: '이름 저장' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith('second', { label: '협업용' }, version))
})

it('도구 연결만 풀 때 다른 프로필의 연결과 원본 계정을 그대로 둔다', async () => {
  const unbind = vi.spyOn(credentialBindingsApi, 'unbind').mockResolvedValue(undefined)
  const remove = vi.spyOn(connectionsApi, 'remove')
  const { user } = await manage()
  await user.click(await screen.findByRole('button', { name: '메모 정리에서 계정 둘 연결 해제' }))
  await user.click(screen.getByRole('button', { name: '이 도구에서 해제' }))
  await waitFor(() => expect(unbind).toHaveBeenCalledWith('tool', 'tool-one', 'second', version))
  expect(remove).not.toHaveBeenCalled()
})

it.each([
  [true, '계정 연결을 해제하고 외부 토큰을 폐기했습니다.'],
  [false, '계정 연결은 해제했지만 외부 토큰을 폐기하지 못했습니다. 공급자에서 직접 확인해 주세요.'],
  [
    'unsupported',
    '계정 연결을 해제했습니다. 외부 서비스에 허용한 권한은 남아 있으니 그 서비스의 계정 설정에서 해제해 주세요.',
  ],
] as const)('외부 폐기 결과를 구분해 표시한다 (%s)', async (outcome, message) => {
  const remove = vi.spyOn(connectionsApi, 'remove').mockResolvedValue({ revoked_upstream: outcome })
  const { user } = await manage()
  await user.click(await screen.findByRole('button', { name: '외부 계정 연결 해제' }))
  expect(remove).not.toHaveBeenCalled()
  vi.mocked(connectionsApi.list).mockResolvedValue({ items: [first, second], version })
  await user.click(screen.getByRole('button', { name: '계정 연결 해제' }))
  await waitFor(() => expect(screen.queryByText('외부 계정')).not.toBeInTheDocument())
  await waitFor(() => expect(remove).toHaveBeenCalledWith('third', version))
  await waitFor(() =>
    expect(vi.mocked(outcome === true ? toast.success : toast.warning).mock.lastCall?.[0]).toBe(
      message,
    ),
  )
})

it.each([false, 'unsupported'] as const)(
  '몰디 계정은 해제한 뒤 남는 자격 증명과 외부 권한을 알린다 (%s)',
  async (outcome) => {
    await disconnectOnly(first, outcome)
    await waitFor(() => expect(toast.warning).toHaveBeenCalled())
    const message = vi.mocked(toast.warning).mock.lastCall?.[0]
    expect(message).toContain('저장된 자격 증명과 외부 서비스에 허용한 권한은 남아 있습니다.')
    expect(message).toContain('자격 증명 목록에서 삭제')
    expect(message).toContain('외부 서비스의 계정 설정')
  },
)

it.each([first, external])(
  '로그인을 마치지 않은 계정은 남는 권한을 안내하지 않는다 ($provider_key)',
  async (account) => {
    await disconnectOnly({ ...account, status: 'pending' }, 'unsupported')
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('계정 연결을 해제했습니다.'))
    expect(toast.warning).not.toHaveBeenCalled()
  },
)

it('프로필이 사용 중이면 409 응답에 담긴 도구를 안내한다', async () => {
  vi.spyOn(connectionsApi, 'remove').mockRejectedValue(
    new ApiError(409, 'in_use', 'busy', {
      resources: [
        { ...tool, resource_name: '일정 확인' },
        {
          resource_type: 'skill',
          resource_id: 'schedule',
          resource_name: '일정 정리',
          is_default: true,
        },
        { resource_type: 'unknown', resource_id: 'other', is_default: true },
      ],
    }),
  )
  const { user } = await manage()
  await user.click(await screen.findByRole('button', { name: '외부 계정 연결 해제' }))
  await user.click(screen.getByRole('button', { name: '계정 연결 해제' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(/일정 확인/)
  expect(screen.getByText('스킬 · 일정 정리')).toBeVisible()
  expect(screen.getByRole('alert')).not.toHaveTextContent('other')
  expect(screen.getByText(external.label)).toBeVisible()
})

it('조직이 바뀌면 열려 있던 계정 관리 화면을 닫는다', async () => {
  const { tree } = await manage()
  await screen.findByText(first.label)
  active.org = 'org-two'
  tree.rerender(<CredentialsPage />)
  expect(screen.queryByText(first.label)).not.toBeInTheDocument()
})

it('연결 기능을 끄면 기존 자격 증명 화면만 표시한다', async () => {
  vi.mocked(connectionsApi.catalog).mockResolvedValue({ enabled: false, items: [] })
  render(<CredentialsPage />)
  await waitFor(() => expect(connectionsApi.catalog).toHaveResolved())
  expect(screen.queryByRole('button', { name: '연결 계정 관리' })).not.toBeInTheDocument()
  expect(connectionsApi.list).not.toHaveBeenCalled()
})

it('채팅에서는 사용자가 선택한 계정만 현재 도구에 연결한다', async () => {
  const done = vi.fn()
  const user = userEvent.setup()
  render(<CredentialBindingDialog open target={target} onOpenChange={vi.fn()} onConnected={done} />)
  const selection = await screen.findByRole('button', { name: '계정 둘 선택' })
  expect(connectionsApi.list).toHaveBeenCalledWith('notes')
  expect(screen.queryByText(external.label)).not.toBeInTheDocument()
  expect(credentialBindingsApi.bindProfile).not.toHaveBeenCalled()
  await user.click(selection)
  await waitFor(() =>
    expect(credentialBindingsApi.bindProfile).toHaveBeenCalledWith(
      'tool',
      'tool-one',
      'second',
      true,
      version,
    ),
  )
  await waitFor(() => expect(done).toHaveBeenCalled())
})

it('이미 다른 요청으로 바뀐 연결 카드는 계정을 바꾸지 않는다', async () => {
  const canContinue = vi.fn().mockReturnValue(false)
  render(
    <CredentialBindingDialog
      open
      target={target}
      onOpenChange={vi.fn()}
      canContinue={canContinue}
    />,
  )
  await userEvent.click(await screen.findByRole('button', { name: '계정 둘 선택' }))
  expect(credentialBindingsApi.bindProfile).not.toHaveBeenCalled()
})

function openProviderCard(profileId: string | null) {
  const requirement = parseConnectionRequirement({
    version: 1,
    reason: 'missing',
    phase: 'in_run',
    required: true,
    resource: { type: 'provider', id: 'provider:new-hub:notes:summary', name: '메모 요약' },
    fixable_by: 'me',
    connect: {
      kind: 'binding',
      provider_key: 'new-hub',
      definition_key: 'notes',
      profile_id: profileId,
    },
  })
  if (!requirement) throw new Error('missing provider requirement')
  const done = vi.fn()
  const card = () => (
    <ConnectionActions
      requirements={[requirement]}
      agentId={null}
      surface="inrun"
      onItemDone={done}
    />
  )
  const { rerender } = render(card())
  return { done, refresh: () => rerender(card()) }
}

it('공급자 기본 계정 선택만으로 작업을 계속하지 않고 사용자가 다시 시도할 때 이어진다', async () => {
  const update = vi
    .spyOn(connectionsApi, 'update')
    .mockResolvedValue({ ...external, is_default: true })
  const user = userEvent.setup()
  const { done } = openProviderCard(null)
  await user.click(screen.getByRole('button', { name: '메모 요약 연결하기' }))
  const button = await screen.findByRole('button', { name: '외부 계정 선택' })
  expect(screen.queryByText(first.label)).not.toBeInTheDocument()
  expect(update).not.toHaveBeenCalled()
  vi.mocked(connectionsApi.list).mockResolvedValue({
    items: [{ ...external, is_default: true }],
    version,
  })
  await user.click(button)
  await waitFor(() => expect(update).toHaveBeenCalledWith('third', { is_default: true }, version))
  const retry = await screen.findByRole('button', { name: '다시 시도' })
  expect(done).not.toHaveBeenCalled()
  await user.click(retry)
  await waitFor(() => expect(done).toHaveBeenCalled())
  expect(credentialBindingsApi.bindProfile).not.toHaveBeenCalled()
})

it('진행 중인 요청에서 계정이 고정됐다면 그 계정의 재연결만 표시한다', async () => {
  vi.mocked(connectionsApi.list).mockResolvedValue({
    items: [external, { ...external, id: 'fourth', label: '다른 계정' }],
    version,
  })
  const { done } = openProviderCard('third')
  await userEvent.click(screen.getByRole('button', { name: '메모 요약 연결하기' }))
  expect(await screen.findByRole('button', { name: '외부 계정 다시 연결' })).toBeVisible()
  expect(screen.queryByText('다른 계정')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '새 계정 연결' })).not.toBeInTheDocument()
  expect(done).not.toHaveBeenCalled()
})

it('같은 서비스의 다른 계정을 기존 기본 계정 변경 없이 도구에 연결한다', async () => {
  vi.mocked(connectionsApi.list).mockResolvedValue({
    items: [first, { ...second, used_by: [] }],
    version,
  })
  const { user } = await manage()
  const select = await screen.findByRole('combobox', { name: '계정 둘에 연결할 도구' })
  await user.selectOptions(select, '메모 정리')
  expect(credentialBindingsApi.bindProfile).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '추가 계정으로 연결' }))
  await waitFor(() =>
    expect(credentialBindingsApi.bindProfile).toHaveBeenCalledWith(
      'tool',
      'tool-one',
      'second',
      false,
      version,
    ),
  )
})

it.each(['active', 'redirect'] as const)(
  '대화에서 양식을 저장하고 %s 결과를 확인한 뒤 기존 도구로 돌아간다',
  async (kind) => {
    const begin = vi.spyOn(connectionsApi, 'start').mockResolvedValue({
      kind: 'form',
      connection_id: 'fourth',
      version: '"form"',
      fields: [{ name: 'workspace', display_name: '작업 공간', kind: 'string', required: true }],
    })
    const complete = vi.spyOn(connectionsApi, 'complete').mockResolvedValue(
      kind === 'active'
        ? { kind, connection_id: 'fourth', version: '"active"' }
        : {
            kind,
            connection_id: 'fourth',
            version: '"redirect"',
            state: 'state',
            authorization_url: 'https://signin.example.test/authorize',
          },
    )
    const get = vi.spyOn(connectionsApi, 'get').mockResolvedValue({
      ...first,
      id: 'fourth',
      label: '계정 넷',
      version: '"active"',
      used_by: [tool],
    })
    vi.spyOn(browser, 'openNamedPopupWindow').mockReturnValue(window)
    vi.spyOn(browser, 'navigateOpenedWindow').mockReturnValue(true)
    vi.spyOn(window, 'close').mockImplementation(() => {})
    const done = vi.fn()
    const user = userEvent.setup()
    render(
      <CredentialBindingDialog open target={target} onOpenChange={vi.fn()} onConnected={done} />,
    )
    await user.click(await screen.findByRole('button', { name: '새 계정 연결' }))
    await user.type(screen.getByRole('textbox', { name: '계정 이름' }), '계정 넷')
    await user.click(screen.getByRole('button', { name: '연결 시작' }))
    await user.type(await screen.findByRole('textbox', { name: /작업 공간/ }), 'office')
    expect(begin).toHaveBeenCalledWith(
      {
        provider_key: 'moldy',
        definition_key: 'notes',
        label: '계정 넷',
        resource: { type: 'tool', id: 'tool-one' },
      },
      version,
    )
    expect(done).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: '입력 완료' }))
    expect(complete).toHaveBeenCalledWith('fourth', { workspace: 'office' }, '"form"')
    if (kind === 'redirect') {
      await user.click(await screen.findByRole('button', { name: '로그인 창 열기' }))
      expect(done).not.toHaveBeenCalled()
      act(() => {
        window.dispatchEvent(
          new MessageEvent('message', {
            origin: window.location.origin,
            source: window,
            data: { type: 'moldy.oauth.completed', connectionId: 'fourth' },
          }),
        )
      })
    }
    await waitFor(() => expect(done).toHaveBeenCalled())
    expect(get).toHaveBeenCalledWith('fourth')
    expect(credentialBindingsApi.bindProfile).not.toHaveBeenCalled()
  },
)

it('다른 탭에서 계정이 바뀌면 목록을 새로 읽고 다시 선택할 때까지 대화를 재개하지 않는다', async () => {
  const done = vi.fn()
  vi.mocked(credentialBindingsApi.bindProfile).mockRejectedValueOnce(
    new ApiError(409, 'stale_version', 'changed'),
  )
  render(<CredentialBindingDialog open target={target} onOpenChange={vi.fn()} onConnected={done} />)
  const selection = await screen.findByRole('button', { name: '계정 둘 선택' })
  vi.mocked(connectionsApi.list).mockResolvedValue({
    version: '"next"',
    items: [{ ...second, version: '"next"', label: '다른 계정' }],
  })
  await userEvent.click(selection)
  expect(await screen.findByRole('alert')).toHaveTextContent('연결 정보가 변경')
  expect(done).not.toHaveBeenCalled()
  await userEvent.click(await screen.findByRole('button', { name: '다른 계정 선택' }))
  await waitFor(() => expect(done).toHaveBeenCalled())
  expect(credentialBindingsApi.bindProfile).toHaveBeenLastCalledWith(
    'tool',
    'tool-one',
    'second',
    true,
    '"next"',
  )
})

it('계정 연결 후 조직을 바꾸면 이전 계정으로 재시도할 수 없다', async () => {
  vi.mocked(connectionsApi.list).mockResolvedValue({
    items: [{ ...external, is_default: true }],
    version,
  })
  const { done, refresh } = openProviderCard(null)
  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: '메모 요약 연결하기' }))
  await user.click(await screen.findByRole('button', { name: '외부 계정 선택' }))
  expect(await screen.findByRole('button', { name: '다시 시도' })).toBeEnabled()
  active.org = 'org-two'
  vi.mocked(connectionsApi.list).mockResolvedValue({ items: [], version })
  refresh()
  expect(screen.queryByRole('button', { name: '다시 시도' })).not.toBeInTheDocument()
  expect(done).not.toHaveBeenCalled()
})

it('연결을 복구하는 동안 이미 다른 계정이 선택됐다면 사용자가 다시 선택하기 전까지 유지한다', async () => {
  const inactive = { ...second, status: 'auth_needed' as const }
  const restored = { ...second, version: '"restored"' }
  vi.mocked(connectionsApi.list).mockResolvedValue({ items: [first, inactive], version })
  vi.spyOn(connectionsApi, 'reconnect').mockResolvedValue({
    kind: 'form',
    connection_id: second.id,
    version: '"renew"',
    fields: [{ name: 'workspace', display_name: '작업 공간', kind: 'string', required: true }],
  })
  vi.spyOn(connectionsApi, 'complete').mockResolvedValue({
    kind: 'active',
    connection_id: second.id,
    version: restored.version,
  })
  vi.spyOn(connectionsApi, 'get').mockResolvedValue(restored)
  const done = vi.fn()
  const user = userEvent.setup()
  render(<CredentialBindingDialog open target={target} onOpenChange={vi.fn()} onConnected={done} />)
  await user.click(await screen.findByRole('button', { name: '계정 둘 다시 연결' }))
  await user.click(screen.getByRole('button', { name: '다시 연결' }))
  await user.type(await screen.findByRole('textbox', { name: /작업 공간/ }), 'office')
  vi.mocked(connectionsApi.list).mockResolvedValue({
    items: [{ ...first, version: restored.version }, restored],
    version: restored.version,
  })
  await user.click(screen.getByRole('button', { name: '입력 완료' }))
  expect(await screen.findByText('사용할 기본 계정을 직접 선택해 주세요.')).toBeVisible()
  expect(credentialBindingsApi.bindProfile).not.toHaveBeenCalled()
  expect(done).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '계정 둘 선택' }))
  await waitFor(() => expect(done).toHaveBeenCalled())
  expect(credentialBindingsApi.bindProfile).toHaveBeenCalledWith(
    'tool',
    'tool-one',
    'second',
    true,
    restored.version,
  )
})
