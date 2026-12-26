import { act, fireEvent } from '@testing-library/react'
import { toast } from 'sonner'

import { CredentialDetailDialog } from '@/components/credential/credential-detail-dialog'
import { ApiError } from '@/lib/api/errors'
import type { Credential, CredentialDefinition, FieldDef } from '@/lib/types/credential'

import { render, screen, userEvent, waitFor, within } from '../../test-utils'

const api = vi.hoisted(() => ({
  get: vi.fn(),
  listTypes: vi.fn(),
  listAuditLogs: vi.fn(),
  update: vi.fn(),
  startOAuth2: vi.fn(),
}))
const permissions = vi.hoisted(() => ({ list: vi.fn() }))

vi.mock('@/lib/api/credentials', () => ({ credentialsApi: api, systemCredentialsApi: {} }))
vi.mock('@/lib/api/resource-permissions', () => ({
  RESOURCE_PERMISSION_BATCH: 100,
  resourcePermissionsApi: permissions,
}))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'user-me' } }) }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

function type(key: string, properties: FieldDef[]): CredentialDefinition {
  return {
    key,
    display_name: key,
    category: 'http',
    extends: [],
    properties,
    has_test: false,
    has_oauth: false,
  }
}

const headerKey = type('http_api_key', [
  { name: 'header_name', display_name: 'Header Name', kind: 'string', required: true },
  { name: 'api_key', display_name: 'API Key', kind: 'password', required: true },
])
const endpoint = type('openai_compatible', [
  { name: 'base_url', display_name: 'Base URL', kind: 'string', required: true },
  { name: 'api_key', display_name: 'API Key', kind: 'password', required: false },
])

type Editor = 'owner' | 'manager'

function openDetail(editor: Editor, overrides: Partial<Credential> = {}) {
  api.get.mockResolvedValue({
    id: 'cred-1',
    user_id: editor === 'owner' ? 'user-me' : 'user-other',
    definition_key: 'http_api_key',
    name: 'Team key',
    field_keys: ['api_key', 'header_name'],
    is_shared: false,
    status: 'active',
    created_at: '2026-12-23T00:00:00',
    updated_at: '2026-12-24T14:16:00.000129',
    ...overrides,
  })
  const managed = [{ id: 'cred-1', my_permissions: ['can_use', 'can_edit', 'can_delete'] }]
  permissions.list.mockResolvedValue({ items: editor === 'manager' ? managed : [] })
  render(<CredentialDetailDialog credentialId="cred-1" open onOpenChange={vi.fn()} />)
}

async function openReplace(editor: Editor, overrides?: Partial<Credential>) {
  openDetail(editor, overrides)
  await userEvent.click(await screen.findByRole('button', { name: '값 바꾸기' }))
  return screen.findByRole('dialog', { name: 'Team key 값 바꾸기' })
}

function fill(dialog: HTMLElement, label: RegExp, value: string) {
  fireEvent.change(within(dialog).getByLabelText(label), { target: { value } })
}

const saveButton = (dialog: HTMLElement) =>
  within(dialog).getByRole('button', { name: '값 바꾸기' })

async function save(dialog: HTMLElement) {
  await userEvent.click(saveButton(dialog))
  const confirm = await screen.findByRole('alertdialog', { name: '자격증명 값을 바꿀까요?' })
  expect(confirm).toHaveTextContent('모든 도구와 에이전트가 바로 새 값을 써요')
  await userEvent.click(within(confirm).getByRole('button', { name: '바꾸기' }))
}

beforeEach(() => {
  vi.clearAllMocks()
  api.listTypes.mockResolvedValue([headerKey, endpoint])
  api.listAuditLogs.mockResolvedValue([])
  api.update.mockResolvedValue({ id: 'cred-1' })
})

describe.each<Editor>(['owner', 'manager'])('changing the values as the %s', (editor) => {
  it('stores what was typed, says where it applies and shows the new audit record', async () => {
    const dialog = await openReplace(editor)
    expect(dialog).toHaveTextContent('모든 도구와 에이전트에 바로 적용돼요')
    expect(api.listAuditLogs).toHaveBeenCalledTimes(1)
    fill(dialog, /API Key/, 'new-secret')
    await save(dialog)

    await waitFor(() =>
      expect(api.update).toHaveBeenCalledWith(
        'cred-1',
        {
          data: { api_key: 'new-secret' },
          merge_data: true,
        },
        '2026-12-24T14:16:00.000129',
      ),
    )
    await waitFor(() => expect(dialog).not.toBeInTheDocument())
    expect(toast.success).toHaveBeenCalledWith('자격증명 값을 바꿨어요')
    expect(screen.getByRole('dialog', { name: 'Team key' })).toBeInTheDocument()
    await waitFor(() => expect(api.listAuditLogs).toHaveBeenCalledTimes(2))
  })

  it('does not save without the secret', async () => {
    const dialog = await openReplace(editor)
    fill(dialog, /Header Name/, 'X-New-Header')
    expect(saveButton(dialog)).toBeDisabled()
  })

  it('leaves a credential that was turned off as it is', async () => {
    const dialog = await openReplace(editor, { status: 'disabled' })
    expect(dialog).toHaveTextContent('값을 바꿔도 비활성 상태로 남아요')
    fill(dialog, /API Key/, 'new-secret')
    await save(dialog)

    await waitFor(() => expect(api.update).toHaveBeenCalledTimes(1))
    expect(api.update.mock.calls[0]?.[1]).not.toHaveProperty('status')
  })

  it.each(['auth_needed', 'expired'])(
    'clears the %s mark that the old value left',
    async (status) => {
      const dialog = await openReplace(editor, { status })
      fill(dialog, /API Key/, 'new-secret')
      await save(dialog)

      await waitFor(() =>
        expect(api.update).toHaveBeenCalledWith(
          'cred-1',
          {
            data: { api_key: 'new-secret' },
            merge_data: true,
            status: 'active',
          },
          '2026-12-24T14:16:00.000129',
        ),
      )
    },
  )
})

describe('a stored secret that the type calls optional', () => {
  const stored = { definition_key: 'openai_compatible', field_keys: ['api_key', 'base_url'] }

  it('must be typed again by a manager', async () => {
    const dialog = await openReplace('manager', stored)
    expect(dialog).toHaveTextContent('저장된 비밀값은 모두 새로 넣어야 해요')
    fill(dialog, /Base URL/, 'https://new.example/v1')
    expect(saveButton(dialog)).toBeDisabled()

    fill(dialog, /API Key/, 'new-secret')
    await save(dialog)
    await waitFor(() =>
      expect(api.update).toHaveBeenCalledWith(
        'cred-1',
        {
          data: { base_url: 'https://new.example/v1', api_key: 'new-secret' },
          merge_data: true,
        },
        '2026-12-24T14:16:00.000129',
      ),
    )
  })

  it('stays as it is when the owner changes only the address', async () => {
    const dialog = await openReplace('owner', stored)
    expect(dialog).not.toHaveTextContent('저장된 비밀값은 모두 새로 넣어야 해요')
    fill(dialog, /Base URL/, 'https://new.example/v1')
    await save(dialog)
    await waitFor(() =>
      expect(api.update).toHaveBeenCalledWith(
        'cred-1',
        {
          data: { base_url: 'https://new.example/v1' },
          merge_data: true,
        },
        '2026-12-24T14:16:00.000129',
      ),
    )
  })

  it('is not asked for when none is stored', async () => {
    const dialog = await openReplace('manager', { ...stored, field_keys: ['base_url'] })
    fill(dialog, /Base URL/, 'https://new.example/v1')
    expect(saveButton(dialog)).toBeEnabled()
  })

  it('leaves nothing to save until something is typed', async () => {
    const dialog = await openReplace('owner', stored)
    expect(saveButton(dialog)).toBeDisabled()
  })
})

it('asks a manager for a stored value the type does not declare', async () => {
  const dialog = await openReplace('manager', {
    field_keys: ['api_key', 'extra_header', 'header_name'],
  })
  fill(dialog, /API Key/, 'new-secret')
  expect(saveButton(dialog)).toBeDisabled()
  fill(dialog, /extra_header/, 'new-extra')
  await save(dialog)
  await waitFor(() =>
    expect(api.update).toHaveBeenCalledWith(
      'cred-1',
      {
        data: { api_key: 'new-secret', extra_header: 'new-extra' },
        merge_data: true,
      },
      '2026-12-24T14:16:00.000129',
    ),
  )
})

describe('values the server did not store', () => {
  async function refuse(error: ApiError, overrides?: Partial<Credential>, storedNow?: string[]) {
    api.update.mockRejectedValue(error)
    const dialog = await openReplace('manager', overrides)
    fill(dialog, /Base URL|Header Name/, 'typed')
    if (within(dialog).queryByText('*')) fill(dialog, /API Key/, 'new-secret')
    const read = await api.get.mock.results[0]?.value
    api.get.mockResolvedValue({ ...read, field_keys: storedNow ?? read.field_keys })
    await save(dialog)
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
    return dialog
  }

  it('names the secrets the owner stored meanwhile, asks for them and keeps what was typed', async () => {
    const opened = { definition_key: 'openai_compatible', field_keys: ['base_url'] }
    const refusal = new ApiError(422, 'CREDENTIAL_SECRETS_REQUIRED', '서버 문구', {
      fields: ['api_key', 'extra_header'],
    })
    const dialog = await refuse(refusal, opened, ['api_key', 'base_url', 'extra_header'])
    expect(toast.error).toHaveBeenCalledWith(
      '저장된 비밀값은 모두 새로 넣어야 해요. 빠진 항목: API Key, extra_header',
    )
    await waitFor(() => expect(saveButton(dialog)).toBeDisabled())
    expect(within(dialog).getByLabelText(/Base URL/)).toHaveValue('typed')
    fill(dialog, /API Key/, 'new-secret')
    fill(dialog, /extra_header/, 'new-extra')
    expect(saveButton(dialog)).toBeEnabled()
  })

  it.each([
    [403, 'permission_required'],
    [404, 'CREDENTIAL_NOT_FOUND'],
  ])('does not send the reader to the screen they are on after a %i', async (status, code) => {
    await refuse(new ApiError(status, code, 'no'))
    expect(toast.error).toHaveBeenCalledWith(
      '지금은 이 자격증명의 값을 바꿀 수 없어요. 삭제됐거나 내 권한이 바뀌었을 수 있어요.',
    )
  })

  it('asks to try again when the save failed for a passing reason', async () => {
    await refuse(new ApiError(503, 'unavailable', 'down'))
    expect(toast.error).toHaveBeenCalledWith(
      '자격증명 값을 바꾸지 못했어요. 잠시 뒤 다시 시도해 주세요.',
    )
  })
})

it('signs in again in a window that can report how it ended', async () => {
  const popup = { location: { href: 'about:blank' }, close: vi.fn(), focus: vi.fn() }
  const open = vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window)
  api.listTypes.mockResolvedValue([{ ...headerKey, has_oauth: true }])
  api.startOAuth2.mockResolvedValue({ authorization_url: 'https://auth.example/go', state: 's' })
  openDetail('owner', { status: 'auth_needed' })
  await userEvent.click(await screen.findByRole('button', { name: '다시 인증' }))
  await waitFor(() => expect(popup.location.href).toBe('https://auth.example/go'))
  expect(open).toHaveBeenCalledWith('about:blank', 'moldy-oauth', expect.any(String))

  const reads = api.get.mock.calls.length
  act(() => {
    window.dispatchEvent(
      new MessageEvent('message', {
        data: { type: 'moldy.oauth.completed', credentialId: 'cred-1' },
        origin: window.location.origin,
      }),
    )
  })
  await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(reads))
  open.mockRestore()
})

it('shows the current expiry after a competing save and never retries the stale edit', async () => {
  openDetail('owner')
  const date = await screen.findByLabelText('키 만료일(선택)')
  fireEvent.change(date, { target: { value: '2035-12-16' } })
  const before = await api.get.mock.results[0]?.value
  api.get.mockResolvedValue({
    ...before,
    expires_on: '2035-12-04',
    updated_at: '2026-12-24T14:16:00.000130',
  })
  api.update.mockRejectedValueOnce(new ApiError(409, 'stale_version', 'server conflict'))
  await userEvent.click(screen.getByRole('button', { name: '만료일 저장' }))
  await waitFor(() => expect(screen.getByLabelText('키 만료일(선택)')).toHaveValue('2035-12-04'))
  expect(toast.error).toHaveBeenCalledWith(
    '이 자격 증명이 다른 화면에서 변경됐어요. 최신 내용을 확인한 뒤 다시 저장해 주세요.',
  )
  expect(api.update).toHaveBeenCalledWith('cred-1', { expires_on: '2035-12-16' }, before.updated_at)
  expect(screen.queryByRole('button', { name: '만료일 저장' })).toBeNull()
  expect(toast.success).not.toHaveBeenCalled()
})
