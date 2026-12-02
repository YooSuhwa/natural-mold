'use client'

import { useRef, useSyncExternalStore } from 'react'
import {
  focusManager,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from '@tanstack/react-query'

import { ApiError } from '@/lib/api/errors'
import { roomsApi } from '@/lib/api/rooms'
import { useSession } from '@/lib/auth/session'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { roomQueryKeys } from '@/lib/query-keys/rooms'
import type { RoomAgentInvite, RoomListFilter, RoomPage, RoomUpdate } from '@/lib/types/room'
import { useMySettings } from './use-feature-settings'
import { useActiveOrganization } from './use-organizations'

export function useRoomsAvailability() {
  const session = useSession()
  const organization = useActiveOrganization()
  const settings = useMySettings()
  const org = organization.activeOrganization
  const userId = session.data?.id
  const readError = session.error ?? organization.error ?? settings.error
  const readPending = session.isPending || organization.isPending || settings.isPending
  const feature = settings.data?.settings.find(({ key }) => key === 'projects.rooms')
  const canRead = Boolean(
    !readError &&
    !readPending &&
    userId &&
    org?.tenant_status === 'active' &&
    feature &&
    feature.reason !== 'operator_stop',
  )
  const canCreate = canRead && feature?.value === true
  const checkHistory = canRead && !canCreate
  const history = useQuery({
    queryKey: roomQueryKeys.query(org?.id, userId, 'visible-history', checkHistory),
    queryFn: ({ signal }) => roomsApi.hasVisibleRooms(signal),
    enabled: checkHistory,
    retry: false,
    gcTime: 0,
    staleTime: 10_000,
    refetchInterval: 15_000,
    refetchOnWindowFocus: 'always',
  })
  const error = readError ?? (checkHistory ? history.error : null)
  return {
    userId,
    orgId: org?.id,
    canRead,
    canCreate,
    readError,
    readPending,
    enabled: canCreate || (checkHistory && !history.isError && history.data === true),
    isPending: readPending || (checkHistory && history.isPending),
    isError: !!error,
    error,
    refetch: () =>
      Promise.all([
        session.refetch(),
        organization.refetch(),
        settings.refetch(),
        ...(checkHistory ? [history.refetch()] : []),
      ]),
  }
}

const subscribeToFocus = (listener: () => void) => focusManager.subscribe(listener)
const readFocus = () => focusManager.isFocused()
const initiallyFocused = () => true

function useRoomQuery<T>(
  key: readonly unknown[],
  read: (signal: AbortSignal) => Promise<T>,
  enabled = true,
  onDenied?: (client: QueryClient, scope: ReturnType<typeof useRoomsAvailability>) => void,
) {
  const scope = useRoomsAvailability()
  const client = useQueryClient()
  const protectedRead = key[0] !== 'list'
  const focused = useSyncExternalStore(subscribeToFocus, readFocus, initiallyFocused)
  const active = enabled && (protectedRead ? scope.canRead && focused : scope.enabled)
  // Switching away from the active key resets this observer's authorization
  // check on re-enable, even when another observer retains the same object.
  const mode = protectedRead && !active ? 'inactive' : scope.canCreate ? null : 'retained'
  const queryKey = mode ? [...key, mode] : key
  const query = useQuery({
    queryKey: roomQueryKeys.query(scope.orgId, scope.userId, ...queryKey),
    queryFn: async ({ signal }) => {
      try {
        return await read(signal)
      } catch (error) {
        if (!signal.aborted && error instanceof ApiError && [403, 404].includes(error.status)) {
          onDenied?.(client, scope)
        }
        throw error
      }
    },
    enabled: active,
    retry: false,
    staleTime: protectedRead ? 0 : 10_000,
    refetchOnMount: protectedRead ? 'always' : true,
    refetchInterval: 15_000,
    refetchOnWindowFocus: 'always',
  })
  const verifying = protectedRead && !query.isFetchedAfterMount
  return {
    ...query,
    isPending: verifying || query.isPending,
    isError: !verifying && query.isError,
    error: verifying ? null : query.error,
    data: active && !verifying && !query.isError ? query.data : undefined,
  }
}

export function useRooms(filter: RoomListFilter = {}) {
  const normalized = {
    search: filter.search?.trim() ?? '',
    archived: filter.archived ?? false,
    offset: filter.offset ?? 0,
    limit: filter.limit ?? 50,
    include_room_id: filter.include_room_id,
  }
  return useRoomQuery(['list', normalized], (signal) => roomsApi.list(normalized, signal))
}

export function useRoom(roomId: string) {
  return useRoomQuery(
    ['detail', roomId],
    (signal) => roomsApi.detail(roomId, signal),
    !!roomId,
    (client, { orgId, userId }) => {
      const lists = { queryKey: roomQueryKeys.query(orgId, userId, 'list') }
      for (const [queryKey, page] of client.getQueriesData<RoomPage>(lists)) {
        // setQueryData marks a query successful. Preserve failed lists until their
        // own server check succeeds and leave unrelated pages in their original state.
        if (!page || client.getQueryState(queryKey)?.status !== 'success') continue
        if (page.pinned?.id !== roomId && !page.items.some((room) => room.id === roomId)) continue
        const exactList = { queryKey, exact: true }
        void client.cancelQueries(exactList)
        client.setQueryData<RoomPage>(queryKey, {
          ...page,
          items: page.items.filter((room) => room.id !== roomId),
          pinned: page.pinned?.id === roomId ? null : page.pinned,
        })
        void client.invalidateQueries(exactList)
      }
    },
  )
}

export function useRoomGovernance(roomId: string, enabled: boolean) {
  return useRoomQuery(
    ['governance', roomId],
    (signal) => roomsApi.governance(roomId, signal),
    !!roomId && enabled,
  )
}

export function useRoomParticipants(roomId: string) {
  return useRoomQuery(
    ['participants', roomId],
    (signal) => roomsApi.participants(roomId, signal),
    !!roomId,
    refreshRoomPermissions(roomId),
  )
}

function refreshRoomPermissions(roomId: string) {
  return (client: QueryClient, { orgId, userId }: ReturnType<typeof useRoomsAvailability>) => {
    void client.invalidateQueries({
      queryKey: roomQueryKeys.query(orgId, userId, 'detail', roomId),
    })
  }
}

export function useRoomAgentCandidates(roomId: string, search = '') {
  const term = search.trim()
  return useRoomQuery(
    ['agent-candidates', roomId, term],
    (signal) => roomsApi.agentCandidates(roomId, term, signal),
    !!roomId,
    refreshRoomPermissions(roomId),
  )
}

function useRoomMutation<TResult, TInput = void>(write: (input: TInput) => Promise<TResult>) {
  const client = useQueryClient()
  const scope = currentOrgScope()
  const assertScope = () => {
    if (!isOrgScopeCurrent(scope))
      throw new DOMException('Active organization changed', 'AbortError')
  }
  return useMutation({
    mutationFn: async (input: TInput) => {
      assertScope()
      const result = await write(input)
      assertScope()
      return result
    },
    onSuccess: async () => {
      assertScope()
      await client.invalidateQueries({ queryKey: roomQueryKeys.all })
      assertScope()
    },
    onError: () => {
      if (isOrgScopeCurrent(scope)) void client.invalidateQueries({ queryKey: roomQueryKeys.all })
    },
  })
}

export function useCreateRoom() {
  const { orgId, userId } = useRoomsAvailability()
  const scope = `${orgId}:${userId}:${currentOrgScope().generation}`
  const intent = useRef<{ scope: string; id: string } | null>(null)
  return useRoomMutation(async () => {
    const request =
      intent.current?.scope === scope ? intent.current : { scope, id: crypto.randomUUID() }
    intent.current = request
    const room = await roomsApi.create(request.id)
    if (intent.current === request) intent.current = null
    return room
  })
}

export function useUpdateRoom(id: string) {
  return useRoomMutation((body: RoomUpdate) => roomsApi.update(id, body))
}

export function useArchiveRoom(id: string) {
  return useRoomMutation(() => roomsApi.archive(id))
}

export function useRestoreRoom(id: string) {
  return useRoomMutation(() => roomsApi.restore(id))
}

export function useDeleteRoom(id: string) {
  return useRoomMutation(() => roomsApi.remove(id))
}

export function useInviteRoomAgent(id: string) {
  return useRoomMutation((body: RoomAgentInvite) => roomsApi.inviteAgent(id, body))
}

export function useUpdateRoomAgent(id: string) {
  return useRoomMutation((body: RoomAgentInvite) => roomsApi.updateAgent(id, body))
}

export function useRemoveRoomAgent(id: string) {
  return useRoomMutation((agentId: string) => roomsApi.removeAgent(id, agentId))
}
