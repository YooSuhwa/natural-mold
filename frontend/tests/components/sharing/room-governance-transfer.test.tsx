import { RoomGovernanceTransfer } from '@/components/sharing/room-governance-transfer'
import { ApiError } from '@/lib/api/errors'
import { render, screen, userEvent, waitFor, within } from '../../test-utils'
import { makeOrganization } from '../../unit/hooks/organization-fixtures'
import { orgApiMock } from '../organizations/org-admin-mocks'
import { grantsApiMock } from './sharing-mocks'

vi.mock('@/lib/api/grants', async () => (await import('./sharing-mocks')).grantsApiMock)
vi.mock(
  '@/lib/api/organizations',
  async () => (await import('../organizations/org-admin-mocks')).orgApiMock,
)
vi.mock('sonner', () => ({ toast: { success: vi.fn() } }))

const { grantsApi } = grantsApiMock
const { meOrganizationsApi, orgAdminApi } = orgApiMock

async function selectRecipient() {
  await userEvent.click(screen.getByRole('button', { name: '소유권 이전' }))
  const dialog = await screen.findByRole('dialog', { name: '소유권 이전' })
  const submit = within(dialog).getByRole('button', { name: '소유권 이전' })
  expect(submit).toBeDisabled()
  const picker = within(dialog).getByRole('combobox', { name: '새 소유자' })
  await waitFor(() => expect(picker).toBeEnabled())
  await userEvent.type(picker, 'Jun')
  await within(dialog).findByRole('option', { name: /Jung/ })
  expect(within(dialog).queryByRole('option', { name: /Private group/ })).not.toBeInTheDocument()
  await userEvent.keyboard('{Enter}')
  expect(within(dialog).getByText('이 룸의 소유권을 Jung님에게 넘길까요?')).toBeVisible()
  expect(within(dialog).queryByRole('textbox')).not.toBeInTheDocument()
  return { dialog, submit }
}

describe('RoomGovernanceTransfer', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    meOrganizationsApi.list.mockResolvedValue([makeOrganization()])
    orgAdminApi.searchPrincipals.mockResolvedValue([
      { type: 'group', id: 'g1', display_name: 'Private group', member_count: 1 },
      { type: 'user', id: 'u2', display_name: 'Jung', email: null, member_count: null },
    ])
  })

  it('transfers to the confirmed user without fetching room access or submitting a reason', async () => {
    grantsApi.transfer.mockResolvedValue({})
    const onTransferred = vi.fn()
    render(<RoomGovernanceTransfer roomId="room-1" onTransferred={onTransferred} />)
    const { submit } = await selectRecipient()
    expect(orgAdminApi.searchPrincipals).toHaveBeenCalledWith('org-1', 'Jun', ['user'], 'no-store')
    expect(grantsApi.transfer).not.toHaveBeenCalled()
    await userEvent.click(submit)
    await waitFor(() => expect(onTransferred).toHaveBeenCalledTimes(1))
    expect(grantsApi.transfer).toHaveBeenCalledWith('room', 'room-1', {
      new_owner_id: 'u2',
      keep_manager: false,
    })
    expect(grantsApi.access).not.toHaveBeenCalled()
    expect(grantsApi.list).not.toHaveBeenCalled()
  })

  it('keeps the dialog open and shows a safe error on a rejected transfer', async () => {
    grantsApi.transfer.mockRejectedValue(new ApiError(404, 'not_found', 'private room detail'))
    render(<RoomGovernanceTransfer roomId="room-1" />)
    const { dialog, submit } = await selectRecipient()
    await userEvent.click(submit)
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('찾을 수 없어요.')
    expect(dialog).not.toHaveTextContent('private room detail')
    expect(grantsApi.access).not.toHaveBeenCalled()
  })
})
