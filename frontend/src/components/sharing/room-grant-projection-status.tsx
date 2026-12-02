'use client'

import { skipToken, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { useEffect, useId } from 'react'

import { ApiError } from '@/lib/api/errors'
import { grantsApi } from '@/lib/api/grants'
import { anySignal } from '@/lib/org-scope/org-scope-signal'
import { grantQueryKeys } from '@/lib/query-keys/grants'
import { roomQueryKeys } from '@/lib/query-keys/rooms'
import type { RoomGrantProjectionWatch } from '@/lib/types/grant'
import type { ShareEntry } from './share-backend'

const MAX_CHECKS = 5
const CHECK_INTERVAL_MS = 2_000
const REQUEST_TIMEOUT_MS = 5_000

type CheckResult = 'pending' | 'confirmed' | 'denied' | 'forbidden' | 'obsolete' | 'stopped'

function discardWatch(client: QueryClient, roomId: string, grantId: string, grantedAt: string) {
  client.setQueryData<RoomGrantProjectionWatch[]>(
    grantQueryKeys.roomProjectionWatches(roomId),
    (watches) =>
      watches?.filter((watch) => watch.grantId !== grantId || watch.grantedAt !== grantedAt),
  )
}

function ProjectionNotice({
  roomId,
  watch: { grantId, grantedAt },
  entry,
}: {
  roomId: string
  watch: RoomGrantProjectionWatch
  entry?: ShareEntry
}) {
  const t = useTranslations('sharing.projection')
  const client = useQueryClient()
  const viewId = useId()
  const key = [...grantQueryKeys.roomProjection(roomId, grantId, grantedAt), viewId]
  const check = useQuery({
    queryKey: key,
    queryFn: async ({ signal }): Promise<CheckResult> => {
      const attempt = (client.getQueryState(key)?.dataUpdateCount ?? 0) + 1
      try {
        const result = await grantsApi.roomProjection(
          roomId,
          grantId,
          grantedAt,
          anySignal([signal, AbortSignal.timeout(REQUEST_TIMEOUT_MS)]),
        )
        if (
          result.grant_id === grantId &&
          (result.projection_status === 'confirmed' || result.projection_status === 'denied')
        )
          return result.projection_status
      } catch (error) {
        if (signal.aborted) throw error
        if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
          // A hidden grant can also mean the reader has lost the entire ACL. Drop its
          // cached rows before starting another check of the dialog's permissions.
          discardWatch(client, roomId, grantId, grantedAt)
          void client.resetQueries({ queryKey: grantQueryKeys.access('room', roomId) })
          void client.invalidateQueries({ queryKey: roomQueryKeys.all })
          return error.status === 404 ? 'obsolete' : 'forbidden'
        }
      }
      return attempt < MAX_CHECKS ? 'pending' : 'stopped'
    },
    enabled: (query) => !query.state.data || query.state.data === 'pending',
    gcTime: 0,
    retry: false,
    networkMode: 'always',
    refetchInterval: CHECK_INTERVAL_MS,
    refetchOnReconnect: false,
    refetchOnWindowFocus: false,
    staleTime: Infinity,
  })
  const status = check.data ?? 'pending'

  useEffect(() => {
    if (status !== 'confirmed' && status !== 'denied') return
    void client.invalidateQueries({ queryKey: grantQueryKeys.access('room', roomId) })
    void client.invalidateQueries({ queryKey: roomQueryKeys.all })
    return () => discardWatch(client, roomId, grantId, grantedAt)
  }, [client, grantId, grantedAt, roomId, status])

  if (status === 'confirmed' && !entry) return null
  const name =
    status === 'pending' || status === 'confirmed' || status === 'stopped'
      ? entry?.principal.displayName
      : null
  return (
    <p role="status" className="moldy-muted-panel px-3 py-2 text-sm">
      {name ? <span className="mr-2 font-medium">{name}</span> : null}
      <span>{t(status === 'forbidden' ? 'denied' : status)}</span>
    </p>
  )
}

export function RoomGrantProjectionStatus({
  roomId,
  entries,
}: {
  roomId: string
  entries: ShareEntry[]
}) {
  const watches = useQuery<RoomGrantProjectionWatch[]>({
    queryKey: grantQueryKeys.roomProjectionWatches(roomId),
    queryFn: skipToken,
  })
  return (
    watches.data?.map((watch) => (
      <ProjectionNotice
        key={`${watch.grantId}:${watch.grantedAt}`}
        roomId={roomId}
        watch={watch}
        entry={entries.find((entry) => entry.revokeId === watch.grantId)}
      />
    )) ?? null
  )
}
