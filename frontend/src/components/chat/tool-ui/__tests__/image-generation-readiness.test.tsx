import { act, fireEvent } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { render, screen, userEvent } from '../../../../../tests/test-utils'
import { HiTLContext, type HiTLContextValue } from '@/lib/chat/hitl-context'
import { ImageApprovalToolUI, ImageChoiceToolUI } from '../image-generation-ui'

function card(
  kind: 'choice' | 'approval',
  hitl: HiTLContextValue,
  { annotated = true, complete = false }: { annotated?: boolean; complete?: boolean } = {},
) {
  const args = {
    phase: 6,
    auto_prompt: 'Original',
    prompt: 'Original',
    image_url: '/images/preview.png',
    ...(annotated && { hitl_interrupt_id: 'image-review', hitl_action_index: 1 }),
  }
  const Component = kind === 'choice' ? ImageChoiceToolUI : ImageApprovalToolUI
  return (
    <HiTLContext.Provider value={hitl}>
      <Component
        type="tool-call"
        toolName={`image_${kind}`}
        toolCallId="image-card"
        argsText={JSON.stringify(args)}
        args={args}
        status={complete ? { type: 'complete' } : { type: 'requires-action', reason: 'interrupt' }}
        addResult={vi.fn()}
        respondToApproval={vi.fn()}
        resume={vi.fn()}
      />
    </HiTLContext.Provider>
  )
}

const label = '새 방식으로 다시 고르기'
const button = () => screen.getByRole('button', { name: label })

describe.each([
  ['choice', 'generate'],
  ['approval', 'regenerate'],
] as const)('legacy image_%s', (kind, choice) => {
  const decision = { type: 'respond', message: JSON.stringify({ choice }) }

  it('offers only the new avatar flow and sends just the verified action', async () => {
    const hitl = {
      canRespond: true,
      onResumeDecisions: vi.fn(),
      registerDecision: vi.fn(),
      approvalGeneration: 'checkpoint-1',
      canRespondTo: (id?: string | null, index?: number) => id === 'image-review' && index === 1,
    }
    const { rerender } = render(card(kind, { ...hitl, canRespond: false }))
    expect(screen.getAllByRole('button')).toHaveLength(1)
    expect(button()).toBeDisabled()
    fireEvent.click(button())
    rerender(card(kind, hitl, { annotated: false }))
    expect(button()).toBeDisabled()
    rerender(card(kind, { ...hitl, canRespondTo: () => false }))
    expect(button()).toBeDisabled()
    expect(hitl.registerDecision).not.toHaveBeenCalled()

    rerender(card(kind, hitl))
    expect(screen.getAllByRole('button')).toHaveLength(1)
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
    expect(screen.queryByText('Original')).not.toBeInTheDocument()
    await userEvent.setup().click(button())
    expect(hitl.registerDecision.mock.calls).toEqual([[1, decision, label, 'image-review']])
    expect(hitl.onResumeDecisions).not.toHaveBeenCalled()
    rerender(card(kind, { ...hitl, canRespond: false, approvalGeneration: null }))
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    rerender(card(kind, { ...hitl, approvalGeneration: 'checkpoint-2' }))
    expect(button()).toBeEnabled()
  })

  it('leaves a replacement approval available if an older acknowledgement fails', async () => {
    const old = Promise.withResolvers<void>()
    const hitl = {
      canRespond: true,
      approvalGeneration: 'first',
      onResumeDecisions: vi.fn(),
      registerDecision: vi.fn().mockReturnValueOnce(old.promise),
    }
    const { rerender } = render(card(kind, hitl))
    fireEvent.click(button())
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    rerender(card(kind, { ...hitl, approvalGeneration: 'second' }))
    await act(async () => old.reject(new Error('Old checkpoint')))
    expect(button()).toBeEnabled()
  })

  it('rechecks a slot that lost permission after rendering', () => {
    const canRespondTo = vi.fn().mockReturnValue(true)
    const hitl = {
      canRespond: true,
      canRespondTo,
      registerDecision: vi.fn(),
      onResumeDecisions: vi.fn(),
    }
    render(card(kind, hitl))
    expect(button()).toBeEnabled()
    canRespondTo.mockReturnValue(false)
    fireEvent.click(button())
    expect(hitl.registerDecision).not.toHaveBeenCalled()
    expect(hitl.onResumeDecisions).not.toHaveBeenCalled()
  })

  it('retries failed legacy responses and hides the action on completed cards', async () => {
    const hitl = {
      onResumeDecisions: vi.fn().mockRejectedValueOnce(new Error('Retry')),
      registerDecision: vi.fn(),
    }
    const { rerender } = render(card(kind, hitl, { annotated: false }))
    const user = userEvent.setup()
    await user.click(button())
    expect(button()).toBeEnabled()
    await user.click(button())
    expect(hitl.onResumeDecisions.mock.calls).toEqual([
      [[decision], label],
      [[decision], label],
    ])
    expect(hitl.registerDecision).not.toHaveBeenCalled()
    rerender(card(kind, { ...hitl, canRespond: false }, { complete: true }))
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })
})
