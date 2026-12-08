import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { HiTLContext, type HiTLContextValue } from '@/lib/chat/hitl-context'
import { createHiTLDecisionCoordinator } from '@/lib/chat/standard-interrupt'
import type { Decision } from '@/lib/types'
import { ApprovalCard } from '../approval-card'
import { GroupedApprovalCard } from '../grouped-approval-card'
import { useApprovalForm } from '../use-approval-form'

vi.mock('next-intl', () => ({
  useTranslations: () => (key: string) => key,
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

describe('ApprovalCard', () => {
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
      const context: HiTLContextValue =
        mode !== 'legacy'
          ? {
              canRespond: true,
              approvalGeneration: 'timed-checkpoint',
              canRespondTo: (id, index) =>
                id === 'timed' && (index === 0 || (mode === 'signed group' && index === 1)),
              registerDecision,
              onResumeDecisions,
            }
          : { onResumeDecisions }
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
        if (mode === 'signed group') {
          expect(screen.queryByText('0:01')).toBeNull()
          expect(screen.getByRole('button', { name: 'approveAll' })).toBeEnabled()
        } else {
          expect(screen.getByText('0:01')).toBeVisible()
        }
        await act(async () => {
          await vi.advanceTimersByTimeAsync(3000)
        })
        if (mode !== 'legacy') {
          if (mode === 'signed group') {
            expect(screen.queryByText('expired')).toBeNull()
            expect(screen.getByTestId('approval-group')).toHaveAttribute(
              'data-hitl-pending-actions',
              '2',
            )
          } else {
            expect(screen.getByText('expired')).toBeVisible()
          }
          expect(onResumeDecisions).not.toHaveBeenCalled()
          expect(registerDecision).not.toHaveBeenCalled()
          expect(addResult).not.toHaveBeenCalled()
        } else {
          expect(screen.getByText('rejected')).toBeVisible()
          expect(onResumeDecisions).toHaveBeenCalledExactlyOnceWith(
            [{ type: 'reject', message: 'autoRejected' }],
            'rejected',
          )
          expect(addResult).toHaveBeenCalledExactlyOnceWith({
            decision: 'rejected',
            reason: 'autoRejected',
          })
        }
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
      for (const name of ['approve', 'edit', 'reject']) {
        const action = screen.getByRole('button', { name })
        expect(action).toBeDisabled()
        action.click()
      }
      const consent = screen.getByRole('checkbox', { name: 'allowForSession' })
      expect(consent).toBeDisabled()
      consent.click()
      expect(consent).not.toBeChecked()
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
    expect(document.body.textContent).toContain('<redacted>')

    fireEvent.click(screen.getByText('args'))
    expect(document.body.textContent).not.toContain('raw-secret-value')
    expect(document.body.textContent).toContain('prompt_tokens')

    fireEvent.click(screen.getByText('edit'))
    expect(document.body.textContent).not.toContain('raw-secret-value')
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

    fireEvent.click(screen.getByText('args'))

    // Each arg name is a label; scalar values render plainly (no JSON quotes).
    expect(screen.getByText('file_path')).toBeInTheDocument()
    expect(screen.getByText('report.md')).toBeInTheDocument()
    expect(screen.getByText('overwrite')).toBeInTheDocument()
    expect(screen.getByText('true')).toBeInTheDocument()
    // Not the old raw `JSON.stringify(args, null, 2)` dump.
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

    // The auto-generated boilerplate (which just repeats the header/tool/args)
    // is suppressed, but the tool name itself is still shown.
    expect(document.body.textContent).not.toContain('Tool execution requires approval')
    expect(document.body.textContent).not.toContain('Args: {')
    expect(screen.getByText('execute_in_skill')).toBeInTheDocument()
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

    // Headline names the actual skill; the generic mechanism name is gone.
    expect(screen.getByText('docx-document')).toBeInTheDocument()
    expect(document.body.textContent).not.toContain('execute_in_skill')
  })

  // Replaces the old "restores redacted placeholders" test, which injected an
  // UN-redacted tool_args and asserted client-side restoration — a path that is
  // a no-op in production (tool_args arrive already redacted) and gave false
  // confidence. The real contract: the secret field is locked read-only and the
  // card submits <redacted>; the BACKEND restores it from the checkpoint by
  // index (covered by test_hitl_wire.py).
  it('locks secret fields read-only and submits <redacted> for the backend to restore', async () => {
    const registerDecision = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          approval_id: 'interrupt-approval:0',
          tool_name: 'write_file',
          // Production shape: tool_args arrive already redacted (key-based).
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

    // Secret field is locked: disabled and masked as <redacted> — not editable.
    const secretField = screen.getByLabelText('api_key') as HTMLInputElement
    expect(secretField).toBeDisabled()
    expect(secretField).toHaveValue('<redacted>')
    expect(screen.getByLabelText('destination')).toBeDisabled()

    // Only the non-secret field is editable; no raw JSON textarea.
    fireEvent.change(screen.getByLabelText('file_path'), {
      target: { value: '/runtime/updated.md' },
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

  it('submits an edit without a tool name (backend fills it by index)', async () => {
    const registerDecision = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    function ApprovalUnderTest() {
      return renderApproval({
        args: {
          // No tool_name — a merged raw-model-call slot can arrive without it.
          // Edit must still submit (no invalidJson abort); the backend fills
          // edited_action.name by positional index.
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

    fireEvent.click(screen.getByText('edit'))
    fireEvent.change(screen.getByLabelText('command'), {
      target: { value: 'node new.cjs' },
    })
    fireEvent.click(screen.getByText('editAndApprove'))

    await waitFor(() => {
      expect(registerDecision).toHaveBeenCalledWith(
        0,
        { type: 'edit', edited_action: { args: { command: 'node new.cjs' } } },
        'editApproved',
        'interrupt-approval',
      )
    })
    expect(screen.queryByText('invalidJson')).toBeNull()
  })

  // ── allowed_decisions 버튼 게이팅 ──────────────────────────────────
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

  // ── 세션 동의 옵션 (스킬 빌더 AD-4) ─────────────────────────────────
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

  // ── 멀티액션 그룹 카드 (모두 승인) ──────────────────────────────────
  it('shows one approval at a time and flushes the existing decision batch on the last step', async () => {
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

    // Compact cards drop their own "승인이 필요합니다" header; the group owns the
    // count header + the single approve-all button.
    expect(screen.queryByText('approvalRequired')).toBeNull()
    expect(screen.getByText('approveAll')).toBeInTheDocument()

    const group = screen.getByTestId('approval-group')
    fireEvent.click(screen.getByTestId('approval-approve-all-button'))

    await waitFor(() => {
      expect(registerDecision).toHaveBeenCalledWith(0, { type: 'approve' }, 'approved', 'intr')
      expect(registerDecision).toHaveBeenCalledWith(1, { type: 'approve' }, 'approved', 'intr')
    })
    await waitFor(() => {
      expect(group).toHaveAttribute('data-hitl-pending-actions', '1')
    })
    expect(screen.getByText('pendingCount')).toBeInTheDocument()
    expect(screen.queryByText('allActionsCompleted')).toBeNull()

    resolveActionZero?.()
    await waitFor(() => {
      expect(group).toHaveAttribute('data-hitl-pending-actions', '1')
    })
    expect(screen.queryByText('allActionsCompleted')).toBeNull()

    resolveActionOne?.()
    await waitFor(() => {
      expect(screen.getByText('allActionsCompleted')).toBeInTheDocument()
    })
    expect(group).toHaveAttribute('data-hitl-pending-actions', '0')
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
          tool_name: 'execute_in_skill',
          tool_args: { command: `cmd-${index}` },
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
    fireEvent.click(screen.getByTestId('approval-action-0').querySelectorAll('button')[2])
    fireEvent.click(screen.getByText('rejectConfirm'))
    await waitFor(() => {
      expect(group).toHaveAttribute('data-hitl-pending-actions', '2')
    })
    expect(registerDecision).not.toHaveBeenCalled()

    fireEvent.click(screen.getByText('edit'))
    fireEvent.click(screen.getByText('editAndApprove'))
    await waitFor(() => {
      expect(group).toHaveAttribute('data-hitl-pending-actions', '1')
    })
    expect(registerDecision).not.toHaveBeenCalled()

    fireEvent.click(screen.getByTestId('approval-approve-button'))
    await waitFor(() => {
      expect(screen.getByText('allActionsCompleted')).toBeInTheDocument()
    })
    expect(registerDecision).toHaveBeenCalledTimes(3)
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

    // Card 0: enter reject mode (reason input open, not yet confirmed).
    fireEvent.click(screen.getAllByText('reject')[0])
    // Approve all.
    fireEvent.click(screen.getByTestId('approval-approve-all-button'))

    await waitFor(() =>
      expect(screen.getByTestId('approval-group')).toHaveAttribute(
        'data-hitl-pending-actions',
        '1',
      ),
    )
    expect(registerDecision).not.toHaveBeenCalled()
    // Card 0 (mid-reject) must NOT have been silently approved.
    expect(registerDecision).not.toHaveBeenCalledWith(
      0,
      { type: 'approve' },
      expect.anything(),
      expect.anything(),
    )

    fireEvent.click(screen.getByText('rejectConfirm'))
    await waitFor(() => expect(registerDecision).toHaveBeenCalledTimes(2))
    expect(registerDecision).toHaveBeenCalledWith(0, { type: 'reject' }, 'rejected', 'intr')
    expect(registerDecision).toHaveBeenCalledWith(1, { type: 'approve' }, 'approved', 'intr')
  })
})
