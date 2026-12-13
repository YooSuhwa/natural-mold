import { afterEach, expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor, within } from '../../../../tests/test-utils'
import type { RoomTimelineItem } from '@/lib/ag-ui/room-types'
import { ApiError } from '@/lib/api/client'
import { RoomInlineWait } from './room-inline-wait'

const roomId = 'room'
const wait: RoomTimelineItem = {
  id: 'wait',
  assignmentId: 'attempt',
  kind: 'wait',
  version: 1,
  status: 'pending',
  body: null,
  waitReason: 'approval',
  canDecide: true,
}
const approval: RoomTimelineItem = {
  ...wait,
  approval: {
    approvalId: 'wait',
    tool: 'current_datetime',
    decisions: ['approve', 'reject'],
  },
}
const question: RoomTimelineItem = {
  ...wait,
  waitReason: 'question',
  answer: {
    kind: 'option',
    prompt: '요청자에게만 보이는 질문',
    options: [{ index: 2, label: '두 번째 항목' }],
    answerToken: 'c'.repeat(64),
  },
}
const fresh = () => ({
  roomId,
  item: wait,
  load: vi.fn<(signal: AbortSignal) => Promise<RoomTimelineItem | null>>(),
  onAnswer: vi.fn(),
})

afterEach(() => vi.unstubAllGlobals())

it('renders nothing for a coarse wait or a closed request and does not probe the protected endpoint', () => {
  const props = fresh()
  const page = render(<RoomInlineWait {...props} item={{ ...wait, canDecide: undefined }} />)
  expect(screen.queryByRole('button')).toBeNull()
  page.rerender(<RoomInlineWait {...props} item={{ ...wait, status: 'approved' }} />)
  expect(screen.queryByRole('button')).toBeNull()
  expect(props.load).not.toHaveBeenCalled()
})

it.each([
  ['ask_room_agent', '동료에게 질문 보내기', 'approve', '실행 승인', 'approved'],
  ['current_datetime', '현재 시각 확인', 'reject', '실행 거절', 'rejected'],
  ['naver_search_news', '네이버 뉴스 검색 결과 건수 확인', 'approve', '실행 승인', 'approved'],
] as const)(
  'decides only the exact currently authorized native %s request directly in the timeline',
  async (tool, label, type, action, status) => {
    const props = fresh()
    props.load.mockResolvedValue({
      ...approval,
      approval: {
        approvalId: 'wait',
        tool,
        decisions: ['approve', 'reject'],
        ...(tool === 'ask_room_agent' && {
          peer: { targetName: '자료 조사', question: '검토한 자료는 몇 건인가요?' },
        }),
      },
    })
    const fetch = vi.fn().mockResolvedValue(
      Response.json({
        id: 'wait',
        room_id: roomId,
        assignment_id: 'attempt',
        source: 'room',
        status,
      }),
    )
    vi.stubGlobal('fetch', fetch)
    render(<RoomInlineWait {...props} />)
    const u = userEvent.setup()
    expect(props.load).not.toHaveBeenCalled()
    await u.click(screen.getByRole('button', { name: '도구 승인 검토' }))
    expect(await screen.findByText(label)).toBeInTheDocument()
    if (tool === 'ask_room_agent') {
      expect(screen.getByText('받는 에이전트 · 자료 조사')).toBeInTheDocument()
      expect(screen.getByText('검토한 자료는 몇 건인가요?')).toBeInTheDocument()
    }
    expect(screen.queryByRole('dialog')).toBeNull()
    await u.click(screen.getByRole('button', { name: action }))
    if (type === 'reject') {
      expect(fetch).not.toHaveBeenCalled()
      expect(screen.queryByRole('textbox')).toBeNull()
      await u.keyboard('{Escape}')
      await u.click(screen.getByRole('button', { name: action }))
      await u.click(screen.getByRole('button', { name: '거절 확인' }))
    }
    expect(await screen.findByText('결정을 보냈습니다.')).toBeInTheDocument()
    expect(fetch).toHaveBeenCalledTimes(1)
    const [url, init] = fetch.mock.calls[0]
    expect(String(url)).toMatch(/\/api\/approvals\/wait\/decision$/)
    expect(init.method).toBe('POST')
    expect(JSON.parse(init.body)).toEqual({ decisions: [{ type }] })
  },
)

it('answers a signed option from the timeline and clears the stale prompt before checking again', async () => {
  const props = fresh()
  props.load.mockResolvedValueOnce(question).mockResolvedValueOnce(null)
  props.onAnswer.mockRejectedValue(new ApiError(409, 'ROOM_WAIT_STALE', 'private server detail'))
  render(<RoomInlineWait {...props} item={{ ...wait, waitReason: 'question' }} />)
  const u = userEvent.setup()
  await u.click(screen.getByRole('button', { name: '여기서 답하기' }))
  const form = await screen.findByRole('form', { name: '요청자에게만 보이는 질문' })
  await u.click(within(form).getByRole('radio', { name: '두 번째 항목' }))
  await u.click(within(form).getByRole('button', { name: '응답 보내기' }))
  expect(props.onAnswer).toHaveBeenCalledWith(
    question,
    { kind: 'option', optionIndex: 2 },
    expect.any(String),
  )
  expect(await screen.findByText('현재 처리할 수 있는 요청이 없습니다.')).toBeInTheDocument()
  expect(screen.queryByText('요청자에게만 보이는 질문')).toBeNull()
  expect(document.body).not.toHaveTextContent('private server detail')
})

it('aborts a pending read when a new version mounts and never displays a late native approval', async () => {
  const props = fresh()
  const held = Promise.withResolvers<RoomTimelineItem | null>()
  props.load.mockReturnValue(held.promise)
  const page = render(<RoomInlineWait {...props} />)
  await userEvent.click(screen.getByRole('button', { name: '도구 승인 검토' }))
  const [signal] = props.load.mock.calls[0]
  page.rerender(<RoomInlineWait {...props} item={{ ...wait, version: 2 }} />)
  expect(signal.aborted).toBe(true)
  held.resolve(approval)
  await waitFor(() => expect(screen.queryByText('현재 시각 확인')).toBeNull())
})

it('discards a native approval when the decision is stale and does not repeat the POST', async () => {
  const props = fresh()
  props.load.mockResolvedValue(approval)
  const fetch = vi
    .fn()
    .mockResolvedValue(Response.json({ detail: 'private native state' }, { status: 409 }))
  vi.stubGlobal('fetch', fetch)
  render(<RoomInlineWait {...props} />)
  await userEvent.click(screen.getByRole('button', { name: '도구 승인 검토' }))
  await userEvent.click(await screen.findByRole('button', { name: '실행 승인' }))
  expect(await screen.findByText('현재 처리할 수 있는 요청이 없습니다.')).toBeInTheDocument()
  expect(screen.queryByRole('button')).toBeNull()
  expect(screen.queryByText('현재 시각 확인')).toBeNull()
  expect(document.body).not.toHaveTextContent('private native state')
  expect(fetch).toHaveBeenCalledOnce()
})

it('checks the pending slot again after an ambiguous native receipt before offering any decision', async () => {
  const props = fresh()
  props.load.mockResolvedValueOnce(approval).mockResolvedValueOnce(null)
  const fetch = vi.fn().mockResolvedValue(
    Response.json({
      id: wait.id,
      room_id: roomId,
      assignment_id: 'different-attempt',
      source: 'room',
      status: 'approved',
    }),
  )
  vi.stubGlobal('fetch', fetch)
  render(<RoomInlineWait {...props} />)
  await userEvent.click(screen.getByRole('button', { name: '도구 승인 검토' }))
  await userEvent.click(await screen.findByRole('button', { name: '실행 승인' }))
  expect(await screen.findByRole('alert')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '실행 승인' })).toBeNull()
  expect(screen.queryByText('결정을 보냈습니다.')).toBeNull()
  await userEvent.click(screen.getByRole('button', { name: '도구 승인 검토' }))
  expect(await screen.findByText('현재 처리할 수 있는 요청이 없습니다.')).toBeInTheDocument()
  expect(props.load).toHaveBeenCalledTimes(2)
  expect(fetch).toHaveBeenCalledOnce()
})
