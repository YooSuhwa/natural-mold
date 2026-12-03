import { act } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '../../../../tests/test-utils'
import { MoldyChat } from '../moldy-chat'
import { RoomTimelineStore } from '@/lib/ag-ui/room-store'
import type { RoomPage, RoomTimelineMessage } from '@/lib/ag-ui/room-types'
import type { RoomDetail } from '@/lib/types/room'

const transport = vi.hoisted(() => ({
  observeRoom: vi.fn<(store: RoomTimelineStore, signal: AbortSignal) => Promise<void>>(),
  loadOlderRoomMessages: vi.fn(),
  submitRoomCommand: vi.fn(),
}))
vi.mock('@/lib/ag-ui/room-client', () => transport)
vi.mock('@/lib/hooks/use-room-files', () => ({
  useRefreshRoomFiles: vi.fn(),
  useRoomFileVersions: () => ({ data: { items: [] } }),
}))

const room: RoomDetail = {
  id: '11111111-1111-4111-a111-111111111111',
  name: 'Room',
  purpose: null,
  archived_at: null,
  response_mode: 'mention_only',
  owner_user_id: 'owner',
  updated_at: '',
  created_at: '',
  last_activity_at: '',
  permissions: ['can_post', 'can_request'],
  textCommandsAvailable: true,
}
function post(id: string, self: boolean): RoomTimelineMessage {
  return {
    id,
    threadId: room.id,
    replyToId: null,
    version: 1,
    state: 'posted',
    createdAt: '2026-12-03T11:00:00Z',
    body: self ? '내가 보낸 글' : '동료가 보낸 글',
    author: {
      v: 1,
      id: self ? 'owner' : 'member',
      kind: 'user',
      displayName: '동명',
      isSelf: self,
    },
    mentions: [],
    canEdit: self,
    canDelete: self,
    canHide: false,
  }
}
const mine = post('mine', true)
const theirs = post('theirs', false)
const snapshot: RoomPage = {
  roomId: room.id,
  version: 1,
  assignmentId: null,
  cursor: 'opaque',
  nextCursor: null,
  messages: [mine, theirs],
  assignments: [],
  items: [],
  participants: [],
}

it('routes the two human authors through the common thread and removes the old projection on denial', async () => {
  transport.observeRoom.mockReset().mockResolvedValue(undefined)
  const page = render(<MoldyChat preset="room" room={room} />)
  await waitFor(() => expect(transport.observeRoom).toHaveBeenCalled())
  const call = transport.observeRoom.mock.lastCall
  if (!call) throw new Error('Expected a mounted room reader')
  const [store, signal] = call
  act(() => store.replace(snapshot))
  const timeline = await screen.findByRole('region', { name: '룸 대화' })
  const ownRow = within(timeline).getByText('내가 보낸 글').closest('article')
  const otherRow = within(timeline).getByText('동료가 보낸 글').closest('article')
  expect(ownRow).toHaveAttribute('data-room-side', 'self')
  expect(otherRow).toHaveAttribute('data-room-side', 'other')
  expect(otherRow).toHaveAttribute('data-moldy-author-id', 'member')
  expect(screen.getByRole('textbox', { name: '룸에 보낼 메시지' })).toBeVisible()
  act(() =>
    store.apply(
      [{ kind: 'message', data: { ...theirs, version: 2, state: 'hidden', body: null } }],
      'opaque2',
    ),
  )
  expect(screen.queryByText('동료가 보낸 글')).toBeNull()
  act(() => store.clear('denied'))
  expect(screen.queryByRole('region', { name: '룸 대화' })).toBeNull()
  expect(screen.queryByRole('textbox')).toBeNull()
  expect(screen.queryByText('내가 보낸 글')).toBeNull()
  expect(transport.submitRoomCommand).not.toHaveBeenCalled()
  page.unmount()
  expect(signal.aborted).toBe(true)
})
