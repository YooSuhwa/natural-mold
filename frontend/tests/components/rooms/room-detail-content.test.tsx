import { ApiError } from '@/lib/api/errors'
import { RoomDetailContent } from '@/features/rooms/components/room-detail-content'
import type { RoomDetail } from '@/lib/types/room'
import { render, screen, userEvent, waitFor, within } from '../../test-utils'

const hooks = vi.hoisted(() => ({
  surface: vi.fn(),
  useRoomsAvailability: vi.fn(),
  useRoom: vi.fn(),
  useRoomGovernance: vi.fn(),
  useRoomParticipants: vi.fn(),
  useUpdateRoom: vi.fn(),
  useArchiveRoom: vi.fn(),
  useRestoreRoom: vi.fn(),
  useDeleteRoom: vi.fn(),
  useUpdateRoomAgent: vi.fn(),
  useRemoveRoomAgent: vi.fn(),
}))
vi.mock('@/lib/hooks/use-rooms', () => hooks)
vi.mock('@/components/chat/moldy-chat', () => ({
  MoldyChat: (props: { preset: string; surface: string; room: RoomDetail }) => {
    hooks.surface(props)
    return null
  },
}))
const navigation = vi.hoisted(() => ({ replace: vi.fn() }))
vi.mock('next/navigation', () => ({ useRouter: () => navigation }))

const room: RoomDetail = {
  id: 'room-1',
  name: 'Room One',
  purpose: 'Room purpose',
  owner_user_id: 'user-1',
  permissions: ['can_view'],
  response_mode: 'mention_only',
  archived_at: null,
  created_at: '2026-12-01',
  updated_at: '2026-12-01',
  last_activity_at: '2026-12-01',
}
const ownerPermissions = [
  'can_view',
  'can_share',
  'can_revoke',
  'can_edit_room',
  'can_govern',
  'can_archive',
  'can_delete',
]

describe('room detail', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    hooks.useRoomsAvailability.mockReturnValue({
      canRead: true,
      canCreate: true,
      orgId: 'org-1',
      userId: 'user-1',
    })
    hooks.useRoom.mockReturnValue({ data: room })
    hooks.useRoomGovernance.mockReturnValue({})
    hooks.useRoomParticipants.mockReturnValue({
      data: {
        humans: [
          { user_id: 'u', display_name: 'Morgan', role: 'editor', sources: ['direct', 'group'] },
        ],
        agents: [],
      },
    })
    const mutation = { isPending: false, mutate: vi.fn(), mutateAsync: vi.fn() }
    for (const hook of [
      hooks.useArchiveRoom,
      hooks.useRestoreRoom,
      hooks.useDeleteRoom,
      hooks.useUpdateRoom,
      hooks.useUpdateRoomAgent,
      hooks.useRemoveRoomAgent,
    ])
      hook.mockReturnValue(mutation)
  })

  it('loads only the visible tab and displays each person once with their current membership sources', async () => {
    render(<RoomDetailContent roomId={room.id} />)
    expect(screen.getByRole('heading', { name: 'Room One' })).toBeVisible()
    expect(hooks.surface).toHaveBeenCalledWith({ preset: 'room', surface: 'chat', room })
    await userEvent.click(screen.getByRole('tab', { name: '개요' }))
    expect(screen.getByText('Room purpose')).toBeVisible()
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
    expect(hooks.useRoomParticipants).not.toHaveBeenCalled()
    const overview = screen.getByRole('tab', { name: '개요' })
    overview.focus()
    await userEvent.keyboard('{ArrowRight}{Enter}')
    expect(await screen.findByRole('heading', { name: '사람 1명' })).toBeVisible()
    expect(screen.getAllByText('Morgan')).toHaveLength(1)
    expect(screen.getByText('그룹으로 참여')).toBeVisible()
    expect(screen.getByText('직접 초대')).toBeVisible()
    expect(screen.queryByRole('button', { name: '사람 초대 및 권한 관리' })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('tab', { name: '파일' }))
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(hooks.surface).toHaveBeenLastCalledWith({ preset: 'room', surface: 'files', room })
  })

  it('opens a retained room in the separate office app only when Office is enabled', () => {
    const { rerender } = render(<RoomDetailContent roomId={room.id} />)
    expect(screen.queryByRole('link', { name: '3D로 보기' })).not.toBeInTheDocument()
    hooks.useRoomsAvailability.mockReturnValue({
      canRead: true,
      canCreate: false,
      officeEnabled: true,
    })
    rerender(<RoomDetailContent roomId={room.id} />)
    expect(screen.getByRole('link', { name: '3D로 보기' })).toHaveAttribute(
      'href',
      '/office/rooms/' + room.id,
    )
    hooks.useRoom.mockReturnValue({
      isError: true,
      error: new ApiError(404, 'not_found', 'missing'),
    })
    hooks.useRoomGovernance.mockReturnValue({ data: { ...room, permissions: ['can_revoke'] } })
    rerender(<RoomDetailContent roomId={room.id} />)
    expect(screen.queryByRole('link', { name: '3D로 보기' })).not.toBeInTheDocument()
  })

  it('keeps the archived room readable and removes edit and invitation controls', async () => {
    hooks.useRoom.mockReturnValue({
      data: { ...room, archived_at: '2026-12-02', permissions: ownerPermissions },
    })
    render(<RoomDetailContent roomId={room.id} />)
    expect(screen.getByRole('status')).toHaveTextContent('보관한 룸입니다')
    expect(screen.getByRole('button', { name: '룸 복원' })).toBeEnabled()
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('tab', { name: '참여자' }))
    expect(await screen.findByText('Morgan')).toBeVisible()
    expect(screen.queryByRole('button', { name: '사람 초대 및 권한 관리' })).not.toBeInTheDocument()
  })

  it('replaces cached participant content with limited governor actions after losing view', async () => {
    const { rerender } = render(<RoomDetailContent roomId={room.id} />)
    await userEvent.click(screen.getByRole('tab', { name: '참여자' }))
    expect(await screen.findByText('Morgan')).toBeVisible()
    hooks.useRoom.mockReturnValue({
      data: room,
      isError: true,
      error: new ApiError(404, 'not_found', 'missing'),
    })
    hooks.useRoomGovernance.mockReturnValue({
      data: {
        id: room.id,
        archived_at: null,
        permissions: ['can_govern', 'can_archive', 'can_delete'],
      },
    })
    rerender(<RoomDetailContent roomId={room.id} />)
    expect(hooks.useRoomGovernance).toHaveBeenLastCalledWith(room.id, true)
    expect(screen.getByRole('heading', { name: '룸 관리' })).toBeVisible()
    expect(screen.getByRole('button', { name: '룸 보관' })).toBeEnabled()
    for (const text of ['Room One', 'Room purpose', 'Morgan', '공통 지침'])
      expect(screen.queryByText(text)).not.toBeInTheDocument()
    expect(screen.queryByRole('tablist')).not.toBeInTheDocument()
  })

  it('hides cached data when both access checks are denied, including a prior governance result', () => {
    hooks.useRoom.mockReturnValue({
      data: room,
      isError: true,
      error: new ApiError(404, 'not_found', 'missing'),
    })
    hooks.useRoomGovernance.mockReturnValue({
      data: { id: room.id, permissions: ['can_govern'] },
      isError: true,
      error: new ApiError(404, 'not_found', 'missing'),
    })
    render(<RoomDetailContent roomId={room.id} />)
    expect(screen.getByRole('heading', { name: '룸을 열 수 없습니다' })).toBeVisible()
    expect(screen.getByRole('link', { name: '룸 목록으로' })).toHaveAttribute('href', '/projects')
    expect(screen.queryByText('Room One')).not.toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    expect(hooks.useRoomParticipants).not.toHaveBeenCalled()
  })

  it('does not consult detail or governance during an operator stop', () => {
    hooks.useRoomsAvailability.mockReturnValue({ canRead: false, canCreate: false })
    render(<RoomDetailContent roomId={room.id} />)
    expect(screen.getByRole('heading', { name: '룸을 열 수 없습니다' })).toBeVisible()
    expect(hooks.useRoom).not.toHaveBeenCalled()
    expect(hooks.useRoomGovernance).not.toHaveBeenCalled()
  })

  it('shows retained content after ordinary disable and keeps authorized access revocation available', async () => {
    hooks.useRoomsAvailability.mockReturnValue({ canRead: true, canCreate: false })
    hooks.useRoom.mockReturnValue({ data: { ...room, permissions: ownerPermissions } })
    render(<RoomDetailContent roomId={room.id} />)
    expect(screen.getByRole('status')).toHaveTextContent('기존 룸은 읽기 전용')
    await userEvent.click(screen.getByRole('tab', { name: '개요' }))
    expect(screen.getByText('Room purpose')).toBeVisible()
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '룸 보관' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '룸 삭제' })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('tab', { name: '참여자' }))
    expect(await screen.findByText('Morgan')).toBeVisible()
    expect(screen.getByRole('button', { name: '공유 권한 회수' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: '사람 초대 및 권한 관리' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '에이전트 초대' })).not.toBeInTheDocument()
  })

  it('offers revocation on the retained governance URL without room contents or directory access', () => {
    hooks.useRoomsAvailability.mockReturnValue({ canRead: true, canCreate: false, enabled: false })
    hooks.useRoom.mockReturnValue({
      isError: true,
      error: new ApiError(404, 'not_found', 'missing'),
    })
    hooks.useRoomGovernance.mockReturnValue({
      data: { id: room.id, archived_at: null, permissions: ['can_revoke'] },
    })
    render(<RoomDetailContent roomId={room.id} />)
    expect(screen.getByRole('heading', { name: '룸 관리' })).toBeVisible()
    expect(screen.getByRole('button', { name: '공유 권한 회수' })).toBeEnabled()
    expect(screen.queryByRole('tablist')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '룸 보관' })).not.toBeInTheDocument()
    expect(hooks.useRoomParticipants).not.toHaveBeenCalled()
  })

  it('confirms deletion and returns to the room list on success', async () => {
    const remove = vi.fn().mockResolvedValue(undefined)
    hooks.useDeleteRoom.mockReturnValue({ mutateAsync: remove })
    hooks.useRoom.mockReturnValue({ data: { ...room, permissions: ownerPermissions } })
    render(<RoomDetailContent roomId={room.id} />)
    await userEvent.click(screen.getByRole('button', { name: '룸 삭제' }))
    const dialog = await screen.findByRole('alertdialog', { name: '룸을 삭제할까요?' })
    expect(remove).not.toHaveBeenCalled()
    await userEvent.click(within(dialog).getByRole('button', { name: '삭제' }))
    await waitFor(() => expect(navigation.replace).toHaveBeenCalledWith('/projects'))
    expect(remove).toHaveBeenCalledTimes(1)
  })
})
