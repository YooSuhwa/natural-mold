import { QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent } from '@testing-library/react'
import { toast } from 'sonner'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/lib/api/errors'
import { connectionRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { credentialQueryKeys } from '@/lib/query-keys/credentials'

import {
  createTestQueryClient,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from '../../../../../tests/test-utils'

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

const headerKeyType = {
  key: 'http_api_key',
  display_name: 'HTTP API Key',
  category: 'http',
  extends: [],
  properties: [
    {
      name: 'header_name',
      display_name: 'Header Name',
      kind: 'string',
      required: true,
      placeholder: 'X-API-Key',
    },
    { name: 'api_key', display_name: 'API Key', kind: 'password', required: true },
  ],
  has_test: false,
  has_oauth: false,
}

const sharedCredential = {
  id: 'c-shared',
  name: 'Team search',
  definition_key: 'http_api_key',
  field_keys: ['header_name', 'api_key'],
  updated_at: '2026-12-26T01:02:03.123456',
  status: 'disabled',
  is_system: false,
}

const sharedKey = () =>
  connectionRequirement(
    { reason: 'expired' },
    { kind: 'api_key', credential_id: 'c-shared', definition_key: 'http_api_key' },
    { id: 'tool-1', type: 'tool', name: 'Search' },
  )

const notReadyShared = {
  overall: 'needs_connection',
  items: [
    {
      kind: 'tool',
      id: 'tool-1',
      name: 'Search',
      required: true,
      result: 'connect_by_me',
      credential: { mode: 'shared', status: 'disabled', credential_id: 'c-shared' },
    },
  ],
}

function renderCard(onAllDone = vi.fn()) {
  render(
    <ConnectionRequiredCard
      requirements={[sharedKey()]}
      surface="start"
      agentId="agent-1"
      onAllDone={onAllDone}
    />,
  )
  return onAllDone
}

async function openReplaceDialog() {
  await userEvent.click(screen.getByRole('button', { name: '키 등록하기' }))
  return screen.findByRole('dialog', { name: 'Search 공유 키 바꾸기' })
}

async function replaceWith(dialog: HTMLElement, secret: string) {
  fireEvent.change(await within(dialog).findByLabelText(/API Key/), {
    target: { value: secret },
  })
  await userEvent.click(within(dialog).getByRole('button', { name: '키 바꾸기' }))
  const confirm = await screen.findByRole('alertdialog', { name: '공유 키를 바꿀까요?' })
  await userEvent.click(within(confirm).getByRole('button', { name: '바꾸기' }))
}

beforeEach(() => {
  vi.clearAllMocks()
  credentials.list.mockResolvedValue([])
  credentials.listTypes.mockResolvedValue([headerKeyType])
  credentials.get.mockResolvedValue(sharedCredential)
  credentials.update.mockResolvedValue({ id: 'c-shared', status: 'active' })
  tools.get.mockResolvedValue({
    id: 'tool-1',
    credential_mode: 'shared',
    credential_id: 'c-shared',
  })
  readiness.get.mockResolvedValue({
    overall: 'ready',
    items: [{ kind: 'tool', id: 'tool-1', name: 'Search', required: true, result: 'ready' }],
  })
})

describe('shared key replace keeps what the owner does not retype', () => {
  it('sends only the new secret and asks the server to keep the other stored values', async () => {
    const onAllDone = renderCard()
    const dialog = await openReplaceDialog()
    expect(within(dialog).getByText(/비워 두면 지금 값을 그대로 써요/)).toBeInTheDocument()

    await replaceWith(dialog, 'new-secret')

    await waitFor(() =>
      expect(credentials.update).toHaveBeenCalledWith(
        'c-shared',
        {
          data: { api_key: 'new-secret' },
          merge_data: true,
          status: 'active',
        },
        sharedCredential.updated_at,
      ),
    )
    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
  })

  it('also changes a non-secret value the owner does type', async () => {
    renderCard()
    const dialog = await openReplaceDialog()
    fireEvent.change(await within(dialog).findByLabelText(/Header Name/), {
      target: { value: 'X-New-Header' },
    })

    await replaceWith(dialog, 'new-secret')

    await waitFor(() =>
      expect(credentials.update).toHaveBeenCalledWith(
        'c-shared',
        {
          data: { header_name: 'X-New-Header', api_key: 'new-secret' },
          merge_data: true,
          status: 'active',
        },
        sharedCredential.updated_at,
      ),
    )
  })

  it('저장한 대화에서 편집 중 키가 바뀌면 재개를 멈추고 새 버전으로 다시 확인한다', async () => {
    const onAllDone = vi.fn()
    const client = createTestQueryClient()
    render(
      <QueryClientProvider client={client}>
        <ConnectionRequiredCard
          requirements={[sharedKey()]}
          surface="failed"
          agentId="agent-1"
          onAllDone={onAllDone}
        />
      </QueryClientProvider>,
    )
    const dialog = await openReplaceDialog()
    fireEvent.change(await within(dialog).findByLabelText(/API Key/), {
      target: { value: 'first-edit' },
    })
    const current = { ...sharedCredential, updated_at: '2026-12-26T01:02:03.123457' }
    credentials.get.mockResolvedValue(current)
    await act(async () => {
      await client.invalidateQueries({ queryKey: credentialQueryKeys.detail('c-shared') })
    })
    credentials.update.mockRejectedValueOnce(new ApiError(409, 'stale_version', 'conflict'))
    await userEvent.click(within(dialog).getByRole('button', { name: '키 바꾸기' }))
    const confirm = await screen.findByRole('alertdialog', { name: '공유 키를 바꿀까요?' })
    expect(credentials.update).not.toHaveBeenCalled()
    await userEvent.click(within(confirm).getByRole('button', { name: '바꾸기' }))

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        '이 자격 증명이 다른 화면에서 변경됐어요. 최신 내용을 확인한 뒤 다시 저장해 주세요.',
      ),
    )
    expect(credentials.update).toHaveBeenCalledExactlyOnceWith(
      'c-shared',
      { data: { api_key: 'first-edit' }, merge_data: true, status: 'active' },
      sharedCredential.updated_at,
    )
    expect(toast.success).not.toHaveBeenCalled()
    expect(onAllDone).not.toHaveBeenCalled()
    expect(credentials.create).not.toHaveBeenCalled()
    expect(bindings.bind).not.toHaveBeenCalled()

    const reopened = await openReplaceDialog()
    expect(await within(reopened).findByLabelText(/API Key/)).toHaveValue('')
    await replaceWith(reopened, 'next-edit')
    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
    expect(credentials.update).toHaveBeenCalledTimes(2)
    expect(credentials.update).toHaveBeenLastCalledWith(
      'c-shared',
      { data: { api_key: 'next-edit' }, merge_data: true, status: 'active' },
      current.updated_at,
    )
  })

  it('does not let the owner save without a new secret', async () => {
    renderCard()
    const dialog = await openReplaceDialog()
    fireEvent.change(await within(dialog).findByLabelText(/Header Name/), {
      target: { value: 'X-New-Header' },
    })
    expect(within(dialog).getByRole('button', { name: '키 바꾸기' })).toBeDisabled()
  })
})

describe('a shared key whose secret is optional', () => {
  const endpointVersion = '2026-12-26T01:02:04.123456'
  const endpointType = {
    key: 'openai_compatible',
    display_name: 'OpenAI Compatible Endpoint',
    category: 'llm',
    extends: [],
    properties: [
      { name: 'base_url', display_name: 'Base URL', kind: 'string', required: true },
      {
        name: 'api_key',
        display_name: 'API Key (optional)',
        kind: 'password',
        required: false,
        type_options: { password: true },
      },
    ],
    has_test: false,
    has_oauth: false,
  }

  beforeEach(() => {
    credentials.listTypes.mockResolvedValue([endpointType])
    credentials.get.mockResolvedValue({
      id: 'c-shared',
      name: 'Team endpoint',
      updated_at: endpointVersion,
      definition_key: 'openai_compatible',
      field_keys: ['base_url'],
      status: 'disabled',
      is_system: false,
    })
  })

  async function confirmReplace(dialog: HTMLElement) {
    await userEvent.click(within(dialog).getByRole('button', { name: '키 바꾸기' }))
    const confirm = await screen.findByRole('alertdialog', { name: '공유 키를 바꿀까요?' })
    await userEvent.click(within(confirm).getByRole('button', { name: '바꾸기' }))
  }

  it('lets the owner turn the key back on without typing anything and keeps every stored value', async () => {
    const onAllDone = renderCard()
    const dialog = await openReplaceDialog()
    await within(dialog).findByLabelText(/Base URL/)
    expect(within(dialog).getByRole('button', { name: '키 바꾸기' })).toBeEnabled()

    await confirmReplace(dialog)

    await waitFor(() =>
      expect(credentials.update).toHaveBeenCalledWith(
        'c-shared',
        { status: 'active' },
        endpointVersion,
      ),
    )
    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
  })

  it('sends only the field the owner changes', async () => {
    renderCard()
    const dialog = await openReplaceDialog()
    fireEvent.change(await within(dialog).findByLabelText(/Base URL/), {
      target: { value: 'https://new-host/v1' },
    })

    await confirmReplace(dialog)

    await waitFor(() =>
      expect(credentials.update).toHaveBeenCalledWith(
        'c-shared',
        {
          data: { base_url: 'https://new-host/v1' },
          merge_data: true,
          status: 'active',
        },
        endpointVersion,
      ),
    )
  })
})

describe('a key whose sharing could not be read', () => {
  it('creates nothing and asks to try again when the tool cannot be read', async () => {
    tools.get.mockRejectedValue(new ApiError(503, 'unavailable', 'down', null))
    readiness.get.mockRejectedValue(new ApiError(503, 'unavailable', 'down', null))
    renderCard()

    await userEvent.click(screen.getByRole('button', { name: '키 등록하기' }))

    expect(
      await screen.findByText(
        '지금은 이 키를 확인하지 못했어요. 잠시 뒤 ‘키 등록하기’를 다시 눌러 주세요.',
      ),
    ).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(credentials.create).not.toHaveBeenCalled()
    expect(bindings.bind).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: '키 등록하기' })).toBeEnabled()

    tools.get.mockResolvedValue({
      id: 'tool-1',
      credential_mode: 'shared',
      credential_id: 'c-shared',
    })
    await openReplaceDialog()
  })

  it('opens the replace dialog from the agent check when the owner may use but not view the tool', async () => {
    tools.get.mockRejectedValue(new ApiError(403, 'permission_required', 'no', null))
    readiness.get.mockResolvedValue(notReadyShared)
    renderCard()

    await openReplaceDialog()
    expect(readiness.get).toHaveBeenCalledWith('agent-1')
    expect(credentials.create).not.toHaveBeenCalled()
  })
})

describe('replace dialog that cannot do its job', () => {
  it('says the key cannot be replaced here when the key types fail to load', async () => {
    credentials.listTypes.mockRejectedValue(new ApiError(503, 'unavailable', 'down', null))
    renderCard()
    const dialog = await openReplaceDialog()

    expect(
      await within(dialog).findByText(
        '지금은 여기서 이 키를 바꿀 수 없어요. 자격증명 화면에서 키 상태를 확인해 주세요.',
      ),
    ).toBeInTheDocument()
    expect(within(dialog).queryByText('자격증명을 불러오는 중이에요')).toBeNull()
  })

  it('says the key cannot be replaced here when its type is not offered', async () => {
    credentials.listTypes.mockResolvedValue([])
    renderCard()
    const dialog = await openReplaceDialog()

    expect(
      await within(dialog).findByText(
        '지금은 여기서 이 키를 바꿀 수 없어요. 자격증명 화면에서 키 상태를 확인해 주세요.',
      ),
    ).toBeInTheDocument()
  })

  it('does not promise a retry when the key is gone or no longer the reader’s', async () => {
    credentials.update.mockRejectedValue(new ApiError(404, 'credential_not_found', 'gone', null))
    const onAllDone = renderCard()
    const dialog = await openReplaceDialog()
    await replaceWith(dialog, 'new-secret')

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        '지금은 여기서 이 키를 바꿀 수 없어요. 자격증명 화면에서 키 상태를 확인해 주세요.',
      ),
    )
    expect(onAllDone).not.toHaveBeenCalled()
  })

  it('asks to try again when the save failed for a passing reason', async () => {
    credentials.update.mockRejectedValue(new ApiError(503, 'unavailable', 'down', null))
    renderCard()
    const dialog = await openReplaceDialog()
    await replaceWith(dialog, 'new-secret')

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        '공유 키를 바꾸지 못했어요. 잠시 뒤 다시 시도해 주세요.',
      ),
    )
  })
})
