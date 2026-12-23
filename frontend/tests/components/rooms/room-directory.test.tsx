import { act, fireEvent } from '@testing-library/react'

import { RoomDirectory } from '@/features/rooms/components/room-directory'
import { ApiError } from '@/lib/api/errors'
import type { RoomCreateResult, RoomListFilter, RoomSummary } from '@/lib/types/room'
import { render, screen, userEvent, waitFor, within } from '../../test-utils'

const hooks = vi.hoisted(() => ({
  availability: vi.fn(),
  list: vi.fn<(options: RoomListFilter) => unknown>(),
  create:
    vi.fn<(input: undefined, callbacks: { onSuccess: (room: RoomCreateResult) => void }) => void>(),
  createState: vi.fn(),
  push: vi.fn(),
}))

vi.mock('@/lib/hooks/use-rooms', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/hooks/use-rooms')>()),
  useRoomsAvailability: hooks.availability,
  useRooms: hooks.list,
  useCreateRoom: hooks.createState,
}))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: hooks.push }),
}))

const available = {
  enabled: true,
  canCreate: true,
  orgId: 'org-a',
  userId: 'viewer-a',
  isPending: false,
  isError: false,
  error: null,
  refetch: vi.fn(),
}

function room(id: string, name: string | null): RoomSummary {
  return {
    id,
    name,
    purpose: null,
    response_mode: 'mention_only',
    created_at: '2026-12-01T08:00:00Z',
    updated_at: '2026-12-01T08:00:00Z',
    last_activity_at: '2026-12-01T08:00:00Z',
    archived_at: null,
  }
}

const namedRoom = room('reports', '영업 보고')
const unnamedRoom = room('new', null)

const creationResult = {
  ...room('created-on-server', '비공개 룸 제목'),
  purpose: '비공개 룸 목적',
  owner_user_id: 'owner',
  permissions: [],
  projection_status: 'confirmed' as const,
}
const pendingCreation = { ...creationResult, projection_status: 'pending' as const }

function setCreateState({
  data,
  isPending = false,
  error,
}: { data?: RoomCreateResult; isPending?: boolean; error?: Error } = {}) {
  hooks.createState.mockReturnValue({
    mutate: hooks.create,
    data,
    isPending,
    isIdle: !data && !isPending && !error,
    isError: !!error,
    error,
  })
}

function page(items = [namedRoom, unnamedRoom], hasMore = false) {
  return {
    data: { items, has_more: hasMore, pinned: null },
    isPending: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }
}

function lastOptions() {
  const options = hooks.list.mock.lastCall?.[0]
  expect(options).toBeDefined()
  return { archived: false, offset: 0, search: '', ...options }
}

describe('RoomDirectory', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    hooks.availability.mockReturnValue(available)
    hooks.list.mockReturnValue(page())
    setCreateState()
  })

  it('links named and untitled rooms and supports moving focus with the keyboard', async () => {
    render(<RoomDirectory />)
    expect(screen.getByRole('heading', { level: 1, name: '프로젝트' })).toBeVisible()
    const first = screen.getByRole('link', { name: '영업 보고' })
    const second = screen.getByRole('link', { name: '새 룸' })
    expect(first).toHaveAttribute('href', '/projects/reports')
    expect(second).toHaveAttribute('href', '/projects/new')
    first.focus()
    await userEvent.keyboard('{ArrowDown}')
    await waitFor(() => expect(second).toHaveFocus())
    await userEvent.keyboard('{Home}')
    await waitFor(() => expect(first).toHaveFocus())
  })

  it('requests the next page and resets to page one when searching or filtering', async () => {
    hooks.list.mockReturnValue(page([namedRoom], true))
    render(<RoomDirectory />)
    const next = () => screen.getByRole('button', { name: '다음 페이지' })
    await userEvent.click(next())
    expect(lastOptions()).toMatchObject({ limit: 50, offset: 50 })
    const input = screen.getByRole('textbox', { name: '룸 검색' })
    fireEvent.change(input, { target: { value: '영' } })
    fireEvent.change(input, { target: { value: '영업' } })
    await waitFor(() => expect(lastOptions()).toMatchObject({ search: '영업', offset: 0 }))
    expect(hooks.list.mock.calls.some(([options]) => options.search === '영')).toBe(false)
    await userEvent.click(next())
    expect(lastOptions()).toMatchObject({ search: '영업', offset: 50 })
    const archived = screen.getByRole('button', { name: '보관됨' })
    await userEvent.click(archived)
    expect(archived).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: '진행 중' })).toHaveAttribute('aria-pressed', 'false')
    expect(lastOptions()).toMatchObject({ archived: true, offset: 0 })
  })

  it('opens the new room immediately when creation returns confirmed access', async () => {
    render(<RoomDirectory />)
    await userEvent.click(screen.getByRole('button', { name: '룸 만들기' }))
    act(() => hooks.create.mock.calls[0][1].onSuccess(creationResult))
    expect(hooks.push).toHaveBeenCalledWith('/projects/created-on-server')
  })

  it('waits for confirmed access before opening a room with a pending projection', async () => {
    const { rerender } = render(<RoomDirectory />)
    await userEvent.click(screen.getByRole('button', { name: '룸 만들기' }))
    expect(hooks.create).toHaveBeenCalledOnce()
    expect(hooks.create.mock.lastCall?.[0]).toBeUndefined()
    setCreateState({ isPending: true })
    rerender(<RoomDirectory />)
    expect(screen.getByRole('status')).toHaveTextContent('룸을 준비하는 중입니다.')
    expect(hooks.push).not.toHaveBeenCalled()
    setCreateState({ data: pendingCreation })
    act(() => hooks.create.mock.calls[0][1].onSuccess(pendingCreation))
    rerender(<RoomDirectory />)
    const waiting = '룸을 만들었습니다. 접근 권한이 반영되기를 기다리고 있습니다.'
    expect(screen.getByRole('status')).toHaveTextContent(waiting)
    expect(screen.queryByText('비공개 룸 제목')).not.toBeInTheDocument()
    expect(screen.queryByText('비공개 룸 목적')).not.toBeInTheDocument()
    expect(hooks.push).not.toHaveBeenCalled()
    const retry = () => screen.getByRole('button', { name: '룸 접근 다시 확인' })
    await userEvent.click(retry())
    expect(hooks.create).toHaveBeenCalledTimes(2)
    setCreateState({ isPending: true })
    rerender(<RoomDirectory />)
    expect(screen.getByRole('status')).toHaveTextContent(waiting)
    expect(retry()).toBeDisabled()
    expect(hooks.push).not.toHaveBeenCalled()
    setCreateState({ error: new TypeError('Failed to fetch') })
    rerender(<RoomDirectory />)
    expect(screen.getByRole('alert')).toBeVisible()
    expect(screen.getByRole('status')).toHaveTextContent(waiting)
    expect(screen.queryByRole('button', { name: '룸 만들기' })).not.toBeInTheDocument()
    await userEvent.click(retry())
    expect(hooks.create).toHaveBeenCalledTimes(3)
    setCreateState({ data: creationResult })
    act(() => hooks.create.mock.calls[2][1].onSuccess(creationResult))
    expect(hooks.push).toHaveBeenCalledWith('/projects/created-on-server')
  })

  it('clears the pending receipt after a terminal replay denial', async () => {
    setCreateState({ data: pendingCreation })
    const { rerender } = render(<RoomDirectory />)
    await userEvent.click(screen.getByRole('button', { name: '룸 접근 다시 확인' }))
    expect(hooks.create).toHaveBeenCalledOnce()
    const denial = new ApiError(404, 'room_not_found', 'Room not found')
    setCreateState({ error: denial })
    rerender(<RoomDirectory />)
    expect(screen.getByRole('alert')).toHaveAttribute('data-error-kind', 'not_found')
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '룸 접근 다시 확인' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '룸 만들기' })).toBeEnabled()
    expect(screen.queryByText('비공개 룸 제목')).not.toBeInTheDocument()
    expect(screen.queryByText('비공개 룸 목적')).not.toBeInTheDocument()
    expect(hooks.push).not.toHaveBeenCalled()
  })

  it('offers to retry a network failure during creation', async () => {
    const { rerender } = render(<RoomDirectory />)
    await userEvent.click(screen.getByRole('button', { name: '룸 만들기' }))
    setCreateState({ error: new TypeError('Failed to fetch') })
    rerender(<RoomDirectory />)
    const alert = within(screen.getByRole('alert'))
    await userEvent.click(alert.getByRole('button', { name: '다시 시도' }))
    expect(hooks.create).toHaveBeenCalledTimes(2)
    expect(hooks.push).not.toHaveBeenCalled()
  })

  it('starts with a fresh create action when creation is disabled then re-enabled', async () => {
    setCreateState({ data: pendingCreation })
    const { rerender } = render(<RoomDirectory />)
    await userEvent.click(screen.getByRole('button', { name: '룸 접근 다시 확인' }))
    setCreateState({ isPending: true })
    rerender(<RoomDirectory />)
    expect(screen.getByRole('button', { name: '룸 접근 다시 확인' })).toBeDisabled()
    hooks.availability.mockReturnValue({ ...available, canCreate: false })
    setCreateState()
    rerender(<RoomDirectory />)
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '룸 만들기' })).not.toBeInTheDocument()
    hooks.availability.mockReturnValue(available)
    rerender(<RoomDirectory />)
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '룸 접근 다시 확인' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '룸 만들기' })).toBeEnabled()
    expect(hooks.create).toHaveBeenCalledOnce()
    expect(hooks.push).not.toHaveBeenCalled()
  })

  it('limits pasted searches to the API limit without splitting a Unicode character', async () => {
    render(<RoomDirectory />)
    const input = screen.getByRole('textbox', { name: '룸 검색' })
    const limit = '🔎'.repeat(200)
    fireEvent.change(input, { target: { value: limit + '가' } })
    expect(input).toHaveValue(limit)
    await waitFor(() => expect(lastOptions().search).toBe(limit))
  })

  it('drops cached rows on a denied refetch and stops reading when no access remains', () => {
    const { rerender } = render(<RoomDirectory />)
    expect(screen.getByRole('link', { name: '영업 보고' })).toBeVisible()
    hooks.list.mockReturnValue({
      ...page(),
      isError: true,
      error: new ApiError(403, 'org_access_denied', 'Access denied'),
    })
    rerender(<RoomDirectory />)
    expect(screen.getByRole('alert')).toBeVisible()
    expect(screen.queryByRole('link', { name: '영업 보고' })).not.toBeInTheDocument()
    hooks.list.mockReturnValue(page())
    hooks.list.mockClear()
    hooks.availability.mockReturnValue({ ...available, enabled: false, canCreate: false })
    rerender(<RoomDirectory />)
    expect(hooks.list).not.toHaveBeenCalled()
    expect(screen.getByRole('link', { name: '홈으로 돌아가기' })).toHaveAttribute('href', '/')
    expect(screen.queryByRole('textbox', { name: '룸 검색' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: '영업 보고' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '룸 만들기' })).not.toBeInTheDocument()
  })

  it.each([
    { visible: 'archived only', active: [] },
    { visible: 'active and archived', active: [namedRoom] },
  ])('keeps existing rooms searchable when creation is off ($visible)', async ({ active }) => {
    const archivedRoom = { ...room('archive', '보관 자료'), archived_at: '2026-12-02T08:00:00Z' }
    hooks.availability.mockReturnValue({ ...available, canCreate: false })
    hooks.list.mockImplementation(({ archived, search }) => {
      const rooms = archived ? [archivedRoom] : active
      return page(rooms.filter(({ name }) => name?.includes(search ?? '')))
    })
    render(<RoomDirectory />)
    expect(screen.queryByRole('button', { name: '룸 만들기' })).not.toBeInTheDocument()
    expect(screen.queryAllByRole('link').map((link) => link.getAttribute('href'))).toEqual(
      active.map(({ id }) => `/projects/${id}`),
    )
    await userEvent.click(screen.getByRole('button', { name: '보관됨' }))
    const input = screen.getByRole('textbox', { name: '룸 검색' })
    fireEvent.change(input, { target: { value: '자료' } })
    await waitFor(() => expect(lastOptions()).toMatchObject({ search: '자료', archived: true }))
    expect(screen.getByRole('link', { name: '보관 자료' })).toHaveAttribute(
      'href',
      '/projects/archive',
    )
    expect(screen.queryByRole('button', { name: '룸 만들기' })).not.toBeInTheDocument()
    expect(hooks.create).not.toHaveBeenCalled()
  })

  it.each([
    { orgId: 'org-b', userId: available.userId },
    { orgId: available.orgId, userId: 'viewer-b' },
  ])('clears search, filter and page when switching to $orgId/$userId', async (scope) => {
    hooks.list.mockReturnValue(page([namedRoom], true))
    const { rerender } = render(<RoomDirectory />)
    const search = () => screen.getByRole('textbox', { name: '룸 검색' })
    fireEvent.change(search(), { target: { value: '영업' } })
    await waitFor(() => expect(lastOptions().search).toBe('영업'))
    await userEvent.click(screen.getByRole('button', { name: '보관됨' }))
    await userEvent.click(screen.getByRole('button', { name: '다음 페이지' }))
    expect(lastOptions()).toMatchObject({ archived: true, offset: 50 })
    hooks.availability.mockReturnValue({ ...available, ...scope })
    hooks.list.mockReturnValue(page([room('engineering', '개발')]))
    rerender(<RoomDirectory />)
    expect(search()).toHaveValue('')
    expect(lastOptions()).toMatchObject({ archived: false, offset: 0 })
    expect(screen.getByRole('button', { name: '진행 중' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.queryByRole('link', { name: '영업 보고' })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: '개발' })).toHaveAttribute(
      'href',
      '/projects/engineering',
    )
  })
})
