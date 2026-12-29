import { expect, it, vi } from 'vitest'
import { render, screen, userEvent } from '../../../tests/test-utils'
import type { ApprovalView } from '@/lib/types/approval'
import { toast } from 'sonner'
import { ApiError } from '@/lib/api/client'
import { ApprovalRequestCard } from './approval-request-card'

const mutate = vi.hoisted(() => vi.fn())
vi.mock('@/lib/hooks/use-approvals', () => ({
  useDecideApproval: () => ({ mutate, isPending: false }),
}))

const projected: ApprovalView = {
  id: 'approval',
  status: 'pending',
  source: 'room',
  kind: 'tool',
  agent_id: null,
  agent_name: '',
  conversation_id: null,
  room_id: 'room',
  assignment_id: 'assignment',
  workflow_run_id: null,
  trigger_id: null,
  actions: [
    {
      name: 'current_datetime',
      args: null,
      description: null,
      allowed_decisions: ['approve', 'reject'],
    },
  ],
  attempt: 1,
  policy_version: 1,
  channel: null,
  reason: null,
  created_at: '2020-01-01T00:00:00Z',
  expires_at: '2100-01-01T00:00:00Z',
  decided_at: null,
}

it('shows the reviewed call name and account only for a registered external tool', () => {
  const action = {
    ...projected.actions[0],
    name: 'lookup_library_book',
    args: { internal: 'do-not-show' },
    account_label: '독서 모임 계정',
  }
  const request: ApprovalView = {
    ...projected,
    source: 'chat',
    room_id: null,
    assignment_id: null,
    actions: [{ ...action, registered_tool: true }],
  }
  const view = render(<ApprovalRequestCard request={request} />)
  expect(screen.getByText('lookup_library_book')).toBeVisible()
  expect(screen.getByText('독서 모임 계정')).toBeVisible()
  expect(document.body).not.toHaveTextContent('do-not-show')
  const korean = { ...action, name: 'http_39634a29', tool_label: '도서 찾기' }
  view.rerender(
    <ApprovalRequestCard
      request={{ ...request, actions: [{ ...korean, registered_tool: true }] }}
    />,
  )
  expect(screen.getByRole('group', { name: '도서 찾기' })).toBeVisible()
  expect(document.body).not.toHaveTextContent('http_39634a29')
  view.rerender(<ApprovalRequestCard request={{ ...request, actions: [korean] }} />)
  expect(document.body).not.toHaveTextContent('도서 찾기')
  view.rerender(<ApprovalRequestCard request={{ ...request, actions: [action] }} />)
  expect(document.body).not.toHaveTextContent('lookup_library_book')
  view.rerender(<ApprovalRequestCard request={{ ...projected, actions: request.actions }} />)
  expect(document.body).not.toHaveTextContent('lookup_library_book')
  expect(document.body).not.toHaveTextContent('독서 모임 계정')
})

it('refuses a paid inbox approval if the review also permits edits', () => {
  const request: ApprovalView = {
    ...projected,
    source: 'chat',
    room_id: null,
    actions: [
      {
        ...projected.actions[0],
        name: 'execute_in_skill',
        allowed_decisions: ['approve', 'edit', 'reject'],
        cost_required: true,
        cost_preview: {
          action_index: 0,
          provider: 'fixture',
          model: 'gpt-image-2',
          items: [{ summary: 'photo', max: '0.04000000' }],
          max_total: '0.04000000',
          currency: 'USD',
          reference_files: [],
          allow_session: false,
          expires_at: projected.expires_at,
        },
      },
    ],
  }
  render(<ApprovalRequestCard request={request} />)
  expect(screen.getByText(/photo · 0.04 USD/)).toBeVisible()
  expect(screen.queryByRole('button', { name: '한 장만 허용' })).toBeNull()
})

it('retains an answer only while the same request is being rechecked', async () => {
  const request: ApprovalView = {
    ...projected,
    source: 'workflow',
    kind: 'business',
    room_id: null,
    assignment_id: null,
    workflow_run_id: 'run',
    actions: [
      {
        name: 'workflow_ask',
        args: { title: '지역' },
        description: null,
        allowed_decisions: ['approve'],
      },
    ],
  }
  const { rerender } = render(<ApprovalRequestCard request={request} />)
  await userEvent.type(screen.getByRole('textbox', { name: '답' }), '서울')
  rerender(<ApprovalRequestCard request={request} checkingAccess />)
  expect(screen.queryByRole('textbox')).toBeNull()
  rerender(<ApprovalRequestCard request={{ ...request }} />)
  expect(screen.getByRole('textbox', { name: '답' })).toHaveValue('서울')
  rerender(<ApprovalRequestCard request={{ ...request, attempt: 2 }} />)
  expect(screen.getByRole('textbox', { name: '답' })).toHaveValue('')
})

it('labels the exact pending projected room clock tool without rendering arguments or enabling edit', async () => {
  render(<ApprovalRequestCard request={projected} />)
  expect(screen.getByText('현재 시각 확인')).toBeVisible()
  expect(screen.getByText('실행 인자는 이 화면에서 숨겨요.')).toBeVisible()
  expect(document.body).not.toHaveTextContent('current_datetime')
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '결정 보내기' })).toBeDisabled()
  await userEvent.setup().click(screen.getByRole('button', { name: '승인' }))
  await userEvent.setup().click(screen.getByRole('button', { name: '결정 보내기' }))
  expect(mutate).toHaveBeenCalledWith(
    { id: 'approval', decisions: [{ type: 'approve' }] },
    expect.anything(),
  )
})

it('keeps expired, malformed, multi-action, unknown and historical room tool labels redacted', () => {
  const view = render(<ApprovalRequestCard request={projected} />)
  const action = projected.actions[0]
  for (const overrides of [
    { status: 'approved' as const },
    { expires_at: '2000-01-01T00:00:00Z' },
    { assignment_id: null },
    { actions: [action, action] },
    { actions: [{ ...action, name: 'unrelated_tool' }] },
    { actions: [{ ...action, description: 'hidden detail', args: { opaque: 'restricted' } }] },
    { actions: [{ ...action, allowed_decisions: ['approve', 'edit', 'reject'] }] },
  ]) {
    view.rerender(<ApprovalRequestCard request={{ ...projected, ...overrides }} />)
    expect(screen.queryByText('현재 시각 확인')).not.toBeInTheDocument()
    expect(screen.getByText('작업 1')).toBeVisible()
    for (const source of ['current_datetime', 'unrelated_tool', 'hidden detail', 'restricted']) {
      expect(document.body).not.toHaveTextContent(source)
    }
  }
})

it('explains the personal news search only for the checked pending action', () => {
  const news = { ...projected.actions[0], name: 'naver_search_news' }
  const view = render(<ApprovalRequestCard request={{ ...projected, actions: [news] }} />)
  expect(screen.getByText('네이버 뉴스 검색 결과 건수 확인')).toBeVisible()
  expect(screen.getByText(/내 연결을 통해 네이버에 검색어를 보내고/)).toBeVisible()
  expect(document.body).not.toHaveTextContent(news.name)
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
  view.rerender(
    <ApprovalRequestCard
      request={{ ...projected, actions: [{ ...news, args: { query: 'private search text' } }] }}
    />,
  )
  expect(screen.queryByText(/네이버/)).not.toBeInTheDocument()
  expect(document.body).not.toHaveTextContent('private search text')
})

it('keeps repeated approvals secondary and gives each destination a full touch target', () => {
  render(
    <>
      <ApprovalRequestCard request={projected} />
      <ApprovalRequestCard request={{ ...projected, id: 'another' }} />
    </>,
  )
  const submissions = screen.getAllByRole('button', { name: '결정 보내기' })
  expect(submissions).toHaveLength(2)
  for (const button of submissions) expect(button).not.toHaveClass('bg-primary-strong')
  const links = screen.getAllByRole('link')
  expect(links).toHaveLength(2)
  for (const link of links) {
    expect(link).toHaveAccessibleName('룸에서 보기')
    expect(link).toHaveAttribute('href', '/projects/room?assignment=assignment')
    expect(link).toHaveClass('inline-flex', 'min-h-6', 'pointer-coarse:min-h-11')
  }
})

it('tells the user to answer in the chat when the conversation waits for several answers', async () => {
  const error = vi.spyOn(toast, 'error')
  mutate.mockImplementationOnce((_input, options) =>
    options.onError(new ApiError(409, 'approval_in_chat', 'together')),
  )
  render(<ApprovalRequestCard request={projected} />)
  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: '승인' }))
  await user.click(screen.getByRole('button', { name: '결정 보내기' }))
  expect(error).toHaveBeenCalledWith(
    '함께 답해야 하는 요청이 더 있어요. 대화를 열어 한 번에 답해 주세요',
  )
})

it.each([
  ['POLICY_BLOCKED', '개인정보 보호 정책에 따라 이 메시지를 처리할 수 없어요.'],
  [
    'PRIVATE_EDIT',
    '고친 내용에 개인정보가 있어 승인하지 않았습니다. 개인정보를 빼고 다시 고쳐 주세요.',
  ],
])('explains when the privacy check refuses the decision: %s', async (reason, notice) => {
  const error = vi.spyOn(toast, 'error')
  mutate.mockImplementationOnce((_input, options) =>
    options.onError(new ApiError(422, `CONVERSATION_GATE_${reason}`, 'blocked')),
  )
  render(<ApprovalRequestCard request={projected} />)
  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: '승인' }))
  await user.click(screen.getByRole('button', { name: '결정 보내기' }))
  expect(error).toHaveBeenCalledWith(notice)
})
