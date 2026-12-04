import { expect, it, vi } from 'vitest'
import { render, screen } from '../../../../tests/test-utils'
import type { RoomTimelineState } from '@/lib/ag-ui/room-store'
import type { RoomTimelineAssignment, RoomTimelineProgress } from '@/lib/ag-ui/room-types'
import { RoomAssignmentDetail } from './room-assignment-detail'

const running: RoomTimelineAssignment = {
  id: 'attempt',
  requestId: 'request',
  messageId: 'posted-request',
  taskId: 'task',
  attemptNo: 1,
  version: 1,
  status: 'running',
  waitReason: null,
  assignee: { v: 1, kind: 'agent', id: 'agent', displayName: '조사', isSelf: false },
  detailAllowed: true,
  canCancel: false,
  canFollowup: true,
  canPublish: false,
  canRetry: false,
}
const first: RoomTimelineProgress = {
  v: 1,
  id: 'preview',
  assignmentId: running.id,
  version: 1,
  text: '검사한 첫 문장.',
}
const baseline: RoomTimelineState = {
  status: 'ready',
  cursor: 'applied',
  nextCursor: null,
  resetGeneration: 0,
  assignments: [running],
  messages: [],
  items: [],
  participants: [],
  progress: [first],
}
const props = {
  roomId: 'room',
  assignment: running,
  onClose: vi.fn(),
  onPublish: vi.fn(),
  onOpenFile: vi.fn(),
}

it('replaces the scoped cumulative prefix in one detail row and yields to the canonical result', () => {
  const page = render(
    <RoomAssignmentDetail
      {...props}
      state={{
        ...baseline,
        progress: [
          first,
          { ...first, id: 'foreign', assignmentId: 'other', text: '다른 배정 본문' },
        ],
      }}
    />,
  )
  const preview = screen.getByRole('region', { name: '작성 중인 응답' })
  expect(preview).toHaveAttribute('data-room-progress-version', '1')
  expect(preview).toHaveTextContent(first.text)
  expect(screen.queryByText('다른 배정 본문')).toBeNull()
  expect(screen.queryByText('표시할 작업 내역이 없습니다.')).toBeNull()

  const cumulative = first.text + ' 검사한 다음 문장.'
  page.rerender(
    <RoomAssignmentDetail
      {...props}
      state={{
        ...baseline,
        progress: [{ ...first, text: cumulative, version: 2 }],
      }}
    />,
  )
  expect(screen.getByRole('region', { name: '작성 중인 응답' })).toBe(preview)
  expect(preview).toHaveAttribute('data-room-progress-version', '2')
  expect(preview.querySelector('[data-room-progress-body]')?.textContent).toBe(cumulative)

  // A final can arrive before the assignment status frame. The earlier stream
  // projection must disappear in that render, including when the text matches.
  page.rerender(
    <RoomAssignmentDetail
      {...props}
      state={{
        ...baseline,
        items: [
          {
            id: 'result',
            kind: 'result',
            assignmentId: running.id,
            version: 1,
            status: 'preview',
            body: cumulative,
            canPublish: false,
          },
        ],
      }}
    />,
  )
  expect(screen.queryByRole('region', { name: '작성 중인 응답' })).toBeNull()
  expect(screen.getAllByText(cumulative)).toHaveLength(1)

  page.rerender(
    <RoomAssignmentDetail
      {...props}
      state={{
        ...baseline,
        messages: [
          {
            id: 'public-final',
            assignmentId: running.id,
            threadId: 'thread',
            replyToId: null,
            version: 1,
            state: 'posted',
            createdAt: '2026-12-03T03:00:00Z',
            body: cumulative,
            author: running.assignee,
            mentions: [],
            canEdit: false,
            canDelete: false,
            canHide: false,
          },
        ],
      }}
    />,
  )
  expect(screen.queryByRole('region', { name: '작성 중인 응답' })).toBeNull()
  expect(screen.getAllByText(cumulative)).toHaveLength(1)
})

it('removes admitted text on suspension, revocation, terminal state and output hold', () => {
  const page = render(<RoomAssignmentDetail {...props} state={baseline} />)
  const renderState = (state: RoomTimelineState, assignment = running) => {
    page.rerender(<RoomAssignmentDetail {...props} assignment={assignment} state={state} />)
    expect(screen.queryByText(first.text)).toBeNull()
    expect(screen.queryByRole('region', { name: '작성 중인 응답' })).toBeNull()
  }
  for (const status of ['connecting', 'retrying', 'denied', 'error'] as const) {
    renderState({ ...baseline, status })
  }
  renderState(baseline, { ...running, detailAllowed: false })
  renderState({ ...baseline, assignments: [{ ...running, detailAllowed: false }] })
  for (const status of ['waiting', 'completed', 'failed', 'canceled', 'rejected'] as const) {
    renderState({ ...baseline, assignments: [{ ...running, status }] })
  }
  renderState(baseline, { ...running, version: 2, status: 'completed' })
  renderState({ ...baseline, resetGeneration: 1, progress: [] })
})
