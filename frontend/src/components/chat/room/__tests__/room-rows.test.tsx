import { describe, expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor, within } from '../../../../../tests/test-utils'
import type {
  RoomRosterEntry,
  RoomTimelineAssignment,
  RoomTimelineMessage,
} from '@/lib/ag-ui/room-types'
import { RoomMessageRow, type RoomMessageRowProps } from '../room-rows'
import { RoomAuthor } from '../room-author'
import { RoomParticipantAvatar } from '../room-author-avatar'
import { fireEvent } from '@testing-library/react'

const self: RoomRosterEntry = {
  v: 1,
  id: 'a',
  kind: 'user',
  displayName: '민지',
  isSelf: true,
  canMention: true,
  canRequest: false,
}
const writer: RoomRosterEntry = {
  v: 1,
  id: 'b',
  kind: 'agent',
  displayName: '다온',
  roleLabel: 'writer',
  isSelf: false,
  canMention: true,
  canRequest: true,
}
const reviewer: RoomRosterEntry = { ...writer, id: 'c', roleLabel: 'reviewer', canRequest: false }
const message: RoomTimelineMessage = {
  id: 'm',
  threadId: 't',
  replyToId: null,
  state: 'posted',
  version: 1,
  author: self,
  createdAt: '2026-12-01T10:00:00Z',
  body: '@다온 본문',
  mentions: [],
  canEdit: true,
  canDelete: true,
  canHide: false,
}
const basic: RoomMessageRowProps = {
  roomId: 'r',
  message,
  assignments: [],
  participants: [self, writer, reviewer],
}

describe('projected room messages', () => {
  it('formats published agent results without loading media or turning requests into markup', () => {
    const body = [
      '**Budget**',
      '',
      '| Pots | Cost |',
      '| --- | --- |',
      '| 1~2 | 3,000~6,000 |',
      '',
      '[Guide](https://example.org) ![Cover](https://example.org/cover.png)',
      '',
      '<img src="/remote.png">',
    ].join('\n')
    const view = render(
      <RoomMessageRow
        {...basic}
        message={{ ...message, author: writer, body, canEdit: false, assignmentId: 'assigned' }}
      />,
    )
    const result = document.querySelector('[data-room-message-body]')
    if (!result) throw new Error('Missing published agent response')
    expect(result.querySelector('strong')).toHaveTextContent('Budget')
    expect(screen.getByRole('cell', { name: '1~2' })).toBeInTheDocument()
    expect(screen.getByRole('cell', { name: '3,000~6,000' })).toBeInTheDocument()
    expect(result.querySelector('del, img, a')).toBeNull()
    expect(result).toHaveTextContent('https://example.org')
    expect(result).toHaveTextContent('Cover')
    view.rerender(<RoomMessageRow {...basic} message={{ ...message, body }} />)
    expect(document.querySelector('[data-room-message-body]')).toHaveTextContent('**Budget**')
    expect(document.querySelector('[data-room-message-body] table')).toBeNull()
  })

  it('replaces revoked or failed photos with projected initials and color', () => {
    const personId = '1c8647f7-abdd-4f1d-a99b-677d68366453'
    const roomId = '10260a7a-d999-4298-b4c7-f965193f60dc'
    const props = {
      roomId,
      kind: writer.kind,
      participantId: personId,
      label: writer.displayName,
      avatarInitials: 'ㄷㅇ',
      avatarColor: 'violet' as const,
    }
    const path = '/api/rooms/' + roomId + '/authors/agent/' + personId + '/avatar'
    const ref = path + '?v=1234567890abcdef'
    const view = render(
      <RoomParticipantAvatar {...props} avatarRef={ref.replace(roomId, personId)} />,
    )
    expect(document.querySelector('img')).toBeNull()
    view.rerender(<RoomParticipantAvatar {...props} avatarRef={ref} />)
    const avatar = screen.getByRole('img', { name: writer.displayName })
    expect(avatar.getAttribute('src')).toEqual(expect.stringContaining(ref))
    fireEvent.error(avatar)
    expect(document.querySelector('img')).toBeNull()
    expect(screen.getByRole('img', { name: writer.displayName })).toHaveTextContent('ㄷㅇ')
    expect(screen.getByRole('img')).toHaveClass('moldy-user-avatar-violet')
    view.rerender(<RoomParticipantAvatar {...props} avatarRef={undefined} />)
    view.rerender(<RoomParticipantAvatar {...props} avatarRef={ref} />)
    expect(document.querySelector('img')).toBeInTheDocument()
    view.rerender(
      <RoomParticipantAvatar {...props} kind="anonymous" label="익명" avatarRef={ref} />,
    )
    expect(screen.getByRole('img', { name: '익명' })).not.toHaveTextContent('ㄷㅇ')
    expect(screen.getByRole('img')).not.toHaveClass('moldy-user-avatar-violet')
    expect(document.querySelector('img')).toBeNull()
  })

  it('uses the server author and explicit recipients, replacing all previous identity, text and actions for an anonymous tombstone', () => {
    const page = render(<RoomMessageRow {...basic} onEdit={vi.fn()} onDelete={vi.fn()} />)
    const row = screen.getByRole('article')
    expect(row).toHaveAttribute('data-room-side', 'self')
    expect(row).toHaveAttribute('data-moldy-author-id', 'a')
    expect(screen.queryByRole('list', { name: '멘션한 참여자' })).not.toBeInTheDocument()
    page.rerender(
      <RoomMessageRow
        {...basic}
        message={{ ...message, author: reviewer, assignmentId: 'attempt', mentions: [writer] }}
        onEdit={vi.fn()}
      />,
    )
    expect(row).toHaveAttribute('data-room-side', 'other')
    expect(row).toHaveAttribute('data-room-assignment-id', 'attempt')
    expect(screen.getByRole('button', { name: '다온 · 검토 참여자 정보 열기' })).toBeInTheDocument()
    expect(within(screen.getByRole('list')).getByText('@다온 · 작성')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '수정' })).not.toBeInTheDocument()
    page.rerender(
      <RoomMessageRow
        {...basic}
        message={{
          ...message,
          version: 2,
          state: 'deleted',
          author: { v: 1, kind: 'anonymous', isSelf: false },
          body: null,
        }}
      />,
    )
    expect(screen.getByRole('article')).not.toHaveAttribute('data-moldy-author-id')
    expect(screen.getByText('삭제된 글입니다.')).toBeInTheDocument()
    expect(screen.queryByText('@다온 본문')).not.toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('opens an accessible namecard without sending a command and returns focus after Escape', async () => {
    const user = userEvent.setup()
    const mention = vi.fn()
    render(
      <RoomAuthor
        roomId="r"
        author={{
          ...writer,
          displayName: '전 이름',
          currentDisplayName: writer.displayName,
          avatarRef: '/api/auth/me/avatar-image',
        }}
        participant={{ ...writer, description: '문서의 근거를 확인합니다.' }}
        participants={basic.participants}
        onMention={mention}
      />,
    )
    const open = screen.getByRole('button', { name: '전 이름 · 작성 참여자 정보 열기' })
    await user.tab()
    await waitFor(() => expect(open).toHaveFocus())
    await user.keyboard('{Enter}')
    const profile = await screen.findByRole('dialog')
    expect(within(profile).getByText('게시 당시 이름 · 전 이름')).toBeInTheDocument()
    expect(profile.querySelector('[data-room-profile-role]')).toHaveTextContent('작성')
    expect(profile.querySelector('[data-room-profile-description]')).toHaveTextContent(
      '문서의 근거를 확인합니다.',
    )
    expect(profile.querySelector('[data-room-profile-name]')).toHaveTextContent('다온 · 작성')
    expect(document.querySelector('img')).toBeNull()
    expect(mention).not.toHaveBeenCalled()
    await user.keyboard('{Escape}')
    await waitFor(() => expect(open).toHaveFocus())
    await user.click(open)
    await user.click(
      within(await screen.findByRole('dialog')).getByRole('button', { name: '담당자로 선택' }),
    )
    expect(mention).toHaveBeenCalledWith(writer.id, 'agent')
  })

  it('sends follow-ups only to the selected attempt in the related row and displays its acknowledged disposition', async () => {
    const user = userEvent.setup()
    const onFollowup = vi.fn().mockResolvedValue('held')
    const target: RoomTimelineAssignment = {
      id: 'attempt',
      requestId: 'request',
      messageId: message.id,
      taskId: 'task',
      attemptNo: 1,
      version: 1,
      status: 'running',
      waitReason: null,
      assignee: writer,
      detailAllowed: true,
      canCancel: false,
      canPublish: false,
      canRetry: false,
      canFollowup: true,
    }
    const other = { ...target, id: 'another-attempt', messageId: 'another-message' }
    render(<RoomMessageRow {...basic} assignments={[other, target]} onFollowup={onFollowup} />)
    const button = screen.getByRole('button', { name: /보충 지시/ })
    await user.click(button)
    await user.type(screen.getByRole('textbox'), '새 자료')
    await user.click(screen.getByRole('button', { name: '지시 보내기' }))
    expect(onFollowup).toHaveBeenCalledWith(target, '새 자료', expect.any(String))
    expect(document.querySelector('[data-room-followup-status="held"]')).toBeInTheDocument()
    expect(screen.queryByText('새 자료')).not.toBeInTheDocument()
  })

  it('retains the request identity on a lost edit receipt, keeps unaccepted text out of the timeline, and closes the draft on version change', async () => {
    const user = userEvent.setup()
    const edit = vi
      .fn()
      .mockRejectedValueOnce(new Error('disconnected'))
      .mockResolvedValue(undefined)
    const props = { ...basic, onEdit: edit, onDelete: vi.fn() }
    const page = render(<RoomMessageRow {...props} />)
    await user.click(screen.getByRole('button', { name: '수정' }))
    const text = screen.getByRole('textbox', { name: '수정' })
    await user.clear(text)
    await user.type(text, 'draft contents')
    const save = screen.getByRole('button', { name: '저장' })
    await user.click(save)
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(document.querySelector('[data-room-message-body]')).toHaveTextContent('@다온 본문')
    await user.click(save)
    expect(edit.mock.calls[0]).toEqual(edit.mock.calls[1])
    expect(edit.mock.calls[0][0].version).toBe(1)
    expect(edit.mock.calls[0][2]).toMatch(/^[a-f\d-]{36}$/)
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    page.rerender(
      <RoomMessageRow
        {...props}
        message={{ ...message, version: 2, state: 'edited', body: '승인된 글' }}
      />,
    )
    expect(document.querySelector('[data-room-message-body]')).toHaveTextContent('승인된 글')
  })

  it('sends a moderator reason without granting editing, and never reveals an unreadable reply', async () => {
    const user = userEvent.setup()
    const hide = vi.fn().mockResolvedValue(undefined)
    const other = {
      ...message,
      author: { ...self, id: 'another', isSelf: false },
      replyToId: 'missing',
      canHide: true,
    }
    render(
      <RoomMessageRow
        {...basic}
        message={other}
        replyTarget={{ ...message, id: 'different', body: 'not approved' }}
        onJumpMessage={vi.fn()}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
        onHide={hide}
      />,
    )
    expect(screen.queryByText('not approved')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '삭제' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '숨기기' }))
    expect(screen.getByRole('button', { name: '숨기기' })).toBeDisabled()
    await user.selectOptions(screen.getByRole('combobox'), 'personal_data')
    await user.click(screen.getByRole('button', { name: '숨기기' }))
    expect(hide).toHaveBeenCalledWith(other, 'personal_data', expect.any(String))
  })
})
