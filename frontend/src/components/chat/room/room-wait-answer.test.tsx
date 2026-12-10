import { expect, it, vi } from 'vitest'
import { act } from '@testing-library/react'
import { render, screen, userEvent } from '../../../../tests/test-utils'
import { ApiError } from '@/lib/api/client'
import type { RoomTimelineItem, RoomWaitAnswer } from '@/lib/ag-ui/room-types'
import { RoomWaitAnswerForm } from './room-wait-answer'

const token = 'a1'.repeat(32)
const textSlot: RoomWaitAnswer = {
  kind: 'text',
  prompt: '확인이 필요한 조건은 무엇인가요?',
  answerToken: token,
}
function props(slot: RoomWaitAnswer) {
  const item: RoomTimelineItem = {
    id: 'wait',
    kind: 'wait',
    assignmentId: 'current',
    version: 3,
    status: 'pending',
    waitReason: slot.kind === 'connection' ? 'connection' : 'question',
    body: null,
    answer: slot,
  }
  return { item, slot, onRefresh: vi.fn(), onAnswer: vi.fn().mockResolvedValue(undefined) }
}

it('leaves free text in this form until accepted, and reuses the command ID on a lost response', async () => {
  const p = props(textSlot)
  p.onAnswer.mockRejectedValueOnce(new Error('private exception'))
  render(<RoomWaitAnswerForm {...p} />)
  const u = userEvent.setup(),
    input = screen.getByRole('textbox', { name: '답변' }),
    send = screen.getByRole('button', { name: '응답 보내기' })
  expect(send).toBeDisabled()
  await u.type(input, '이번 주 회의')
  expect(new XMLSerializer().serializeToString(document.body)).not.toContain(token)
  await u.click(send)
  expect(await screen.findByRole('alert')).not.toHaveTextContent('private exception')
  await u.click(send)
  const id = p.onAnswer.mock.calls[0][2]
  expect(id).toMatch(/^[\da-f-]{36}$/)
  expect(p.onAnswer.mock.calls).toEqual([
    [p.item, { kind: 'text', text: '이번 주 회의' }, id],
    [p.item, { kind: 'text', text: '이번 주 회의' }, id],
  ])
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
  expect(screen.getByRole('status')).toHaveTextContent('응답을 접수했습니다.')
})

it('preserves original option indexes and gates a stale generation before refreshing', async () => {
  const slot = {
    kind: 'option',
    prompt: '검토할 항목',
    answerToken: token,
    options: [
      { index: 6, label: '첫 검토' },
      { index: 21, label: '다음 검토' },
    ],
  } as const
  const p = props({ ...slot, options: [...slot.options] })
  p.onAnswer.mockRejectedValueOnce(new ApiError(409, 'ROOM_WAIT_STALE', 'hidden'))
  render(<RoomWaitAnswerForm {...p} />)
  const u = userEvent.setup()
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
  await u.click(screen.getByRole('radio', { name: '다음 검토' }))
  await u.click(screen.getByRole('button', { name: '응답 보내기' }))
  expect(p.onAnswer.mock.calls[0][1]).toEqual({ kind: 'option', optionIndex: 21 })
  expect(p.onRefresh).toHaveBeenCalledOnce()
  expect(screen.queryByRole('form')).not.toBeInTheDocument()
  expect(document.body).not.toHaveTextContent('검토할 항목')
})

it('submits only a projected connection decision with its exact attempt', async () => {
  const p = props({
    kind: 'connection',
    actions: ['skip', 'cancel'],
    attempt: 4,
    answerToken: token,
  })
  render(<RoomWaitAnswerForm {...p} />)
  const u = userEvent.setup()
  expect(screen.queryByRole('radio', { name: '다시 시도' })).not.toBeInTheDocument()
  await u.click(screen.getByRole('radio', { name: '건너뛰기' }))
  await u.click(screen.getByRole('button', { name: '응답 보내기' }))
  expect(p.onAnswer.mock.calls[0][1]).toEqual({ kind: 'connection', action: 'skip', attempt: 4 })
})

it('can send a written answer to the same prompt after selecting an option', async () => {
  const p = props({
    kind: 'option',
    prompt: '어느 시간에 검토할까요?',
    answerToken: token,
    allowsCustomText: true,
    options: [
      { index: 1, label: '오전' },
      { index: 2, label: '오후' },
    ],
  })
  render(<RoomWaitAnswerForm {...p} />)
  const u = userEvent.setup()
  const option = screen.getByRole('radio', { name: '오후' })
  const send = screen.getByRole('button', { name: '응답 보내기' })
  expect(send).toBeDisabled()
  await u.click(option)
  expect(option).toBeChecked()
  await u.type(screen.getByRole('textbox', { name: '또는 직접 입력' }), '다음 주 화요일')
  expect(option).not.toBeChecked()
  await u.click(send)
  expect(p.onAnswer.mock.calls[0][1]).toEqual({ kind: 'text', text: '다음 주 화요일' })
})

it('requires the projected selection count and sends the original indexes in order', async () => {
  const p = props({
    kind: 'options',
    prompt: '포함할 항목을 골라 주세요.',
    answerToken: token,
    minSelections: 2,
    maxSelections: 2,
    options: [
      { index: 1, label: '요약' },
      { index: 7, label: '근거' },
      { index: 9, label: '다음 단계' },
    ],
  })
  render(<RoomWaitAnswerForm {...p} />)
  const u = userEvent.setup()
  const send = screen.getByRole('button', { name: '응답 보내기' })
  await u.click(screen.getByRole('checkbox', { name: '다음 단계' }))
  expect(send).toBeDisabled()
  await u.click(screen.getByRole('checkbox', { name: '요약' }))
  expect(screen.getByRole('checkbox', { name: '근거' })).toBeDisabled()
  await u.click(send)
  expect(p.onAnswer.mock.calls[0][1]).toEqual({ kind: 'options', optionIndices: [1, 9] })
})

it('does not refresh the next assignment if a stale response arrives after closing', async () => {
  const p = props(textSlot)
  let fail!: (reason: Error) => void
  p.onAnswer.mockImplementation(
    () =>
      new Promise((_, reject) => {
        fail = reject
      }),
  )
  const form = render(<RoomWaitAnswerForm {...p} />)
  const u = userEvent.setup()
  await u.type(screen.getByRole('textbox'), '확인')
  await u.click(screen.getByRole('button', { name: '응답 보내기' }))
  form.unmount()
  await act(async () => fail(new ApiError(409, 'ROOM_WAIT_STALE', '')))
  expect(p.onRefresh).not.toHaveBeenCalled()
})
