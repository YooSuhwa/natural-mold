import { fireEvent } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { roomAssignment } from '@/lib/ag-ui/room-types'
import { render, screen, waitFor } from '../../../../tests/test-utils'
import { RoomComposer, type RoomComposerProps } from './room-composer'
import type { RoomFollowupAction } from './room-cards-followup'

const id = (n: number) => `00112233-4455-4677-8899-${String(n).padStart(12, '0')}`
const reviewer = { kind: 'agent' as const, id: id(1), label: '검토', canSelect: true }
const assignment = roomAssignment.parse({
  id: id(2),
  requestId: id(3),
  messageId: id(4),
  taskId: id(5),
  attemptNo: 1,
  version: 2,
  status: 'completed',
  assignee: { v: 1, kind: 'agent', id: reviewer.id, displayName: '검토', isSelf: false },
  detailAllowed: true,
  canCancel: false,
  canPublish: false,
  canRetry: false,
  canFollowup: true,
})
function base(): RoomComposerProps {
  return {
    roomId: id(8),
    participants: [reviewer],
    canRequest: true,
    files: [],
    replyTo: { id: id(6), label: '검토', routing: { kind: 'attempt', assignment } },
    onClearReply: vi.fn(),
    onPost: vi.fn(async () => undefined),
    onFollowup: vi.fn<RoomFollowupAction>().mockResolvedValue('applied'),
  }
}
const input = () => screen.getByRole('textbox', { name: '룸에 보낼 메시지' })
const send = () => screen.getByRole('button', { name: '보내기' })
const type = (text: string) => fireEvent.change(input(), { target: { value: text } })

describe('contextual result reply in the room composer', () => {
  it('keeps the same attempt, text, UUID and typed status when capability changes after a lost successful receipt', async () => {
    const onFollowup = vi
      .fn<RoomFollowupAction>()
      .mockRejectedValueOnce(new TypeError('EOF'))
      .mockResolvedValue('applied')
    const props = { ...base(), onFollowup }
    const view = render(<RoomComposer {...props} />)
    const mode = () => view.container.querySelector('[data-room-reply-mode]')
    type('확인했어요')
    expect(mode()).toHaveAttribute('data-room-reply-mode', 'followup')
    fireEvent.click(send())
    await screen.findByRole('alert')
    view.rerender(
      <RoomComposer
        {...props}
        replyTo={{ id: id(6), label: '검토', routing: { kind: 'record' } }}
      />,
    )
    expect(mode()).toHaveAttribute('data-room-reply-mode', 'followup')
    fireEvent.click(send())
    await waitFor(() => expect(input()).toHaveValue(''))
    expect(onFollowup.mock.calls[1]).toEqual(onFollowup.mock.calls[0])
    expect(props.onPost).not.toHaveBeenCalled()
    const receipt = view.container.querySelector('[data-room-followup-status="applied"]')
    expect(receipt).toHaveAttribute('data-room-followup-assignment-id', assignment.id)
    expect(receipt).toHaveAttribute(
      'data-room-followup-client-request-id',
      onFollowup.mock.calls[0][2],
    )
  })

  it('keeps a result reply with conflicting structured recipients intact and offers an explicit way to post only to people', async () => {
    const props = base()
    const view = render(<RoomComposer {...props} />)
    type('확인했어요')
    fireEvent.click(screen.getByRole('button', { name: '참여자 멘션' }))
    fireEvent.click(screen.getByRole('option', { name: /검토/ }))
    expect(view.container.querySelector('[data-room-reply-mode="clarify"]')).toBeVisible()
    expect(send()).toBeDisabled()
    fireEvent.submit(screen.getByRole('form'))
    expect(props.onFollowup).not.toHaveBeenCalled()
    expect(props.onPost).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '사람에게만' }))
    expect(view.container.querySelector('[data-room-reply-mode="post"]')).toBeVisible()
    fireEvent.click(send())
    await waitFor(() => expect(input()).toHaveValue(''))
    expect(props.onPost).toHaveBeenCalledWith(
      expect.objectContaining({ audience: 'humans', recipientIds: [], replyToMessageId: id(6) }),
    )
    expect(props.onFollowup).not.toHaveBeenCalled()
  })

  it('accepts a 16,000-code-point follow-up and retains the 8,000 limit for recorded replies', async () => {
    const props = base()
    render(<RoomComposer {...props} />)
    type('🌿'.repeat(16_000))
    expect(send()).toBeEnabled()
    type('🌿'.repeat(16_001))
    expect(send()).toBeDisabled()
    type('🌿'.repeat(8_001))
    fireEvent.click(screen.getByRole('button', { name: '사람에게만' }))
    expect(send()).toBeDisabled()
  })

  it('counts only visible distinct input versions for direct assignments, and permits people-only recording with the same file', async () => {
    const props = base()
    const pins = Array.from({ length: 16 }, (_, i) => id(100 + i))
    const files = [{ versionId: id(200), label: '메모 V1' }]
    const view = render(
      <RoomComposer {...props} replyTo={null} files={files} instructionFileVersionIds={pins} />,
    )
    const pick = (label: string) => {
      fireEvent.click(screen.getByRole('button', { name: '참여자 멘션' }))
      fireEvent.click(screen.getByRole('option', { name: new RegExp(label) }))
    }
    pick('메모 V1')
    pick('검토')
    type('검토해 주세요')
    expect(send()).toBeDisabled()
    expect(screen.getByRole('alert')).toHaveTextContent('16개까지')
    expect(view.container).toHaveTextContent('17/16')
    fireEvent.click(screen.getByRole('button', { name: '사람에게만' }))
    expect(send()).toBeEnabled()
    fireEvent.click(send())
    await waitFor(() => expect(input()).toHaveValue(''))
    expect(props.onPost).toHaveBeenCalledWith(
      expect.objectContaining({ audience: 'humans', recipientIds: [], fileVersionIds: [id(200)] }),
    )
  })
})
