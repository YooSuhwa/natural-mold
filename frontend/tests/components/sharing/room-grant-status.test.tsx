import { act } from '@testing-library/react'
import { toast } from 'sonner'

import { ResourceShareDialog } from '@/components/sharing/resource-share-dialog'
import { ApiError } from '@/lib/api/errors'
import ko from '../../../messages/ko.json'
import { render, screen, userEvent, waitFor, within } from '../../test-utils'
import { makeOrganization } from '../../unit/hooks/organization-fixtures'
import { orgApiMock } from '../organizations/org-admin-mocks'
import { accessList, entry, grantsApiMock } from './sharing-mocks'

vi.mock('@/lib/api/grants', async () => (await import('./sharing-mocks')).grantsApiMock)
vi.mock(
  '@/lib/api/organizations',
  async () => (await import('../organizations/org-admin-mocks')).orgApiMock,
)
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'user-me' } }) }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))

const { grantsApi } = grantsApiMock
const roomId = 'room-1'
const recipient = {
  type: 'user',
  id: 'user-lee',
  display_name: 'Lee Park',
  email: null,
  member_count: null,
} as const
const grant = {
  grant_id: 'grant-lee',
  principal: { type: recipient.type, id: recipient.id },
  level: 'member',
  expires_at: null,
  granted_by: 'user-me',
  granted_at: '2026-12-01T00:00:00.123456Z',
} as const

const baseAcl = accessList()
const roomAcl = {
  ...baseAcl,
  items: baseAcl.items.map((row) =>
    row.level === 'consumer' ? { ...row, level: 'member' as const } : row,
  ),
}
const kimGrantId = 'grant-kim'

function openSharing() {
  return render(
    <ResourceShareDialog
      open
      onOpenChange={vi.fn()}
      resourceType="room"
      resourceId={roomId}
      resourceName="Office"
    />,
  )
}

async function selectRecipient() {
  const picker = await screen.findByRole('combobox', { name: '공유할 사람 또는 그룹' })
  await waitFor(() => expect(picker).toBeEnabled())
  await userEvent.type(picker, 'Lee')
  await userEvent.click(await screen.findByRole('option', { name: /Lee Park/ }))
  return screen.getByRole('button', { name: '공유' })
}

async function requestPendingPromotion() {
  grantsApi.create.mockResolvedValue({
    ...grant,
    grant_id: kimGrantId,
    principal: { type: 'user', id: 'user-kim' },
    level: 'manager',
    projection_status: 'pending',
  })
  grantsApi.access.mockResolvedValue({
    ...roomAcl,
    items: roomAcl.items.map((row) =>
      row.grant_id === kimGrantId ? { ...row, level: 'manager' } : row,
    ),
  })
  const role = await screen.findByRole('combobox', { name: 'Kim 역할 변경' })
  await userEvent.click(role)
  await userEvent.click(await screen.findByRole('option', { name: '관리' }))
  expect(await screen.findByText(ko.sharing.projection.pending)).toBeVisible()
}

describe('Room grant confirmation', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    orgApiMock.meOrganizationsApi.list.mockResolvedValue([makeOrganization()])
    orgApiMock.orgAdminApi.searchPrincipals.mockResolvedValue([recipient])
    grantsApi.access.mockResolvedValueOnce(roomAcl).mockResolvedValue({
      ...roomAcl,
      items: [
        ...roomAcl.items,
        entry({ principal: recipient, grant_id: grant.grant_id, level: 'member', revocable: true }),
      ],
    })
  })

  it('shows a confirmed invite after one submission and refreshes the ACL', async () => {
    grantsApi.create.mockResolvedValue({ ...grant, projection_status: 'confirmed' })
    openSharing()
    await userEvent.click(await selectRecipient())
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Lee Park에게 공유했어요.'))
    expect(grantsApi.create).toHaveBeenCalledTimes(1)
    expect(grantsApi.access).toHaveBeenCalledTimes(2)
    expect(grantsApi.roomProjection).not.toHaveBeenCalled()
  })

  it('does not treat a room response without confirmation as a successful invite', async () => {
    grantsApi.create.mockResolvedValue(grant)
    openSharing()
    await userEvent.click(await selectRecipient())
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(ko.sharing.projection.unknown))
    expect(toast.success).not.toHaveBeenCalled()
    expect(grantsApi.roomProjection).not.toHaveBeenCalled()
  })

  it('confirms a pending invite by reading the original grant version without another write', async () => {
    const confirmed = { grant_id: grant.grant_id, projection_status: 'confirmed' } as const
    const finalRead = Promise.withResolvers<typeof confirmed>()
    grantsApi.create.mockResolvedValue({ ...grant, projection_status: 'pending' })
    grantsApi.roomProjection
      .mockResolvedValueOnce({ grant_id: grant.grant_id, projection_status: 'pending' })
      .mockReturnValueOnce(finalRead.promise)
    openSharing()
    await userEvent.click(await selectRecipient())
    expect(await screen.findByText(ko.sharing.projection.pending)).toBeVisible()
    await waitFor(() => expect(grantsApi.roomProjection).toHaveBeenCalledTimes(2), {
      timeout: 4000,
    })
    expect(toast.success).not.toHaveBeenCalled()
    expect(screen.queryByText(ko.sharing.projection.confirmed)).not.toBeInTheDocument()
    for (const args of grantsApi.roomProjection.mock.calls) {
      expect(args).toEqual([roomId, grant.grant_id, grant.granted_at, expect.any(AbortSignal)])
    }
    await act(async () => finalRead.resolve(confirmed))
    expect(await screen.findByText(ko.sharing.projection.confirmed)).toBeVisible()
    expect(screen.queryByText(ko.sharing.projection.pending)).not.toBeInTheDocument()
    expect(grantsApi.create).toHaveBeenCalledTimes(1)
  })

  it('stops checking a pending role change after five reads without replaying it', async () => {
    const pending = { grant_id: kimGrantId, projection_status: 'pending' } as const
    const initialRead = Promise.withResolvers<typeof pending>()
    grantsApi.roomProjection.mockReturnValueOnce(initialRead.promise).mockResolvedValue(pending)
    const view = openSharing()
    await requestPendingPromotion()
    await waitFor(() =>
      expect(screen.getByRole('combobox', { name: 'Kim 역할 변경' })).toHaveTextContent('관리'),
    )
    await waitFor(() => expect(grantsApi.roomProjection).toHaveBeenCalledTimes(1))
    vi.useFakeTimers()
    try {
      await act(async () => initialRead.resolve(pending))
      for (let interval = 0; interval < 8; interval++) {
        await act(() => vi.advanceTimersByTimeAsync(2500))
      }
      expect(screen.getByText(ko.sharing.projection.stopped)).toBeVisible()
      expect(screen.queryByText(ko.sharing.projection.pending)).not.toBeInTheDocument()
      expect(grantsApi.roomProjection).toHaveBeenCalledTimes(5)
      await act(() => vi.advanceTimersByTimeAsync(60_000))
      expect(grantsApi.roomProjection).toHaveBeenCalledTimes(5)
      expect(grantsApi.create).toHaveBeenCalledTimes(1)
      expect(toast.success).not.toHaveBeenCalled()
    } finally {
      view.unmount()
      vi.useRealTimers()
    }
  })

  it('clears the visible ACL when the grant disappears and the writer loses access', async () => {
    const gone = Promise.withResolvers<never>()
    const deniedAccess = Promise.withResolvers<never>()
    grantsApi.create.mockResolvedValue({ ...grant, projection_status: 'pending' })
    grantsApi.roomProjection.mockReturnValueOnce(gone.promise)
    openSharing()
    await userEvent.click(await selectRecipient())
    expect(await screen.findByText(ko.sharing.projection.pending)).toBeVisible()
    expect(screen.getByText('Team')).toBeVisible()
    await waitFor(() => expect(grantsApi.roomProjection).toHaveBeenCalledTimes(1))
    const aclReads = grantsApi.access.mock.calls.length
    grantsApi.access.mockReturnValue(deniedAccess.promise)
    await act(async () => gone.reject(new ApiError(404, 'not_found', 'private grant')))
    await waitFor(() => expect(grantsApi.access.mock.calls.length).toBeGreaterThan(aclReads))
    expect(screen.queryByText('Team')).not.toBeInTheDocument()
    expect(screen.queryByText('Lee Park')).not.toBeInTheDocument()
    expect(screen.queryByText(ko.sharing.projection.pending)).not.toBeInTheDocument()
    expect(screen.queryByText(ko.sharing.projection.confirmed)).not.toBeInTheDocument()
    await act(async () => deniedAccess.reject(new ApiError(404, 'not_found', 'private list')))
    expect(await screen.findByRole('alert')).toHaveTextContent('찾을 수 없어요.')
    expect(screen.queryByText('Team')).not.toBeInTheDocument()
    expect(screen.queryByText(ko.sharing.projection.pending)).not.toBeInTheDocument()
    expect(screen.queryByText(ko.sharing.projection.confirmed)).not.toBeInTheDocument()
    expect(screen.queryByText(/private list|private grant/)).not.toBeInTheDocument()
    expect(toast.success).not.toHaveBeenCalled()
    expect(grantsApi.create).toHaveBeenCalledTimes(1)
  })

  it('shows the denied outcome without claiming the user has room access', async () => {
    grantsApi.create.mockResolvedValue({ ...grant, projection_status: 'pending' })
    grantsApi.roomProjection.mockResolvedValue({
      grant_id: grant.grant_id,
      projection_status: 'denied',
    })
    openSharing()
    await userEvent.click(await selectRecipient())
    expect(await screen.findByText(ko.sharing.projection.denied)).toBeVisible()
    expect(screen.queryByText(ko.sharing.projection.confirmed)).not.toBeInTheDocument()
    expect(toast.success).not.toHaveBeenCalled()
    expect(grantsApi.roomProjection).toHaveBeenCalledTimes(1)
    expect(grantsApi.create).toHaveBeenCalledTimes(1)
  })

  it('cancels the pending check when the sharing dialog closes', async () => {
    const confirmed = { grant_id: grant.grant_id, projection_status: 'confirmed' } as const
    const delayed = Promise.withResolvers<typeof confirmed>()
    grantsApi.create.mockResolvedValue({ ...grant, projection_status: 'pending' })
    grantsApi.roomProjection.mockReturnValueOnce(delayed.promise)
    const view = openSharing()
    await userEvent.click(await selectRecipient())
    expect(await screen.findByText(ko.sharing.projection.pending)).toBeVisible()
    await waitFor(() => expect(grantsApi.roomProjection).toHaveBeenCalledTimes(1))
    const signal: AbortSignal = grantsApi.roomProjection.mock.calls[0][3]
    expect(signal.aborted).toBe(false)
    view.unmount()
    expect(signal.aborted).toBe(true)
    await act(async () => delayed.resolve(confirmed))
    expect(screen.queryByText(ko.sharing.projection.confirmed)).not.toBeInTheDocument()
    expect(toast.success).not.toHaveBeenCalled()
    expect(grantsApi.create).toHaveBeenCalledTimes(1)
  })

  it('ignores a delayed confirmation after the pending grant is revoked', async () => {
    const confirmed = { grant_id: kimGrantId, projection_status: 'confirmed' } as const
    const delayed = Promise.withResolvers<typeof confirmed>()
    grantsApi.roomProjection.mockReturnValueOnce(delayed.promise)
    grantsApi.revoke.mockImplementationOnce(async () => {
      grantsApi.access.mockResolvedValue({
        ...roomAcl,
        items: roomAcl.items.filter((row) => row.grant_id !== kimGrantId),
      })
    })
    openSharing()
    await requestPendingPromotion()
    await waitFor(() => expect(grantsApi.roomProjection).toHaveBeenCalledTimes(1))
    const signal: AbortSignal = grantsApi.roomProjection.mock.calls[0][3]
    await userEvent.click(screen.getByRole('button', { name: 'Kim 공유 회수' }))
    const confirm = await screen.findByRole('alertdialog')
    await userEvent.click(within(confirm).getByRole('button', { name: '회수' }))
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Kim의 공유를 회수했어요.'))
    expect(signal.aborted).toBe(true)
    await act(async () => delayed.resolve(confirmed))
    expect(screen.queryByText(ko.sharing.projection.confirmed)).not.toBeInTheDocument()
    expect(screen.queryByText(ko.sharing.projection.pending)).not.toBeInTheDocument()
    expect(screen.queryByText('Kim')).not.toBeInTheDocument()
    expect(toast.success).toHaveBeenCalledTimes(1)
    expect(grantsApi.revoke).toHaveBeenCalledWith(kimGrantId)
    expect(grantsApi.create).toHaveBeenCalledTimes(1)
  })
})
