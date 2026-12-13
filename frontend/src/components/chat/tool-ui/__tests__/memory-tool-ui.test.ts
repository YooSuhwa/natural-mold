import { fireEvent, render, screen } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { AssistantThreadDynamicContext } from '../../assistant-thread-context'
import { ChatConversationContext } from '../../conversation-context'
import type { MemoryProposalSource } from '@/lib/types'

import {
  addMemoryToolResultIfSupported,
  memoryReasonLabelKey,
  memoryToolPillStatus,
  memoryResultFromProposal,
  SaveUserMemoryToolUI,
  shouldMemoryToolDefaultExpand,
} from '../memory-tool-ui'

vi.mock('next-intl', () => ({
  useTranslations: () => (key: string) => key,
}))

vi.mock('sonner', () => ({
  toast: {
    error: vi.fn(),
    success: vi.fn(),
  },
}))

const state = vi.hoisted(() => ({ error: false, content: 'User prefers concise Korean answers.' }))
vi.mock('@/lib/hooks/use-memory', () => ({
  useApproveMemoryProposal: () => ({ isPending: false, mutateAsync: vi.fn() }),
  useEditAndApproveMemoryProposal: () => ({ isPending: false, mutateAsync: vi.fn() }),
  useMemoryProposal: (id?: string) => ({
    isError: state.error,
    isFetchedAfterMount: true,
    data: id
      ? {
          id,
          user_id: 'owner',
          conversation_id: 'conversation',
          status: 'pending',
          action: 'create',
          scope: 'user',
          content: state.content,
        }
      : null,
  }),
  useRejectMemoryProposal: () => ({ isPending: false, mutateAsync: vi.fn() }),
}))

type ToolUiRender = {
  render: (props: {
    args: { content?: string; reason?: string | null; scope?: 'user' | 'agent' }
    result?: unknown
    status: { type: string }
    addResult?: (result: unknown) => void
  }) => ReactNode
}

const renderSaveUserMemory: ToolUiRender['render'] = (props) =>
  createElement(
    AssistantThreadDynamicContext.Provider,
    {
      value: {
        activities: [],
        agentImagePublicAsset: false,
        isBuilder: false,
        showMessageTimestamp: false,
        user: { id: 'owner' } as import('@/lib/types/user').User,
      },
    },
    createElement(
      ChatConversationContext.Provider,
      { value: 'conversation' },
      (SaveUserMemoryToolUI as unknown as ToolUiRender['render'])(props),
    ),
  )
it.each([true, false])('locks unavailable and masked proposals %s', (error) => {
  state.error = error
  state.content = '<redacted>'
  try {
    render(
      renderSaveUserMemory({
        args: {},
        result: {
          id: 'proposal-1',
          memory_event: 'memory_proposed',
          scope: 'user',
          content: 'stale raw content',
        },
        status: { type: 'complete' },
      }),
    )
    expect(screen.queryByTestId('memory-proposal-approve')).toBeNull()
    expect(screen.queryByText(/redacted|stale raw/)).toBeNull()
  } finally {
    state.error = false
    state.content = 'User prefers concise Korean answers.'
  }
})

describe('memory tool UI result bridge', () => {
  it('does not throw when the current assistant runtime cannot accept tool results', () => {
    const unsupportedAddResult = vi.fn(() => {
      throw new Error('Runtime does not support tool results.')
    })

    expect(() =>
      addMemoryToolResultIfSupported(unsupportedAddResult, {
        memory_event: 'memory_saved',
        content: 'User prefers concise answers.',
      }),
    ).not.toThrow()
    expect(unsupportedAddResult).toHaveBeenCalledTimes(1)
  })

  it('maps persisted proposal status back to the card event state', () => {
    const baseProposal = {
      id: 'proposal-1',
      user_id: 'user-1',
      agent_id: null,
      conversation_id: 'conversation-1',
      source_run_id: null,
      scope: 'user',
      content: 'User prefers concise answers.',
      reason: null,
      created_at: '2026-06-04T00:00:00',
      resolved_at: null,
      kind: 'fact',
      subject: 'self',
      topic: null,
      origin: 'agent_inferred',
      sensitivity: 'normal',
      flags: {},
      action: 'create',
      record_id: null,
      target_record_id: null,
      source_ids: null,
      profile_change: null,
      sources: [] as MemoryProposalSource[],
      bulk_block: null,
    } as const

    expect(memoryResultFromProposal({ ...baseProposal, status: 'pending' })).toMatchObject({
      memory_event: 'memory_proposed',
    })
    expect(memoryResultFromProposal({ ...baseProposal, status: 'approved' })).toMatchObject({
      memory_event: 'memory_saved',
    })
    expect(memoryResultFromProposal({ ...baseProposal, status: 'rejected' })).toMatchObject({
      memory_event: 'memory_rejected',
    })
  })

  it('uses a rejection-specific reason label for rejected memory events', () => {
    expect(memoryReasonLabelKey('memory_rejected')).toBe('rejectedReason')
    expect(memoryReasonLabelKey('memory_saved')).toBe('reason')
    expect(memoryReasonLabelKey('memory_proposed')).toBe('reason')
    expect(memoryReasonLabelKey(undefined)).toBe('reason')
  })

  it('keeps completed memory result cards collapsed by default', () => {
    expect(shouldMemoryToolDefaultExpand('memory_saved', 'complete')).toBe(false)
    expect(shouldMemoryToolDefaultExpand('memory_rejected', 'complete')).toBe(false)
    expect(shouldMemoryToolDefaultExpand(undefined, 'running')).toBe(false)
  })

  it('opens actionable memory proposals by default', () => {
    expect(shouldMemoryToolDefaultExpand('memory_proposed', 'complete')).toBe(true)
  })

  it('maps memory events to compact tool pill status tones', () => {
    expect(memoryToolPillStatus('memory_saved', 'complete')).toBe('success')
    expect(memoryToolPillStatus('memory_rejected', 'complete')).toBe('error')
    expect(memoryToolPillStatus('memory_proposed', 'complete')).toBe('loading')
    expect(memoryToolPillStatus(undefined, 'running')).toBe('loading')
  })

  it('syncs the editable draft when a streaming proposal result resolves content', () => {
    const proposalResult = JSON.stringify({
      memory_event: 'memory_proposed',
      id: 'proposal-1',
      scope: 'user',
      content: 'User prefers concise Korean answers.',
      reason: 'User said this preference.',
    })

    const view = render(
      renderSaveUserMemory({
        args: { content: '' },
        result: undefined,
        status: { type: 'running' },
      }),
    )

    view.rerender(
      renderSaveUserMemory({
        args: { content: '' },
        result: proposalResult,
        status: { type: 'complete' },
      }),
    )

    expect(screen.getAllByText('User prefers concise Korean answers.').length).toBeGreaterThan(0)
    expect(screen.getByTestId('memory-proposal-approve')).toBeEnabled()

    fireEvent.click(screen.getByTestId('memory-proposal-edit'))

    expect(screen.getByLabelText('contentLabel')).toHaveValue(
      'User prefers concise Korean answers.',
    )
  })
})
