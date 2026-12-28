import { focusManager, onlineManager } from '@tanstack/react-query'
import { act } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import { toast } from 'sonner'

import { ApprovalsPageClient } from '@/app/approvals/_components/approvals-page-client'
import { ApprovalRequestCard } from '@/components/approvals/approval-request-card'
import { ApiError } from '@/lib/api/client'
import { usePendingApprovalCount } from '@/lib/hooks/use-approvals'
import type { ApprovalView, EmergencyStopView } from '@/lib/types/approval'
import en from '../../messages/en.json'
import ko from '../../messages/ko.json'
import { render, screen, userEvent, waitFor, within } from '../test-utils'

const approvals = vi.hoisted(() => ({
  list: vi.fn(),
  pendingCount: vi.fn(),
  decide: vi.fn(),
  runs: vi.fn(),
}))
const stops = vi.hoisted(() => ({ list: vi.fn(), stop: vi.fn(), release: vi.fn() }))

vi.mock('@/lib/api/approvals', () => ({ approvalsApi: approvals, emergencyStopsApi: stops }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

function request(overrides: Partial<ApprovalView> = {}): ApprovalView {
  return {
    id: 'apr-1',
    status: 'pending',
    source: 'trigger',
    agent_id: 'agent-1',
    agent_name: '메일 비서',
    kind: 'tool',
    conversation_id: 'conv-1',
    workflow_run_id: null,
    trigger_id: 'trig-1',
    actions: [
      {
        name: 'send_email',
        args: { to: 'a@example.com' },
        description: null,
        allowed_decisions: ['approve', 'edit', 'reject'],
      },
      {
        name: 'execute_in_skill',
        args: {},
        description: null,
        allowed_decisions: ['approve', 'reject'],
      },
    ],
    attempt: 1,
    policy_version: 1,
    channel: null,
    reason: null,
    created_at: '2026-11-07T00:00:00Z',
    expires_at: '2099-11-08T00:00:00Z',
    decided_at: null,
    ...overrides,
  }
}

function stop(): EmergencyStopView {
  return {
    id: 'stop-1',
    scope_type: 'agent',
    scope_id: 'agent-1',
    scope_name: '메일 비서',
    status: 'active',
    reason: '오발송 의심',
    stopped_by: 'u1',
    stopped_at: '2026-11-07T00:00:00Z',
    released_by: null,
    released_at: null,
    release_reason: null,
    state: {
      block_received: true,
      new_calls_blocked: true,
      runs_cancel_requested: 2,
      runs_cancel_confirmed: 1,
      schedules_paused: 1,
      deployments_disabled: 0,
      approvals_canceled: 3,
      external_side_effects: 'unknown',
    },
  }
}

describe('ApprovalsPageClient', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    approvals.decide.mockReset()
    approvals.list.mockResolvedValue({ items: [request()] })
    approvals.runs.mockResolvedValue({ items: [] })
    stops.list.mockResolvedValue({ items: [stop()] })
  })

  it('identifies the visible request in the dialog without copying the path or file content', async () => {
    const item = request({
      agent_name: '고객 문의 도우미',
      actions: [
        {
          name: 'write_file',
          args: { path: '/private/folder/주간보고서.docx', content: '비공개 본문' },
          description: null,
          allowed_decisions: ['approve', 'reject'],
        },
      ],
    })
    approvals.list.mockResolvedValue({ items: [item] })
    approvals.decide.mockResolvedValue({ ...item, status: 'rejected' })
    render(<ApprovalsPageClient />)
    await userEvent.click(await screen.findByRole('button', { name: '거절' }))
    const dialog = screen.getByRole('alertdialog')
    expect(dialog).toHaveAccessibleDescription(/^고객 문의 도우미\s+파일 쓰기\s+주간보고서\.docx$/)
    expect(dialog).not.toHaveTextContent(/private|비공개 본문|write_file/)
    expect(approvals.decide).not.toHaveBeenCalled()
    await userEvent.click(within(dialog).getByRole('button', { name: '거절 확인' }))
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('파일 쓰기 요청을 거절했어요.'))
    expect(approvals.decide).toHaveBeenCalledExactlyOnceWith(item.id, [{ type: 'reject' }])
  })

  it('confirms file approval without claiming execution or revealing the filename in the toast', async () => {
    const item = request({
      actions: [
        {
          name: 'write_file',
          args: { file_path: '기록.docx' },
          description: null,
          allowed_decisions: ['approve', 'reject'],
        },
      ],
    })
    approvals.list.mockResolvedValue({ items: [item] })
    approvals.decide.mockResolvedValue({ ...item, status: 'approved' })
    render(<ApprovalsPageClient />)
    await userEvent.click(await screen.findByRole('button', { name: '승인' }))
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('파일 쓰기 요청을 승인했어요.'))
  })

  it('reports a confirmed rejection even if the row disappears before the pending count refreshes', async () => {
    const item = request({ actions: [request().actions[0]] })
    approvals.list.mockResolvedValueOnce({ items: [item] }).mockResolvedValue({ items: [] })
    approvals.decide.mockResolvedValue({ ...item, status: 'rejected' })
    let release!: () => void
    const refresh = new Promise<void>((resolve) => {
      release = resolve
    })
    approvals.pendingCount.mockResolvedValueOnce({ count: 1 }).mockImplementation(async () => {
      await refresh
      return { count: 0 }
    })
    function Inbox() {
      usePendingApprovalCount()
      return <ApprovalsPageClient />
    }
    render(<Inbox />)
    await userEvent.click(await screen.findByRole('button', { name: '거절' }))
    await userEvent.click(screen.getByRole('button', { name: '거절 확인' }))
    try {
      await waitFor(() => expect(screen.queryByText('메일 비서')).not.toBeInTheDocument())
      await waitFor(() => expect(approvals.pendingCount).toHaveBeenCalledTimes(2))
    } finally {
      await act(async () => {
        release()
        await refresh
      })
      approvals.pendingCount.mockReset()
    }
    await waitFor(() => expect(toast.success).toHaveBeenCalledExactlyOnceWith('요청을 거절했어요.'))
    expect(approvals.decide).toHaveBeenCalledTimes(1)
  })

  it('requires an explicit decision for a document without exposing the internal command', async () => {
    const command = 'node scripts/create_docx.cjs --output weekly-report.docx'
    const action = {
      ...request().actions[1],
      args: { skill_directory: '/skills/docx-document', command },
    }
    approvals.list.mockResolvedValue({ items: [request({ actions: [action] })] })
    approvals.decide.mockResolvedValue(request({ actions: [action], status: 'approved' }))
    render(<ApprovalsPageClient />)

    const choices = await screen.findByRole('group', { name: '문서 만들기 결정' })
    const approve = within(choices).getByRole('button', { name: '승인' })
    const submit = screen.getByRole('button', { name: '결정 보내기' })
    expect(document.body).not.toHaveTextContent(command)
    expect(approve).toHaveAttribute('aria-pressed', 'false')
    expect(submit).toBeDisabled()
    await userEvent.click(approve)
    expect(approve).toHaveAttribute('aria-pressed', 'true')
    expect(approvals.decide).not.toHaveBeenCalled()
    await userEvent.click(submit)
    await waitFor(() =>
      expect(approvals.decide).toHaveBeenCalledWith('apr-1', [{ type: 'approve' }]),
    )
    expect(approvals.decide).toHaveBeenCalledTimes(1)
  })

  it('shows what to decide and sends one decision per action, edits included', async () => {
    approvals.decide.mockResolvedValue(request({ status: 'edited' }))
    render(<ApprovalsPageClient />)

    expect(await screen.findByText('메일 비서')).toBeInTheDocument()
    expect(screen.getByText('예약')).toBeInTheDocument()
    const conversation = screen.getByRole('link', { name: '대화 열기' })
    expect(conversation).toHaveAttribute('href', '/agents/agent-1/conversations/conv-1')
    expect(conversation).toHaveClass(
      'min-h-6',
      'min-w-6',
      'pointer-coarse:min-h-11',
      'pointer-coarse:min-w-11',
    )
    expect(document.body).not.toHaveTextContent('send_email')
    expect(screen.getByRole('button', { name: '결정 보내기' })).toBeDisabled()
    const mail = screen.getByRole('group', { name: '메일 보내기 결정' })
    await userEvent.click(within(mail).getByRole('button', { name: '수정' }))
    const editor = screen.getByLabelText('받는 사람')
    await userEvent.clear(editor)
    await userEvent.type(editor, 'b@example.com')
    const skill = screen.getByRole('group', { name: '스킬 실행 결정' })
    expect(within(skill).queryByRole('button', { name: '수정' })).toBeNull()
    await userEvent.click(within(skill).getByRole('button', { name: '거절' }))
    await userEvent.click(screen.getByRole('button', { name: '결정 보내기' }))

    await waitFor(() =>
      expect(approvals.decide).toHaveBeenCalledWith('apr-1', [
        { type: 'edit', edited_action: { args: { to: 'b@example.com' } } },
        { type: 'reject' },
      ]),
    )
    expect(toast.success).toHaveBeenCalledWith('승인 0건 · 수정 후 승인 1건 · 거절 1건')
  })

  it('blocks unchanged and invalid recipient edits and restores the original on cancel', async () => {
    render(<ApprovalsPageClient />)
    const mail = await screen.findByRole('group', { name: '메일 보내기 결정' })
    const skill = screen.getByRole('group', { name: '스킬 실행 결정' })
    await userEvent.click(within(skill).getByRole('button', { name: '거절' }))
    await userEvent.click(within(mail).getByRole('button', { name: '수정' }))
    const editor = screen.getByLabelText('받는 사람')
    const send = screen.getByRole('button', { name: '결정 보내기' })
    expect(send).toBeDisabled()
    await userEvent.clear(editor)
    await userEvent.type(editor, 'not an address')
    expect(send).toBeDisabled()
    await userEvent.keyboard('{Escape}')
    expect(screen.getByText('a@example.com')).toBeVisible()
    expect(approvals.decide).not.toHaveBeenCalled()
  })

  it('sends a single known recipient approval once and rejects an unrelated response', async () => {
    const item = request({ actions: [request().actions[0]] })
    approvals.list.mockResolvedValue({ items: [item] })
    approvals.decide.mockResolvedValue({ ...item, id: 'not-this-request', status: 'approved' })
    render(<ApprovalsPageClient />)
    const button = await screen.findByRole('button', { name: '승인' })
    await userEvent.click(button)
    await waitFor(() =>
      expect(approvals.decide).toHaveBeenCalledExactlyOnceWith(item.id, [{ type: 'approve' }]),
    )
    expect(toast.success).not.toHaveBeenCalled()
    expect(await screen.findByRole('alert')).toHaveTextContent('결정 결과를 확인하지 못했어요')
    expect(approvals.list).toHaveBeenCalledTimes(2)
  })

  it('requires review for a hidden destination and does not submit without confirmation', async () => {
    const item = request({ actions: [{ ...request().actions[0], args: { subject: '비공개' } }] })
    approvals.list.mockResolvedValue({ items: [item] })
    render(<ApprovalsPageClient />)
    await userEvent.click(await screen.findByRole('button', { name: '승인' }))
    expect(approvals.decide).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: '결정 보내기' })).toBeEnabled()
  })

  it('keeps edited fields while the same request remains pending after connection failure', async () => {
    const item = request({ actions: [request().actions[0]] })
    approvals.list.mockResolvedValue({ items: [item] })
    approvals.decide.mockRejectedValueOnce(new Error('connection lost'))
    render(<ApprovalsPageClient />)
    await userEvent.click(await screen.findByRole('button', { name: '수정' }))
    const field = screen.getByLabelText('받는 사람')
    await userEvent.clear(field)
    await userEvent.type(field, 'edited@example.test')
    expect(screen.queryByRole('button', { name: '승인' })).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: '수정 후 승인' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('결정 결과를 확인하지 못했어요')
    expect(screen.getByLabelText('받는 사람')).toHaveValue('edited@example.test')
    expect(approvals.decide).toHaveBeenCalledTimes(1)
    expect(approvals.list).toHaveBeenCalledTimes(2)
  })

  it('puts immediate approval after edit and rejection in keyboard order', async () => {
    approvals.list.mockResolvedValue({ items: [request({ actions: [request().actions[0]] })] })
    render(<ApprovalsPageClient />)
    const edit = await screen.findByRole('button', { name: '수정' })
    edit.focus()
    await userEvent.tab()
    await waitFor(() => expect(screen.getByRole('button', { name: '거절' })).toHaveFocus())
    await userEvent.tab()
    await waitFor(() => expect(screen.getByRole('button', { name: '승인' })).toHaveFocus())
    expect(approvals.decide).not.toHaveBeenCalled()
  })

  it('restores a failed rejection only for the same pending request', async () => {
    const item = request({ actions: [request().actions[0]] })
    approvals.list.mockResolvedValue({ items: [item] })
    approvals.decide.mockRejectedValueOnce(new Error('offline'))
    render(<ApprovalsPageClient />)
    await userEvent.click(await screen.findByRole('button', { name: '거절' }))
    await userEvent.type(screen.getByLabelText('거절 사유'), '대상 재확인')
    await userEvent.click(screen.getByRole('button', { name: '거절 확인' }))
    await screen.findByRole('alert')
    await userEvent.click(await screen.findByRole('button', { name: '거절' }))
    expect(screen.getByLabelText('거절 사유')).toHaveValue('대상 재확인')
    expect(approvals.decide).toHaveBeenCalledTimes(1)
    approvals.list.mockResolvedValue({ items: [{ ...item, attempt: 2 }] })
    approvals.decide.mockRejectedValueOnce(new Error('changed'))
    await userEvent.click(screen.getByRole('button', { name: '거절 확인' }))
    await waitFor(() => expect(approvals.list).toHaveBeenCalledTimes(3))
    await userEvent.click(await screen.findByRole('button', { name: '거절' }))
    expect(screen.getByLabelText('거절 사유')).toHaveValue('')
  })

  it('clears a canceled rejection and transmits only the confirmed reason', async () => {
    const item = request({ actions: [request().actions[0]] })
    approvals.list.mockResolvedValue({ items: [item] })
    approvals.decide.mockResolvedValue({ ...item, status: 'rejected' })
    render(<ApprovalsPageClient />)
    const trigger = await screen.findByRole('button', { name: '거절' })
    await userEvent.click(trigger)
    await userEvent.type(screen.getByLabelText('거절 사유'), '취소할 내용')
    await userEvent.keyboard('{Escape}')
    expect(approvals.decide).not.toHaveBeenCalled()
    await waitFor(() => expect(trigger).toHaveFocus())
    await userEvent.click(trigger)
    const note = screen.getByLabelText('거절 사유')
    expect(note).toHaveValue('')
    await userEvent.type(note, '  대상 확인 필요  ')
    await userEvent.click(screen.getByRole('button', { name: '거절 확인' }))
    await waitFor(() =>
      expect(approvals.decide).toHaveBeenCalledExactlyOnceWith(item.id, [
        { type: 'reject', message: '대상 확인 필요' },
      ]),
    )
  })

  it('does not label an invalid deadline as a confirmed expiration', async () => {
    approvals.list.mockResolvedValue({ items: [request({ expires_at: '2099-02-30T01:01:00Z' })] })
    render(<ApprovalsPageClient />)
    expect(await screen.findByText(/기한을 확인할 수 없어요/)).toBeVisible()
    expect(screen.queryByText(/만료됨/)).toBeNull()
    expect(screen.queryByRole('button', { name: '결정 보내기' })).toBeNull()
  })

  it('shows the room assignment alongside its masked action and decides by approval ID', async () => {
    const room = request({
      source: 'room',
      room_id: 'room-1',
      assignment_id: 'assignment-1',
      conversation_id: null,
      agent_name: '',
      actions: [
        {
          name: '<redacted>',
          args: null,
          description: null,
          allowed_decisions: ['approve', 'reject'],
        },
      ],
    })
    approvals.list.mockResolvedValue({ items: [room] })
    approvals.decide.mockResolvedValue({ ...room, status: 'approved' })
    render(<ApprovalsPageClient />)

    expect(await screen.findByRole('link', { name: '룸에서 보기' })).toHaveAttribute(
      'href',
      '/projects/room-1?assignment=assignment-1',
    )
    expect(screen.getByText('룸 작업 승인')).toBeVisible()
    expect(screen.getByText('룸')).toBeVisible()
    expect(screen.getByRole('group', { name: '작업 1 결정' })).toBeVisible()
    expect(screen.queryByText('<redacted>')).toBeNull()
    expect(screen.queryByText('{}')).toBeNull()
    expect(screen.queryByRole('button', { name: '수정' })).toBeNull()
    expect(screen.queryByRole('link', { name: '대화 열기' })).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: '승인' }))
    await userEvent.click(screen.getByRole('button', { name: '결정 보내기' }))
    await waitFor(() =>
      expect(approvals.decide).toHaveBeenCalledWith('apr-1', [{ type: 'approve' }]),
    )
    expect(toast.success).toHaveBeenCalledWith('룸 작업 요청을 승인했어요.')
  })

  it('never opens a personal conversation for an incomplete room destination', async () => {
    approvals.list.mockResolvedValue({
      items: [request({ source: 'room', room_id: 'room-1', assignment_id: null })],
    })
    render(<ApprovalsPageClient />)
    expect(await screen.findByText('룸')).toBeVisible()
    expect(screen.queryByRole('link')).toBeNull()
  })

  it('keeps a mixed decision when the same room approval is reauthorized on focus', async () => {
    const room = request({ source: 'room', room_id: 'room-1', assignment_id: 'assignment-1' })
    const refreshed = Promise.withResolvers<{ items: ApprovalView[] }>()
    approvals.list.mockResolvedValueOnce({ items: [room] }).mockReturnValueOnce(refreshed.promise)
    approvals.decide.mockResolvedValue({ ...room, status: 'approved' })
    render(<ApprovalsPageClient />)
    const group = await screen.findByRole('group', { name: '작업 2 결정' })
    await userEvent.click(
      within(screen.getByRole('group', { name: '작업 1 결정' })).getByRole('button', {
        name: '승인',
      }),
    )
    await userEvent.click(within(group).getByRole('button', { name: '거절' }))
    try {
      await act(async () => {
        onlineManager.setOnline(false)
        focusManager.setFocused(false)
        focusManager.setFocused(true)
      })
      await waitFor(() => expect(screen.queryByText('작업 2')).toBeNull())
      expect(screen.queryByRole('button', { name: '결정 보내기' })).toBeNull()
      expect(approvals.list).toHaveBeenCalledTimes(1)
      await act(async () => onlineManager.setOnline(true))
      await waitFor(() => expect(approvals.list).toHaveBeenCalledTimes(2))
      expect(screen.queryByRole('button', { name: '결정 보내기' })).toBeNull()
      await act(async () => refreshed.resolve({ items: [room] }))
      const confirmed = await screen.findByRole('group', { name: '작업 2 결정' })
      expect(within(confirmed).getByRole('button', { name: '거절' })).toHaveAttribute(
        'aria-pressed',
        'true',
      )
      await userEvent.click(screen.getByRole('button', { name: '결정 보내기' }))
      await waitFor(() =>
        expect(approvals.decide).toHaveBeenCalledWith('apr-1', [
          { type: 'approve' },
          { type: 'reject' },
        ]),
      )
    } finally {
      onlineManager.setOnline(true)
      focusManager.setFocused(undefined)
    }
  })

  it('ignores a personal link override for a room assignment', () => {
    render(
      <ApprovalRequestCard
        request={request({ source: 'room', room_id: 'room-1', assignment_id: 'assignment-1' })}
        conversationLink="/agents/agent-1/conversations/private"
      />,
    )
    expect(screen.getByRole('link', { name: '룸에서 보기' })).toHaveAttribute(
      'href',
      '/projects/room-1?assignment=assignment-1',
    )
    expect(screen.queryByText('send_email')).toBeNull()
    expect(screen.queryByText(/a@example.com/)).toBeNull()
    expect(screen.queryByRole('button', { name: '수정' })).toBeNull()
  })

  it('hides cached room previews while reopening the inbox and after access is denied', async () => {
    approvals.list.mockResolvedValueOnce({
      items: [request({ source: 'room', room_id: 'room-1', assignment_id: 'assignment-1' })],
    })
    const deny = Promise.withResolvers<never>()
    approvals.list.mockResolvedValueOnce({ items: [] }).mockReturnValueOnce(deny.promise)
    render(<ApprovalsPageClient />)
    expect(await screen.findByText('작업 1')).toBeVisible()
    await userEvent.click(screen.getByRole('tab', { name: '처리됨' }))
    expect(await screen.findByText('처리한 승인 요청이 없어요')).toBeVisible()
    await userEvent.click(screen.getByRole('tab', { name: '승인 대기' }))
    await waitFor(() => expect(approvals.list).toHaveBeenCalledTimes(3))
    expect(screen.queryByText('작업 1')).toBeNull()
    deny.reject(new ApiError(403, 'permission_required', 'denied'))
    expect(await screen.findByRole('alert')).toBeVisible()
    expect(screen.queryByText('작업 1')).toBeNull()
  })

  it.each([
    {
      locale: 'ko',
      messages: ko,
      rejectAll: '모두 거절',
      submit: '결정 보내기',
      status: 409,
      code: 'approval_busy',
      notice: '앞에서 보낸 결정으로 실행하고 있어요. 잠시 뒤 다시 결정해 주세요',
    },
    {
      locale: 'en',
      messages: en,
      rejectAll: 'Reject all',
      submit: 'Send decision',
      status: 409,
      code: 'approval_busy',
      notice: 'The run is continuing with your earlier decision. Try again in a moment',
    },
    {
      locale: 'ko',
      messages: ko,
      rejectAll: '모두 거절',
      submit: '결정 보내기',
      status: 503,
      code: 'approval_check_unavailable',
      notice: '지금은 승인 요청을 확인할 수 없어요. 잠시 뒤 결정을 다시 보내 주세요.',
    },
    {
      locale: 'en',
      messages: en,
      rejectAll: 'Reject all',
      submit: 'Send decision',
      status: 503,
      code: 'approval_check_unavailable',
      notice:
        'We could not verify this approval request. Try sending your decision again in a moment.',
    },
  ])(
    'keeps an approval ready to retry in $locale after $code',
    async ({ locale, messages, rejectAll, submit, status, code, notice }) => {
      approvals.decide
        .mockRejectedValueOnce(new ApiError(status, code, 'raw'))
        .mockResolvedValueOnce(request({ status: 'rejected' }))
      render(
        <NextIntlClientProvider locale={locale} messages={messages}>
          <ApprovalsPageClient />
        </NextIntlClientProvider>,
      )
      await userEvent.click(await screen.findByRole('button', { name: rejectAll }))
      await userEvent.click(screen.getByRole('button', { name: submit }))

      await waitFor(() => expect(toast.error).toHaveBeenCalledWith(notice))
      const retry = screen.getByRole('button', { name: submit })
      expect(retry).toBeEnabled()
      await userEvent.click(retry)
      await waitFor(() => expect(toast.success).toHaveBeenCalled())
      expect(approvals.decide).toHaveBeenLastCalledWith('apr-1', [
        { type: 'reject' },
        { type: 'reject' },
      ])
    },
  )

  it.each([
    {
      locale: 'ko',
      messages: ko,
      edit: '수정',
      submit: '수정 후 승인',
      notice: '가려진 값을 복원할 수 없어요. 원래 작업에서 해당 값을 다시 입력해 주세요.',
    },
    {
      locale: 'en',
      messages: en,
      edit: 'Edit',
      submit: 'Edit And Approve',
      notice: 'We could not restore a hidden value. Enter the value again in the original task.',
    },
  ])(
    'explains how to replace an unresolved hidden value in $locale',
    async ({ locale, messages, edit, submit, notice }) => {
      const mail = { ...request().actions[0], args: { to: 'a@example.com', token: '<redacted>' } }
      approvals.list.mockResolvedValue({ items: [request({ actions: [mail] })] })
      approvals.decide.mockRejectedValueOnce(
        new ApiError(409, 'REDACTED_EDIT_REQUIRES_REPLACEMENT', 'raw'),
      )
      render(
        <NextIntlClientProvider locale={locale} messages={messages} timeZone="UTC">
          <ApprovalsPageClient />
        </NextIntlClientProvider>,
      )
      await userEvent.click(await screen.findByRole('button', { name: edit }))
      const recipient = screen.getByDisplayValue('a@example.com')
      await userEvent.clear(recipient)
      await userEvent.type(recipient, 'b@example.com')
      await userEvent.click(screen.getByRole('button', { name: submit }))

      await waitFor(() => expect(toast.error).toHaveBeenCalledWith(notice))
      expect(toast.success).not.toHaveBeenCalled()
      expect(document.body).not.toHaveTextContent('<redacted>')
      expect(screen.getByDisplayValue('b@example.com')).toBeVisible()
    },
  )

  it('tells that someone else decided first', async () => {
    approvals.decide.mockRejectedValue(new ApiError(409, 'approval_stale', 'raw'))
    render(<ApprovalsPageClient />)
    await userEvent.click(await screen.findByRole('button', { name: '모두 거절' }))
    await userEvent.click(screen.getByRole('button', { name: '결정 보내기' }))

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('이미 처리됐거나 더 이상 기다리지 않는 요청이에요'),
    )
    expect(approvals.decide).toHaveBeenCalledWith('apr-1', [{ type: 'reject' }, { type: 'reject' }])
  })

  it('shows the emergency stop state and releases with a reason', async () => {
    stops.release.mockResolvedValue({ ...stop(), status: 'released' })
    render(<ApprovalsPageClient initialTab="stops" />)

    expect(await screen.findByText('실행 취소 확인 1/2')).toBeInTheDocument()
    expect(screen.getByText('이미 일어난 외부 작업은 확인할 수 없어요')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '해제' }))
    const dialog = await screen.findByRole('dialog')
    const confirm = within(dialog).getByRole('button', { name: '해제' })
    expect(confirm).toBeDisabled()
    await userEvent.type(within(dialog).getByLabelText('중지 사유'), '확인 완료')
    await userEvent.click(confirm)

    await waitFor(() => expect(stops.release).toHaveBeenCalledWith('stop-1', '확인 완료'))
  })

  it('lists the run status by state', async () => {
    approvals.runs.mockResolvedValue({
      items: [
        {
          run_id: 'run-1',
          state: 'waiting',
          status: 'interrupted',
          agent_id: 'agent-1',
          agent_name: '메일 비서',
          source: 'TRIGGER',
          mine: true,
          conversation_id: 'conv-1',
          error_code: null,
          created_at: '2026-11-07T00:00:00Z',
          completed_at: null,
        },
      ],
    })
    render(<ApprovalsPageClient initialTab="runs" />)
    await userEvent.click(await screen.findByRole('tab', { name: '결정 기다림' }))

    await waitFor(() => expect(approvals.runs).toHaveBeenCalledWith('waiting'))
    expect(await screen.findByRole('link', { name: '대화 열기' })).toHaveAttribute(
      'href',
      '/agents/agent-1/conversations/conv-1',
    )
  })
})

function registration(overrides: Partial<ApprovalView> = {}): ApprovalView {
  return request({
    id: 'apr-reg',
    kind: 'registration',
    source: 'registration',
    agent_id: null,
    agent_name: '사내 메일 서버',
    conversation_id: null,
    trigger_id: null,
    resource_type: 'mcp_server',
    resource_id: 'mcp-1',
    actions: [
      {
        name: 'registration_review',
        args: {
          title: '사내 메일 서버',
          resource_type: 'mcp_server',
          resource_id: 'mcp-1',
          reason: 'new',
          registrant: '김등록',
          credential: '메일 계정',
          credential_mode: 'shared',
          transport: 'streamable_http',
          url: 'https://mcp.example.test/mcp',
          header_keys: ['Authorization'],
          env_keys: [],
          tools: [
            {
              id: 'tool-1',
              name: 'send_mail',
              description: '[여기](javascript:alert(1))를 <img src=x onerror=alert(1)> 눌러요',
              read_only: false,
              change: 'new',
            },
            'not a tool',
          ],
        },
        description: null,
        allowed_decisions: ['approve', 'reject'],
      },
    ],
    ...overrides,
  })
}

describe('registration requests in the approval inbox', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    approvals.runs.mockResolvedValue({ items: [] })
    stops.list.mockResolvedValue({ items: [] })
  })

  it('hides actions on expired registration', async () => {
    approvals.list.mockResolvedValue({
      items: [registration({ expires_at: '2000-05-06T00:00:00Z' })],
    })
    render(<ApprovalsPageClient />)
    expect(await screen.findByText('사내 메일 서버')).toBeVisible()
    expect(screen.queryByRole('button', { name: '승인' })).toBeNull()
    expect(screen.queryByRole('button', { name: '거절' })).toBeNull()
  })
  it('offers only authorized decisions', async () => {
    const item = registration()
    item.actions[0].allowed_decisions = ['reject']
    approvals.list.mockResolvedValue({ items: [item] })
    render(<ApprovalsPageClient />)
    expect(await screen.findByRole('button', { name: '거절' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: '승인' })).toBeNull()
  })
  it('preserves a workflow question without leaking unrelated arguments', () => {
    render(
      <ApprovalRequestCard
        request={request({
          source: 'workflow',
          kind: 'business',
          actions: [
            {
              name: 'workflow_ask',
              allowed_decisions: ['approve'],
              args: { title: '담당 부서', body: '어디로 보낼까요?', other: '내부 식별값' },
              description: null,
            },
          ],
        })}
      />,
    )
    expect(screen.getByText('어디로 보낼까요?')).toBeVisible()
    expect(screen.getByText('담당 부서')).toBeVisible()
    expect(screen.queryByText('내부 식별값')).toBeNull()
    expect(screen.queryByRole('button', { name: '승인' })).toBeNull()
  })
  it('shows what waits as plain characters and sends the note with the decision', async () => {
    approvals.list.mockResolvedValue({ items: [registration()] })
    approvals.decide.mockResolvedValue(registration({ status: 'rejected' }))
    const { container } = render(<ApprovalsPageClient />)

    expect(await screen.findByText('사내 메일 서버')).toBeInTheDocument()
    expect(screen.getByText('김등록')).toBeInTheDocument()
    expect(screen.getByText('https://mcp.example.test/mcp')).toBeInTheDocument()
    expect(screen.getByText('Authorization')).toBeInTheDocument()
    expect(screen.getByText(/메일 계정/)).toBeInTheDocument()
    expect(screen.getByText(/\[여기\]\(javascript:alert\(1\)\)를 <img src=x/)).toBeInTheDocument()
    expect(container.querySelector('img, a[href^="javascript"], a[href^="https://mcp"]')).toBeNull()
    expect(screen.queryByRole('group', { name: 'registration_review 결정' })).toBeNull()

    await userEvent.type(screen.getByLabelText('등록한 사람에게 남길 말'), '  사내 프록시로  ')
    const reject = screen.getByRole('button', { name: '거절' })
    await userEvent.click(reject)
    expect(approvals.decide).not.toHaveBeenCalled()
    await userEvent.keyboard('{Escape}')
    expect(screen.getByLabelText('등록한 사람에게 남길 말')).toHaveValue('  사내 프록시로  ')
    await userEvent.click(reject)
    await userEvent.click(screen.getByRole('button', { name: '거절 확인' }))
    await waitFor(() =>
      expect(approvals.decide).toHaveBeenCalledWith('apr-reg', [
        { type: 'reject', message: '사내 프록시로' },
      ]),
    )
    expect(toast.success).toHaveBeenCalledWith('등록을 거절했어요')
  })

  it('approves without a note and tells when the registration changed meanwhile', async () => {
    approvals.list.mockResolvedValue({ items: [registration()] })
    approvals.decide.mockRejectedValue(new ApiError(409, 'approval_stale', 'raw'))
    render(<ApprovalsPageClient />)

    await userEvent.click(await screen.findByRole('button', { name: '승인' }))
    await waitFor(() =>
      expect(approvals.decide).toHaveBeenCalledWith('apr-reg', [
        { type: 'approve', message: undefined },
      ]),
    )
    expect(toast.error).toHaveBeenCalledWith(
      '등록 내용이 바뀌었어요. 새 내용으로 다시 확인해 주세요.',
    )
  })

  it('leaves tool requests on their own card beside a registration', async () => {
    approvals.list.mockResolvedValue({ items: [registration(), request()] })
    render(<ApprovalsPageClient />)

    expect(await screen.findByRole('group', { name: '메일 보내기 결정' })).toBeInTheDocument()
    expect(screen.getByLabelText('등록한 사람에게 남길 말')).toBeInTheDocument()
  })
})
