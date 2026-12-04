'use client'

import { useState } from 'react'
import { FolderIcon } from 'lucide-react'
import Link from 'next/link'
import { useTranslations } from 'next-intl'

import { parseChatRoute } from '@/components/layout/chat-navigator-utils'
import {
  SidebarGroup,
  SidebarGroupContent,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarMenuSub,
  SidebarMenuSubButton,
  SidebarMenuSubItem,
  useSidebar,
} from '@/components/ui/sidebar'
import { RoomActivityIndicator } from '@/features/rooms/components/room-activity-indicator'
import { selectRoomFromList } from '@/lib/rooms/room-view-location'
import { focusAdjacentRoom } from '@/features/rooms/room-link-navigation'
import { useRooms } from '@/lib/hooks/use-rooms'
import type { RoomSummary } from '@/lib/types/room'

const RECENT_ROOM_LIMIT = 8

interface RoomPosition {
  roomId: string
  index: number
}

interface ProjectsNavProps {
  rooms: RoomSummary[]
  activeRoomId: string | null
  listActive: boolean
  onChooseRoom: (position: RoomPosition) => void
}

function placeCurrentRoom(
  recent: RoomSummary[],
  current: RoomSummary | undefined,
  slot: number | null,
) {
  if (!current) return recent
  const rows = recent.filter((room) => room.id !== current.id).slice(0, RECENT_ROOM_LIMIT - 1)
  rows.splice(slot ?? rows.length, 0, current)
  return rows
}

/** Keep the selected slot across mobile Sheet unmounts. Room data always comes from the query. */
export function useProjectsNav(pathname: string): ProjectsNavProps | null {
  const { roomId } = parseChatRoute(pathname)
  const listActive = pathname === '/projects' || pathname === '/projects/'
  const query = useRooms({
    limit: listActive ? 50 : RECENT_ROOM_LIMIT,
    include_room_id: roomId ?? undefined,
    activity: true,
    attention: true,
  })
  const enabled = query.isEnabled
  const data = query.data
  const recent = data?.items.slice(0, RECENT_ROOM_LIMIT) ?? []
  const current =
    (data?.pinned?.id === roomId ? data.pinned : undefined) ?? recent.find((r) => r.id === roomId)
  const [visit, setVisit] = useState<{ roomId: string | null; index: number | null }>({
    roomId,
    index: null,
  })
  const [chosen, setChosen] = useState<RoomPosition | null>(null)

  if (visit.roomId !== roomId) {
    setVisit({ roomId, index: chosen && chosen.roomId === roomId ? chosen.index : null })
    setChosen(null)
  } else if (current && visit.index === null) {
    const index = recent.findIndex((room) => room.id === current.id)
    setVisit({ roomId, index: index < 0 ? RECENT_ROOM_LIMIT - 1 : index })
  } else if (visit.index !== null && !current && (data || query.isError || !enabled)) {
    setVisit({ roomId, index: null })
  }

  if (!enabled) return null
  const overflowCurrent = current && visit.index !== null && visit.index >= RECENT_ROOM_LIMIT
  const primary = overflowCurrent
    ? recent.filter((r) => r.id !== current.id)
    : placeCurrentRoom(recent, current, visit.index)
  const ids = new Set(primary.map((room) => room.id))
  const attention = [...(data?.items ?? []), ...(data?.attention ?? [])].filter((room) => {
    if (
      !room.activity?.decisions ||
      ids.has(room.id) ||
      (overflowCurrent && room.id === current.id)
    )
      return false
    ids.add(room.id)
    return true
  })
  const rows = [...primary, ...attention]
  if (overflowCurrent) rows.splice(visit.index ?? rows.length, 0, current)
  return {
    rooms: rows,
    activeRoomId: roomId,
    listActive,
    onChooseRoom: setChosen,
  }
}

function RoomRow({
  room,
  active,
  onNavigate,
}: {
  room: RoomSummary
  active: boolean
  onNavigate: () => void
}) {
  const t = useTranslations('roomsList')
  return (
    <SidebarMenuSubItem>
      <SidebarMenuSubButton
        isActive={active}
        render={
          <Link
            href={`/projects/${encodeURIComponent(room.id)}`}
            prefetch={false}
            aria-current={active ? 'page' : undefined}
            data-room-link=""
            onKeyDown={(event) => focusAdjacentRoom(event, event.currentTarget.closest('ul'))}
            onNavigate={onNavigate}
          />
        }
      >
        <span className={room.activity?.unread ? 'truncate font-semibold' : 'truncate'}>
          {room.name ?? t('untitled')}
        </span>
        <RoomActivityIndicator room={room} />
      </SidebarMenuSubButton>
    </SidebarMenuSubItem>
  )
}

export function ProjectsNav({ rooms, activeRoomId, listActive, onChooseRoom }: ProjectsNavProps) {
  const t = useTranslations('roomsList')
  const tSidebar = useTranslations('sidebar.nav')
  const { isMobile, setOpenMobile, state, setOpen } = useSidebar()
  const finishNavigation = () => {
    if (isMobile) setOpenMobile(false)
    else if (state === 'collapsed') setOpen(true)
  }

  return (
    <SidebarGroup>
      <SidebarGroupContent>
        <nav aria-label={t('recentRooms')}>
          <SidebarMenu>
            <SidebarMenuItem>
              <SidebarMenuButton
                className="moldy-sidebar-nav-item"
                isActive={listActive}
                tooltip={tSidebar('projects')}
                render={
                  <Link
                    href="/projects"
                    aria-current={listActive ? 'page' : undefined}
                    onNavigate={finishNavigation}
                  />
                }
              >
                <FolderIcon aria-hidden="true" />
                <span>{tSidebar('projects')}</span>
              </SidebarMenuButton>
              <SidebarMenuSub>
                {rooms.map((room, index) => (
                  <RoomRow
                    key={room.id}
                    room={room}
                    active={room.id === activeRoomId}
                    onNavigate={() => {
                      selectRoomFromList(room.id)
                      onChooseRoom({ roomId: room.id, index })
                      finishNavigation()
                    }}
                  />
                ))}
                <SidebarMenuSubItem>
                  <SidebarMenuSubButton
                    render={<Link href="/projects" onNavigate={finishNavigation} />}
                  >
                    <span>{t('allRooms')}</span>
                  </SidebarMenuSubButton>
                </SidebarMenuSubItem>
              </SidebarMenuSub>
            </SidebarMenuItem>
          </SidebarMenu>
        </nav>
      </SidebarGroupContent>
    </SidebarGroup>
  )
}
