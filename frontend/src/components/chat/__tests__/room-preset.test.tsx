import { act } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor, within } from '../../../../tests/test-utils'
import { MoldyChat } from '../moldy-chat'
import { RoomTimelineStore } from '@/lib/ag-ui/room-store'
import type {
  RoomPage,
  RoomTimelineAssignment,
  RoomTimelineItem,
  RoomTimelineMessage,
} from '@/lib/ag-ui/room-types'
import type { RoomDetail } from '@/lib/types/room'

const transport = vi.hoisted(() => ({
  observeRoom: vi.fn<(store: RoomTimelineStore, signal: AbortSignal) => Promise<void>>(),
  loadOlderRoomMessages: vi.fn(),
  loadRoomInlineWait: vi.fn(),
  submitRoomCommand: vi.fn(),
}))
vi.mock('next/navigation', async (importOriginal) => ({
  ...(await importOriginal<typeof import('next/navigation')>()),
  useSearchParams: () => new URLSearchParams(window.location.search),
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
  progress: [],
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

it.each(['timeline', 'detail'] as const)(
  'allows an authorized wait on the %s while new posting is closed',
  async (surface) => {
    const assignment: RoomTimelineAssignment = {
      id: 'bbbbbbbb-bbbb-4bbb-abbb-bbbbbbbbbbbb',
      requestId: 'request',
      taskId: 'task',
      messageId: mine.id,
      attemptNo: 1,
      version: 3,
      status: 'waiting',
      waitReason: 'question',
      assignee: { v: 1, kind: 'agent', id: 'agent', displayName: '담당', isSelf: false },
      detailAllowed: true,
      canPublish: false,
      canCancel: false,
      canRetry: false,
      canFollowup: false,
    }
    const token = 'a'.repeat(64)
    const prompt = '요청자에게만 보이는 질문'
    const pending: RoomTimelineItem = {
      id: 'wait',
      kind: 'wait',
      assignmentId: assignment.id,
      version: 1,
      status: 'pending',
      body: null,
      waitReason: 'question',
      canDecide: true,
    }
    const reviewed: RoomTimelineItem = {
      ...pending,
      answer: { kind: 'text', prompt, answerToken: token },
    }
    transport.loadRoomInlineWait.mockReset().mockResolvedValue(reviewed)
    transport.observeRoom.mockReset().mockImplementation(async (store) => {
      store.replace({
        ...snapshot,
        assignmentId: store.assignmentId,
        assignments: [assignment],
        items: store.assignmentId ? [reviewed] : [pending],
      })
    })
    transport.submitRoomCommand.mockReset().mockResolvedValue({})
    window.history.replaceState(null, '', '/projects/' + room.id)
    const chat = (
      <MoldyChat
        preset="room"
        room={{ ...room, permissions: ['can_view'], textCommandsAvailable: false }}
      />
    )
    const page = render(chat)
    await screen.findByText('내가 보낸 글')
    expect(screen.queryByRole('textbox')).toBeNull()
    expect(screen.queryByText(prompt)).toBeNull()
    if (surface === 'timeline') {
      await userEvent.click(screen.getByRole('button', { name: '여기서 답하기' }))
      expect(transport.loadRoomInlineWait).toHaveBeenCalledOnce()
      expect(transport.observeRoom).toHaveBeenCalledTimes(1)
    } else {
      const open = page.container.querySelector<HTMLButtonElement>(
        '[data-room-action="open-assignment"]',
      )
      if (!open) throw new Error('Expected an authorized detail action')
      await userEvent.click(open)
      expect(new URLSearchParams(window.location.search).get('panel')).toBe(
        'assignment:' + assignment.id,
      )
      // The Next router rerenders the subtree after a native history update.
      page.rerender(<MoldyChat {...chat.props} />)
      expect(transport.loadRoomInlineWait).not.toHaveBeenCalled()
    }
    const form = await screen.findByRole('form', { name: prompt })
    await userEvent.type(within(form).getByRole('textbox'), '승인된 응답')
    await userEvent.click(within(form).getByRole('button'))
    await waitFor(() => expect(transport.submitRoomCommand).toHaveBeenCalledTimes(1))
    const [target, command, commandId, signal] = transport.submitRoomCommand.mock.calls[0]
    expect(target).toBe(room.id)
    expect(command).toEqual({
      operation: 'room_answer',
      assignmentId: assignment.id,
      waitId: 'wait',
      answerToken: token,
      answer: { kind: 'text', text: '승인된 응답' },
    })
    expect(commandId).toMatch(/^[0-9a-f-]{36}$/)
    const reader = transport.observeRoom.mock.calls.find(
      ([store]) => store.assignmentId === (surface === 'timeline' ? null : assignment.id),
    )
    expect(signal).toBe(reader?.[1])
    page.unmount()
    expect(signal.aborted).toBe(true)
  },
)
