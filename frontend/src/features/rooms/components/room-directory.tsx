'use client'

import { useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useLocale, useTranslations } from 'next-intl'
import {
  ChevronLeftIcon,
  ChevronRightIcon,
  FolderIcon,
  PlusIcon,
  RefreshCwIcon,
} from 'lucide-react'

import { ApiErrorState } from '@/components/shared/api-error-state'
import { EmptyState } from '@/components/shared/empty-state'
import {
  ResourceGrid,
  ResourceListCard,
  ResourcePage,
  ResourcePanel,
} from '@/components/shared/resource-layout'
import { ResourceListState } from '@/components/shared/resource-list-state'
import { SearchFilterBar } from '@/components/shared/search-filter-bar'
import { Button, buttonVariants } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { useDebouncedValue } from '@/features/platform-tenants/lib/use-debounced-value'
import { selectRoomFromList } from '@/lib/rooms/room-view-location'
import { focusAdjacentRoom } from '@/features/rooms/room-link-navigation'
import { mapApiErrorToUiState } from '@/lib/api/error-ui'
import {
  isTerminalRoomCreateError,
  useCreateRoom,
  useRooms,
  useRoomsAvailability,
} from '@/lib/hooks/use-rooms'
import { getResourceTone, resourceCardClassName } from '@/lib/resource-tones'
import type { RoomSummary } from '@/lib/types/room'
import { formatDisplayDateTime } from '@/lib/utils/display-format'

import { RoomActivityIndicator } from './room-activity-indicator'
import { RoomReadMenu } from './room-read-menu'

const PAGE_SIZE = 50
const MAX_SEARCH_LENGTH = 200

export function RoomDirectory() {
  const t = useTranslations('roomsList')
  const availability = useRoomsAvailability()
  if (availability.enabled && !availability.isError && !availability.isPending) {
    return (
      <AvailableRoomDirectory
        key={`${availability.userId}:${availability.orgId}`}
        canCreate={availability.canCreate}
      />
    )
  }

  return (
    <ResourcePage title={t('projects')}>
      {availability.isError ? (
        <ApiErrorState error={availability.error} onRetry={() => void availability.refetch()} />
      ) : availability.isPending ? (
        <RoomListSkeleton />
      ) : (
        <EmptyState
          title={t('disabled')}
          description={t('accessHint')}
          action={
            <Link href="/" className={buttonVariants()}>
              {t('goHome')}
            </Link>
          }
        />
      )}
    </ResourcePage>
  )
}

function AvailableRoomDirectory({ canCreate }: { canCreate: boolean }) {
  const t = useTranslations('roomsList')
  const router = useRouter()
  const [search, setSearch] = useState('')
  const [archived, setArchived] = useState(false)
  const [checkingPendingReceipt, setCheckingPendingReceipt] = useState(false)
  const queryText = useDebouncedValue(search.trim(), 250)
  const create = useCreateRoom()
  const terminalError = create.isError && isTerminalRoomCreateError(create.error)
  const awaitingAccess =
    !create.isIdle &&
    !terminalError &&
    (checkingPendingReceipt || create.data?.projection_status === 'pending')
  const retryFromError =
    create.isError &&
    !terminalError &&
    !awaitingAccess &&
    mapApiErrorToUiState(create.error).retryable

  function createRoom() {
    setCheckingPendingReceipt(awaitingAccess)
    create.mutate(undefined, {
      onSuccess: (room) => {
        setCheckingPendingReceipt(false)
        if (room.projection_status === 'confirmed') {
          router.push(`/projects/${encodeURIComponent(room.id)}`)
        }
      },
    })
  }

  return (
    <ResourcePage
      title={t('projects')}
      action={
        canCreate &&
        !retryFromError && (
          <Button disabled={create.isPending} onClick={createRoom}>
            {awaitingAccess ? (
              <RefreshCwIcon aria-hidden="true" />
            ) : (
              <PlusIcon aria-hidden="true" />
            )}
            {t(awaitingAccess ? 'retryCreate' : 'create')}
          </Button>
        )
      }
    >
      {canCreate && (awaitingAccess || create.isPending) && (
        <p role="status" className="moldy-muted-panel p-3 text-sm">
          {t(awaitingAccess ? 'createPending' : 'creating')}
        </p>
      )}
      {canCreate && create.isError && (
        <ApiErrorState error={create.error} onRetry={retryFromError ? createRoom : undefined} />
      )}
      <ResourcePanel>
        <ResourcePanel.Toolbar>
          <SearchFilterBar
            value={search}
            onValueChange={(value) =>
              setSearch(Array.from(value).slice(0, MAX_SEARCH_LENGTH).join(''))
            }
            searchLabel={t('search')}
            placeholder={t('search')}
            filters={
              <div role="group" aria-label={t('filterGroup')} className="flex gap-1">
                {(['active', 'archived'] as const).map((state) => {
                  const isArchived = state === 'archived'
                  return (
                    <Button
                      key={state}
                      aria-pressed={archived === isArchived}
                      variant={archived === isArchived ? 'secondary' : 'ghost'}
                      onClick={() => setArchived(isArchived)}
                    >
                      {t(state)}
                    </Button>
                  )
                })}
              </div>
            }
          />
        </ResourcePanel.Toolbar>
        <ResourcePanel.Body>
          <RoomResults key={`${archived}:${queryText}`} search={queryText} archived={archived} />
        </ResourcePanel.Body>
      </ResourcePanel>
    </ResourcePage>
  )
}

function RoomResults({ search, archived }: { search: string; archived: boolean }) {
  const t = useTranslations('roomsList')
  const [offset, setOffset] = useState(0)
  const rooms = useRooms({
    search,
    archived,
    offset,
    limit: PAGE_SIZE,
    activity: true,
    attention: !search && !archived && offset === 0,
  })
  const items = rooms.data?.items ?? []
  if (rooms.isError) {
    return <ApiErrorState error={rooms.error} onRetry={() => void rooms.refetch()} />
  }

  return (
    <>
      {rooms.isPending || !items.length ? (
        <ResourceListState
          loading={rooms.isPending}
          skeleton={<RoomListSkeleton />}
          emptyTitle={t(archived ? 'emptyArchived' : 'empty')}
          isFiltered={Boolean(search)}
          filteredEmptyTitle={t('emptySearch')}
        />
      ) : (
        <RoomCards rooms={items} />
      )}
      {(offset > 0 || rooms.data?.has_more) && (
        <div className="flex justify-end gap-2 pt-4">
          <Button
            variant="outline"
            disabled={offset === 0}
            onClick={() => setOffset((value) => Math.max(0, value - PAGE_SIZE))}
          >
            <ChevronLeftIcon aria-hidden="true" />
            {t('previous')}
          </Button>
          <Button
            variant="outline"
            disabled={!rooms.data?.has_more}
            onClick={() => setOffset((value) => value + PAGE_SIZE)}
          >
            {t('next')}
            <ChevronRightIcon aria-hidden="true" />
          </Button>
        </div>
      )}
    </>
  )
}

function RoomListSkeleton() {
  const t = useTranslations('roomsList')
  return (
    <div role="status">
      <span className="sr-only">{t('loading')}</span>
      <Skeleton className="h-24 w-full" />
    </div>
  )
}

function RoomCards({ rooms }: { rooms: RoomSummary[] }) {
  const t = useTranslations('roomsList')
  const locale = useLocale()
  return (
    <ResourceGrid>
      {rooms.map((room) => {
        const name = room.name || t('untitled')
        return (
          <div key={room.id} className="relative flex min-w-0">
            <Link
              href={`/projects/${encodeURIComponent(room.id)}`}
              prefetch={false}
              aria-label={name}
              data-room-link=""
              onNavigate={() => selectRoomFromList(room.id)}
              onKeyDown={(event) =>
                focusAdjacentRoom(event, event.currentTarget.parentElement?.parentElement ?? null)
              }
              className={resourceCardClassName(
                getResourceTone('general'),
                'w-full min-w-0 gap-2 pe-12',
              )}
            >
              <ResourceListCard.Header className="items-center justify-start gap-2">
                <FolderIcon aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
                <ResourceListCard.Title
                  className={room.activity?.unread ? 'mt-0 font-semibold' : 'mt-0'}
                >
                  {name}
                </ResourceListCard.Title>
              </ResourceListCard.Header>
              {room.purpose && (
                <ResourceListCard.Description>{room.purpose}</ResourceListCard.Description>
              )}
              <ResourceListCard.MetaRow className="mt-auto text-xs">
                {room.activity ? (
                  <RoomActivityIndicator room={room} />
                ) : (
                  <time dateTime={room.last_activity_at}>
                    {t('lastActivity', {
                      date: formatDisplayDateTime(room.last_activity_at, { locale }),
                    })}
                  </time>
                )}
              </ResourceListCard.MetaRow>
            </Link>
            <RoomReadMenu roomId={room.id} name={name} />
          </div>
        )
      })}
    </ResourceGrid>
  )
}
