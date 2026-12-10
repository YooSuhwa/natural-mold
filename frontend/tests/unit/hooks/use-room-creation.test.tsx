import { QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'

import { ApiError } from '@/lib/api/errors'
import { roomsApi } from '@/lib/api/rooms'
import { SESSION_QUERY_KEY } from '@/lib/auth/session'
import { featureSettingKeys } from '@/lib/hooks/use-feature-settings'
import { useCreateRoom } from '@/lib/hooks/use-rooms'
import { beginOrgSwitch, finishOrgSwitch } from '@/lib/org-scope/org-scope-signal'
import { organizationQueryKeys } from '@/lib/query-keys/organizations'
import type { RoomCreateResult } from '@/lib/types/room'
import { createTestQueryClient } from '../../test-utils'

const confirmed = {
  id: '3ff93990-88c7-474a-8ffb-700a746d79a0',
  name: null,
  purpose: null,
  owner_user_id: 'user-a',
  response_mode: 'mention_only',
  created_at: '2026-12-03T00:00:00Z',
  updated_at: '2026-12-03T00:00:00Z',
  last_activity_at: '2026-12-03T00:00:00Z',
  archived_at: null,
  permissions: ['can_view'],
  projection_status: 'confirmed',
} satisfies RoomCreateResult
const pending = {
  ...confirmed,
  permissions: [],
  projection_status: 'pending',
} satisfies RoomCreateResult

async function advance(milliseconds: number) {
  await act(() => vi.advanceTimersByTimeAsync(milliseconds))
}

function setup() {
  const client = createTestQueryClient()
  const setUser = (id: string) => client.setQueryData(SESSION_QUERY_KEY, { id })
  const setOrg = (id: string) =>
    client.setQueryData(organizationQueryKeys.mine, [
      { id, is_active: true, tenant_status: 'active' },
    ])
  const setFeature = (value: boolean, reason: string | null = null) =>
    client.setQueryData(featureSettingKeys.mine, {
      settings: [{ key: 'projects.rooms', value, reason }],
    })
  setUser('user-a')
  setOrg('org-a')
  setFeature(true)
  vi.spyOn(roomsApi, 'hasVisibleRooms').mockResolvedValue(true)
  const create = vi.spyOn(roomsApi, 'create')
  const navigate = vi.fn()
  const { result, unmount } = renderHook(() => useCreateRoom(), {
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  })
  async function start() {
    act(() =>
      result.current.mutate(undefined, {
        onSuccess: (room) => {
          if (room.projection_status === 'confirmed') navigate(room.id)
        },
      }),
    )
    await advance(0)
  }
  return { create, navigate, result, start, setUser, setOrg, setFeature, unmount }
}

type Creation = ReturnType<typeof setup>
const boundaries: [string, (creation: Creation) => void][] = [
  [
    'ordinary feature stop with readable history',
    ({ setFeature }) => {
      setFeature(false)
    },
  ],
  [
    'operator stop',
    ({ setFeature }) => {
      setFeature(false, 'operator_stop')
    },
  ],
  [
    'actor change',
    ({ setUser }) => {
      setUser('user-b')
    },
  ],
  [
    'active organization change',
    ({ setOrg }) => {
      setOrg('org-b')
    },
  ],
  [
    'organization switch generation',
    () => {
      beginOrgSwitch()
      finishOrgSwitch()
    },
  ],
  ['unmount', ({ unmount }) => unmount()],
]

describe('room creation authorization projection', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('waits at least a second and navigates once after the same request is confirmed', async () => {
    const { create, navigate, start } = setup()
    create.mockResolvedValueOnce(pending).mockResolvedValue(confirmed)
    await start()
    expect(create).toHaveBeenCalledTimes(1)
    expect(navigate).not.toHaveBeenCalled()
    const id = create.mock.calls[0][0]
    expect(id).toMatch(/^[0-9a-f-]{36}$/)
    await advance(999)
    expect(create).toHaveBeenCalledTimes(1)
    await advance(1)
    expect(create.mock.calls.map(([requestId]) => requestId)).toEqual([id, id])
    expect(navigate).toHaveBeenCalledExactlyOnceWith(confirmed.id)
    await advance(8_000)
    expect(create).toHaveBeenCalledTimes(2)
  })

  it('stops after 1, 2 and 4 second retries and keeps the request id for an explicit retry', async () => {
    const { create, navigate, result, start } = setup()
    create.mockResolvedValue(pending)
    await start()
    let attempts = 1
    for (const delay of [1_000, 2_000, 4_000]) {
      await advance(delay - 1)
      expect(create).toHaveBeenCalledTimes(attempts)
      await advance(1)
      attempts++
      expect(create).toHaveBeenCalledTimes(attempts)
    }
    await advance(8_000)
    expect(create).toHaveBeenCalledTimes(4)
    expect(result.current.data?.projection_status).toBe('pending')
    expect(result.current.isPending).toBe(false)
    expect(navigate).not.toHaveBeenCalled()
    create.mockResolvedValue(confirmed)
    await start()
    const ids = create.mock.calls.map(([requestId]) => requestId)
    expect(ids).toHaveLength(5)
    expect(new Set(ids).size).toBe(1)
    expect(navigate).toHaveBeenCalledExactlyOnceWith(confirmed.id)
  })

  it('treats a 404 on replay as terminal and starts a new intent only on explicit creation', async () => {
    const { create, navigate, result, start } = setup()
    const revoked = new ApiError(404, 'not_found', 'Not found')
    create
      .mockResolvedValueOnce(pending)
      .mockRejectedValueOnce(revoked)
      .mockResolvedValue(confirmed)
    await start()
    await advance(1_000)
    await advance(8_000)
    expect(create).toHaveBeenCalledTimes(2)
    expect(result.current.error).toBe(revoked)
    expect(navigate).not.toHaveBeenCalled()
    const firstId = create.mock.calls[0][0]
    expect(create.mock.calls[1][0]).toBe(firstId)
    await start()
    expect(create.mock.calls[2][0]).not.toBe(firstId)
    expect(navigate).toHaveBeenCalledExactlyOnceWith(confirmed.id)
  })

  it.each(boundaries)('cancels a scheduled retry on %s', async (_reason, changeScope) => {
    const creation = setup()
    creation.create.mockResolvedValueOnce(pending).mockResolvedValue(confirmed)
    await creation.start()
    expect(creation.create).toHaveBeenCalledOnce()
    act(() => changeScope(creation))
    await advance(8_000)
    expect(creation.create).toHaveBeenCalledOnce()
    expect(creation.navigate).not.toHaveBeenCalled()
  })

  it.each(boundaries)(
    'ignores an in-flight confirmation after %s',
    async (_reason, changeScope) => {
      const creation = setup()
      const replay = Promise.withResolvers<typeof confirmed>()
      creation.create.mockResolvedValueOnce(pending).mockReturnValueOnce(replay.promise)
      await creation.start()
      await advance(1_000)
      expect(creation.create).toHaveBeenCalledTimes(2)
      const signal = creation.create.mock.calls[1][1]
      expect(signal?.aborted).toBe(false)
      act(() => changeScope(creation))
      await advance(1)
      expect(signal?.aborted).toBe(true)
      await act(async () => replay.resolve(confirmed))
      await advance(8_000)
      expect(creation.navigate).not.toHaveBeenCalled()
      expect(creation.create).toHaveBeenCalledTimes(2)
    },
  )

  it.each(boundaries)(
    'discards a confirmation settling in the same turn as %s',
    async (_reason, changeScope) => {
      const creation = setup()
      const receipt = Promise.withResolvers<typeof confirmed>()
      creation.create.mockReturnValue(receipt.promise)
      await creation.start()
      await act(async () => {
        changeScope(creation)
        receipt.resolve(confirmed)
      })
      await advance(1)
      expect(creation.navigate).not.toHaveBeenCalled()
    },
  )
})
