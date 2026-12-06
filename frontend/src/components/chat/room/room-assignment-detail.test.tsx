import { expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import type { RoomTimelineState } from '@/lib/ag-ui/room-store'
import type { RoomTimelineAssignment, RoomTimelineItem } from '@/lib/ag-ui/room-types'
import { RoomAssignmentDetail } from './room-assignment-detail'

vi.mock('@/features/rooms/components/room-files-candidates', () => ({
  RoomCandidateFiles: ({ assignmentId }: { assignmentId: string }) => (
    <div data-testid="candidates">{assignmentId}</div>
  ),
}))

const assignment: RoomTimelineAssignment = {
  id: 'attempt',
  requestId: 'request',
  messageId: 'root',
  taskId: 'task',
  attemptNo: 1,
  version: 1,
  status: 'completed',
  waitReason: null,
  assignee: { v: 1, kind: 'agent', id: 'agent', displayName: '검토', isSelf: false },
  detailAllowed: true,
  canPublish: true,
  canCancel: false,
  canFollowup: false,
  canRetry: false,
}
const result = {
  id: 'result',
  kind: 'result',
  assignmentId: 'attempt',
  version: 1,
  status: 'preview',
  body: '승인된 미리보기',
  canPublish: true,
} satisfies RoomTimelineItem
const state: RoomTimelineState = {
  status: 'ready',
  resetGeneration: 0,
  progress: [],
  assignments: [assignment],
  participants: [],
  messages: [],
  items: [result],
  cursor: 'token',
  nextCursor: null,
}
function baseProps() {
  return {
    roomId: 'room',
    assignment,
    state,
    onClose: vi.fn(),
    onPublish: vi.fn().mockResolvedValue(undefined),
    onOpenFile: vi.fn(),
  }
}

it('identifies the immutable published result even when the publication journal has advanced', () => {
  const published = { ...result, status: 'published', version: 2, resultVersion: 1 } as const
  render(<RoomAssignmentDetail {...baseProps()} state={{ ...state, items: [published] }} />)
  expect(screen.getByText(result.body).closest('[data-room-result-id]')).toHaveAttribute(
    'data-room-result-version',
    '1',
  )
})

it('confirms and retries exactly the reviewed version and command identity', async () => {
  const props = baseProps()
  props.onPublish.mockRejectedValueOnce(new Error('internal detail')).mockResolvedValue(undefined)
  render(<RoomAssignmentDetail {...props} />)
  expect(screen.getByRole('dialog', { name: '배정 상세' })).toHaveTextContent('승인된 미리보기')
  expect(screen.getByTestId('candidates')).toHaveTextContent('attempt')
  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: '룸에 결과 공개' }))
  expect(props.onPublish).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '공개하기' }))
  expect(await screen.findByRole('alert')).not.toHaveTextContent('internal detail')
  const receipt = props.onPublish.mock.calls[0][1]
  expect(receipt).toMatch(/^[0-9a-f-]{36}$/)
  await user.click(screen.getByRole('button', { name: '공개하기' }))
  expect(props.onPublish.mock.calls).toEqual([
    [result, receipt],
    [result, receipt],
  ])
  expect(await screen.findByText('공개 요청을 접수했습니다.')).toBeInTheDocument()
})

it('discards confirmation for superseded versions and removes stale projections during recovery or denial', async () => {
  const props = baseProps()
  const page = render(<RoomAssignmentDetail {...props} />)
  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: '룸에 결과 공개' }))
  page.rerender(
    <RoomAssignmentDetail
      {...props}
      state={{ ...state, items: [{ ...result, version: 2, body: '재검사한 결과' }] }}
    />,
  )
  expect(screen.queryByRole('button', { name: '공개하기' })).not.toBeInTheDocument()
  expect(screen.queryByText(result.body)).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '룸에 결과 공개' })).toBeInTheDocument()
  for (const status of ['connecting', 'retrying', 'denied', 'error'] as const) {
    page.rerender(<RoomAssignmentDetail {...props} state={{ ...state, status }} />)
    expect(screen.queryByText(result.body)).not.toBeInTheDocument()
    expect(screen.queryByTestId('candidates')).not.toBeInTheDocument()
    expect(screen.queryByText(/검토/)).not.toBeInTheDocument()
  }
  page.rerender(
    <RoomAssignmentDetail
      {...props}
      state={{ ...state, assignments: [{ ...assignment, detailAllowed: false }] }}
    />,
  )
  expect(screen.getByText('이 배정의 상세를 볼 수 없습니다.')).toBeInTheDocument()
  expect(screen.queryByText(result.body)).not.toBeInTheDocument()
})

it('exposes only the scoped approved file ID and never renders held, unrelated or raw wait data', async () => {
  const props = baseProps()
  const version = {
    id: 'file',
    kind: 'file',
    assignmentId: 'attempt',
    version: 3,
    status: 'published',
    body: null,
    fileVersionId: 'exact-version',
    name: '자료.txt',
  } as const
  render(
    <RoomAssignmentDetail
      {...props}
      state={{
        ...state,
        assignments: [{ ...assignment, canPublish: false }],
        items: [
          result,
          version,
          { ...result, id: 'other', assignmentId: 'other-attempt', body: '다른 배정 결과' },
          { ...result, id: 'held', status: 'held', body: '검사 중 결과' },
          { ...result, id: 'wait', kind: 'wait', status: 'pending', body: '비공개 질문' },
        ],
      }}
    />,
  )
  for (const text of ['다른 배정 결과', '검사 중 결과', '비공개 질문'])
    expect(screen.queryByText(text)).not.toBeInTheDocument()
  expect(screen.queryByTestId('candidates')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '룸에 결과 공개' })).not.toBeInTheDocument()
  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: '파일 열기 · 자료.txt' }))
  expect(props.onOpenFile).toHaveBeenCalledWith('exact-version')
  await user.click(screen.getByRole('button', { name: '닫기' }))
  await waitFor(() => expect(props.onClose).toHaveBeenCalledOnce())
})

it('opens the eligible file-candidate panel independently of the text result permission', () => {
  const props = baseProps()
  render(
    <RoomAssignmentDetail
      {...props}
      state={{ ...state, items: [{ ...result, canPublish: false }] }}
    />,
  )
  expect(screen.getByTestId('candidates')).toBeVisible()
  expect(screen.getByText(result.body)).toBeVisible()
  expect(screen.queryByRole('button', { name: '룸에 결과 공개' })).not.toBeInTheDocument()
})

it('exposes only the live approval inbox link and a content-free supplement status in the requester detail', () => {
  const p = baseProps()
  const wait: RoomTimelineItem = {
    id: 'approval',
    assignmentId: assignment.id,
    version: 1,
    kind: 'wait',
    status: 'pending',
    waitReason: 'approval',
    body: null,
  }
  const note: RoomTimelineItem = {
    id: 'note',
    assignmentId: assignment.id,
    version: 1,
    kind: 'supplement',
    status: 'needs_review',
    body: null,
  }
  const page = render(<RoomAssignmentDetail {...p} state={{ ...state, items: [wait, note] }} />)
  expect(screen.getByRole('link', { name: '승인함에서 확인' })).toHaveAttribute(
    'href',
    '/approvals',
  )
  expect(screen.getByText('전달되지 않은 보충 지시가 있습니다.')).toBeVisible()
  page.rerender(
    <RoomAssignmentDetail
      {...p}
      state={{
        ...state,
        items: [
          { ...wait, status: 'expired' },
          { ...note, assignmentId: 'other' },
        ],
      }}
    />,
  )
  expect(screen.queryByRole('link')).not.toBeInTheDocument()
  expect(screen.queryByText('전달되지 않은 보충 지시가 있습니다.')).not.toBeInTheDocument()
})

it('preserves eligible older-attempt candidates when the next attempt arrives and drops them on revocation', () => {
  const p = baseProps()
  const page = render(<RoomAssignmentDetail {...p} />)
  const original = screen.getByTestId('candidates')
  const newer = { ...assignment, id: 'next', attemptNo: 2 }
  page.rerender(
    <RoomAssignmentDetail {...p} state={{ ...state, assignments: [assignment, newer] }} />,
  )
  expect(screen.getByTestId('candidates')).toBe(original)
  page.rerender(
    <RoomAssignmentDetail
      {...p}
      state={{ ...state, assignments: [{ ...assignment, canPublish: false }, newer] }}
    />,
  )
  expect(screen.queryByTestId('candidates')).not.toBeInTheDocument()
})
