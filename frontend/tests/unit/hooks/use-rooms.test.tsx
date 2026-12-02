import { QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/lib/api/errors'
import { roomsApi } from '@/lib/api/rooms'
import { SESSION_QUERY_KEY } from '@/lib/auth/session'
import { featureSettingKeys } from '@/lib/hooks/use-feature-settings'
import { useCreateRoom, useRoom, useRooms, useRoomsAvailability } from '@/lib/hooks/use-rooms'
import { beginOrgSwitch, finishOrgSwitch } from '@/lib/org-scope/org-scope-signal'
import { organizationQueryKeys } from '@/lib/query-keys/organizations'
import type { RoomDetail, RoomPage } from '@/lib/types/room'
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
