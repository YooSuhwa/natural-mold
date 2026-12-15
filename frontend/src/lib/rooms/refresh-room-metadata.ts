import type { QueryClient } from '@tanstack/react-query'

import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { roomQueryKeys } from '@/lib/query-keys/rooms'
import type { RoomDetail, RoomPage, RoomSummary } from '@/lib/types/room'

export async function refreshRoomMetadata(
  client: QueryClient,
  orgId: string | undefined,
  userId: string | undefined,
  roomId: string,
) {
  const scope = currentOrgScope()
  const detail = roomQueryKeys.query(orgId, userId, 'detail', roomId)
  const lists = { queryKey: roomQueryKeys.query(orgId, userId, 'list') }
  const previous = client.getQueryState(detail)?.dataUpdateCount ?? 0
  // Invalidation alone reuses an in-flight initial fetch, which may still
  // contain the room name from before the edit.
  await Promise.all([client.cancelQueries(lists), client.invalidateQueries({ queryKey: detail })])
  if (!isOrgScopeCurrent(scope)) return

  const saved = client.getQueryState<RoomDetail>(detail)
  if (
    saved?.status === 'success' &&
    saved.data?.id === roomId &&
    saved.dataUpdateCount > previous
  ) {
    const { name, purpose } = saved.data
    const patch = (row: RoomSummary) => (row.id === roomId ? { ...row, name, purpose } : row)
    client.setQueriesData<RoomPage>(
      { ...lists, type: 'active', predicate: (query) => query.state.status === 'success' },
      (page) =>
        page && {
          ...page,
          items: page.items.map(patch),
          pinned: page.pinned && patch(page.pinned),
          ...(page.attention && { attention: page.attention.map(patch) }),
        },
    )
  }
  void client.invalidateQueries(lists)
}
