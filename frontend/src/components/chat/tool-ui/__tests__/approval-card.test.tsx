import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react'
import { Profiler, type ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/lib/api/client'
import { HiTLContext, type HiTLContextValue } from '@/lib/chat/hitl-context'
import { createHiTLDecisionCoordinator } from '@/lib/chat/standard-interrupt'
import type { Decision } from '@/lib/types'
import { ApprovalCard } from '../approval-card'
import { GroupedApprovalCard } from '../grouped-approval-card'
import { useApprovalForm } from '../use-approval-form'

vi.mock('next-intl', () => ({
  useFormatter: () => ({ dateTime: () => 'deadline' }),
  useTranslations: () => (key: string, values?: { title?: string }) => values?.title ?? key,
}))

type ToolUiRender = {
  render: (props: {
    args: {
      approval_id?: string
      tool_name?: string
      tool_args?: Record<string, unknown>
      description?: string
      message?: string
      hitl_action_index?: number
      hitl_total_actions?: number
      hitl_interrupt_id?: string | null
      allowed_decisions?: string[]
      session_consent_eligible?: boolean
      tool_label?: string
      account_label?: string
      registered_tool?: boolean
      destination?: string
      approval_reason?: string
      cost_required?: boolean
      cost_preview?: unknown
      timeout_seconds?: number
    }
    result?: unknown
    status: { type: string }
    addResult?: (result: unknown) => void
  }) => ReactNode
}

const renderApproval = ApprovalCard as unknown as ToolUiRender['render']

function PendingApproval({ index = 0, count = 1 }: { index?: number; count?: number }) {
  return renderApproval({
    args: {
      approval_id: `interrupt:${index}`,
      tool_name: 'write_file',
      tool_args: { path: `report-${index}.md` },
      hitl_interrupt_id: 'interrupt',
      hitl_action_index: index,
      hitl_total_actions: count,
      allowed_decisions: ['approve', 'edit', 'reject'],
      session_consent_eligible: true,
    },
    status: { type: 'requires-action' },
  })
}

const verified = vi.hoisted(() => vi.fn<(id: string) => string | null>())
vi.mock('@/lib/hooks/use-verified-conversation-title', () => ({
  useVerifiedConversationTitle: verified,
}))

describe('ApprovalCard', () => {
  it('shows the reviewed account and destination with the reason for a new decision', () => {
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          approval_id: 'review-again',
          tool_name: 'send_note',
          tool_args: { count: 1 },
          account_label: 'Sample account',
          registered_tool: true,
          destination: 'https://example.test',
          approval_reason: 'account_changed',
          allowed_decisions: ['approve', 'reject'],
        },
        status: { type: 'requires-action' },
      })
    }
    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn() }}>
        <ApprovalUnderTest />
      </HiTLContext.Provider>,
    )
    expect(screen.getByText('send_note')).toBeVisible()
    expect(screen.getByText('Sample account')).toBeVisible()
    expect(screen.getByText('https://example.test')).toBeVisible()
    expect(screen.getByText('changedAccount')).toBeVisible()
  })

  it('등록한 이름으로 도구를 보여 주고 호출용 이름은 숨긴다', () => {
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          approval_id: 'korean-name',
          tool_name: 'http_39634a29',
          tool_args: {},
          tool_label: '상담 일정 조회',
          registered_tool: true,
          allowed_decisions: ['approve', 'reject'],
        },
        status: { type: 'requires-action' },
      })
    }
    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn() }}>
        <ApprovalUnderTest />
      </HiTLContext.Provider>,
    )
    expect(screen.getByText('상담 일정 조회')).toBeVisible()
    expect(document.body).not.toHaveTextContent('http_39634a29')
  })

  function imageGroup(
    registerDecision: HiTLContextValue['registerDecision'],
    summary = 'photo',
    expires = '2100-01-01T00:00:00Z',
  ) {
    return (
      <HiTLContext.Provider value={{ registerDecision, onResumeDecisions: vi.fn() }}>
        <GroupedApprovalCard count={2}>
          <PendingApproval count={2} />
          {renderApproval({
            args: {
              approval_id: 'interrupt:1',
              tool_name: 'execute_in_skill',
              tool_args: {},
              hitl_interrupt_id: 'interrupt',
              hitl_action_index: 1,
              hitl_total_actions: 2,
              allowed_decisions: ['approve', 'reject'],
              cost_required: true,
              cost_preview: {
                action_index: 1,
                provider: 'fixture',
                model: 'gpt-image-2',
                items: [{ summary, max: '0.04000000' }],
                currency: 'USD',
                max_total: '0.04000000',
                reference_files: [],
                allow_session: false,
                expires_at: expires,
              },
            },
            status: { type: 'requires-action' },
          })}
        </GroupedApprovalCard>
      </HiTLContext.Provider>
    )
  }

  it('requires a separate choice for a paid action hidden behind an ordinary one', async () => {
    const register = vi.fn()
    render(imageGroup(register))
    const all = screen.getByTestId('approval-approve-all-button')
    expect(all).toBeDisabled()
    fireEvent.click(all)
    expect(screen.queryByTestId('approval-send-batch')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'approve' }))
    fireEvent.click(await screen.findByRole('button', { name: 'approveOne' }))
    const send = await screen.findByTestId('approval-send-batch')
    expect(screen.getByText(/photo · 0.04 USD/)).toBeVisible()
    expect(register).not.toHaveBeenCalled()
    fireEvent.click(send)
    await waitFor(() => expect(register).toHaveBeenCalledTimes(2))
    expect(register.mock.calls[1][1]).toEqual({ type: 'approve' })
  })

  it('does not submit a staged image approval after its quote changes', async () => {
    const register = vi.fn()
    const view = render(imageGroup(register))
    fireEvent.click(screen.getByRole('button', { name: 'approve' }))
    fireEvent.click(await screen.findByRole('button', { name: 'approveOne' }))
    const send = await screen.findByTestId('approval-send-batch')
    view.rerender(imageGroup(register, 'another image'))
    expect(send).toBeDisabled()
    fireEvent.click(send)
    expect(register).not.toHaveBeenCalled()
    fireEvent.click(
      within(screen.getByTestId('approval-action-1')).getByRole('button', { name: 'changeChoice' }),
    )
    fireEvent.click(await screen.findByRole('button', { name: 'approveOne' }))
    expect(await screen.findByTestId('approval-send-batch')).toBeEnabled()
  })

  it('checks the cost deadline at final submission even before the next timer tick', async () => {
    const register = vi.fn()
    const expiry = Date.now() + 60000
    render(imageGroup(register, 'photo', new Date(expiry).toISOString()))
    fireEvent.click(screen.getByRole('button', { name: 'approve' }))
    fireEvent.click(await screen.findByRole('button', { name: 'approveOne' }))
    const send = await screen.findByTestId('approval-send-batch')
    const clock = vi.spyOn(Date, 'now').mockReturnValue(expiry)
    try {
      fireEvent.click(send)
      expect(register).not.toHaveBeenCalled()
    } finally {
      clock.mockRestore()
    }
  })

  it('keeps recipients visible through final review and blocks stale or unverified destinations', async () => {
    const registerDecision = vi.fn()
    const id = (i: number) => '12345678-1234-4321-8234-12345678900' + i
    const view = () => (
      <HiTLContext.Provider value={{ registerDecision, onResumeDecisions: vi.fn() }}>
        <GroupedApprovalCard count={2}>
          {[0, 1].map((index) => (
            <div key={index}>
              {renderApproval({
                args: {
                  approval_id: 'intr:' + index,
                  tool_name: 'send_to_conversation',
                  tool_args: { conversation_id: id(index), message: 'private-body' },
                  hitl_interrupt_id: 'intr',
                  hitl_action_index: index,
                  hitl_total_actions: 2,
                  allowed_decisions: ['approve', 'reject'],
                },
                status: { type: 'requires-action' },
              })}
            </div>
          ))}
        </GroupedApprovalCard>
      </HiTLContext.Provider>
    )
    verified.mockImplementation((key) => (key === id(0) ? 'Room A' : null))
    const { rerender } = render(view())
    expect(screen.getByText('Room A')).toBeVisible()
    const all = screen.getByTestId('approval-approve-all-button')
    expect(all).toBeDisabled()
    verified.mockImplementation((key) => (key === id(0) ? 'Room A' : 'Room B'))
    rerender(view())
    fireEvent.click(all)
    const send = await screen.findByTestId('approval-send-batch')
    expect(send).toBeEnabled()
    expect(screen.getByText('Room A')).toBeVisible()
    expect(screen.getByText('Room B')).toBeVisible()
    expect(document.body).not.toHaveTextContent('private-body')
    expect(document.body).not.toHaveTextContent(id(1))
    verified.mockImplementation((key) => (key === id(0) ? 'Room A' : 'Room C'))
    rerender(view())
    expect(send).toBeDisabled()
    expect(screen.getByText('Room C')).toBeVisible()
    verified.mockReturnValue(null)
    rerender(view())
    expect(send).toBeDisabled()
    expect(screen.queryByText('Room B')).toBeNull()
    fireEvent.click(send)
    expect(registerDecision).not.toHaveBeenCalled()
  })

  it('moves focus to the next step and review without stealing focus on arrival', async () => {
    render(
      <HiTLContext.Provider value={{ registerDecision: vi.fn(), onResumeDecisions: vi.fn() }}>
        <GroupedApprovalCard count={2}>
          <PendingApproval index={0} count={2} />
          <PendingApproval index={1} count={2} />
        </GroupedApprovalCard>
      </HiTLContext.Provider>,
    )
    const first = screen.getByRole('button', { name: 'approve' })
    first.focus()
    fireEvent.click(first)
    await waitFor(() => expect(screen.getByRole('heading')).toHaveFocus())
    fireEvent.click(screen.getByRole('button', { name: 'approve' }))
    await screen.findByTestId('approval-send-batch')
    await waitFor(() => expect(screen.getByRole('heading')).toHaveFocus())
    expect(screen.getByRole('heading')).toHaveTextContent('reviewBatch')
  })

  it.each(['signed', 'signed group', 'legacy'] as const)(
    'handles an elapsed approval deadline in a %s chat',
    async (mode) => {
      const onResumeDecisions = vi
        .fn<HiTLContextValue['onResumeDecisions']>()
        .mockResolvedValue(undefined)
      const registerDecision = vi
        .fn<NonNullable<HiTLContextValue['registerDecision']>>()
        .mockResolvedValue(undefined)
      const addResult = vi.fn()
      function TimedApproval({ index = 0 }: { index?: number }) {
        return renderApproval({
          args: {
            approval_id: `timed:${index}`,
            hitl_interrupt_id: 'timed',
            hitl_action_index: index,
            hitl_total_actions: mode === 'signed group' ? 2 : 1,
            timeout_seconds: 1,
            allowed_decisions: ['approve', 'reject'],
          },
          status: { type: 'requires-action' },
          addResult,
        })
      }
      const expiresAt = new Date(Date.now() + 1000).toISOString()
      const context: HiTLContextValue =
        mode !== 'legacy'
          ? {
              canRespond: true,
              approvalGeneration: 'timed-checkpoint',
              deadlineFor: () => expiresAt,
              canRespondTo: (id, index) =>
                id === 'timed' && (index === 0 || (mode === 'signed group' && index === 1)),
              registerDecision,
              onResumeDecisions,
            }
          : { onResumeDecisions, deadlineFor: () => expiresAt }
      vi.useFakeTimers()
      try {
        render(
          <HiTLContext.Provider value={context}>
            {mode === 'signed group' ? (
              <GroupedApprovalCard count={2}>
                <TimedApproval index={0} />
                <TimedApproval index={1} />
              </GroupedApprovalCard>
            ) : (
              <TimedApproval />
            )}
          </HiTLContext.Provider>,
        )
        expect(screen.getAllByText('0:01')[0]).toBeVisible()
        await act(async () => {
          await vi.advanceTimersByTimeAsync(3000)
        })
        expect(screen.getAllByText('expired')[0]).toBeVisible()
        expect(screen.queryByRole('button', { name: 'approve' })).toBeNull()
        expect(onResumeDecisions).not.toHaveBeenCalled()
        expect(registerDecision).not.toHaveBeenCalled()
        expect(addResult).not.toHaveBeenCalled()
      } finally {
        vi.useRealTimers()
      }
    },
  )

  it('requires a bound action for direct approval-form callbacks in a signed chat', async () => {
    const onResumeDecisions = vi
      .fn<HiTLContextValue['onResumeDecisions']>()
      .mockResolvedValue(undefined)
    const registerDecision = vi.fn<NonNullable<HiTLContextValue['registerDecision']>>()
    function mountForm(value: HiTLContextValue) {
      return renderHook(() => useApprovalForm({ isComplete: false }), {
        wrapper: ({ children }) => (
          <HiTLContext.Provider value={value}>{children}</HiTLContext.Provider>
        ),
      })
    }
    const signed = mountForm({
      approvalGeneration: 'checkpoint',
      canRespond: true,
      canRespondTo: (id, index) => id === 'interrupt' && index === 0,
      registerDecision,
      onResumeDecisions,
    })
    expect(signed.result.current.isLocked).toBe(true)
    await act(async () => {
      await signed.result.current.handleApprove()
      await signed.result.current.handleRevision()
    })
    expect(signed.result.current.submitted).toBeNull()
    expect(registerDecision).not.toHaveBeenCalled()
    expect(onResumeDecisions).not.toHaveBeenCalled()
    signed.unmount()

    const builder = mountForm({ onResumeDecisions })
    expect(builder.result.current.isLocked).toBe(false)
    await act(async () => builder.result.current.handleApprove())
    expect(builder.result.current.submitted).toBe('approved')
    expect(onResumeDecisions).toHaveBeenCalledExactlyOnceWith([{ type: 'approve' }], 'approve')
  })

  it('only enables a signed action and its session grant after its own slot is confirmed', async () => {
    const registerDecision = vi
      .fn<NonNullable<HiTLContextValue['registerDecision']>>()
      .mockResolvedValue(undefined)
    const onResumeDecisions = vi.fn<HiTLContextValue['onResumeDecisions']>()
    const view = (canRespond: boolean, expectedId: string, expectedIndex: number) => (
      <HiTLContext.Provider
        value={{
          canRespond,
          approvalGeneration: canRespond ? 'checkpoint' : null,
          canRespondTo: (id, index) => id === expectedId && index === expectedIndex,
          registerDecision,
          onResumeDecisions,
        }}
      >
        <PendingApproval />
      </HiTLContext.Provider>
    )
    const { rerender } = render(view(false, 'interrupt', 0))
    function expectLocked() {
      for (const name of ['approve', 'edit', 'reject'])
        expect(screen.queryByRole('button', { name })).toBeNull()
      expect(screen.queryByRole('checkbox', { name: 'allowForSession' })).toBeNull()
      expect(registerDecision).not.toHaveBeenCalled()
      expect(onResumeDecisions).not.toHaveBeenCalled()
    }
    expectLocked()
    rerender(view(true, 'different-interrupt', 0))
    expectLocked()
    rerender(view(true, 'interrupt', 1))
    expectLocked()
    rerender(view(true, 'interrupt', 0))
    fireEvent.click(screen.getByRole('checkbox', { name: 'allowForSession' }))
    fireEvent.click(screen.getByRole('button', { name: 'approve' }))
    expect(await screen.findByText('approved')).toBeVisible()
    expect(registerDecision).toHaveBeenCalledExactlyOnceWith(
      0,
      { type: 'approve', scope: 'session' },
      'approved',
      'interrupt',
    )
    rerender(view(false, 'interrupt', 0))
    expect(screen.getByText('approved')).toBeVisible()
    expect(screen.queryByRole('button', { name: 'approve' })).toBeNull()
    expect(onResumeDecisions).not.toHaveBeenCalled()
  })

  it.each(['direct', 'recheck'])('resets staged group votes on %s rollover', async (mode) => {
    const registerDecision = vi
      .fn<NonNullable<HiTLContextValue['registerDecision']>>()
      .mockResolvedValue(undefined)
    const onResumeDecisions = vi.fn<HiTLContextValue['onResumeDecisions']>()
    const view = (approvalGeneration: string | null, interruptId = 'interrupt') => (
      <HiTLContext.Provider
        value={{
          canRespond: approvalGeneration !== null,
          approvalGeneration,
          canRespondTo: (id, index) => id === interruptId && (index === 0 || index === 1),
          registerDecision,
          onResumeDecisions,
        }}
      >
        <GroupedApprovalCard count={2}>
          <PendingApproval index={0} count={2} />
          <PendingApproval index={1} count={2} />
        </GroupedApprovalCard>
      </HiTLContext.Provider>
    )
    const { rerender } = render(view('checkpoint-a', 'historical-interrupt'))
    expect(screen.getByRole('button', { name: 'approveAll' })).toBeDisabled()
    rerender(view('checkpoint-a'))
    fireEvent.click(screen.getByRole('button', { name: 'approve' }))
    await waitFor(() => expect(screen.getByTestId('approval-action-1')).toBeVisible())
    expect(registerDecision).not.toHaveBeenCalled()

    if (mode === 'recheck') {
      rerender(view(null))
      expect(screen.getByRole('button', { name: 'approveAll' })).toBeDisabled()
    }
    rerender(view('checkpoint-b'))
    expect(screen.getByTestId('approval-group')).toHaveAttribute('data-hitl-pending-actions', '2')
    expect(screen.getByTestId('approval-action-0')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: 'reject' }))
    fireEvent.click(screen.getByRole('button', { name: 'rejectConfirm' }))
    await waitFor(() => expect(screen.getByTestId('approval-action-1')).toBeVisible())
    expect(registerDecision).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'approve' }))
    fireEvent.click(await screen.findByTestId('approval-send-batch'))
    expect(await screen.findByText('allActionsCompleted')).toBeVisible()
    expect(registerDecision.mock.calls).toEqual([
      [0, { type: 'reject' }, 'rejected', 'interrupt'],
      [1, { type: 'approve' }, 'approved', 'interrupt'],
    ])
    rerender(view(null))
    expect(screen.getByText('allActionsCompleted')).toBeVisible()
    rerender(view('checkpoint-c', 'another-interrupt'))
    expect(screen.getByText('allActionsCompleted')).toBeVisible()
    expect(registerDecision).toHaveBeenCalledTimes(2)
    expect(onResumeDecisions).not.toHaveBeenCalled()
  })

  it('uses neutral card surfaces for single and grouped pending approvals', () => {
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          approval_id: 'neutral-approval',
          tool_name: 'write_file',
          tool_args: { path: 'report.md' },
        },
        status: { type: 'requires-action' },
      })
    }

    const { rerender } = render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn() }}>
        <ApprovalUnderTest />
      </HiTLContext.Provider>,
    )

    const singleCard = screen.getByText('approvalRequired').closest('.moldy-chat-card')
    expect(singleCard).toHaveClass('border-border', 'bg-card', 'text-foreground')
    expect(singleCard).not.toHaveClass('moldy-status-surface')

    rerender(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn() }}>
        <GroupedApprovalCard count={2}>
          <div>pending actions</div>
        </GroupedApprovalCard>
      </HiTLContext.Provider>,
    )

    expect(screen.getByTestId('approval-group')).toHaveClass(
      'border-border',
      'bg-card',
      'text-foreground',
    )
    expect(screen.getByTestId('approval-group')).not.toHaveClass('moldy-status-surface')
  })

  it('resumes approval even when the runtime cannot accept tool results', async () => {
    const onResumeDecisions = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    const unsupportedAddResult = vi.fn(() => {
      throw new Error('Runtime does not support tool results.')
    })
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          approval_id: 'toolu-1',
          tool_name: 'write_file',
          tool_args: {
            file_path: '/runtime/today_diary.md',
            content: '오늘 하루 기록',
          },
        },
        status: { type: 'requires-action' },
        addResult: unsupportedAddResult,
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions }}>
        <ApprovalUnderTest />
      </HiTLContext.Provider>,
    )

    fireEvent.click(screen.getByText('approve'))

    await waitFor(() => {
      expect(onResumeDecisions).toHaveBeenCalledWith([{ type: 'approve' }], 'approved')
    })
    expect(unsupportedAddResult).toHaveBeenCalledTimes(1)
  })

  it('keeps the approval pending when resume fails', async () => {
    const onResumeDecisions = vi.fn<() => Promise<void>>().mockRejectedValue(new Error('stale'))
    const addResult = vi.fn()
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          approval_id: 'toolu-1',
          tool_name: 'write_file',
          tool_args: { file_path: '/runtime/report.md' },
        },
        status: { type: 'requires-action' },
        addResult,
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions }}>
        <ApprovalUnderTest />
      </HiTLContext.Provider>,
    )

    fireEvent.click(screen.getByText('approve'))

    expect(await screen.findByText('resumeFailed')).toBeVisible()
    expect(addResult).not.toHaveBeenCalled()
    expect(screen.getByText('approve')).toBeEnabled()
  })

  it('passes the LangGraph interrupt id when registering an approval decision', async () => {
    const registerDecision = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          approval_id: 'interrupt-approval:0',
          tool_name: 'write_file',
          tool_args: { path: 'report.md' },
          hitl_action_index: 0,
          hitl_total_actions: 1,
          hitl_interrupt_id: 'interrupt-approval',
        },
        status: { type: 'requires-action' },
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn(), registerDecision }}>
        <ApprovalUnderTest />
      </HiTLContext.Provider>,
    )

    fireEvent.click(screen.getByText('approve'))

    await waitFor(() => {
      expect(registerDecision).toHaveBeenCalledWith(
        0,
        { type: 'approve' },
        'approved',
        'interrupt-approval',
      )
    })
  })

  it('keeps a rejected result visible after LangGraph resume accepts the decision', async () => {
    const registerDecision = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          approval_id: 'interrupt-approval:0',
          tool_name: 'execute_in_skill',
          tool_args: { command: 'node scripts/create_docx.cjs' },
          hitl_action_index: 0,
          hitl_total_actions: 1,
          hitl_interrupt_id: 'interrupt-approval',
        },
        status: { type: 'requires-action' },
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn(), registerDecision }}>
        <ApprovalUnderTest />
      </HiTLContext.Provider>,
    )

    fireEvent.click(screen.getByText('reject'))
    fireEvent.click(screen.getByText('rejectConfirm'))

    await waitFor(() => {
      expect(registerDecision).toHaveBeenCalledWith(
        0,
        { type: 'reject', message: undefined },
        'rejected',
        'interrupt-approval',
      )
    })
    expect(await screen.findByText('rejected')).toBeVisible()
  })

  it('gives the rejection reason textarea its translated accessible name', () => {
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          approval_id: 'reject-name',
          tool_name: 'write_file',
          tool_args: { path: 'report.md' },
        },
        status: { type: 'requires-action' },
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn() }}>
        <ApprovalUnderTest />
      </HiTLContext.Provider>,
    )

    fireEvent.click(screen.getByText('reject'))

    expect(screen.getByRole('textbox', { name: 'rejectReasonLabel' })).toBeInTheDocument()
  })

  it('redacts sensitive approval descriptions and args before rendering', () => {
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          approval_id: 'interrupt-approval:0',
          tool_name: 'execute_in_skill',
          description:
            "Args: {'command': 'node scripts/create_docx.cjs', 'api_key': 'raw-secret-value'}",
          tool_args: {
            command: 'node scripts/create_docx.cjs',
            api_key: 'raw-secret-value',
            usage_metadata: { prompt_tokens: 12 },
          },
          allowed_decisions: ['approve', 'edit', 'reject'],
        },
        status: { type: 'requires-action' },
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn() }}>
        <ApprovalUnderTest />
      </HiTLContext.Provider>,
    )

    expect(document.body.textContent).not.toContain('raw-secret-value')
    expect(document.body.textContent).not.toContain('prompt_tokens')
    expect(document.body.textContent).not.toContain('create_docx')
    expect(screen.queryByText('edit')).toBeNull()
  })

  it('renders tool args as a readable key/value list, not a raw JSON dump', () => {
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          approval_id: 'toolu-kv',
          tool_name: 'write_file',
          tool_args: { file_path: 'report.md', overwrite: true },
        },
        status: { type: 'requires-action' },
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn() }}>
        <ApprovalUnderTest />
      </HiTLContext.Provider>,
    )

    expect(screen.queryByText('file_path')).toBeNull()
    expect(screen.getByText('report.md')).toBeInTheDocument()
    expect(screen.queryByText('overwrite')).toBeNull()
    expect(document.body.textContent).not.toContain('"file_path"')
    expect(document.body.textContent).not.toContain('{\n')
  })

  it('drops the langchain boilerplate description (header/tool/args duplication)', () => {
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          approval_id: 'toolu-boiler',
          tool_name: 'execute_in_skill',
          tool_args: { command: 'node build.cjs' },
          description:
            'Tool execution requires approval\n\nTool: execute_in_skill\nArgs: {"command": "node build.cjs"}',
        },
        status: { type: 'requires-action' },
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn() }}>
        <ApprovalUnderTest />
      </HiTLContext.Provider>,
    )

    expect(document.body.textContent).not.toContain('Tool execution requires approval')
    expect(document.body.textContent).not.toContain('Args: {')
    expect(screen.getByText('builtins.execute_in_skill.name')).toBeInTheDocument()
  })

  it('explains checking and storing the diagram without displaying the shell command', () => {
    function ApproveDiagram() {
      return renderApproval({
        args: {
          approval_id: 'draw',
          tool_name: 'execute_in_skill',
          tool_args: {
            skill_directory: '/runtime/skills/diagram-design',
            command:
              'python scripts/export_png.py draft-' + 'v'.repeat(32) + ' "$OUTPUTS_DIR/여정.png" 2',
          },
        },
        status: { type: 'requires-action' },
      })
    }
    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn() }}>
        <ApproveDiagram />
      </HiTLContext.Provider>,
    )
    expect(screen.getByText('builtins.diagramExport.name')).toBeInTheDocument()
    expect(screen.getByText('builtins.diagramExport.description')).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/scripts\/|draft-|OUTPUTS_DIR/)
    expect(screen.getByTestId('approval-approve-button')).toBeInTheDocument()
  })

  it('names the skill in the headline instead of the generic execute_in_skill', () => {
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          approval_id: 'toolu-skill',
          tool_name: 'execute_in_skill',
          tool_args: {
            skill_directory: '/skills/docx-document',
            command: 'node scripts/create_docx.cjs',
          },
        },
        status: { type: 'requires-action' },
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn() }}>
        <ApprovalUnderTest />
      </HiTLContext.Provider>,
    )

    expect(screen.getByText('builtins.document.name')).toBeInTheDocument()
    expect(screen.queryByText('docx-document')).toBeNull()
    expect(document.body.textContent).not.toContain('execute_in_skill')
  })

  it('locks secret fields read-only and submits <redacted> for the backend to restore', async () => {
    const registerDecision = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          approval_id: 'interrupt-approval:0',
          tool_name: 'write_file',
          tool_args: {
            file_path: '/runtime/report.md',
            api_key: '<redacted>',
            destination: '<redacted>',
          },
          hitl_action_index: 0,
          hitl_total_actions: 1,
          hitl_interrupt_id: 'interrupt-approval',
          allowed_decisions: ['approve', 'edit', 'reject'],
        },
        status: { type: 'requires-action' },
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn(), registerDecision }}>
        <ApprovalUnderTest />
      </HiTLContext.Provider>,
    )

    fireEvent.click(screen.getByText('edit'))

    expect(screen.queryByLabelText('api_key')).toBeNull()
    expect(screen.queryByLabelText('destination')).toBeNull()
    expect(screen.queryByRole('button', { name: 'approve' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'reject' })).toBeNull()
    expect(screen.getByRole('button', { name: 'editAndApprove' })).toBeDisabled()
    const path = screen.getByLabelText('fields.file_path')
    fireEvent.change(path, { target: { value: '../invalid' } })
    expect(path).toHaveAccessibleDescription('invalidField')
    fireEvent.change(path, {
      target: { value: 'updated.md' },
    })
    fireEvent.click(screen.getByText('editAndApprove'))

    await waitFor(() => {
      expect(registerDecision).toHaveBeenCalledWith(
        0,
        {
          type: 'edit',
          edited_action: {
            name: 'write_file',
            args: {
              file_path: '/runtime/updated.md',
              api_key: '<redacted>',
              destination: '<redacted>',
            },
          },
        },
        'editApproved',
        'interrupt-approval',
      )
    })
  })

  it('never presents an unregistered command as an editable field', async () => {
    const registerDecision = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          approval_id: 'interrupt-approval:0',
          tool_args: { command: 'node old.cjs' },
          hitl_action_index: 0,
          hitl_total_actions: 1,
          hitl_interrupt_id: 'interrupt-approval',
          allowed_decisions: ['approve', 'edit', 'reject'],
        },
        status: { type: 'requires-action' },
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn(), registerDecision }}>
        <ApprovalUnderTest />
      </HiTLContext.Provider>,
    )

    expect(screen.queryByText('edit')).toBeNull()
    expect(screen.queryByText('node old.cjs')).toBeNull()
    expect(registerDecision).not.toHaveBeenCalled()
  })

  function renderCard(args: Record<string, unknown>, hitl?: Record<string, unknown>) {
    function ApprovalUnderTest() {
      return renderApproval({
        args: args as never,
        status: { type: 'requires-action' },
      })
    }
    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn(), ...hitl } as never}>
        <ApprovalUnderTest />
      </HiTLContext.Provider>,
    )
  }

  it('hides the edit button when allowed_decisions excludes edit', () => {
    renderCard({
      approval_id: 'gate-1',
      tool_name: 'execute_in_skill',
      tool_args: { command: 'node build.cjs' },
      allowed_decisions: ['approve', 'reject'],
    })

    expect(screen.getByText('approve')).toBeInTheDocument()
    expect(screen.getByText('reject')).toBeInTheDocument()
    expect(screen.queryByText('edit')).toBeNull()
  })

  it('shows no decision buttons when the review config is missing (empty allow-list)', () => {
    renderCard({
      approval_id: 'gate-none',
      tool_name: 'delete_record',
      tool_args: { id: 7 },
      allowed_decisions: [],
    })

    expect(screen.getByTestId('approval-no-review-config')).toHaveTextContent('noReviewConfig')
    expect(screen.queryByText('approve')).toBeNull()
    expect(screen.queryByText('reject')).toBeNull()
    expect(screen.queryByText('edit')).toBeNull()
  })

  it('shows approve, edit, and reject when all are allowed', () => {
    renderCard({
      approval_id: 'gate-2',
      tool_name: 'write_file',
      tool_args: { file_path: 'report.md' },
      allowed_decisions: ['approve', 'edit', 'reject'],
    })

    expect(screen.getByText('approve')).toBeInTheDocument()
    expect(screen.getByText('edit')).toBeInTheDocument()
    expect(screen.getByText('reject')).toBeInTheDocument()
    expect(screen.getAllByRole('button').map((node) => node.textContent)).toEqual([
      'edit',
      'reject',
      'approve',
    ])
  })

  it('keeps the draft and announces a failed rejection before explicit retry', async () => {
    const onResumeDecisions = vi
      .fn()
      .mockRejectedValueOnce(new Error('retry'))
      .mockResolvedValue(undefined)
    let focusAtFailure: Element | null = null
    function captureFocus() {
      if (screen.queryByRole('alert')) focusAtFailure ??= document.activeElement
    }
    render(
      <HiTLContext.Provider value={{ onResumeDecisions, refreshPending: vi.fn() }}>
        <Profiler id="rejection" onRender={captureFocus}>
          <PendingApproval />
        </Profiler>
      </HiTLContext.Provider>,
    )
    fireEvent.click(screen.getByText('reject'))
    const reason = () => screen.getByRole('textbox', { name: 'rejectReasonLabel' })
    fireEvent.change(reason(), { target: { value: '수정이 필요해요' } })
    fireEvent.click(screen.getByText('rejectConfirm'))
    expect(await screen.findByRole('alert')).toHaveTextContent('resumeFailed')
    expect(reason()).toHaveValue('수정이 필요해요')
    expect(focusAtFailure).toBe(reason())
    expect(reason()).toHaveFocus()
    expect(screen.queryByText('approve')).toBeNull()
    expect(onResumeDecisions).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByText('rejectConfirm'))
    expect(await screen.findByRole('status')).toHaveTextContent(/^rejected$/)
    expect(screen.queryByRole('alert')).toBeNull()
    expect(onResumeDecisions).toHaveBeenCalledTimes(2)
    expect(onResumeDecisions).toHaveBeenLastCalledWith(
      [{ type: 'reject', message: '수정이 필요해요' }],
      'rejected',
    )
  })

  it.each([undefined, { decision: 'unknown' }, 'invalid'])(
    'does not claim approval for a completed tool without a valid decision (%j)',
    (result) => {
      function Completed() {
        return renderApproval({ args: {}, status: { type: 'complete' }, result })
      }
      render(<Completed />)
      expect(screen.queryByText('approved')).toBeNull()
    },
  )

  it('preserves a saved rejection without announcing the private reason', () => {
    function Completed() {
      return renderApproval({
        args: {},
        status: { type: 'complete' },
        result: JSON.stringify({ decision: 'rejected', reason: 'private' }),
      })
    }
    render(<Completed />)
    expect(document.body).not.toHaveTextContent('private')
    expect(screen.getByRole('status')).toHaveTextContent(/^rejected$/)
    expect(screen.queryByText('approved')).toBeNull()
  })

  it('links to the original review route when no arguments are safe to show', () => {
    renderCard({
      approval_id: 'masked',
      tool_name: 'unknown_operation',
      tool_args: { internal: 'private-marker' },
      allowed_decisions: ['approve', 'reject'],
    })
    expect(screen.getByRole('link', { name: 'reviewInbox' })).toHaveAttribute('href', '/approvals')
    expect(document.body).not.toHaveTextContent('private-marker')
    expect(document.body).not.toHaveTextContent('unknown_operation')
  })

  it('falls back to approve+reject (no edit) when allowed_decisions is missing', () => {
    renderCard({
      approval_id: 'gate-3',
      tool_name: 'write_file',
      tool_args: { file_path: 'report.md' },
    })

    expect(screen.getByText('approve')).toBeInTheDocument()
    expect(screen.getByText('reject')).toBeInTheDocument()
    expect(screen.queryByText('edit')).toBeNull()
  })

  it('shows only reject (with confirm) when allowed_decisions is reject-only', async () => {
    const registerDecision = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    renderCard(
      {
        approval_id: 'gate-4:0',
        tool_name: 'send_email',
        tool_args: { to: 'x@y' },
        hitl_action_index: 0,
        hitl_total_actions: 1,
        hitl_interrupt_id: 'gate-4',
        allowed_decisions: ['reject'],
      },
      { registerDecision },
    )

    expect(screen.queryByText('approve')).toBeNull()
    expect(screen.queryByText('edit')).toBeNull()
    expect(screen.getByText('reject')).toBeInTheDocument()

    fireEvent.click(screen.getByText('reject'))
    fireEvent.click(screen.getByText('rejectConfirm'))

    await waitFor(() => {
      expect(registerDecision).toHaveBeenCalledWith(
        0,
        { type: 'reject', message: undefined },
        'rejected',
        'gate-4',
      )
    })
  })

  it('세션 동의 옵션은 review_configs 플래그가 있을 때만 렌더된다', () => {
    renderCard({
      approval_id: 'consent-0',
      tool_name: 'test_skill_draft',
      tool_args: { command: 'python scripts/run.py' },
      allowed_decisions: ['approve', 'reject'],
    })
    expect(screen.queryByTestId('approval-session-consent')).toBeNull()
  })

  it('associates the session consent checkbox with its translated label', () => {
    renderCard({
      approval_id: 'consent-name',
      tool_name: 'test_skill_draft',
      tool_args: { command: 'python scripts/run.py' },
      allowed_decisions: ['approve', 'reject'],
      session_consent_eligible: true,
    })

    expect(screen.getByRole('checkbox', { name: 'allowForSession' })).toBeInTheDocument()
  })

  it('동의 체크 후 승인하면 decision에 scope:session이 첨부된다', async () => {
    const onResumeDecisions = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    renderCard(
      {
        approval_id: 'consent-1',
        tool_name: 'test_skill_draft',
        tool_args: { command: 'python scripts/run.py' },
        allowed_decisions: ['approve', 'reject'],
        session_consent_eligible: true,
      },
      { onResumeDecisions },
    )

    fireEvent.click(screen.getByTestId('approval-session-consent'))
    fireEvent.click(screen.getByText('approve'))

    await waitFor(() => {
      expect(onResumeDecisions).toHaveBeenCalledWith(
        [{ type: 'approve', scope: 'session' }],
        'approved',
      )
    })
  })

  it('동의 체크 없이 승인하면 표준 approve만 전송된다', async () => {
    const onResumeDecisions = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    renderCard(
      {
        approval_id: 'consent-2',
        tool_name: 'test_skill_draft',
        tool_args: { command: 'python scripts/run.py' },
        allowed_decisions: ['approve', 'reject'],
        session_consent_eligible: true,
      },
      { onResumeDecisions },
    )

    expect(screen.getByText('allowForSession')).toBeInTheDocument()
    fireEvent.click(screen.getByText('approve'))

    await waitFor(() => {
      expect(onResumeDecisions).toHaveBeenCalledWith([{ type: 'approve' }], 'approved')
    })
  })

  it.each(['expire', 'partial'])('guards final submission after %s', async (mode) => {
    const registerDecision = vi
      .fn()
      .mockResolvedValueOnce(undefined)
      .mockRejectedValueOnce(new Error('retry'))
      .mockResolvedValue(undefined)
    const deadline = Date.now() + 50000
    const view = (expired = false) => (
      <HiTLContext.Provider
        value={{
          onResumeDecisions: vi.fn(),
          registerDecision,
          deadlineFor: (_, index) =>
            new Date(expired && index === 1 ? 1000 : deadline).toISOString(),
        }}
      >
        <GroupedApprovalCard count={2}>
          {[0, 1].map((index) => (
            <div key={index}>
              {renderApproval({
                args: {
                  approval_id: 'a' + index,
                  tool_name: 'send_email',
                  tool_args: {},
                  hitl_action_index: index,
                  hitl_total_actions: 2,
                  hitl_interrupt_id: 'intr',
                  allowed_decisions: ['approve', 'reject'],
                },
                status: { type: 'requires-action' },
              })}
            </div>
          ))}
        </GroupedApprovalCard>
      </HiTLContext.Provider>
    )
    const { rerender } = render(view())
    fireEvent.click(screen.getByTestId('approval-approve-all-button'))
    const button = await screen.findByTestId('approval-send-batch')
    if (mode === 'expire') {
      rerender(view(true))
      expect(button).toBeDisabled()
      fireEvent.click(button)
      expect(registerDecision).not.toHaveBeenCalled()
    } else {
      fireEvent.click(button)
      await screen.findByRole('alert')
      fireEvent.click(screen.getByTestId('approval-send-batch'))
      await waitFor(() =>
        expect(registerDecision.mock.calls.map((args) => args[0])).toEqual([0, 1, 1]),
      )
    }
  })
  it('shows one approval at a time and sends only after explicit confirmation', async () => {
    const registerDecision = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    function Card({ index }: { index: number }) {
      return renderApproval({
        args: {
          approval_id: `intr:${index}`,
          tool_name: `tool-${index + 1}`,
          tool_args: { command: `cmd-${index + 1}` },
          hitl_action_index: index,
          hitl_total_actions: 2,
          hitl_interrupt_id: 'intr',
          allowed_decisions: ['approve', 'reject'],
        },
        status: { type: 'requires-action' },
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn(), registerDecision }}>
        <GroupedApprovalCard count={2}>
          <Card index={0} />
          <Card index={1} />
        </GroupedApprovalCard>
      </HiTLContext.Provider>,
    )

    expect(screen.getByTestId('approval-action-0')).toBeVisible()
    expect(screen.getByTestId('approval-action-1')).not.toBeVisible()

    fireEvent.click(screen.getAllByTestId('approval-approve-button')[0])
    await waitFor(() => expect(screen.getByTestId('approval-action-1')).toBeVisible())
    expect(registerDecision).not.toHaveBeenCalled()

    fireEvent.click(
      within(screen.getByTestId('approval-action-1')).getByTestId('approval-approve-button'),
    )
    const send = await screen.findByTestId('approval-send-batch')
    expect(registerDecision).not.toHaveBeenCalled()
    fireEvent.click(send)
    fireEvent.click(send)
    await waitFor(() => expect(registerDecision).toHaveBeenCalledTimes(2))
    expect(registerDecision).toHaveBeenNthCalledWith(1, 0, { type: 'approve' }, 'approved', 'intr')
    expect(registerDecision).toHaveBeenNthCalledWith(2, 1, { type: 'approve' }, 'approved', 'intr')
  })

  it('marks the group complete only after every async approval resolves', async () => {
    let resolveActionZero: (() => void) | undefined
    let resolveActionOne: (() => void) | undefined
    const registerDecision = vi.fn(
      (actionIndex: number) =>
        new Promise<void>((resolve) => {
          if (actionIndex === 0) resolveActionZero = resolve
          if (actionIndex === 1) resolveActionOne = resolve
        }),
    )
    function Card({ index }: { index: number }) {
      return renderApproval({
        args: {
          approval_id: `intr:${index}`,
          tool_name: 'execute_in_skill',
          tool_args: { command: `cmd-${index}` },
          hitl_action_index: index,
          hitl_total_actions: 2,
          hitl_interrupt_id: 'intr',
          allowed_decisions: ['approve', 'reject'],
        },
        status: { type: 'requires-action' },
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn(), registerDecision }}>
        <GroupedApprovalCard count={2}>
          <Card index={0} />
          <Card index={1} />
        </GroupedApprovalCard>
      </HiTLContext.Provider>,
    )

    expect(screen.queryByText('approvalRequired')).toBeNull()
    expect(screen.getByText('approveAll')).toBeInTheDocument()

    const group = screen.getByTestId('approval-group')
    fireEvent.click(screen.getByTestId('approval-approve-all-button'))
    const send = await screen.findByTestId('approval-send-batch')
    expect(registerDecision).not.toHaveBeenCalled()
    fireEvent.click(send)
    await waitFor(() => {
      expect(registerDecision).toHaveBeenCalledWith(0, { type: 'approve' }, 'approved', 'intr')
      expect(registerDecision).toHaveBeenCalledWith(1, { type: 'approve' }, 'approved', 'intr')
    })
    expect(screen.getByTestId('approval-send-batch')).toBeDisabled()
    expect(screen.queryByText('allActionsCompleted')).toBeNull()

    resolveActionZero?.()
    expect(screen.getByTestId('approval-send-batch')).toBeDisabled()
    expect(screen.queryByText('allActionsCompleted')).toBeNull()

    resolveActionOne?.()
    await waitFor(() => {
      expect(screen.getByText('allActionsCompleted')).toBeInTheDocument()
    })
    expect(group).toHaveAttribute('data-hitl-pending-actions', '0')
  })

  it('says why the privacy check refused a batch', async () => {
    const registerDecision = vi
      .fn<() => Promise<void>>()
      .mockRejectedValue(new ApiError(422, 'CONVERSATION_GATE_PRIVATE_EDIT', 'refused'))
    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn(), registerDecision }}>
        <GroupedApprovalCard count={2}>
          <PendingApproval count={2} />
          <PendingApproval index={1} count={2} />
        </GroupedApprovalCard>
      </HiTLContext.Provider>,
    )

    fireEvent.click(screen.getByTestId('approval-approve-all-button'))
    fireEvent.click(await screen.findByTestId('approval-send-batch'))

    expect(await screen.findByRole('alert')).toHaveTextContent('gate_private_edit')
    expect(screen.getByTestId('approval-group')).toHaveAttribute('data-hitl-pending-actions', '2')
  })

  it('keeps a rejected item draft after the entire batch fails', async () => {
    const onResumeDecisions = vi.fn().mockRejectedValueOnce(new Error('retry'))
    const item = (index: number) =>
      renderApproval({
        args: {
          approval_id: 'row' + index,
          tool_name: 'write_file',
          tool_args: { file_path: 'report.md' },
          hitl_action_index: index,
          hitl_total_actions: 2,
          hitl_interrupt_id: 'intr',
          allowed_decisions: ['approve', 'reject'],
        },
        status: { type: 'requires-action' },
      })
    render(
      <HiTLContext.Provider value={{ onResumeDecisions }}>
        <GroupedApprovalCard count={2}>
          {item(0)}
          {item(1)}
        </GroupedApprovalCard>
      </HiTLContext.Provider>,
    )
    fireEvent.click(screen.getAllByText('reject')[0])
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '먼저 확인해 주세요' } })
    fireEvent.click(screen.getByText('rejectConfirm'))
    fireEvent.click(await screen.findByRole('button', { name: 'approve' }))
    fireEvent.click(await screen.findByTestId('approval-send-batch'))
    await screen.findByRole('alert')
    expect(await screen.findByRole('textbox')).toHaveValue('먼저 확인해 주세요')
    expect(onResumeDecisions).toHaveBeenCalledTimes(1)
  })

  it('retries the full coordinator batch after the final grouped approval resume fails', async () => {
    const onResumeDecisions = vi
      .fn<
        (decisions: Decision[], displayText?: string, interruptId?: string | null) => Promise<void>
      >()
      .mockRejectedValueOnce(new Error('resume rejected'))
      .mockResolvedValueOnce(undefined)
    const coordinator = createHiTLDecisionCoordinator({
      totalActions: 2,
      interruptId: 'intr',
      resume: onResumeDecisions,
    })
    const registerDecision = (actionIndex: number, decision: Decision, displayText?: string) =>
      coordinator.registerDecision(actionIndex, decision, displayText)
    function Card({ index }: { index: number }) {
      return renderApproval({
        args: {
          approval_id: `intr:${index}`,
          tool_name: 'execute_in_skill',
          tool_args: { command: `cmd-${index}` },
          hitl_action_index: index,
          hitl_total_actions: 2,
          hitl_interrupt_id: 'intr',
          allowed_decisions: ['approve', 'reject'],
        },
        status: { type: 'requires-action' },
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions, registerDecision }}>
        <GroupedApprovalCard count={2}>
          <Card index={0} />
          <Card index={1} />
        </GroupedApprovalCard>
      </HiTLContext.Provider>,
    )

    const group = screen.getByTestId('approval-group')
    const approveAll = screen.getByTestId('approval-approve-all-button')
    fireEvent.click(approveAll)
    fireEvent.click(await screen.findByTestId('approval-send-batch'))
    expect(await screen.findByRole('alert')).toHaveTextContent('resumeFailed')
    await waitFor(() => {
      expect(group).toHaveAttribute('data-hitl-pending-actions', '2')
      expect(approveAll).toBeEnabled()
    })
    expect(screen.getByText('pendingCount')).toBeInTheDocument()
    expect(screen.queryByText('allActionsCompleted')).toBeNull()
    expect(screen.queryByText('approved')).toBeNull()

    expect(onResumeDecisions).toHaveBeenCalledWith(
      [{ type: 'approve' }, { type: 'approve' }],
      'approved | approved',
      'intr',
    )

    fireEvent.click(approveAll)
    fireEvent.click(await screen.findByTestId('approval-send-batch'))
    await waitFor(() => {
      expect(onResumeDecisions).toHaveBeenCalledTimes(2)
      expect(screen.getByText('allActionsCompleted')).toBeInTheDocument()
    })
    expect(onResumeDecisions).toHaveBeenLastCalledWith(
      [{ type: 'approve' }, { type: 'approve' }],
      'approved | approved',
      'intr',
    )
    expect(group).toHaveAttribute('data-hitl-pending-actions', '0')
  })

  it('keeps reject and edit rows pending until their manual decisions resolve', async () => {
    const registerDecision = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    function Card({ index }: { index: number }) {
      return renderApproval({
        args: {
          approval_id: `intr:${index}`,
          tool_name: 'write_file',
          tool_args: { file_path: `report-${index}.md` },
          hitl_action_index: index,
          hitl_total_actions: 3,
          hitl_interrupt_id: 'intr',
          allowed_decisions: index === 1 ? ['approve', 'edit', 'reject'] : ['approve', 'reject'],
        },
        status: { type: 'requires-action' },
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn(), registerDecision }}>
        <GroupedApprovalCard count={3}>
          <Card index={0} />
          <Card index={1} />
          <Card index={2} />
        </GroupedApprovalCard>
      </HiTLContext.Provider>,
    )

    const group = screen.getByTestId('approval-group')
    fireEvent.click(
      within(screen.getByTestId('approval-action-0')).getByRole('button', { name: 'reject' }),
    )
    fireEvent.click(screen.getByText('rejectConfirm'))
    await waitFor(() => {
      expect(group).toHaveAttribute('data-hitl-pending-actions', '2')
    })
    expect(registerDecision).not.toHaveBeenCalled()

    fireEvent.click(screen.getByText('edit'))
    fireEvent.change(screen.getByLabelText('fields.file_path'), { target: { value: 'changed.md' } })
    fireEvent.click(screen.getByText('editAndApprove'))
    await waitFor(() => {
      expect(group).toHaveAttribute('data-hitl-pending-actions', '1')
    })
    expect(registerDecision).not.toHaveBeenCalled()

    fireEvent.click(screen.getByTestId('approval-approve-button'))
    await screen.findByTestId('approval-send-batch')
    expect(registerDecision).not.toHaveBeenCalled()
    fireEvent.click(screen.getAllByText('changeChoice')[2])
    fireEvent.click(await screen.findByRole('button', { name: 'reject' }))
    fireEvent.click(screen.getByText('rejectConfirm'))
    fireEvent.click(await screen.findByTestId('approval-send-batch'))
    await waitFor(() => {
      expect(screen.getByText('allActionsCompleted')).toBeInTheDocument()
    })
    expect(registerDecision).toHaveBeenCalledTimes(3)
    expect(registerDecision.mock.calls).toEqual([
      [0, { type: 'reject' }, 'rejected', 'intr'],
      [
        1,
        { type: 'edit', edited_action: { name: 'write_file', args: { file_path: 'changed.md' } } },
        'editApproved',
        'intr',
      ],
      [2, { type: 'reject' }, 'rejected', 'intr'],
    ])
    expect(group).toHaveAttribute('data-hitl-pending-actions', '0')
  })

  it('does not let "모두 승인" override a card the user put into reject mode', async () => {
    const registerDecision = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    function Card({ index }: { index: number }) {
      return renderApproval({
        args: {
          approval_id: `intr:${index}`,
          tool_name: 'execute_in_skill',
          tool_args: { command: `cmd-${index}` },
          hitl_action_index: index,
          hitl_total_actions: 2,
          hitl_interrupt_id: 'intr',
          allowed_decisions: ['approve', 'reject'],
        },
        status: { type: 'requires-action' },
      })
    }

    render(
      <HiTLContext.Provider value={{ onResumeDecisions: vi.fn(), registerDecision }}>
        <GroupedApprovalCard count={2}>
          <Card index={0} />
          <Card index={1} />
        </GroupedApprovalCard>
      </HiTLContext.Provider>,
    )

    fireEvent.click(screen.getAllByText('reject')[0])
    fireEvent.click(screen.getByTestId('approval-approve-all-button'))

    await waitFor(() =>
      expect(screen.getByTestId('approval-group')).toHaveAttribute(
        'data-hitl-pending-actions',
        '1',
      ),
    )
    expect(registerDecision).not.toHaveBeenCalled()
    expect(registerDecision).not.toHaveBeenCalledWith(
      0,
      { type: 'approve' },
      expect.anything(),
      expect.anything(),
    )

    fireEvent.click(screen.getByText('rejectConfirm'))
    fireEvent.click(await screen.findByTestId('approval-send-batch'))
    await waitFor(() => expect(registerDecision).toHaveBeenCalledTimes(2))
    expect(registerDecision).toHaveBeenCalledWith(0, { type: 'reject' }, 'rejected', 'intr')
    expect(registerDecision).toHaveBeenCalledWith(1, { type: 'approve' }, 'approved', 'intr')
  })
})

it.each([
  ['confirm_gmail_recipient', 'to', '[이메일]', 'approved@example.org'],
  ['confirm_contact_search', 'query', '[전화번호]', '010-7834-5601'],
])('only sends the private field in the review answer for %s', async (name, field, mask, value) => {
  const onResumeDecisions = vi.fn().mockResolvedValue(undefined)
  const addResult = vi.fn()
  function Card() {
    return renderApproval({
      args: {
        approval_id: 'private-action',
        tool_name: name,
        tool_args: { [field]: mask, destination: 'Directory', subject: 'Sample' },
        allowed_decisions: ['edit', 'reject'],
      },
      status: { type: 'requires-action' },
      addResult,
    })
  }
  render(
    <HiTLContext.Provider value={{ onResumeDecisions }}>
      <Card />
    </HiTLContext.Provider>,
  )
  expect(screen.queryByText('approve')).toBeNull()
  fireEvent.click(screen.getByText('edit'))
  const input = screen.getByRole('textbox')
  expect(input).toHaveValue('')
  expect(input).toHaveAttribute('autocomplete', 'off')
  fireEvent.change(input, { target: { value } })
  fireEvent.click(screen.getByText('editAndApprove'))
  await waitFor(() => expect(onResumeDecisions).toHaveBeenCalledOnce())
  expect(onResumeDecisions.mock.calls[0][0][0].edited_action.args[field]).toBe(value)
  expect(addResult).toHaveBeenCalledOnce()
  expect(JSON.stringify(addResult.mock.calls)).not.toContain(value)
  expect(screen.queryByDisplayValue(value)).toBeNull()
  expect(screen.queryByText(value)).toBeNull()
})

it('approves using the original chat arguments without another input field', async () => {
  const onResumeDecisions = vi.fn().mockResolvedValue(undefined)
  const addResult = vi.fn()
  function Card() {
    return renderApproval({
      args: {
        approval_id: 'private-action',
        tool_name: 'confirm_private_arguments',
        tool_args: {
          destination: 'Directory · lookup_order',
          arguments: '{"customer":"[이메일]#1"}',
        },
        allowed_decisions: ['approve', 'reject'],
      },
      status: { type: 'requires-action' },
      addResult,
    })
  }
  render(
    <HiTLContext.Provider value={{ onResumeDecisions }}>
      <Card />
    </HiTLContext.Provider>,
  )
  expect(screen.getByText('Directory · lookup_order')).toBeInTheDocument()
  expect(screen.getByText(/이메일\]#1/)).toBeInTheDocument()
  expect(screen.queryByRole('textbox')).toBeNull()
  expect(screen.queryByText('edit')).toBeNull()
  fireEvent.click(screen.getByTestId('approval-approve-button'))
  await waitFor(() => expect(onResumeDecisions).toHaveBeenCalledOnce())
  expect(onResumeDecisions.mock.calls[0][0]).toEqual([{ type: 'approve' }])
})
