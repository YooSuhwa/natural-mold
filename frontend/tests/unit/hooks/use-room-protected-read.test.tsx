import { focusManager, QueryClientProvider, QueryObserver } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { SESSION_QUERY_KEY } from '@/lib/auth/session'
import { featureSettingKeys } from '@/lib/hooks/use-feature-settings'
import {
  useRoom,
  useRoomAgentCandidates,
  useRoomGovernance,
  useRoomParticipants,
} from '@/lib/hooks/use-rooms'
import { organizationQueryKeys } from '@/lib/query-keys/organizations'
import { roomQueryKeys } from '@/lib/query-keys/rooms'
import type {
  RoomAgentCandidate,
  RoomDetail,
  RoomGovernance,
  RoomParticipants,
} from '@/lib/types/room'
import { createTestQueryClient } from '../../test-utils'

const roomId = 'restricted-room'
const detail: RoomDetail = {
  id: roomId,
  owner_user_id: 'owner',
  name: 'Original name',
  purpose: null,
  response_mode: 'mention_only',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  last_activity_at: '2026-01-01T00:00:00Z',
  archived_at: null,
  permissions: ['can_view'],
}
const governance: RoomGovernance = {
  id: roomId,
  archived_at: null,
  permissions: ['can_archive'],
}
const participants: RoomParticipants = {
  humans: [{ user_id: 'owner', display_name: 'Original owner', role: 'owner', sources: ['owner'] }],
  agents: [],
}
const agent: RoomAgentCandidate = { agent_id: 'candidate', display_name: 'Original candidate' }
const featureSettings = { settings: [{ key: 'projects.rooms', value: true }] }

const cases = [
  {
    name: 'detail',
    path: `/api/rooms/${roomId}`,
    useRead: () => useRoom(roomId),
    original: detail,
    current: { ...detail, name: 'Current name' },
  },
  {
    name: 'governance',
    path: `/api/rooms/${roomId}/governance`,
    useRead: () => useRoomGovernance(roomId, true),
    original: governance,
    current: { ...governance, archived_at: '2026-01-02T00:00:00Z', permissions: ['can_restore'] },
  },
  {
    name: 'participants',
    path: `/api/rooms/${roomId}/participants`,
    useRead: () => useRoomParticipants(roomId),
    original: participants,
    current: { ...participants, humans: [] },
  },
  {
    name: 'agent candidates',
    path: `/api/rooms/${roomId}/agent-candidates?limit=50&search=agent`,
    useRead: () => useRoomAgentCandidates(roomId, 'agent'),
    original: { items: [agent] },
    current: { items: [{ ...agent, display_name: 'Current candidate' }] },
  },
]

function setup() {
  const client = createTestQueryClient()
  client.setQueryData(SESSION_QUERY_KEY, { id: 'reader' })
  client.setQueryData(organizationQueryKeys.mine, [
    { id: 'org', is_active: true, tenant_status: 'active' },
  ])
  client.setQueryData(featureSettingKeys.mine, featureSettings)
  function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>
  }
  return { client, wrapper: Wrapper }
}

describe('reopening protected room data', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    focusManager.setFocused(undefined)
  })

  it.each(cases)(
    'checks $name access before exposing cached data',
    async ({ path, useRead, original, current }) => {
      const { client, wrapper } = setup()
      function open() {
        const history: unknown[] = []
        const view = renderHook(
          () => {
            const read = useRead()
            history.push(read.data)
            return read
          },
          { wrapper },
        )
        return { ...view, history }
      }

      const initial = Promise.withResolvers<Response>()
      const revoked = Promise.withResolvers<Response>()
      const restored = Promise.withResolvers<Response>()
      const fetch = vi
        .fn<typeof globalThis.fetch>()
        .mockReturnValueOnce(initial.promise)
        .mockReturnValueOnce(revoked.promise)
        .mockReturnValueOnce(restored.promise)
      vi.stubGlobal('fetch', fetch)

      const first = open()
      expect(first.result.current.isPending).toBe(true)
      expect(first.result.current.data).toBeUndefined()
      await act(async () => initial.resolve(Response.json(original)))
      await waitFor(() => expect(first.result.current.data).toEqual(original))

      // Another subscriber can keep the data cached even when the protected screen closes.
      const [cached] = client.getQueryCache().findAll({
        queryKey: roomQueryKeys.all,
        predicate: (query) => query.state.data === first.result.current.data,
      })
      expect(cached).toBeDefined()
      const keepCached = new QueryObserver(client, { queryKey: cached.queryKey, enabled: false })
      const unsubscribe = keepCached.subscribe(() => {})
      try {
        first.unmount()
        expect(client.getQueryData(cached.queryKey)).toEqual(original)

        const denied = open()
        expect(denied.history).not.toContainEqual(original)
        expect(denied.result.current.isPending).toBe(true)
        expect(denied.result.current.data).toBeUndefined()
        await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
        expect(denied.result.current.data).toBeUndefined()
        await act(async () =>
          revoked.resolve(
            Response.json({ error: { code: 'not_found', message: 'Not found' } }, { status: 404 }),
          ),
        )
        await waitFor(() => expect(denied.result.current.isError).toBe(true))
        expect(denied.result.current.error).toMatchObject({ status: 404 })
        expect(denied.history.every((data) => data === undefined)).toBe(true)
        denied.unmount()

        const authorized = open()
        expect(authorized.result.current.isPending).toBe(true)
        expect(authorized.result.current.data).toBeUndefined()
        await waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
        expect(authorized.result.current.data).toBeUndefined()
        await act(async () => restored.resolve(Response.json(current)))
        await waitFor(() => expect(authorized.result.current.data).toEqual(current))
        expect(authorized.history).not.toContainEqual(original)
        expect(authorized.result.current.isError).toBe(false)
        for (const [input, init] of fetch.mock.calls) {
          const url = new URL(String(input))
          expect(url.pathname + url.search).toBe(path)
          expect(init?.method).toBe('GET')
        }
        authorized.unmount()
      } finally {
        unsubscribe()
        client.clear()
      }
    },
  )

  it('withholds a previously visible room on foreground return until access is checked', async () => {
    const { client, wrapper } = setup()
    const revoked = Promise.withResolvers<Response>()
    const roomFetch = vi
      .fn<() => Promise<Response>>()
      .mockResolvedValueOnce(Response.json(detail))
      .mockReturnValueOnce(revoked.promise)
    vi.stubGlobal('fetch', async (input: RequestInfo | URL) => {
      const path = new URL(String(input)).pathname
      if (path === '/api/me/settings') return Response.json(featureSettings)
      expect(path).toBe(`/api/rooms/${roomId}`)
      return roomFetch()
    })
    const renders: Array<RoomDetail | undefined> = []
    const view = renderHook(
      () => {
        const room = useRoom(roomId)
        renders.push(room.data)
        return room
      },
      { wrapper },
    )

    try {
      await waitFor(() => expect(view.result.current.data).toEqual(detail))
      await act(async () => focusManager.setFocused(false))
      expect(view.result.current.data).toBeUndefined()
      expect(roomFetch).toHaveBeenCalledTimes(1)
      renders.length = 0

      await act(async () => focusManager.setFocused(true))
      await waitFor(() => expect(roomFetch).toHaveBeenCalledTimes(2))
      expect(view.result.current.isPending).toBe(true)
      expect(view.result.current.data).toBeUndefined()
      await act(async () =>
        revoked.resolve(
          Response.json({ error: { code: 'not_found', message: 'Not found' } }, { status: 404 }),
        ),
      )
      await waitFor(() => expect(view.result.current.error).toMatchObject({ status: 404 }))
      expect(renders.every((data) => data === undefined)).toBe(true)
    } finally {
      view.unmount()
      client.clear()
    }
  })
})
