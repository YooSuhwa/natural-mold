import type { ComponentProps } from 'react'
import { parseChatRoute } from '@/components/layout/chat-navigator-utils'
import { ProjectsNav, useProjectsNav } from '@/components/layout/projects-nav'
import { SidebarProvider } from '@/components/ui/sidebar'
import { render, screen, userEvent, within } from '../../test-utils'

const mocks = vi.hoisted(() => ({
  enabled: vi.fn(),
  rooms: vi.fn(),
  mobile: vi.fn(),
  closeSheet: vi.fn(),
}))

vi.mock('@/lib/hooks/use-rooms', () => ({
  useRooms: (filter: unknown) => ({ isEnabled: mocks.enabled(), ...mocks.rooms(filter) }),
}))
vi.mock('@/components/ui/sidebar', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/components/ui/sidebar')>()
  return {
    ...actual,
    useSidebar: () => ({
      ...actual.useSidebar(),
      isMobile: mocks.mobile(),
      setOpenMobile: mocks.closeSheet,
    }),
  }
})

// Simulate Next's same-tab navigation in jsdom, which has no App Router.
vi.mock('next/link', () => ({
  default: ({
    onNavigate,
    prefetch,
    ...props
  }: ComponentProps<'a'> & { onNavigate?: () => void; prefetch?: boolean }) => (
    <a
      {...props}
      data-prefetch={prefetch}
      onClick={(event) => {
        event.preventDefault()
        if (!event.metaKey && !event.ctrlKey) onNavigate?.()
      }}
    />
  ),
}))

function Navigation({ pathname }: { pathname: string }) {
  const projects = useProjectsNav(pathname)
  return <SidebarProvider>{projects && <ProjectsNav {...projects} />}</SidebarProvider>
}

function room(n: number) {
  return { id: `badc0ffe-0000-4000-8000-${String(n).padStart(12, '0')}`, name: `룸 ${n}` }
}

function roomPath(n: number) {
  return `/projects/${room(n).id}`
}

const rooms = Array.from({ length: 10 }, (_, index) => room(index + 1))

function recentRoomLinks() {
  return within(screen.getByRole('navigation', { name: '최근 룸' }))
    .getAllByRole('link')
    .filter((link) => link.hasAttribute('data-room-link'))
}

describe('Projects navigation', () => {
  beforeEach(() => {
    mocks.enabled.mockReturnValue(true)
    mocks.rooms.mockReturnValue({ data: { items: rooms, pinned: null } })
    mocks.mobile.mockReturnValue(false)
    mocks.closeSheet.mockClear()
  })

  it('distinguishes project and conversation routes', () => {
    expect(parseChatRoute(`${roomPath(1)}/`)).toEqual({
      agentId: null,
      conversationId: null,
      roomId: room(1).id,
    })
    expect(parseChatRoute('/agents/a1/conversations/c1')).toEqual({
      agentId: 'a1',
      conversationId: 'c1',
      roomId: null,
    })
    const id = room(1).id
    for (const form of [id.replaceAll('-', ''), `%7B${id}%7D`, `urn:uuid:${id}`]) {
      expect(parseChatRoute(`/projects/${form}`).roomId).toBe(id)
    }
    for (const other of [
      '/projects',
      '/projects/',
      '/projects/invalid',
      '/projects/%zz',
      '/projects-other/r1',
    ]) {
      expect(parseChatRoute(other).roomId).toBeNull()
    }
  })

  it('selects the canonical room for an uppercase UUID and still lists siblings for an invalid id', () => {
    const current = room(2)
    const { rerender } = render(<Navigation pathname={`/projects/${current.id.toUpperCase()}`} />)
    expect(mocks.rooms).toHaveBeenLastCalledWith({
      activity: true,
      attention: true,
      limit: 8,
      include_room_id: current.id,
    })
    expect(screen.getByRole('link', { name: current.name })).toHaveAttribute('aria-current', 'page')
    rerender(<Navigation pathname="/projects/not-a-uuid" />)
    expect(mocks.rooms).toHaveBeenLastCalledWith({
      activity: true,
      attention: true,
      limit: 8,
      include_room_id: undefined,
    })
    expect(recentRoomLinks()).toHaveLength(8)
    expect(recentRoomLinks().some((link) => link.hasAttribute('aria-current'))).toBe(false)
  })

  it('shares the index query and renders only the first eight viewer-visible rows', () => {
    const { rerender } = render(<Navigation pathname="/projects" />)
    expect(mocks.rooms).toHaveBeenLastCalledWith({ activity: true, attention: true, limit: 50 })
    expect(recentRoomLinks().map((link) => link.textContent)).toEqual(
      rooms.slice(0, 8).map((r) => r.name),
    )
    expect(screen.getByRole('link', { name: 'Projects' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByRole('link', { name: '모든 룸 보기' })).toHaveAttribute('href', '/projects')
    rerender(<Navigation pathname="/" />)
    expect(mocks.rooms).toHaveBeenLastCalledWith({
      activity: true,
      attention: true,
      limit: 8,
      include_room_id: undefined,
    })
  })

  it('keeps the directory reachable for archived-only access and hides it when browsing is disabled', () => {
    mocks.rooms.mockReturnValue({ data: { items: [], pinned: null } })
    const { rerender } = render(<Navigation pathname="/" />)
    expect(recentRoomLinks()).toHaveLength(0)
    expect(screen.getByRole('link', { name: '모든 룸 보기' })).toHaveAttribute('href', '/projects')
    mocks.enabled.mockReturnValue(false)
    rerender(<Navigation pathname="/" />)
    expect(screen.queryByRole('navigation', { name: '최근 룸' })).not.toBeInTheDocument()
  })

  it('keeps the clicked position through reordering and releases it on navigation', async () => {
    const user = userEvent.setup()
    const { rerender } = render(<Navigation pathname="/" />)
    await user.click(screen.getByRole('link', { name: '룸 3' }))
    mocks.rooms.mockReturnValue({ data: { items: rooms.slice(2), pinned: room(3) } })
    rerender(<Navigation pathname={roomPath(3)} />)
    expect(mocks.rooms).toHaveBeenLastCalledWith({
      activity: true,
      attention: true,
      limit: 8,
      include_room_id: room(3).id,
    })
    expect(recentRoomLinks()[2]).toHaveAttribute('aria-current', 'page')
    expect(recentRoomLinks()[2]).toHaveAttribute('href', roomPath(3))
    rerender(<Navigation pathname="/" />)
    expect(recentRoomLinks()[0]).toHaveAttribute('href', roomPath(3))
    expect(recentRoomLinks().some((link) => link.hasAttribute('aria-current'))).toBe(false)
  })

  it('pins a readable direct entry within the cap and drops it immediately after revocation', () => {
    const visible = rooms.slice(0, 8)
    mocks.rooms.mockReturnValue({ data: { items: visible, pinned: room(10) } })
    const { rerender } = render(<Navigation pathname={roomPath(10)} />)
    expect(recentRoomLinks()).toHaveLength(8)
    expect(recentRoomLinks()[7]).toHaveAttribute('aria-current', 'page')
    expect(recentRoomLinks()[7]).toHaveAttribute('href', roomPath(10))
    mocks.rooms.mockReturnValue({ data: { items: visible, pinned: null } })
    rerender(<Navigation pathname={roomPath(10)} />)
    expect(screen.queryByRole('link', { name: '룸 10' })).not.toBeInTheDocument()
    expect(recentRoomLinks()[7]).toHaveAttribute('href', roomPath(8))
    mocks.rooms.mockReturnValue({ isError: true, data: undefined })
    rerender(<Navigation pathname={roomPath(10)} />)
    expect(recentRoomLinks()).toEqual([])
  })

  it('moves keyboard focus between room links and closes the mobile Sheet on Enter', async () => {
    const user = userEvent.setup()
    mocks.mobile.mockReturnValue(true)
    render(<Navigation pathname="/" />)
    const links = recentRoomLinks()
    links[0].focus()
    await user.keyboard('{ArrowDown}')
    expect(links[1]).toHaveFocus()
    await user.keyboard('{End}{ArrowUp}')
    expect(links[6]).toHaveFocus()
    await user.keyboard('{Home}')
    expect(links[0]).toHaveFocus()
    expect(mocks.closeSheet).not.toHaveBeenCalled()
    await user.keyboard('{Enter}')
    expect(mocks.closeSheet).toHaveBeenCalledWith(false)
  })
})
