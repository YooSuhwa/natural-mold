import { act, createRef } from 'react'
import { fireEvent } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '@/lib/api/client'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { RoomComposer, type RoomComposerHandle, type RoomComposerProps } from './room-composer'

const participants: RoomComposerProps['participants'] = [
  { id: 'agent-a', kind: 'agent', label: '검토 · 작성', canSelect: true },
  { id: 'agent-b', kind: 'agent', label: '검토 · 리서치', canSelect: true },
  { id: 'human-c', kind: 'user', label: '민지', canSelect: true },
]
const files = [{ versionId: 'published-v1', label: '검토 보고서 · V1' }]
const noop = () => undefined
function defaultProps(): RoomComposerProps {
  return {
    roomId: 'room-a',
    participants,
    replyTo: null,
    onClearReply: noop,
    canRequest: true,
    onPost: vi.fn(async () => undefined),
  }
}
const input = () => screen.getByRole('textbox', { name: '룸에 보낼 메시지' })
const send = () => screen.getByRole('button', { name: '보내기' })
const picker = () => screen.getByRole('button', { name: '참여자 멘션' })
function draft(text: string) {
  fireEvent.change(input(), { target: { value: text } })
}
function pick(label: string) {
  fireEvent.click(picker())
  fireEvent.click(screen.getByRole('option', { name: new RegExp(label) }))
}

describe('RoomComposer', () => {
  it('records an untargeted request only when the sender chooses the agent destination', async () => {
    const props = defaultProps()
    render(<RoomComposer {...props} />)
    fireEvent.click(screen.getByRole('button', { name: '에이전트에게 요청' }))
    draft('지난달 환불 사유를 정리해 주세요')
    fireEvent.click(send())
    await waitFor(() =>
      expect(props.onPost).toHaveBeenCalledWith(
        expect.objectContaining({ requestAgent: true, recipientIds: [] }),
      ),
    )
  })

  it('posts explicit participants and an immutable room file version separately from quoted @ names', async () => {
    const props = defaultProps()
    const { container } = render(
      <RoomComposer
        {...props}
        files={files}
        replyTo={{ id: 'm9', label: '준호', excerpt: '어제 글' }}
      />,
    )
    draft('@검토')
    const choices = screen.getAllByRole('option')
    expect(choices[0]).toHaveAttribute('data-moldy-participant-id', 'agent-a')
    expect(choices[1]).toHaveAttribute('data-moldy-participant-id', 'agent-b')
    fireEvent.keyDown(input(), { key: 'ArrowDown' })
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(input()).toHaveValue('')
    expect(container.querySelector('[data-moldy-recipient-id="agent-b"]')).toHaveTextContent(
      '검토 · 리서치',
    )
    pick('검토 · 작성')
    pick('민지')
    pick('검토 보고서')
    draft('인용문: @경영 검토 요청')
    fireEvent.click(send())
    expect(props.onPost).toHaveBeenCalledWith({
      text: '인용문: @경영 검토 요청',
      audience: 'room',
      clientRequestId: expect.any(String),
      recipientIds: [
        { kind: 'agent', id: 'agent-b' },
        { kind: 'agent', id: 'agent-a' },
        { kind: 'user', id: 'human-c' },
      ],
      fileVersionIds: ['published-v1'],
      replyToMessageId: 'm9',
    })
    await waitFor(() => expect(input()).toHaveValue(''))
  })

  it('never resolves names from text and keeps Enter during Korean composition local', async () => {
    const props = defaultProps()
    render(<RoomComposer {...props} />)
    draft('@검토 지금 실행 이라는 문장')
    fireEvent.compositionStart(input())
    fireEvent.keyDown(input(), { key: 'Enter', keyCode: 229 })
    expect(props.onPost).not.toHaveBeenCalled()
    fireEvent.compositionEnd(input())
    fireEvent.keyDown(input(), { key: 'Enter', shiftKey: true })
    expect(props.onPost).not.toHaveBeenCalled()
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(props.onPost).toHaveBeenCalledWith(
      expect.objectContaining({ text: '@검토 지금 실행 이라는 문장', recipientIds: [] }),
    )
    await waitFor(() => expect(input()).toHaveValue(''))
  })

  it('removes agents when people-only is selected and leaves the preference on after an accepted post', async () => {
    const props = defaultProps()
    const handle = createRef<RoomComposerHandle>()
    const { container } = render(<RoomComposer {...props} ref={handle} />)
    act(() => handle.current?.mention(participants[0]))
    expect(container.querySelector('[data-moldy-recipient-id="agent-a"]')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '사람에게만' }))
    fireEvent.click(picker())
    const agent = screen.getByRole('option', { name: /검토 · 작성/ })
    expect(agent).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(agent)
    expect(container.querySelector('[data-moldy-recipient-id="agent-a"]')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('option', { name: /민지/ }))
    draft('함께 봐요')
    fireEvent.click(send())
    await waitFor(() => expect(input()).toHaveValue(''))
    expect(props.onPost).toHaveBeenCalledWith(
      expect.objectContaining({
        audience: 'humans',
        recipientIds: [{ kind: 'user', id: 'human-c' }],
      }),
    )
    expect(screen.getByRole('button', { name: '사람에게만' })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
  })

  it('retries an unacknowledged or blocked post with the same UUID, creating a new ID only for a new command', async () => {
    const onPost = vi
      .fn<RoomComposerProps['onPost']>()
      .mockRejectedValueOnce(new TypeError('EOF'))
      .mockRejectedValueOnce(
        new ApiError(422, 'CONVERSATION_GATE_POLICY_BLOCKED', 'private backend detail'),
      )
      .mockResolvedValue(undefined)
    const onClearReply = vi.fn()
    render(<RoomComposer {...defaultProps()} onPost={onPost} onClearReply={onClearReply} />)
    draft('검사를 기다리는 입력')
    fireEvent.click(send())
    expect(await screen.findByRole('alert')).toHaveTextContent('전송을 확인하지 못했어요')
    expect(input()).toHaveValue('검사를 기다리는 입력')
    expect(onClearReply).not.toHaveBeenCalled()
    fireEvent.click(send())
    expect(await screen.findByRole('alert')).toHaveTextContent('내용을 확인하고')
    expect(screen.queryByText('private backend detail')).not.toBeInTheDocument()
    expect(onPost.mock.calls[1][0]).toEqual(onPost.mock.calls[0][0])
    draft('수정된 문장')
    fireEvent.click(send())
    await waitFor(() => expect(onClearReply).toHaveBeenCalledOnce())
    expect(onPost.mock.calls[2][0].clientRequestId).not.toEqual(
      onPost.mock.calls[0][0].clientRequestId,
    )
  })

  it('hides revoked participant and file labels and prevents posting to stale targets until they are removed', async () => {
    const props = defaultProps()
    const view = render(<RoomComposer {...props} files={files} />)
    pick('검토 · 리서치')
    pick('검토 보고서')
    draft('선택한 파일 참고')
    view.rerender(<RoomComposer {...props} participants={[]} />)
    expect(send()).toBeDisabled()
    expect(view.container).not.toHaveTextContent('검토 · 리서치')
    expect(view.container).not.toHaveTextContent('검토 보고서')
    expect(view.container.querySelector('[data-moldy-file-version-id]')).toBeNull()
    expect(view.container.querySelector('[data-moldy-recipient-id]')).toBeNull()
    for (const chip of screen.getAllByRole('button', { name: /선택할 수 없는 항목/ }))
      fireEvent.click(chip)
    expect(send()).toBeEnabled()
  })

  it('requests a versioned result only for an explicitly selected agent and supported format', async () => {
    const user = userEvent.setup()
    const props = defaultProps()
    const view = render(<RoomComposer {...props} files={[]} />)
    const format = () => screen.queryByRole('combobox', { name: '결과 파일 형식' })
    expect(format()).toBeNull()
    pick('검토 · 리서치')
    expect(format()).toHaveTextContent('파일 없이')
    await user.click(screen.getByRole('combobox', { name: '결과 파일 형식' }))
    await user.click(await screen.findByRole('option', { name: '마크다운 (.md)' }))
    draft('검토 결과를 남겨줘')
    fireEvent.click(send())
    expect(props.onPost).toHaveBeenCalledWith(
      expect.objectContaining({ resultFileFormat: 'markdown' }),
    )
    await waitFor(() => expect(input()).toHaveValue(''))
    pick('검토 · 리서치')
    expect(format()).toHaveTextContent('파일 없이')
    await user.click(screen.getByRole('combobox', { name: '결과 파일 형식' }))
    await user.click(await screen.findByRole('option', { name: '텍스트 (.txt)' }))
    view.rerender(<RoomComposer {...props} />)
    expect(format()).toBeNull()
    expect(screen.getByRole('alert')).toHaveTextContent('결과 파일을 요청할 수 없어')
    view.rerender(<RoomComposer {...props} files={[]} />)
    expect(format()).toHaveTextContent('파일 없이')
  })

  it('counts Unicode code points, so 8,000 supplementary characters are accepted', async () => {
    const props = defaultProps()
    render(<RoomComposer {...props} />)
    draft('🌿'.repeat(8_001))
    expect(send()).toBeDisabled()
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(props.onPost).not.toHaveBeenCalled()
    draft('🌿'.repeat(8_000))
    fireEvent.click(send())
    await waitFor(() => expect(input()).toHaveValue(''))
    expect(props.onPost).toHaveBeenCalledOnce()
  })

  it('retains the draft, selection and request UUID through a disconnect and a late receipt', async () => {
    let acknowledge: () => void = noop
    const onPost = vi
      .fn<RoomComposerProps['onPost']>()
      .mockImplementationOnce(
        () =>
          new Promise<void>((resolve) => {
            acknowledge = resolve
          }),
      )
      .mockResolvedValue(undefined)
    const onClearReply = vi.fn()
    const props = {
      ...defaultProps(),
      onPost,
      onClearReply,
      replyTo: { id: 'parent', label: '준호' },
    }
    const view = render(<RoomComposer {...props} />)
    pick('검토 · 리서치')
    draft('연결이 복구되면 이어서 전송')
    fireEvent.click(send())
    view.rerender(<RoomComposer {...props} connected={false} />)
    await act(async () => acknowledge())
    expect(input()).toHaveValue('연결이 복구되면 이어서 전송')
    expect(input()).toBeEnabled()
    expect(send()).toBeDisabled()
    expect(view.container.querySelector('[data-moldy-recipient-id="agent-b"]')).toBeInTheDocument()
    expect(screen.getByText('준호에게 답글')).toBeInTheDocument()
    fireEvent.keyDown(input(), { key: 'Enter' })
    fireEvent.submit(screen.getByRole('form'))
    expect(onPost).toHaveBeenCalledTimes(1)
    expect(onClearReply).not.toHaveBeenCalled()
    view.rerender(<RoomComposer {...props} connected />)
    fireEvent.click(send())
    await waitFor(() => expect(input()).toHaveValue(''))
    expect(onPost).toHaveBeenCalledTimes(2)
    expect(onPost.mock.calls[1][0]).toEqual(onPost.mock.calls[0][0])
    expect(onClearReply).toHaveBeenCalledOnce()
  })

  it('sends only once while waiting for a receipt and discards the old continuation after a scope change', async () => {
    let acknowledge: () => void = noop
    const onPost = vi.fn<RoomComposerProps['onPost']>(
      () =>
        new Promise<void>((resolve) => {
          acknowledge = resolve
        }),
    )
    const onClearReply = vi.fn()
    const props = { ...defaultProps(), onPost, onClearReply }
    const view = render(<RoomComposer key="first-period" {...props} />)
    draft('비공개 입력')
    fireEvent.submit(screen.getByRole('form'))
    fireEvent.submit(screen.getByRole('form'))
    expect(onPost).toHaveBeenCalledOnce()
    view.rerender(<RoomComposer key="new-period" {...props} />)
    expect(input()).toHaveValue('')
    await act(async () => acknowledge())
    expect(onClearReply).not.toHaveBeenCalled()
  })
})
