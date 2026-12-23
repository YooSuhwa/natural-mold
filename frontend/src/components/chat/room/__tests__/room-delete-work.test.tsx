import { act } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor, within } from '../../../../../tests/test-utils'
import { useRoomDeleteWork } from '../room-delete-work'
import type {
  RoomCommand,
  RoomTimelineAssignment,
  RoomTimelineMessage,
} from '@/lib/ag-ui/room-types'

const message: RoomTimelineMessage = {
  id: 'original',
  threadId: 'thread',
  replyToId: null,
  state: 'posted',
  version: 1,
  author: { v: 1, kind: 'user', id: 'person', displayName: '민지', isSelf: true },
  createdAt: '2026-12-03T01:00:00Z',
  body: '회의 자료',
  mentions: [],
  canEdit: true,
  canDelete: true,
  canHide: false,
}
const tombstone: RoomTimelineMessage = {
  ...message,
  version: 2,
  state: 'deleted',
  body: null,
  author: { v: 1, kind: 'anonymous', isSelf: false },
  canEdit: false,
  canDelete: false,
}
function assignment(id: string, name: string): RoomTimelineAssignment {
  return {
    id,
    requestId: 'request',
    messageId: message.id,
    taskId: id,
    attemptNo: 1,
    version: 2,
    status: 'running',
    waitReason: null,
    canCancel: true,
    canFollowup: true,
    canPublish: false,
    canRetry: false,
    detailAllowed: true,
    assignee: { v: 1, id: 'agent-' + id, kind: 'agent', displayName: name, isSelf: false },
  }
}
const a = assignment('a', '문서')
const b = assignment('b', '검토')
const work: RoomTimelineAssignment[] = [
  a,
  b,
  { ...a, id: 'other', messageId: 'other-message' },
  { ...a, id: 'done', status: 'completed' },
  { ...a, id: 'unauthorized', canCancel: false },
]
const key = 'c7682bc7-1f76-4843-b63b-de23570adde1'
type Submit = (command: RoomCommand, key: string) => Promise<void>
function Shell({
  source = message,
  assignments = work,
  submit,
  enabled = true,
  refreshing = false,
}: {
  source?: RoomTimelineMessage
  assignments?: RoomTimelineAssignment[]
  submit: Submit
  enabled?: boolean
  refreshing?: boolean
}) {
  const flow = useRoomDeleteWork({
    messages: [source],
    assignments,
    participants: [],
    enabled,
    refreshing,
    submit,
  })
  return (
    <>
      {source.state === 'posted' && (
        <button
          onClick={() => {
            void flow.removeMessage(source, key).catch(() => {})
          }}
        >
          Delete
        </button>
      )}
      {flow.prompt}
    </>
  )
}

it('recovers the same deletion receipt after its row is unmounted and preserves every assignment until the author chooses', async () => {
  const user = userEvent.setup()
  const network = Promise.withResolvers<void>()
  const submit = vi
    .fn<Submit>()
    .mockImplementationOnce(() => network.promise)
    .mockResolvedValue(undefined)
  const page = render(<Shell submit={submit} />)
  await user.click(screen.getByRole('button', { name: 'Delete' }))
  page.rerender(<Shell source={tombstone} submit={submit} />)
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  await act(async () => network.reject(new TypeError('connection ended')))
  const prompt = await screen.findByRole('alertdialog')
  expect(submit.mock.calls).toEqual(
    Array.from({ length: 2 }, () => [
      { operation: 'room_delete', messageId: 'original', expectedVersion: 1 },
      key,
    ]),
  )
  expect(prompt.querySelectorAll('[data-room-delete-work-assignment]')).toHaveLength(2)
  await waitFor(() =>
    expect(within(prompt).getByRole('button', { name: '작업 계속' })).toHaveFocus(),
  )
  await user.click(within(prompt).getByRole('button', { name: '작업 계속' }))
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  expect(submit).toHaveBeenCalledTimes(2)
})

it('only stops the named attempt, reuses its cancel key on response loss, and forgets a revoked attempt', async () => {
  const user = userEvent.setup()
  const submit = vi
    .fn<Submit>()
    .mockResolvedValueOnce(undefined)
    .mockRejectedValueOnce(new TypeError('connection ended'))
    .mockResolvedValue(undefined)
  const page = render(<Shell submit={submit} />)
  await user.click(screen.getByRole('button', { name: 'Delete' }))
  const first = await screen.findByRole('button', { name: '문서의 1회차 중지' })
  await user.click(first)
  expect(screen.getByRole('alert')).toBeVisible()
  await user.click(first)
  await waitFor(() =>
    expect(screen.queryByRole('button', { name: '문서의 1회차 중지' })).not.toBeInTheDocument(),
  )
  const stopCall = submit.mock.calls[1]
  expect(stopCall[0]).toEqual({ operation: 'room_cancel', assignmentId: 'a' })
  expect(stopCall[1]).not.toBe(key)
  expect(submit.mock.calls[2]).toEqual(stopCall)
  expect(screen.getByRole('button', { name: '검토의 1회차 중지' })).toBeVisible()
  page.rerender(
    <Shell submit={submit} source={tombstone} assignments={[{ ...b, canCancel: false }]} />,
  )
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  page.rerender(<Shell submit={submit} source={tombstone} assignments={[b]} />)
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  expect(submit).toHaveBeenCalledTimes(3)
})

it('confirms a twice-lost receipt independently of the removed row and never treats a peer tombstone as an invitation', async () => {
  const user = userEvent.setup()
  const submit = vi
    .fn<Submit>()
    .mockRejectedValueOnce(new TypeError('lost'))
    .mockRejectedValueOnce(new TypeError('lost'))
    .mockResolvedValue(undefined)
  const page = render(<Shell submit={submit} />)
  await user.click(screen.getByRole('button', { name: 'Delete' }))
  page.rerender(<Shell submit={submit} source={tombstone} />)
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '글 삭제 결과 확인' }))
  expect(await screen.findByRole('alertdialog')).toBeVisible()
  expect(submit.mock.calls[2]).toEqual(submit.mock.calls[0])
  page.unmount()
  render(<Shell submit={submit} source={tombstone} />)
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  expect(screen.queryByRole('button')).not.toBeInTheDocument()
})

it('discards the pending local choice when permission disappears or another user owns the source', async () => {
  const user = userEvent.setup()
  const network = Promise.withResolvers<void>()
  const submit = vi.fn<Submit>().mockImplementation(() => network.promise)
  const page = render(<Shell submit={submit} />)
  await user.click(screen.getByText('Delete'))
  page.rerender(<Shell submit={submit} source={tombstone} enabled={false} />)
  await act(async () => network.resolve())
  page.rerender(
    <Shell submit={submit} source={{ ...message, author: { ...message.author, isSelf: false } }} />,
  )
  await user.click(screen.getByText('Delete'))
  expect(submit).toHaveBeenCalledTimes(1)
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
})

it('waits for the replacement snapshot before recovering an interrupted delete', async () => {
  const network = Promise.withResolvers<void>()
  const submit = vi
    .fn<Submit>()
    .mockImplementationOnce(() => network.promise)
    .mockResolvedValue(undefined)
  const page = render(<Shell submit={submit} />)
  await userEvent.click(screen.getByText('Delete'))
  page.rerender(<Shell submit={submit} assignments={[]} enabled={false} refreshing />)
  await act(async () => network.reject(new DOMException('Scope changed', 'AbortError')))
  expect(submit).toHaveBeenCalledTimes(1)
  page.rerender(<Shell submit={submit} source={tombstone} />)
  expect(await screen.findByRole('alertdialog')).toBeVisible()
  expect(submit.mock.calls[1]).toEqual(submit.mock.calls[0])
})
