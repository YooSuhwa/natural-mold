'use client'

import { useEffect, useRef, useSyncExternalStore } from 'react'
import {
  focusManager,
  hashKey,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from '@tanstack/react-query'

import { officeAccess } from '@moldy/room-client/office-access'

import { ApiError } from '@/lib/api/errors'
import { roomsApi } from '@/lib/api/rooms'
import { SESSION_QUERY_KEY, useSession } from '@/lib/auth/session'
import {
  currentOrgScope,
  isOrgScopeCurrent,
  signalForOrgScope,
} from '@/lib/org-scope/org-scope-signal'
import { roomQueryKeys } from '@/lib/query-keys/rooms'
import { organizationQueryKeys } from '@/lib/query-keys/organizations'
import type { MySettings } from '@/lib/types/feature-settings'
import type { OrganizationSummary } from '@/lib/types/organization'
import type { User } from '@/lib/types/user'
import type { RoomWorkGroup } from '@/lib/types/room-work'
import type {
  RoomAgentInvite,
  RoomAgentUpdate,
  RoomListFilter,
  RoomPage,
  RoomUpdate,
} from '@/lib/types/room'
import { featureSettingKeys, useMySettings } from './use-feature-settings'
import { useOfficeInstalled } from './use-office-installed'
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
  const officeAllowed = canRead && officeAccess(settings.data?.settings).canRead
  const office = useOfficeInstalled(officeAllowed)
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
    officeEnabled: officeAllowed && !office.isError && office.data === true,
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

export function useRoomQuery<T>(
  key: readonly unknown[],
  read: (signal: AbortSignal) => Promise<T>,
  enabled = true,
  onDenied?: (client: QueryClient, scope: ReturnType<typeof useRoomsAvailability>) => void,
) {
  const scope = useRoomsAvailability()
  const client = useQueryClient()
  const directoryRead = key[0] === 'list'
  const protectedRead = !directoryRead || key.includes('activity')
  const workRead = key[0] === 'work' || key[0] === 'agent-history'
  const focused = useSyncExternalStore(subscribeToFocus, readFocus, initiallyFocused)
  const eligible = (directoryRead ? scope.enabled : scope.canRead) && (!protectedRead || focused)
  const active = enabled && eligible
  const initialDirectory = directoryRead && key.at(-1) === 'initial'
  const inactive = protectedRead && !(active || (initialDirectory && eligible))
  const mode = inactive ? 'inactive' : scope.canCreate ? null : 'retained'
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
    retry: (failures, error) =>
      workRead &&
      failures < 3 &&
      error instanceof ApiError &&
      (error.status === 429 || (error.status === 503 && error.code === 'AG_UI_READ_UNAVAILABLE')),
    retryDelay: 1000,
    staleTime: protectedRead ? 0 : 10_000,
    gcTime: protectedRead ? 0 : undefined,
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
  const page = {
    search: filter.search?.trim() ?? '',
    archived: filter.archived ?? false,
    offset: filter.offset ?? 0,
    limit: filter.limit ?? 50,
    include_room_id: filter.include_room_id,
  }
  const normalized = {
    ...page,
    ...(filter.activity && { activity: true }),
    ...(filter.attention && { attention: true }),
  }
  const withActivity = Boolean(filter.activity || filter.attention)
  const result = useRoomQuery(
    withActivity ? ['list', normalized, 'activity'] : ['list', normalized],
    (signal) => roomsApi.list(normalized, signal),
  )
  const loading = withActivity && result.isEnabled && result.isPending && !result.isError
  const initial = useRoomQuery(
    ['list', page, 'activity', 'initial'],
    async (signal) => {
      await waitForRoomRead(250, signal)
      return roomsApi.list(page, signal)
    },
    loading,
  )
  return loading && initial.data ? { ...result, data: initial.data, isPending: false } : result
}

export function useRoom(roomId: string) {
  return useRoomQuery(
    ['detail', roomId],
    (signal) => roomsApi.detail(roomId, signal),
    !!roomId,
    (client, { orgId, userId }) => {
      const lists = { queryKey: roomQueryKeys.query(orgId, userId, 'list') }
      for (const [queryKey, page] of client.getQueriesData<RoomPage>(lists)) {
        if (!page || client.getQueryState(queryKey)?.status !== 'success') continue
        if (
          page.pinned?.id !== roomId &&
          !page.items.some((room) => room.id === roomId) &&
          !page.attention?.some((room) => room.id === roomId)
        )
          continue
        const exactList = { queryKey, exact: true }
        void client.cancelQueries(exactList)
        client.setQueryData<RoomPage>(queryKey, {
          ...page,
          items: page.items.filter((room) => room.id !== roomId),
          ...(page.attention && { attention: page.attention.filter((room) => room.id !== roomId) }),
          pinned: page.pinned?.id === roomId ? null : page.pinned,
        })
        void client.invalidateQueries(exactList)
      }
    },
  )
}

export function useRoomAgentHistory(
  roomId: string,
  agentId: string,
  current: boolean,
  offset: number,
  limit: number,
) {
  return useRoomQuery(
    ['agent-history', roomId, agentId, current, offset, limit],
    (signal) => roomsApi.agentHistory(roomId, agentId, current, offset, limit, signal),
    Boolean(roomId && agentId),
    refreshRoomPermissions(roomId),
  )
}

export function useRoomProposal(roomId: string, proposal: string) {
  return useRoomQuery(
    ['work', roomId, 'proposal', proposal],
    (signal) => roomsApi.workItems(roomId, 'decisions', 0, 1, signal, proposal),
    !!proposal,
    refreshRoomPermissions(roomId),
  )
}

export function useRoomWorkItems(
  roomId: string,
  offsets: Record<RoomWorkGroup, number>,
  limit: number,
) {
  return useRoomQuery(
    ['work', roomId, offsets, limit],
    async (signal) => {
      const read = (group: RoomWorkGroup) =>
        roomsApi.workItems(roomId, group, offsets[group], limit, signal)
      return {
        decisions: await read('decisions'),
        waiting: await read('waiting'),
        unassigned: await read('unassigned'),
      }
    },
    !!roomId,
    refreshRoomPermissions(roomId),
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

async function refreshRoomSetup(client: QueryClient, assertScope: () => void) {
  await client.invalidateQueries({
    queryKey: roomQueryKeys.all,
    predicate: ({ queryKey }) => !roomQueryKeys.isDirectory(queryKey),
  })
  assertScope()
  void client.invalidateQueries({
    queryKey: roomQueryKeys.all,
    predicate: ({ queryKey }) => roomQueryKeys.isDirectory(queryKey),
  })
}

function useRoomMutation<TResult, TInput = void>(
  write: (input: TInput) => Promise<TResult>,
  refresh: 'all' | 'setup' = 'all',
) {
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
      if (refresh === 'setup') await refreshRoomSetup(client, assertScope)
      else await client.invalidateQueries({ queryKey: roomQueryKeys.all })
      assertScope()
    },
    onError: () => {
      if (isOrgScopeCurrent(scope)) void client.invalidateQueries({ queryKey: roomQueryKeys.all })
    },
  })
}

export function isTerminalRoomCreateError(error: unknown) {
  return error instanceof ApiError && [401, 403, 404].includes(error.status)
}

function waitForRoomRead(delay: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    signal.throwIfAborted()
    const abort = () => {
      clearTimeout(timer)
      reject(signal.reason)
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', abort)
      resolve()
    }, delay)
    signal.addEventListener('abort', abort, { once: true })
  })
}

async function createWithOwnerConfirmation(requestId: string, signal: AbortSignal) {
  let result = await roomsApi.create(requestId, signal)
  for (const delay of [1_000, 2_000, 4_000]) {
    if (result.projection_status !== 'pending') break
    await waitForRoomRead(delay, signal)
    signal.throwIfAborted()
    result = await roomsApi.create(requestId, signal)
  }
  if (result.projection_status !== 'pending' && result.projection_status !== 'confirmed') {
    throw new Error('Missing room creation confirmation')
  }
  return result
}

const creationScopeQueries = new Set(
  [SESSION_QUERY_KEY, organizationQueryKeys.mine, featureSettingKeys.mine].map((key) =>
    hashKey(key),
  ),
)

function currentCreationScope(client: QueryClient) {
  const session = client.getQueryState<User | null>(SESSION_QUERY_KEY)
  const orgs = client.getQueryState<OrganizationSummary[]>(organizationQueryKeys.mine)
  const settings = client.getQueryState<MySettings>(featureSettingKeys.mine)
  if (session?.status !== 'success' || orgs?.status !== 'success' || settings?.status !== 'success')
    return null
  const org = orgs.data?.find((item) => item.is_active)
  const feature = settings.data?.settings.find((item) => item.key === 'projects.rooms')
  if (
    !session.data ||
    org?.tenant_status !== 'active' ||
    feature?.value !== true ||
    feature.reason === 'operator_stop'
  )
    return null
  return `${org.id}:${session.data.id}:${currentOrgScope().generation}`
}

export function useCreateRoom() {
  const { orgId, userId, canCreate } = useRoomsAvailability()
  const client = useQueryClient()
  const { generation } = currentOrgScope()
  const scope = canCreate ? `${orgId}:${userId}:${generation}` : null
  const intent = useRef<{ scope: string; signal: AbortSignal; requestId?: string } | null>(null)
  const mutation = useMutation({
    networkMode: 'always',
    mutationFn: async () => {
      const current = intent.current
      if (!current || current.scope !== scope)
        throw new DOMException('Room creation stopped', 'AbortError')
      const { signal } = current
      signal.throwIfAborted()
      current.requestId ??= crypto.randomUUID()
      try {
        const result = await createWithOwnerConfirmation(current.requestId, signal)
        signal.throwIfAborted()
        if (result.projection_status === 'confirmed') {
          await refreshRoomSetup(client, () => signal.throwIfAborted())
          signal.throwIfAborted()
          current.requestId = undefined
        }
        return result
      } catch (error) {
        signal.throwIfAborted()
        if (isTerminalRoomCreateError(error)) {
          current.requestId = undefined
          void client.invalidateQueries({ queryKey: roomQueryKeys.all })
        }
        throw error
      }
    },
  })
  const reset = mutation.reset
  useEffect(() => {
    reset()
    if (!scope) return
    let controller: AbortController | null = null
    const syncScope = () => {
      if (currentCreationScope(client) === scope) {
        if (controller) return
        controller = new AbortController()
        const signal =
          signalForOrgScope({ generation }, '/api/rooms', controller.signal) ?? controller.signal
        intent.current = { scope, signal }
      } else if (controller) {
        controller.abort()
        controller = null
        intent.current = null
        reset()
      }
    }
    syncScope()
    const unsubscribe = client.getQueryCache().subscribe((event) => {
      if (
        (event.type === 'updated' || event.type === 'removed') &&
        creationScopeQueries.has(event.query.queryHash)
      )
        syncScope()
    })
    return () => {
      unsubscribe()
      controller?.abort()
      intent.current = null
    }
  }, [client, generation, reset, scope])
  return mutation
}

export function useUpdateRoom(id: string) {
  return useRoomMutation((body: RoomUpdate) => roomsApi.update(id, body), 'setup')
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
  return useRoomMutation((body: RoomAgentInvite) => roomsApi.inviteAgent(id, body), 'setup')
}

export function useUpdateRoomAgent(id: string) {
  return useRoomMutation((body: RoomAgentUpdate) => roomsApi.updateAgent(id, body), 'setup')
}

export function useRemoveRoomAgent(id: string) {
  return useRoomMutation((agentId: string) => roomsApi.removeAgent(id, agentId))
}
