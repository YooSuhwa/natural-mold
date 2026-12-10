'use client'

import { useState, type ReactNode } from 'react'
import Link from 'next/link'
import { useTranslations } from 'next-intl'
import { ArrowLeftIcon } from 'lucide-react'

import { ApiErrorState } from '@/components/shared/api-error-state'
import { PageShell } from '@/components/shared/page-shell'
import { MoldyChat } from '@/components/chat/moldy-chat'
import { RoomGovernanceTransfer } from '@/components/sharing/room-governance-transfer'
import { buttonVariants } from '@/components/ui/button'
import { LineTabsList, LineTabsTrigger } from '@/components/ui/line-tabs'
import { Tabs, TabsContent } from '@/components/ui/tabs'
import { ApiError } from '@/lib/api/client'
import { useRoom, useRoomGovernance, useRoomsAvailability } from '@/lib/hooks/use-rooms'
import type { RoomGovernance } from '@/lib/types/room'

import { changeRoomLayer } from '../room-panel-navigation'
import { RoomLifecycleActions } from './room-lifecycle-actions'
import { RoomOverview } from './room-overview'
import { RoomParticipantsPanel } from './room-participants-panel'
import { RoomShareManagement } from './room-share-management'

function RoomListLink() {
  const t = useTranslations('roomDetail')
  return (
    <Link href="/projects" className={buttonVariants({ variant: 'ghost', size: 'sm' })}>
      <ArrowLeftIcon aria-hidden="true" />
      {t('back')}
    </Link>
  )
}

export function RoomUnavailable({ children }: { children?: ReactNode }) {
  const t = useTranslations('roomDetail')
  return (
    <PageShell title={t('unavailable')} action={<RoomListLink />}>
      {children}
    </PageShell>
  )
}

function RoomLoading() {
  const t = useTranslations('roomDetail')
  return (
    <PageShell title={t('loading')}>
      <div role="status" aria-label={t('loading')} className="moldy-skeleton-card h-28" />
    </PageShell>
  )
}

function RoomActions({ room, showTransfer }: { room: RoomGovernance; showTransfer: boolean }) {
  const t = useTranslations('roomAutomation')
  return (
    <>
      <RoomListLink />
      {!room.archived_at && room.permissions.includes('can_manage_work') && (
        <Link
          href={'/always-on/' + room.id}
          className={buttonVariants({ variant: 'outline', size: 'sm' })}
        >
          {t('title')}
        </Link>
      )}
      {showTransfer && !room.archived_at && room.permissions.includes('can_govern') && (
        <RoomGovernanceTransfer roomId={room.id} />
      )}
      <RoomLifecycleActions
        roomId={room.id}
        archived={Boolean(room.archived_at)}
        permissions={room.permissions}
      />
    </>
  )
}

function effectivePermissions<T extends RoomGovernance>(room: T, retained: boolean): T {
  if (!retained) return room
  return {
    ...room,
    permissions: room.permissions.filter(
      (permission) => permission === 'can_view' || permission === 'can_revoke',
    ),
  }
}

export function RoomDetailContent({ roomId }: { roomId: string }) {
  const access = useRoomsAvailability()
  if (access.readError)
    return (
      <RoomUnavailable>
        <ApiErrorState error={access.readError} onRetry={() => access.refetch()} />
      </RoomUnavailable>
    )
  if (access.readPending) return <RoomLoading />
  if (!access.canRead) return <RoomUnavailable />
  return (
    <AuthorizedRoom
      key={JSON.stringify([access.orgId, access.userId, roomId])}
      roomId={roomId}
      retained={!access.canCreate}
      officeEnabled={access.officeEnabled === true}
    />
  )
}

function AuthorizedRoom({
  roomId,
  retained,
  officeEnabled,
}: {
  roomId: string
  retained: boolean
  officeEnabled: boolean
}) {
  const t = useTranslations('roomDetail')
  const list = useTranslations('roomsList')
  const [tab, setTab] = useState('chat')
  const detail = useRoom(roomId)
  const hidden =
    detail.isError && detail.error instanceof ApiError && [403, 404].includes(detail.error.status)
  const governance = useRoomGovernance(roomId, hidden)
  if (hidden) {
    if (governance.isError) {
      const denied =
        governance.error instanceof ApiError && [403, 404].includes(governance.error.status)
      return (
        <RoomUnavailable>
          {!denied && (
            <ApiErrorState error={governance.error} onRetry={() => governance.refetch()} />
          )}
        </RoomUnavailable>
      )
    }
    if (!governance.data) return <RoomLoading />
    const room = effectivePermissions(governance.data, retained)
    return (
      <PageShell
        title={t('governance')}
        description={t(retained ? 'retainedNotice' : 'governanceDescription')}
        action={
          <>
            <RoomActions room={room} showTransfer />
            {room.permissions.includes('can_revoke') && (
              <RoomShareManagement roomId={roomId} name={t('governance')} canInvite={false} />
            )}
          </>
        }
      >
        {room.archived_at && (
          <p role="status" className="moldy-muted-panel p-4 text-sm">
            {t(retained ? 'archivedLabel' : 'archivedNotice')}
          </p>
        )}
      </PageShell>
    )
  }
  if (detail.isError)
    return (
      <RoomUnavailable>
        <ApiErrorState error={detail.error} onRetry={() => detail.refetch()} />
      </RoomUnavailable>
    )
  if (!detail.data) return <RoomLoading />
  const room = effectivePermissions(detail.data, retained)
  return (
    <PageShell
      title={room.name || list('untitled')}
      action={
        <>
          {officeEnabled && room.permissions.includes('can_view') && (
            <a
              href={`/office/rooms/${room.id}`}
              className={buttonVariants({ variant: 'outline', size: 'sm' })}
            >
              {t('viewInOffice')}
            </a>
          )}
          <RoomActions
            room={room}
            showTransfer={
              !room.permissions.includes('can_share') || !room.permissions.includes('can_revoke')
            }
          />
        </>
      }
    >
      {retained && (
        <p role="status" className="moldy-muted-panel p-4 text-sm">
          {t('retainedNotice')}
        </p>
      )}
      {room.archived_at && (
        <p role="status" className="moldy-muted-panel p-4 text-sm">
          {t(retained ? 'archivedLabel' : 'archivedNotice')}
        </p>
      )}
      <Tabs value={tab} onValueChange={(value) => setTab(String(value))}>
        <LineTabsList aria-label={t('sections')}>
          <LineTabsTrigger value="chat">{t('chat')}</LineTabsTrigger>
          <LineTabsTrigger value="overview">{t('overview')}</LineTabsTrigger>
          <LineTabsTrigger value="participants">{t('participants')}</LineTabsTrigger>
          <LineTabsTrigger value="files">{t('files')}</LineTabsTrigger>
        </LineTabsList>
        {(tab === 'chat' || tab === 'files') && (
          <TabsContent value={tab}>
            <MoldyChat preset="room" room={room} surface={tab} />
          </TabsContent>
        )}
        <TabsContent value="overview">
          <RoomOverview room={room} />
        </TabsContent>
        <TabsContent value="participants">
          <RoomParticipantsPanel
            room={room}
            onHistory={(id) => {
              setTab('chat')
              changeRoomLayer(room.id, 'panel', 'agent:' + id)
            }}
          />
        </TabsContent>
      </Tabs>
    </PageShell>
  )
}
