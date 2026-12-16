import { QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/lib/api/errors'
import { roomsApi } from '@/lib/api/rooms'
import { SESSION_QUERY_KEY } from '@/lib/auth/session'
import { featureSettingKeys } from '@/lib/hooks/use-feature-settings'
import {
  useCreateRoom,
  useInviteRoomAgent,
  useRoom,
  useRoomParticipants,
  useRooms,
  useRoomsAvailability,
} from '@/lib/hooks/use-rooms'
import { beginOrgSwitch, finishOrgSwitch } from '@/lib/org-scope/org-scope-signal'
import { organizationQueryKeys } from '@/lib/query-keys/organizations'
import { refreshRoomMetadata } from '@/lib/rooms/refresh-room-metadata'
import type { RoomDetail, RoomPage, RoomParticipants } from '@/lib/types/room'
import { createTestQueryClient } from '../../test-utils'
import { server } from '../../setup'

const room: RoomDetail = {
  id: 'room-a',
  name: 'Room with restricted membership',
  purpose: null,
  owner_user_id: 'owner',
  response_mode: 'mention_only',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  last_activity_at: '2026-01-01T00:00:00Z',
  archived_at: null,
  permissions: ['can_view'],
}
const populated: RoomPage = { items: [room], pinned: room, has_more: false }
const empty: RoomPage = { items: [], pinned: null, has_more: false }
const confirmed = { ...room, projection_status: 'confirmed' as const }

function setup(enabled = true) {
  const client = createTestQueryClient()
  client.setQueryData(SESSION_QUERY_KEY, { id: 'user-a' })
  const setOrganization = (id: string) =>
    client.setQueryData(organizationQueryKeys.mine, [
      { id, is_active: true, tenant_status: 'active' },
    ])
  const setFeature = (value: boolean, reason: string | null = null) =>
    client.setQueryData(featureSettingKeys.mine, {
      settings: [{ key: 'projects.rooms', value, reason }],
    })
  setOrganization('org-a')
  setFeature(enabled)
  function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>
  }
  return { wrapper: Wrapper, client, setOrganization, setFeature }
}

describe('room query scope', () => {
  afterEach(() => vi.restoreAllMocks())

  it.each([
    ['moldy-office-v1', true],
    ['unavailable', false],
    ['<html>fallback</html>', false],
  ] as const)(
    'checks the Office installation before showing a room link (%s)',
    async (body, installed) => {
      const { wrapper, client } = setup()
      client.setQueryData(featureSettingKeys.mine, {
        settings: [
          { key: 'projects.rooms', value: true },
          { key: 'projects.rooms.office', value: true },
        ],
      })
      server.use(http.get('*/office/availability.txt', () => HttpResponse.text(body)))
      const { result } = renderHook(() => useRoomsAvailability(), { wrapper })
      expect(result.current.officeEnabled).toBe(false)
      await waitFor(() => expect(client.getQueryData(['office', 'installation'])).toBe(installed))
      await waitFor(() => expect(result.current.officeEnabled).toBe(installed))
      expect(result.current.canCreate).toBe(true)
    },
  )

  it('shares the first-page request and hides navigation when an ordinary stop has no visible history', async () => {
    const probe = vi.spyOn(roomsApi, 'hasVisibleRooms').mockResolvedValue(false)
    const list = vi.spyOn(roomsApi, 'list').mockResolvedValue(populated)
    const { wrapper, setFeature } = setup(false)
    const { result } = renderHook(
      () => ({
        sidebar: useRooms({ limit: 50 }),
        directory: useRooms({ offset: 0, search: '', archived: false, limit: 50 }),
      }),
      { wrapper },
    )
    expect(result.current.sidebar.isEnabled).toBe(false)
    expect(list).not.toHaveBeenCalled()
    expect(probe).toHaveBeenCalledOnce()
    act(() => {
      setFeature(true)
    })
    await waitFor(() => expect(result.current.directory.data).toEqual(populated))
    expect(result.current.sidebar.data).toEqual(populated)
    expect(list).toHaveBeenCalledTimes(1)
    act(() => {
      setFeature(false)
    })
    await waitFor(() => expect(result.current.sidebar.data).toBeUndefined())
    expect(result.current.directory.data).toBeUndefined()
  })

  it('discovers archived-only readable history with one bounded request and stops reads at operator stop', async () => {
    const requests: URL[] = []
    server.use(
      http.get('*/api/rooms', ({ request }) => {
        requests.push(new URL(request.url))
        return HttpResponse.json({
          ...populated,
          items: [{ ...room, archived_at: room.updated_at }],
        })
      }),
    )
    const { wrapper, setFeature } = setup(false)
    const { result } = renderHook(() => useRoomsAvailability(), { wrapper })
    await waitFor(() => expect(result.current.enabled).toBe(true))
    expect(result.current.canCreate).toBe(false)
    expect(requests).toHaveLength(1)
    expect(Object.fromEntries(requests[0].searchParams)).toEqual({
      limit: '1',
      include_archived: 'true',
    })
    act(() => {
      setFeature(false, 'operator_stop')
    })
    await waitFor(() => expect(result.current.canRead).toBe(false))
    expect(result.current.enabled).toBe(false)
    expect(requests).toHaveLength(1)
  })

  it('changes the data scope when the active organization changes', async () => {
    const next = Promise.withResolvers<RoomPage>()
    vi.spyOn(roomsApi, 'list').mockResolvedValueOnce(populated).mockReturnValue(next.promise)
    const { wrapper, setOrganization } = setup()
    const { result } = renderHook(() => useRooms(), { wrapper })
    await waitFor(() => expect(result.current.data).toEqual(populated))
    act(() => {
      setOrganization('org-b')
    })
    await waitFor(() => expect(result.current.data).toBeUndefined())
    next.resolve(empty)
    await waitFor(() => expect(result.current.data).toEqual(empty))
  })

  it('removes a denied room from cached results and its pinned slot while a fresh list is pending', async () => {
    const next = Promise.withResolvers<RoomPage>()
    const list = vi.spyOn(roomsApi, 'list').mockResolvedValue(populated)
    const detail = vi.spyOn(roomsApi, 'detail').mockResolvedValue(room)
    const { wrapper } = setup()
    const { result } = renderHook(
      () => ({
        sidebar: useRooms({ limit: 8, include_room_id: room.id }),
        otherPage: useRooms({ search: 'private' }),
        detail: useRoom(room.id),
      }),
      { wrapper },
    )
    await waitFor(() => expect(result.current.detail.data).toEqual(room))
    expect(result.current.sidebar.data).toEqual(populated)
    expect(result.current.otherPage.data).toEqual(populated)
    list.mockRejectedValueOnce(new ApiError(503, 'authz_unavailable', 'Unavailable'))
    await act(async () => {
      await result.current.otherPage.refetch()
    })
    await waitFor(() => expect(result.current.otherPage.data).toBeUndefined())
    list.mockReturnValue(next.promise)
    detail.mockRejectedValue(new ApiError(404, 'not_found', 'Not found'))
    await act(async () => {
      await result.current.detail.refetch()
    })
    await waitFor(() => expect(result.current.detail.isError).toBe(true))
    expect(result.current.detail.data).toBeUndefined()
    expect(result.current.sidebar.data).toEqual(empty)
    expect(result.current.otherPage.isError).toBe(true)
    expect(result.current.otherPage.data).toBeUndefined()
    next.resolve(empty)
  })

  it('shows fresh authorized room names while activity loads and clears them on denial', async () => {
    const activity = Promise.withResolvers<RoomPage>()
    const list = vi.spyOn(roomsApi, 'list').mockImplementation(async (filter) => {
      if (filter.activity) return activity.promise
      return populated
    })
    const { wrapper } = setup()
    const filter = { activity: true, attention: true, limit: 8, include_room_id: room.id }
    const { result } = renderHook(() => useRooms(filter), { wrapper })
    await waitFor(() => expect(result.current.data?.pinned?.name).toBe(room.name))
    expect(result.current.isPending).toBe(false)
    expect(result.current.isFetching).toBe(true)
    expect(result.current.data?.items[0]?.activity).toBeUndefined()
    expect(list.mock.calls[1]?.[0]).toEqual({
      limit: 8,
      include_room_id: room.id,
      offset: 0,
      archived: false,
      search: '',
    })
    activity.reject(new ApiError(403, 'denied', 'Denied'))
    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.data).toBeUndefined()
  })

  it('does not abort a late directory response when activity wins in the same scope', async () => {
    const activity = Promise.withResolvers<RoomPage>()
    const initial = Promise.withResolvers<RoomPage>()
    const list = vi.spyOn(roomsApi, 'list').mockImplementation((filter) =>
      filter.activity ? activity.promise : initial.promise,
    )
    const { wrapper } = setup()
    const { result } = renderHook(() => useRooms({ activity: true, limit: 8 }), { wrapper })
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2))
    const signal = list.mock.calls[1]?.[1]
    activity.resolve(empty)
    await waitFor(() => expect(result.current.data).toEqual(empty))
    expect(signal?.aborted).toBe(false)
    await act(async () => initial.resolve(populated))
    expect(result.current.data).toEqual(empty)
  })

  it('shares an initial room list and replaces it when activity arrives', async () => {
    const activity = Promise.withResolvers<RoomPage>()
    const list = vi.spyOn(roomsApi, 'list').mockImplementation(async (filter) => {
      if (filter.activity) return activity.promise
      return populated
    })
    const { wrapper } = setup()
    const { result } = renderHook(
      () => ({ sidebar: useRooms({ activity: true }), directory: useRooms({ activity: true }) }),
      { wrapper },
    )
    await waitFor(() => expect(result.current.directory.data).toEqual(populated))
    expect(result.current.sidebar.data).toEqual(populated)
    const badges = { unread: true, running: false, badge_count: 2, decisions: 1 }
    activity.resolve({ ...populated, items: [{ ...room, activity: badges }] })
    await waitFor(() => expect(result.current.sidebar.data?.items[0]?.activity).toEqual(badges))
    expect(result.current.directory.data?.items[0]?.activity).toEqual(badges)
    expect(list).toHaveBeenCalledTimes(2)
  })

  it('rejects a pre-rename activity response arriving after the new room title', async () => {
    const old = Promise.withResolvers<RoomPage>()
    const next = Promise.withResolvers<RoomPage>()
    const saved = { ...room, name: 'Saved name', purpose: 'Saved purpose' }
    const fresh = { ...populated, items: [saved], pinned: saved }
    const detail = vi.spyOn(roomsApi, 'detail').mockResolvedValue(room)
    let updated = false
    vi.spyOn(roomsApi, 'list').mockImplementation(async (filter) => {
      if (!filter.activity) return updated ? fresh : populated
      return updated ? next.promise : old.promise
    })
    const { wrapper, client } = setup()
    const { result } = renderHook(
      () => ({
        sidebar: useRooms({ activity: true, include_room_id: room.id }),
        detail: useRoom(room.id),
      }),
      { wrapper },
    )
    await waitFor(() => expect(result.current.sidebar.data?.pinned?.name).toBe(room.name))
    updated = true
    detail.mockResolvedValue(saved)
    act(() => {
      void refreshRoomMetadata(client, 'org-a', 'user-a', room.id)
    })
    await waitFor(() => expect(result.current.detail.data?.name).toBe(saved.name))
    await act(async () => old.resolve(populated))
    try {
      await waitFor(() => expect(result.current.sidebar.data?.pinned?.name).toBe(saved.name))
      expect(result.current.sidebar.data?.items[0]?.purpose).toBe(saved.purpose)
      expect(result.current.sidebar.isFetching).toBe(true)
    } finally {
      next.resolve(fresh)
    }
    await waitFor(() => expect(result.current.sidebar.isFetching).toBe(false))
  })

  it('applies only published fields to the current list while preserving activity', async () => {
    const next = Promise.withResolvers<RoomPage>()
    const activity = { unread: true, running: true, decisions: 2, badge_count: 3 }
    const row = { ...room, activity }
    const page = { ...populated, items: [row], pinned: row, attention: [row] }
    vi.spyOn(roomsApi, 'list').mockResolvedValueOnce(page).mockReturnValue(next.promise)
    const detail = vi.spyOn(roomsApi, 'detail').mockResolvedValue(room)
    const { wrapper, client } = setup()
    const { result } = renderHook(
      () => ({
        sidebar: useRooms({ activity: true, attention: true, include_room_id: room.id }),
        detail: useRoom(room.id),
      }),
      { wrapper },
    )
    await waitFor(() => expect(result.current.sidebar.data).toEqual(page))
    detail.mockResolvedValue({
      ...room,
      name: null,
      purpose: 'New purpose',
      instructions: 'Private detail',
    })
    act(() => {
      void refreshRoomMetadata(client, 'org-a', 'user-a', room.id)
    })
    try {
      await waitFor(() => expect(result.current.detail.data?.name).toBeNull())
      const expected = { ...row, name: null, purpose: 'New purpose' }
      await waitFor(() => expect(result.current.sidebar.data?.items).toEqual([expected]))
      expect(result.current.sidebar.data?.attention).toEqual([expected])
      expect(result.current.sidebar.data?.pinned).toEqual(expected)
    } finally {
      next.resolve(empty)
    }
    await waitFor(() => expect(result.current.sidebar.data).toEqual(empty))
  })

  it('opens a confirmed room while the directory is refreshing activity from other rooms', async () => {
    const refresh = Promise.withResolvers<RoomPage>()
    const list = vi
      .spyOn(roomsApi, 'list')
      .mockResolvedValueOnce(empty)
      .mockReturnValue(refresh.promise)
    vi.spyOn(roomsApi, 'create').mockResolvedValue(confirmed)
    const { wrapper } = setup()
    const onSuccess = vi.fn()
    const { result } = renderHook(
      () => ({ directory: useRooms({ activity: true, attention: true }), create: useCreateRoom() }),
      { wrapper },
    )
    await waitFor(() => expect(result.current.directory.data).toEqual(empty))
    act(() => result.current.create.mutate(undefined, { onSuccess }))
    try {
      await waitFor(() => expect(list).toHaveBeenCalledTimes(2))
      await waitFor(() => expect(onSuccess).toHaveBeenCalledOnce())
      expect(result.current.directory.isFetching).toBe(true)
    } finally {
      refresh.resolve(populated)
    }
    await waitFor(() => expect(result.current.directory.data).toEqual(populated))
  })

  it('waits for the invited agent on the roster without blocking on sidebar activity', async () => {
    const refresh = Promise.withResolvers<RoomPage>()
    const roster = Promise.withResolvers<RoomParticipants>()
    const agent = {
      agent_id: 'tori',
      display_name: 'Tori',
      role: 'researcher',
      availability: 'available',
    } as const
    vi.spyOn(roomsApi, 'inviteAgent').mockResolvedValue(agent)
    vi.spyOn(roomsApi, 'list').mockResolvedValueOnce(populated).mockReturnValue(refresh.promise)
    vi.spyOn(roomsApi, 'participants')
      .mockResolvedValueOnce({ agents: [], humans: [] })
      .mockReturnValue(roster.promise)
    const { wrapper } = setup()
    const onSuccess = vi.fn()
    const { result } = renderHook(
      () => ({
        sidebar: useRooms({ limit: 8, activity: true, include_room_id: room.id }),
        roster: useRoomParticipants(room.id),
        invite: useInviteRoomAgent(room.id),
      }),
      { wrapper },
    )
    await waitFor(() => expect(result.current.sidebar.data).toEqual(populated))
    await waitFor(() => expect(result.current.roster.data?.agents).toEqual([]))
    act(() =>
      result.current.invite.mutate({ agent_id: agent.agent_id, role: agent.role }, { onSuccess }),
    )
    try {
      await waitFor(() => expect(result.current.roster.isFetching).toBe(true))
      expect(onSuccess).not.toHaveBeenCalled()
      roster.resolve({ agents: [agent], humans: [] })
      await waitFor(() => expect(result.current.roster.data?.agents).toEqual([agent]))
      await waitFor(() => expect(onSuccess).toHaveBeenCalledOnce())
      expect(result.current.sidebar.isFetching).toBe(true)
    } finally {
      refresh.resolve(empty)
    }
    await waitFor(() => expect(result.current.sidebar.data).toEqual(empty))
  })

  it('does not navigate if the organization changes while a create is refreshing the list', async () => {
    const refresh = Promise.withResolvers<void>()
    const { wrapper, client } = setup()
    const invalidate = vi.spyOn(client, 'invalidateQueries').mockReturnValue(refresh.promise)
    vi.spyOn(roomsApi, 'create').mockResolvedValue(confirmed)
    const onSuccess = vi.fn()
    const { result } = renderHook(() => useCreateRoom(), { wrapper })
    act(() => result.current.mutate(undefined, { onSuccess }))
    await waitFor(() => expect(invalidate).toHaveBeenCalledOnce())
    beginOrgSwitch()
    finishOrgSwitch()
    refresh.resolve()
    await waitFor(() =>
      expect(client.getMutationCache().getAll()[0]?.state.error).toMatchObject({
        name: 'AbortError',
      }),
    )
    expect(onSuccess).not.toHaveBeenCalled()
  })

  it('reuses a creation request id only for retries by the same actor and organization', async () => {
    const requests: { request_id: string }[] = []
    let dropResponse = true
    server.use(
      http.post('*/api/rooms', async ({ request }) => {
        const data = await request.json()
        expect(data).toMatchObject({ request_id: expect.any(String) })
        const body = data as { request_id: string }
        expect(Object.keys(body)).toEqual(['request_id'])
        requests.push(body)
        return dropResponse ? HttpResponse.error() : HttpResponse.json(confirmed, { status: 201 })
      }),
    )
    const { wrapper, setOrganization } = setup()
    const { result } = renderHook(
      () => ({
        ...useCreateRoom(),
        organization: useRoomsAvailability().orgId,
      }),
      { wrapper },
    )
    await act(async () => {
      await expect(result.current.mutateAsync()).rejects.toThrow()
    })
    dropResponse = false
    await act(async () => {
      await result.current.mutateAsync()
    })
    expect(requests[1]).toEqual(requests[0])
    dropResponse = true
    await act(async () => {
      await expect(result.current.mutateAsync()).rejects.toThrow()
    })
    expect(requests[2]).not.toEqual(requests[1])
    await act(async () => {
      setOrganization('org-b')
    })
    await waitFor(() => expect(result.current.organization).toBe('org-b'))
    dropResponse = false
    await act(async () => {
      await result.current.mutateAsync()
    })
    expect(requests[3]).not.toEqual(requests[2])
  })
})
