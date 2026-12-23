import { act, fireEvent, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { render, screen, userEvent, within } from '../../../../../tests/test-utils'
import type { RoomTimelineAssignment, RoomTimelineItem } from '@/lib/ag-ui/room-types'
import { RoomRequestCards } from '../room-cards'
import type { RoomFollowupAction, RoomFollowupStatus } from '../room-cards-followup'

const requestId = 'req-1'
const messageId = 'message-1'

function assignment(changes: Partial<RoomTimelineAssignment> = {}): RoomTimelineAssignment {
  return {
    id: 'assignment-1',
    requestId,
    messageId,
    taskId: 'task-1',
    attemptNo: 1,
    version: 4,
    assignee: { v: 1, kind: 'agent', id: 'research', displayName: '조사', isSelf: false },
    status: 'running',
    waitReason: null,
    detailAllowed: true,
    canCancel: true,
    canPublish: false,
    canRetry: false,
    canFollowup: false,
    ...changes,
  }
}

function item(changes: Partial<RoomTimelineItem> = {}): RoomTimelineItem {
  return {
    id: 'result-1',
    kind: 'result',
    assignmentId: 'assignment-1',
    version: 1,
    status: 'published',
    body: '검토를 마친 조사 요약',
    ...changes,
  }
}

describe('RoomRequestCards', () => {
  it('opens the selected attempt when two agents work on one request', async () => {
    const first = assignment({ status: 'completed', canCancel: false })
    const second = assignment({
      id: 'assignment-2',
      taskId: 'task-2',
      attemptNo: 2,
      assignee: { v: 1, kind: 'agent', id: 'writer', displayName: '작성', isSelf: false },
      status: 'waiting',
      waitReason: 'approval',
    })
    const open = vi.fn()
    const cancel = vi.fn()
    const user = userEvent.setup()
    render(
      <RoomRequestCards
        requestId={requestId}
        messageId={messageId}
        messageVersion={2}
        assignments={[first, second]}
        onOpenAssignment={open}
        onCancelAssignment={cancel}
      />,
    )
    const [done, waiting] = screen.getAllByRole('article')
    expect(within(done).getByText('완료')).toBeVisible()
    expect(within(done).queryByRole('button', { name: /중지/ })).not.toBeInTheDocument()
    expect(within(waiting).getByText('2회차')).toBeVisible()
    expect(within(waiting).getByText('승인 대기')).toBeVisible()
    await user.click(within(waiting).getByRole('button', { name: '작성의 2회차 작업 내역 열기' }))
    expect(open).toHaveBeenCalledExactlyOnceWith('assignment-2')
    await user.click(within(waiting).getByRole('button', { name: '작성의 2회차 중지' }))
    expect(cancel).toHaveBeenCalledExactlyOnceWith(second, expect.any(String))
  })

  it('does not expose another request, another root message, or unauthorized work details', () => {
    const open = vi.fn()
    const cancel = vi.fn()
    render(
      <RoomRequestCards
        requestId={requestId}
        messageId={messageId}
        messageVersion={2}
        assignments={[
          assignment({
            status: 'queued',
            waitReason: 'turn',
            canCancel: false,
            detailAllowed: false,
          }),
          assignment({ id: 'other-request', requestId: 'foreign-request' }),
          assignment({ id: 'other-root', messageId: 'foreign-root' }),
        ]}
        items={[
          item({ id: 'detached', assignmentId: 'other-request', body: '타 요청 결과' }),
          item({ id: 'question', kind: 'wait', body: '상세 전용 질문' }),
          item({ id: 'draft', status: 'preview', body: '공개 전 본문' }),
        ]}
        onOpenAssignment={open}
        onCancelAssignment={cancel}
      />,
    )
    expect(screen.getAllByRole('article')).toHaveLength(1)
    expect(screen.getByText('실행 차례 대기')).toBeVisible()
    expect(screen.getByText('이 작업의 상세 내역은 볼 수 없어요.')).toBeVisible()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    for (const secret of [
      'other-request',
      'foreign-root',
      '타 요청 결과',
      '상세 전용 질문',
      '공개 전 본문',
    ])
      expect(document.body).not.toContainHTML(secret)
  })

  it('starts a new attempt only on click and reuses the command ID after an ambiguous reply', async () => {
    const source = assignment({ status: 'failed', canCancel: false, canRetry: true })
    const retry = vi
      .fn<(row: RoomTimelineAssignment, id: string) => Promise<void>>()
      .mockRejectedValueOnce(new TypeError('connection lost'))
      .mockResolvedValue(undefined)
    const props = {
      requestId,
      messageId,
      assignments: [source],
      onRequestAgain: retry,
    }
    const user = userEvent.setup()
    const { rerender } = render(<RoomRequestCards {...props} messageVersion={2} />)
    expect(retry).not.toHaveBeenCalled()
    const button = screen.getByRole('button', { name: '조사에게 수정된 글로 새 회차 요청' })
    await user.click(button)
    expect(screen.getByRole('alert')).toBeVisible()
    await user.click(button)
    expect(retry.mock.calls[1][1]).toBe(retry.mock.calls[0][1])
    expect(button).toBeDisabled()
    rerender(<RoomRequestCards {...props} messageVersion={3} />)
    await user.click(screen.getByRole('button', { name: '조사에게 수정된 글로 새 회차 요청' }))
    expect(retry.mock.calls[2][1]).not.toBe(retry.mock.calls[0][1])
    rerender(
      <RoomRequestCards
        {...props}
        messageVersion={3}
        assignments={[{ ...source, canRetry: false }]}
      />,
    )
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it.each([
    ['running', 'waiting', '다음 모델 호출에 전달할 보충 지시를 접수했어요.'],
    ['waiting', 'held', '작업을 재개할 때 전달할 보충 지시를 접수했어요.'],
    ['completed', 'applied', '수정 요청을 새 회차로 접수했어요.'],
  ] as const)(
    'announces only the signed disposition for a %s attempt',
    async (status, workStatus, label) => {
      const source = assignment({ status, canFollowup: true })
      const followup = vi.fn<RoomFollowupAction>().mockResolvedValue(workStatus)
      const user = userEvent.setup()
      const view = render(
        <RoomRequestCards
          {...{ requestId, messageId }}
          messageVersion={1}
          assignments={[source]}
          onFollowup={followup}
        />,
      )
      const toggle = screen.getByRole('button', { name: /1회차.*(보충 지시|수정 요청)/ })
      await user.click(toggle)
      const instructions = screen.getByRole('textbox', { name: '지시 내용' })
      await waitFor(() => expect(instructions).toHaveFocus())
      expect(screen.getByRole('button', { name: '지시 보내기' })).toBeDisabled()
      fireEvent.change(instructions, { target: { value: '실행 전 확인' } })
      await user.click(screen.getByRole('button', { name: '지시 보내기' }))
      const notice = screen.getByRole('status')
      expect(notice).toHaveTextContent(label)
      expect(notice).toHaveAttribute('data-room-followup-status', workStatus)
      const clientId = followup.mock.calls[0][2]
      expect(followup).toHaveBeenCalledExactlyOnceWith(source, '실행 전 확인', clientId)
      expect(notice).toHaveAttribute('data-room-followup-client-request-id', clientId)
      expect(instructions).not.toBeInTheDocument()
      expect(document.body).not.toHaveTextContent('실행 전 확인')
      view.rerender(
        <RoomRequestCards
          {...{ requestId, messageId }}
          messageVersion={1}
          assignments={[{ ...source, canFollowup: false, detailAllowed: false }]}
          onFollowup={followup}
        />,
      )
      expect(screen.queryByRole('status')).toBeNull()
      expect(screen.queryByRole('button', { name: /1회차.*(보충 지시|수정 요청)/ })).toBeNull()
      view.rerender(
        <RoomRequestCards
          {...{ requestId, messageId }}
          messageVersion={1}
          assignments={[source]}
          onFollowup={followup}
        />,
      )
      expect(screen.queryByRole('status')).toBeNull()
    },
  )

  it('preserves a follow-up UUID for an ambiguous retry, changes it for a new instruction, and counts Unicode code points', async () => {
    const source = assignment({ canFollowup: true })
    const followup = vi
      .fn<RoomFollowupAction>()
      .mockRejectedValueOnce(new Error())
      .mockRejectedValueOnce(new Error())
      .mockResolvedValue('waiting')
    const user = userEvent.setup()
    render(
      <RoomRequestCards
        {...{ requestId, messageId }}
        messageVersion={1}
        assignments={[source]}
        onFollowup={followup}
      />,
    )
    await user.click(screen.getByRole('button', { name: /보충 지시/ }))
    const instructions = screen.getByRole('textbox')
    const send = screen.getByRole('button', { name: '지시 보내기' })
    fireEvent.change(instructions, { target: { value: '🪴'.repeat(16_001) } })
    expect(send).toBeDisabled()
    fireEvent.change(instructions, { target: { value: '🪴'.repeat(16_000) } })
    expect(send).toBeEnabled()
    await user.click(send)
    expect(screen.getByRole('alert')).toHaveTextContent('접수 결과를 확인하지 못했어요.')
    await user.click(send)
    expect(followup.mock.calls[1][2]).toBe(followup.mock.calls[0][2])
    fireEvent.change(instructions, { target: { value: '종료 전 확인' } })
    await user.click(send)
    expect(followup.mock.calls[2][2]).not.toBe(followup.mock.calls[0][2])
  })

  it('keeps the signed new-attempt receipt after supersession within the same task only', async () => {
    const source = assignment({ status: 'completed', canFollowup: true })
    const successor = assignment({ id: 'next', attemptNo: 2, canFollowup: true })
    const pending = Promise.withResolvers<RoomFollowupStatus>()
    const followup = vi.fn<RoomFollowupAction>().mockReturnValue(pending.promise)
    const props = { requestId, messageId, messageVersion: 1, onFollowup: followup }
    const user = userEvent.setup()
    const view = render(<RoomRequestCards {...props} assignments={[source]} />)
    await user.click(screen.getByRole('button', { name: /1회차 결과에 수정 요청/ }))
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '바뀐 버전만 다시 확인' } })
    await user.click(screen.getByRole('button', { name: '지시 보내기' }))
    expect(screen.getByRole('button', { name: '지시 보내기' })).toBeDisabled()
    view.rerender(<RoomRequestCards {...props} assignments={[successor]} />)
    expect(screen.queryByRole('textbox')).toBeNull()
    await act(async () => pending.resolve('applied'))
    const notice = screen.getByRole('status')
    expect(notice).toHaveAttribute('data-room-followup-status', 'applied')
    expect(notice).toHaveAttribute(
      'data-room-followup-client-request-id',
      followup.mock.calls[0][2],
    )
    expect(notice).not.toHaveAttribute('data-room-followup-assignment-id')
    expect(document.body).not.toHaveTextContent('바뀐 버전만 다시 확인')
    view.rerender(
      <RoomRequestCards {...props} assignments={[{ ...successor, taskId: 'other-task' }]} />,
    )
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('discards an unsubmitted active supplement when the attempt ends', async () => {
    const source = assignment({ canFollowup: true })
    const props = {
      requestId,
      messageId,
      messageVersion: 1,
      onFollowup: vi.fn<RoomFollowupAction>(),
    }
    const user = userEvent.setup()
    const view = render(<RoomRequestCards {...props} assignments={[source]} />)
    await user.click(screen.getByRole('button', { name: /보충 지시/ }))
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '진행 중인 작업 전용' } })
    view.rerender(
      <RoomRequestCards {...props} assignments={[{ ...source, status: 'completed' }]} />,
    )
    expect(screen.queryByRole('textbox')).toBeNull()
    await user.click(screen.getByRole('button', { name: /1회차 결과에 수정 요청/ }))
    expect(screen.getByRole('textbox')).toHaveValue('')
    expect(screen.getByText('수정 요청을 보내면 같은 작업에 새 회차가 생겨요.')).toBeVisible()
    expect(props.onFollowup).not.toHaveBeenCalled()
  })

  it('renders authorized published results and opens only the pinned recipient-visible file version', async () => {
    const openFile = vi.fn()
    const jump = vi.fn()
    const user = userEvent.setup()
    render(
      <RoomRequestCards
        requestId={requestId}
        messageId={messageId}
        messageVersion={2}
        assignments={[assignment()]}
        items={[
          item(),
          item({ id: 'posted', messageId: 'published-message', body: '별도 메시지 본문' }),
          item({
            id: 'file',
            kind: 'file',
            fileVersionId: 'version-1',
            name: '비교표.csv',
            body: '/private/download',
          }),
          item({
            id: 'draft',
            kind: 'file',
            status: 'preview',
            fileVersionId: 'version-2',
            name: '비공개.csv',
          }),
        ]}
        onOpenFile={openFile}
        onOpenResultMessage={jump}
      />,
    )
    expect(screen.getByText('검토를 마친 조사 요약')).toBeVisible()
    expect(screen.queryByText('별도 메시지 본문')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '결과 메시지로 이동' }))
    expect(jump).toHaveBeenCalledExactlyOnceWith('published-message')
    await user.click(screen.getByRole('button', { name: '비교표.csv 열기' }))
    expect(openFile).toHaveBeenCalledExactlyOnceWith('version-1')
    expect(document.body).not.toContainHTML('비공개.csv')
    expect(document.body).not.toContainHTML('/private/download')
  })
})
